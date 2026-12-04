namespace FFXO.Core;

/// <summary>
///     Live skeleton of an actor, read from its runtime PMeshInstance. Matrices in memory are column-major with the
///     translation in elements 12..14 (as in the .dae.phyre files); loading those 16 floats into a
///     <see cref="Matrix4x4"/> gives the row-vector form, so a joint's world matrix is <c>local * parent_world</c>.
///     m_currentPose holds LOCAL matrices; the root chain carries the actor's placement (game units, Y down).
/// </summary>
public static unsafe class Skeleton {
    public static Matrix4x4 load(float* m) => new(
        m[0],  m[1],  m[2],  m[3],
        m[4],  m[5],  m[6],  m[7],
        m[8],  m[9],  m[10], m[11],
        m[12], m[13], m[14], m[15]);

    /// <summary>
    ///     Joint matrices in game space. Some actors carry their placement in the pose root (the joints are then
    ///     already where they stand); NPCs are placed by the instance's world matrix instead, and their joints sit
    ///     around the model origin at their feet. Those are turned to the actor's facing and moved to where it stands:
    ///     model space faces -Z with +X to the left, and an actor facing yaw looks along (cos yaw, 0, sin yaw).
    /// </summary>
    public static bool game_pose(Actor* a, nint inst, out Matrix4x4[] world, out int[] parents) {
        if (!world_pose(inst, out world, out parents)) return false;
        var p = new Vector3(a->chr_pos_vec.X, a->chr_pos_vec.Y, a->chr_pos_vec.Z);
        for (int j = 2; j < world.Length; j++)
            if (new Vector2(world[j].Translation.X - p.X, world[j].Translation.Z - p.Z).Length() < 20) return true;
        float phi = a->chr_rotation_rad + MathF.PI / 2;
        var place = Matrix4x4.CreateRotationY(-phi) * Matrix4x4.CreateTranslation(p);   // row vectors: (x, z) -> (x cos - z sin, x sin + z cos)
        for (int j = 0; j < world.Length; j++) world[j] *= place;
        return true;
    }

    // ---- the mesh's rest pose (PMesh +0x18/+0x1C m_defaultPose, local) and its skinned joints

    private static readonly System.Collections.Concurrent.ConcurrentDictionary<(nint, nint), Matrix4x4[]> _rest = new();
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<(nint, nint), Dictionary<string, int>> _aliases = new();

    /// <summary>Model-space rest-pose matrices of a mesh (cached per mesh); empty if unreadable.</summary>
    public static Matrix4x4[] rest_world(nint mesh) {
        nint def = Mem.ptr_at(mesh + 0x1C), par = Mem.ptr_at(mesh + 0x2C);   // keyed with the pose pointer: a freed mesh's address can be reused
        if (_rest.TryGetValue((mesh, def), out var w)) return w;
        w = [];
        int joints = GameAddrs.array_count(mesh + 0x18);
        if (joints > 0 && joints < 1024 && Mem.readable(def, joints * 64) && Mem.readable(par, joints * 4)) {
            w = new Matrix4x4[joints];
            for (int j = 0; j < joints; j++) {
                int p = ((int*)par)[j];
                Matrix4x4 local = load((float*)(def + j * 64));
                w[j] = p >= 0 && p < j ? local * w[p] : local;
            }
        }
        _rest[(mesh, def)] = w;
        return w;
    }

    /// <summary>Hierarchy indices of the joints the mesh's skin is bound to (PMesh +0x10/+0x14 m_skeletonBounds: 32-byte entries, joint at +0xC).</summary>
    public static HashSet<int> skinned(nint mesh, int joints) {
        var s = new HashSet<int>();
        int n = GameAddrs.array_count(mesh + 0x10);
        nint b = Mem.ptr_at(mesh + 0x14);
        if (n <= 0 || n > 1024 || !Mem.readable(b, n * 32)) return s;
        for (int i = 0; i < n; i++) { int j = *(int*)(b + i * 32 + 0xC); if (j >= 0 && j < joints) s.Add(j); }
        return s;
    }

    /// <summary>
    ///     Bone aliases found from the rest pose, for characters with no library entry: "chest" (where both arm chains
    ///     meet), "spine" (the first skinned joint below it), "neck" (the first central joint above the chest) and
    ///     "head" (where the skinned joints above the shoulders meet: the skull, not the jaw or eyes below it). Model
    ///     space is Y down; arms are the skinned joints furthest out in X. Cached per mesh; empty if the skeleton does
    ///     not fit.
    /// </summary>
    public static IReadOnlyDictionary<string, int> auto_aliases(nint mesh) {
        var key = (mesh, Mem.ptr_at(mesh + 0x1C));
        if (_aliases.TryGetValue(key, out var found)) return found;
        found = new();
        try { find_aliases(mesh, found); } catch (Exception) { found.Clear(); }
        _aliases[key] = found;
        return found;
    }

