"""Hair and cloth chains for our runtime models (plan 5.2, "Hair and cloth physics", milestone A5).

A model spec's "physics" section names groups of vertices that should swing (hair, a hood, cloth flaps) and the
collision shapes they must stay out of. tools/render/fxm.py calls build() to turn each group into chains of new joints
(appended after the game's skeleton), re-weights the group's vertices onto them, and writes the chains and colliders
into the .fxm; ffxo_render simulates the chains each frame and poses those joints.

    "physics": {
      "groups": [
        {"name": "hair", "segments": [0, 1, 2, 3], "anchor": "SkeletonNode_61",
         "centre": [0, -16.7, 0.1], "start": 1.0,              # radial: strands spread out from a centre
         "strands": 10, "joints": 3,
         "stiffness": 0.15, "damping": 0.1, "gravity": 0.3, "follow": 0.6, "radius": 0.12, "limit": 20, "wind": 1,
         "colliders": ["head", "neck"]},
        {"name": "hood", "segments": [10], "anchor": "SkeletonNode_6",
         "direction": [0, 1, 0.5], "start": 0.0, ...}          # hanging: strands run along a direction
      ],
      "colliders": [
        {"name": "head", "joint": "SkeletonNode_61", "a": [0, -16.7, 0.05], "radius": 1.0},
        {"name": "neck", "joint": "SkeletonNode_59", "a": [...], "b": [...], "radius": 0.6}
      ]
    }

All points are in the model's bind space (game model space: game units, Y down, the character faces -Z).

A group's vertices are split into "strands" (k-means: by direction from the centre, or by position across the
direction), and each strand becomes a chain of "joints" joints placed along it, from "start" (radial: the distance
from the centre where the chain begins, about the scalp; hanging: the fraction of the strand's length to skip at its
top) to its far end. Joint 0 is pinned to the anchor joint; the rest swing. A vertex is weighted between the two chain
joints around it, and between its strand and the next nearest one ("blend", in the clustering's units), so strands
bend smoothly; near the root its weight goes back to its original joints.

Simulation settings, per group (all per 1/60 s step):
- stiffness  0..1   how far each step pulls a joint back to where the animation alone would put it
- damping    0..1   how much of its speed a joint loses each step
- gravity           x the real one (98 game units/s^2, +Y)
- follow     0..1   how much of the anchor's movement the chain takes along rigidly (1 = none is left to swing)
- radius            the joints' collision radius (game units)
- limit             degrees a segment may swing away from its animated direction
- wind              x the global wind
- colliders         names of the colliders it collides with (default all)
"""
from __future__ import annotations

import struct

import numpy as np

SIM_KEYS = ("stiffness", "damping", "gravity", "follow", "radius", "limit", "wind")
SIM_DEFAULTS = {"stiffness": 0.1, "damping": 0.1, "gravity": 1.0, "follow": 0.5, "radius": 0.1, "limit": 30.0, "wind": 1.0}
GROUP_KEYS = {"name", "segments", "anchor", "centre", "direction", "start", "strands", "joints", "blend", "colliders",
              "note", *SIM_KEYS}
COLLIDER_KEYS = {"name", "joint", "a", "b", "radius", "note"}

PHYS_HEAD = struct.Struct("<4I")           # groups, chains, colliders, reserved
GROUP_NAME_BYTES = 32
CHAIN = struct.Struct("<5I7f16x")          # first joint, joint count, anchor joint, group, collider mask; SIM_KEYS
COLLIDER = struct.Struct("<if3f3f")        # joint, radius, a, b (in the joint's bind-local space)
assert CHAIN.size == 64 and COLLIDER.size == 32
MAX_COLLIDERS = 32


