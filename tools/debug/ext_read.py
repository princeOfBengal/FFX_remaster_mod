"""Read-only external snapshot of a running FFX.exe (no mod needed): module base, static camera matrices and each
in-use actor's live skeleton (world joint positions, game units). Writes the same JSON shape as ffxo.core's raw
dump (cams/actors), so tools/debug/fit_camera.py etc. work on it.

    python -I tools/debug/ext_read.py <pid> <out.json>
"""
import ctypes
import ctypes.wintypes as wt
import json
import struct
import sys

PROCESS_VM_READ, PROCESS_QUERY_INFORMATION = 0x10, 0x400
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
psapi = ctypes.WinDLL("psapi", use_last_error=True)

pid = int(sys.argv[1])
h = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
if not h:
    sys.exit(f"OpenProcess failed: {ctypes.get_last_error()}")


def read(addr: int, n: int) -> bytes | None:
    buf = ctypes.create_string_buffer(n)
    got = ctypes.c_size_t()
    ok = k32.ReadProcessMemory(h, ctypes.c_void_p(addr), buf, n, ctypes.byref(got))
    return buf.raw[: got.value] if ok and got.value == n else None


def u32(a):
    b = read(a, 4)
    return struct.unpack("<I", b)[0] if b else None


def floats(a, n):
    b = read(a, 4 * n)
    return list(struct.unpack(f"<{n}f", b)) if b else None


# module base of FFX.exe (32-bit target): EnumProcessModulesEx with LIST_MODULES_32BIT
mods = (wt.HMODULE * 512)()
needed = wt.DWORD()
psapi.EnumProcessModulesEx(h, mods, ctypes.sizeof(mods), ctypes.byref(needed), 0x01)
base = None
name = ctypes.create_unicode_buffer(260)
for m in mods[: needed.value // ctypes.sizeof(wt.HMODULE)]:
    if not m:
        continue
    psapi.GetModuleBaseNameW(h, wt.HMODULE(m), name, 260)
    if name.value.lower() == "ffx.exe":
        base = m
        break
if base is None:
    sys.exit("FFX.exe module not found")
print(f"FFX.exe base {base:08X}")

P = floats(base + 0x88FC08, 16)
V = floats(base + 0x88FD3C, 16)
C2W = floats(base + 0x88FCFC, 16)
count = u32(base + 0x1FC44E0)
table = u32(base + 0x1FC44E4)
print(f"proj {P[0]:.3f} {P[5]:.3f}; actors {count} @ {table:08X}")


def masked(a):
    v = u32(a)
    return None if v is None else v & 0x7FFFFFFF


def is_mesh(mesh):
    if mesh is None or mesh & 3 or read(mesh, 0x38) is None:
        return 0
    j = masked(mesh + 0x18)
    if not j or j < 2 or j > 1024 or masked(mesh + 0x20) != j or masked(mesh + 0x28) != j:
        return 0
    par = u32(mesh + 0x2C)
    first = read(par, 4) if par else None
    return j if first and struct.unpack("<i", first)[0] == -1 else 0


def find_instance(model, limit):
    blob = read(model, limit)
    if blob is None:
        # read as much as possible in 4 KiB steps
        parts = []
        for off in range(0, limit, 0x1000):
            b = read(model + off, 0x1000)
            if b is None:
                break
            parts.append(b)
        blob = b"".join(parts)
    for off in range(0, len(blob) - 16, 4):
        mesh, = struct.unpack_from("<I", blob, off)
        cnt, = struct.unpack_from("<I", blob, off + 8)
        if mesh & 3 or (cnt & 0x7FFFFFFF) < 2:
            continue
        j = is_mesh(mesh)
        if j and (cnt & 0x7FFFFFFF) == j:
            return model + off, mesh, j
    return None


def mat(v):
    return [v[0:4], v[4:8], v[8:12], v[12:16]]


def mul(a, b):  # row-vector 4x4
    return [[sum(a[r][k] * b[k][c] for k in range(4)) for c in range(4)] for r in range(4)]


actors = []
models = []
for i in range(count):
    a = table + i * 0x880
    if (read(a + 2, 1) or b"\0")[0] == 0:
        continue
    models.append((i, a, u32(a + 0x830) or 0))
starts = sorted(m for _, _, m in models if m)
for i, a, model in models:
    chr_id = struct.unpack("<H", read(a, 2))[0]
    pos = floats(a + 0xC, 3)
    nxt = [s for s in starts if s > model]
    limit = min(0x80000, (nxt[0] - model) if nxt else 0x80000)
    hit = find_instance(model, limit) if model else None
    if not hit:
        continue
    inst, mesh, j = hit
    pose = u32(inst + 0xC)
    parents = list(struct.unpack(f"<{j}i", read(u32(mesh + 0x2C), 4 * j)))
    raw = floats(pose, 16 * j)
    world = []
    for k in range(j):
        local = mat(raw[16 * k:16 * k + 16])
        p = parents[k]
        world.append(mul(local, world[p]) if 0 <= p < k else local)
    actors.append({"slot": i, "chr": chr_id, "pos": pos, "l2w": None, "parents": parents,
                   "joints": [w[3][:3] for w in world], "inst": inst, "mesh": mesh})
    print(f"slot {i} chr {chr_id} joints {j} inst {inst:08X} j1 {[round(x, 2) for x in world[1][3][:3]]}")

out = {"base": base, "cams": [{"proj": base + 0x88FC08, "P": P,
                               "views": [{"addr": base + 0x88FD3C, "V": V}, {"addr": base + 0x88FCFC, "V": C2W}]}],
       "actors": actors}
json.dump(out, open(sys.argv[2], "w", encoding="utf-8"))
print(f"wrote {sys.argv[2]}")