    private static void find_aliases(nint mesh, Dictionary<string, int> found) {
        var w = rest_world(mesh);
        int n = w.Length;
        if (n < 8) return;
        int* par = (int*)Mem.ptr_at(mesh + 0x2C);
        var sk = skinned(mesh, n);
        if (sk.Count < 4) return;
        Vector3 pos(int j) => w[j].Translation;
        var kids = new List<int>[n];
        for (int j = 0; j < n; j++) kids[j] = new();
        for (int j = 0; j < n; j++) if (par[j] >= 0 && par[j] < j) kids[par[j]].Add(j);
        var moves = new bool[n];          // the joint's subtree carries skin
        var top = new float[n];           // highest (smallest Y) skinned point in the subtree
        for (int j = n - 1; j >= 0; j--) {
            moves[j] = sk.Contains(j); top[j] = sk.Contains(j) ? pos(j).Y : float.MaxValue;
            foreach (int c in kids[j]) { moves[j] |= moves[c]; top[j] = MathF.Min(top[j], top[c]); }
        }
        float ymin = sk.Min(j => pos(j).Y), ymax = sk.Max(j => pos(j).Y);
        float h = ymax - ymin, central = 0.08f * h;
        if (h <= 0) return;
        int l = sk.MaxBy(j => pos(j).X), r = sk.MinBy(j => pos(j).X);
        List<int> chain_of(int j) { var a = new List<int>(); while (j >= 0 && a.Count < n) { a.Add(j); j = j < n && par[j] < j ? par[j] : -1; } return a; }
        var al = chain_of(l); var ar = chain_of(r).ToHashSet();
        int chest = al.FirstOrDefault(ar.Contains, -1);
        if (chest < 0 || chest == l || chest == r) return;
        found["chest"] = chest;
        var spine = chain_of(chest).Skip(1).FirstOrDefault(j => sk.Contains(j) && j != 0, -1);
        if (spine >= 0) found["spine"] = spine;
        find_arm("l", al, chest, pos, kids, moves, sk, h, found);
        find_arm("r", chain_of(r), chest, pos, kids, moves, sk, h, found);
        var up = new List<int>();
        for (int j = chest; ;) {
            int next = -1;
            foreach (int c in kids[j])
                if (MathF.Abs(pos(c).X) < central && moves[c] && !al.Contains(c) && !ar.Contains(c) && (next < 0 || top[c] < top[next])) next = c;
            if (next < 0) break;
            up.Add(j = next);
        }
        if (up.Count == 0) return;
        found["neck"] = up[0];
        // head: where the skinned joints above the shoulders meet (the skull; the jaw and eyes hang below it)
        var below_neck = new List<int>();
        void collect(int j) { if (sk.Contains(j) && j != up[0] && pos(j).Y < pos(chest).Y - 0.04f * h) below_neck.Add(j); foreach (int c in kids[j]) collect(c); }
        collect(up[0]);
        if (below_neck.Count == 0) return;
        var common = chain_of(below_neck[0]);
        foreach (int j in below_neck.Skip(1)) { var anc = chain_of(j).ToHashSet(); common = common.Where(anc.Contains).ToList(); }
        int head = common.FirstOrDefault(-1);
        if (head >= 0 && head != up[0] && chain_of(head).Contains(up[0])) found["head"] = head;
    }

    /// <summary>
    ///     The arm on one side, from the chest out to <paramref name="chain"/>'s tip (the skinned joint furthest out):
    ///     "hand" where the fingers branch off (at least 0.27 h from the chest; else the last skinned joint),
    ///     "upper_arm" the first skinned joint out of the middle of the body, "shoulder" the skinned joint before it
    ///     (the collarbone), "forearm" the skinned joint between upper arm and hand nearest their midpoint (the elbow).
    ///     Model space faces -Z (body-space +X bows forward), so +X is the character's left.
    /// </summary>
    private static void find_arm(string side, List<int> chain, int chest, Func<int, Vector3> pos, List<int>[] kids,
                                 bool[] moves, HashSet<int> sk, float h, Dictionary<string, int> found) {
        int ci = chain.IndexOf(chest);
        if (ci < 2) return;
        var path = chain.Take(ci).Reverse().ToList();                 // chest's child ... tip
        var c = pos(chest);
        int hand = path.FirstOrDefault(j => kids[j].Count(k => moves[k]) > 1 && Vector3.Distance(pos(j), c) > 0.27f * h, -1);
        if (hand < 0) hand = path.LastOrDefault(sk.Contains, -1);
        if (hand < 0) return;
        var skin = path.Take(path.IndexOf(hand) + 1).Where(j => sk.Contains(j) || j == hand).ToList();
        int ui = skin.FindIndex(j => j != hand && MathF.Abs(pos(j).X - c.X) > 0.08f * h);
        if (ui < 0) return;
        int upper = skin[ui];
        var mid = (pos(upper) + pos(hand)) * 0.5f;
        int elbow = skin.Skip(ui + 1).TakeWhile(j => j != hand).DefaultIfEmpty(-1).MinBy(j => j < 0 ? float.MaxValue : Vector3.Distance(pos(j), mid));
        if (ui > 0) found[side + "_shoulder"] = skin[ui - 1];
        found[side + "_upper_arm"] = upper;
        if (elbow >= 0) found[side + "_forearm"] = elbow;
        found[side + "_hand"] = hand;
    }

    /// <summary>Model-space joint matrices (pose composed along the hierarchy) and parent indices.</summary>
    public static bool world_pose(nint inst, out Matrix4x4[] world, out int[] parents) {
        world = []; parents = [];
        if (!GameAddrs.is_mesh_instance(inst, out nint mesh, out int joints, out nint pose)) return false;
        int* par = (int*)Mem.ptr_at(mesh + 0x2C);
        world   = new Matrix4x4[joints];
        parents = new int[joints];
        for (int j = 0; j < joints; j++) {
            parents[j] = par[j];
            Matrix4x4 local = load((float*)(pose + j * 64));
            int p = par[j];
            world[j] = p >= 0 && p < j ? local * world[p] : local;
        }
        return true;
    }
}