class Built:
    def __init__(self):
        self.group_names: list[str] = []
        self.joint_names: list[str] = []
        self.joint_parents: list[int] = []
        self.joint_positions: list[np.ndarray] = []        # bind space
        self.chains: list[dict] = []                       # first, count, anchor, group, mask, sim
        self.colliders: list[dict] = []                    # name, joint, radius, a, b (bind space), local_a, local_b
        self.weights: dict[int, tuple[list[int], list[float]]] = {}   # global vertex -> 4 joints, 4 weights
        self.notes: list[str] = []
        self.problems: list[str] = []
        self.strand_of: dict[int, int] = {}                # global vertex -> chain index (previews)

    def pack(self) -> bytes:
        out = bytearray(PHYS_HEAD.pack(len(self.group_names), len(self.chains), len(self.colliders), 0))
        for n in self.group_names:
            b = n.encode("utf-8")[:GROUP_NAME_BYTES - 1]
            out += b + b"\0" * (GROUP_NAME_BYTES - len(b))
        for c in self.chains:
            out += CHAIN.pack(c["first"], c["count"], c["anchor"], c["group"], c["mask"], *(float(c["sim"][k]) for k in SIM_KEYS))
        for c in self.colliders:
            out += COLLIDER.pack(c["joint"], float(c["radius"]), *c["local_a"], *c["local_b"])
        return bytes(out)


def unpack(d: bytes, o: int) -> tuple[dict, int]:
    """The physics block at offset o: (contents, offset after it)."""
    ng, nc, nl, _ = PHYS_HEAD.unpack_from(d, o)
    o += PHYS_HEAD.size
    groups = []
    for _ in range(ng):
        groups.append(d[o:o + GROUP_NAME_BYTES].split(b"\0")[0].decode())
        o += GROUP_NAME_BYTES
    chains = []
    for _ in range(nc):
        first, count, anchor, group, mask, *sim = CHAIN.unpack_from(d, o)
        chains.append({"first": first, "count": count, "anchor": anchor, "group": group, "mask": mask, "sim": dict(zip(SIM_KEYS, sim))})
        o += CHAIN.size
    colliders = []
    for _ in range(nl):
        joint, radius, *ab = COLLIDER.unpack_from(d, o)
        colliders.append({"joint": joint, "radius": radius, "a": ab[:3], "b": ab[3:]})
        o += COLLIDER.size
    return {"groups": groups, "chains": chains, "colliders": colliders}, o


def kmeans(feat: np.ndarray, k: int, iters: int = 40) -> np.ndarray:
    """Cluster labels; farthest-point start from the first point, so the result is the same every build."""
    k = max(1, min(k, len(feat)))
    centres = [feat[0]]
    d = np.linalg.norm(feat - centres[0], axis=1)
    for _ in range(1, k):
        centres.append(feat[int(np.argmax(d))])
        d = np.minimum(d, np.linalg.norm(feat - centres[-1], axis=1))
    c = np.array(centres, dtype=np.float64)
    labels = np.zeros(len(feat), dtype=np.int64)
    for _ in range(iters):
        dist = np.linalg.norm(feat[:, None, :] - c[None, :, :], axis=2)
        new = np.argmin(dist, axis=1)
        for j in range(k):
            if np.any(new == j):
                c[j] = feat[new == j].mean(axis=0)
        if np.array_equal(new, labels):
            break
        labels = new
    return labels


def capsule_distance(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    ab = b - a
    L = float(ab @ ab)
    t = 0.0 if L < 1e-12 else float(np.clip((p - a) @ ab / L, 0, 1))
    return float(np.linalg.norm(p - (a + ab * t)))


def chain_weights(u: float, n: int) -> list[tuple[int, float]]:
    """Weights of a vertex at fractional joint position u along a chain of n joints; -1 = the anchor's own joints.
    Joint k turns the stretch between joint k and k+1, so a vertex is shared by the joints of the stretches around it."""
    v = u - 0.5
    if v <= -1:
        return [(-1, 1.0)]
    if v >= n - 1:
        return [(n - 1, 1.0)]
    k0 = int(np.floor(v))
    f = v - k0
    return [(k0, 1 - f), (k0 + 1, f)]


def build(phys: dict, names: list[str], bind_world: list[np.ndarray], ibm: list[np.ndarray],
          segments: dict[int, tuple[int, np.ndarray, np.ndarray, np.ndarray]], n_game: int) -> Built:
    """phys: the spec's "physics"; names, bind_world, ibm: the game skeleton (row-vector 4x4); segments: segment index ->
    (first global vertex, positions, joints, weights)."""
    out = Built()
    index = {n: i for i, n in enumerate(names)}

    def joint(name: str, what: str) -> int:
        if name not in index:
            raise ValueError(f"{what}: no joint {name!r} in the skeleton")
        return index[name]

    # colliders
    for c in phys.get("colliders", []):
        unknown = set(c) - COLLIDER_KEYS
        if unknown:
            raise ValueError(f"collider {c.get('name')}: unknown keys {sorted(unknown)}")
        j = joint(c["joint"], f"collider {c['name']}")
        a = np.array(c["a"], dtype=np.float64)
        b = np.array(c.get("b", c["a"]), dtype=np.float64)
        la = (np.append(a, 1) @ ibm[j])[:3]
        lb = (np.append(b, 1) @ ibm[j])[:3]
        out.colliders.append({"name": c["name"], "joint": j, "radius": float(c["radius"]), "a": a, "b": b, "local_a": la, "local_b": lb})
    if len(out.colliders) > MAX_COLLIDERS:
        raise ValueError(f"more than {MAX_COLLIDERS} colliders")
    collider_index = {c["name"]: i for i, c in enumerate(out.colliders)}

    claimed: dict[int, str] = {}
    for g in phys.get("groups", []):
        unknown = set(g) - GROUP_KEYS
        if unknown:
            raise ValueError(f"group {g.get('name')}: unknown keys {sorted(unknown)}")
        gname = g["name"]
        gi = len(out.group_names)
        out.group_names.append(gname)
        anchor = joint(g["anchor"], f"group {gname}")
        sim = {k: float(g.get(k, SIM_DEFAULTS[k])) for k in SIM_KEYS}
        names_c = g.get("colliders", [c["name"] for c in out.colliders])
        mask = 0
        for n in names_c:
            if n not in collider_index:
                raise ValueError(f"group {gname}: no collider {n!r}")
            mask |= 1 << collider_index[n]

        # the group's vertices
        ids, pos, ojs, ows = [], [], [], []
        for s in g["segments"]:
            if s not in segments:
                raise ValueError(f"group {gname}: segment {s} is not in the model")
            first, p, js, ws = segments[s]
            for i in range(len(p)):
                if first + i in claimed:
                    raise ValueError(f"group {gname}: vertex {first + i} is also in group {claimed[first + i]}")
                claimed[first + i] = gname
            ids += list(range(first, first + len(p)))
            pos.append(p); ojs.append(js); ows.append(ws)
        P = np.concatenate(pos).astype(np.float64)
        OJ = np.concatenate(ojs)
        OW = np.concatenate(ows)

        radial = "centre" in g
        if radial == ("direction" in g):
            raise ValueError(f"group {gname}: give either a centre (radial strands) or a direction (hanging strands)")
        if radial:
            c0 = np.array(g["centre"], dtype=np.float64)
            rel = P - c0
            param = np.linalg.norm(rel, axis=1)
            feat = rel / np.maximum(param[:, None], 1e-9)
            blend = float(g.get("blend", 0.12))
        else:
            d = np.array(g["direction"], dtype=np.float64)
            d /= np.linalg.norm(d)
            param = P @ d
            feat = P - param[:, None] * d
            blend = float(g.get("blend", 0.25))
        n = int(g.get("joints", 3))
        if n < 2:
            raise ValueError(f"group {gname}: a chain needs at least 2 joints")
        labels = kmeans(feat, int(g.get("strands", 4)))
        strands = sorted(set(labels.tolist()))
        centres = np.array([feat[labels == s].mean(axis=0) for s in strands])

        chain_of_strand = {}
        lens = []
        for si, s in enumerate(strands):
            m = labels == s
            ps, pp = P[m], param[m]
            if radial:
                lo = float(g.get("start", np.percentile(pp, 5)))
            else:
                lo = float(pp.min() + float(g.get("start", 0.0)) * (pp.max() - pp.min()))
            hi = float(np.percentile(pp, 98))
            if hi - lo < 0.2:
                out.problems.append(f"{gname}: strand {si} is only {hi - lo:.2f} units long past its start (fewer strands, or a lower start?)")
                hi = lo + 0.2
            t = np.linspace(lo, hi, n)
            hw = (hi - lo) / (n - 1) * 0.6
            joints_at = []
            for k in range(n):
                near = np.abs(pp - t[k]) < hw
                if near.sum() < 3:
                    near = np.argsort(np.abs(pp - t[k]))[:5]
                q = ps[near].mean(axis=0)
                if radial:
                    q = c0 + (q - c0) / max(np.linalg.norm(q - c0), 1e-9) * t[k]
                else:
                    q = q + d * (t[k] - q @ d)
                joints_at.append(q)
            first = n_game + len(out.joint_names)
            for k in range(n):
                out.joint_names.append(f"{gname}_{si}_{k}")
                out.joint_parents.append(anchor if k == 0 else first + k - 1)
                out.joint_positions.append(joints_at[k])
            ci = len(out.chains)
            out.chains.append({"first": first, "count": n, "anchor": anchor, "group": gi, "mask": mask, "sim": sim,
                               "t": t, "name": f"{gname}_{si}"})
            chain_of_strand[s] = ci
            lens.append(float(sum(np.linalg.norm(joints_at[k + 1] - joints_at[k]) for k in range(n - 1))))
            # joints that start inside a collider they collide with: pushed out every frame, the chain never rests
            for k in range(1, n):
                for li, col in enumerate(out.colliders):
                    if mask >> li & 1:
                        dist = capsule_distance(joints_at[k], col["a"], col["b"])
                        if dist < col["radius"] + sim["radius"] - 1e-6:
                            out.problems.append(f"{gname}_{si}_{k} rests inside collider {col['name']} "
                                                f"({dist:.2f} from its axis, radius {col['radius']:.2f} + {sim['radius']:.2f})")

        # weights: the two nearest strands, each between the chain joints around the vertex
        dist = np.linalg.norm(feat[:, None, :] - centres[None, :, :], axis=2)
        order = np.argsort(dist, axis=1)
        for i in range(len(P)):
            sa = strands[order[i, 0]]
            parts = [(sa, 1.0)]
            if len(strands) > 1:
                sb = strands[order[i, 1]]
                gap = dist[i, order[i, 1]] - dist[i, order[i, 0]]
                wa = 0.5 + 0.5 * min(gap / blend, 1.0) if blend > 0 else 1.0
                parts = [(sa, wa), (sb, 1 - wa)]
            acc: dict[int, float] = {}
            anchor_w = 0.0
            for s, ws in parts:
                if ws <= 0:
                    continue
                ch = out.chains[chain_of_strand[s]]
                u = float(np.interp(param[i], ch["t"], np.arange(n)))
                if param[i] < ch["t"][0]:
                    u = (param[i] - ch["t"][0]) / (ch["t"][1] - ch["t"][0])
                for k, w in chain_weights(u, n):
                    if k < 0:
                        anchor_w += ws * w
                    else:
                        acc[ch["first"] + k] = acc.get(ch["first"] + k, 0.0) + ws * w
            if anchor_w > 0:
                for j, w in zip(OJ[i], OW[i]):
                    if w > 0:
                        acc[int(j)] = acc.get(int(j), 0.0) + anchor_w * float(w)
            top = sorted(acc.items(), key=lambda kv: -kv[1])[:4]
            total = sum(w for _, w in top)
            js = [j for j, _ in top] + [0] * (4 - len(top))
            wl = [w / total for _, w in top] + [0.0] * (4 - len(top))
            out.weights[ids[i]] = (js, wl)
            out.strand_of[ids[i]] = chain_of_strand[sa]
        out.notes.append(f"{gname}: {len(P)} vertices, {len(strands)} chains of {n} joints on {g['anchor']}, "
                         f"{min(lens):.2f}-{max(lens):.2f} units long; colliders {', '.join(names_c) or 'none'}")
    if out.colliders:
        out.notes.append("colliders: " + ", ".join(f"{c['name']} ({names[c['joint']]}, r {c['radius']:g})" for c in out.colliders))
    return out
