namespace FFXO.Core;

/// <summary>
///     Game addresses we found ourselves that Fahrenheit does not expose yet.
///     Offsets are relative to FFX.exe's base (as with <c>FhUtil.get_at</c>); see docs/re/ffx-exe.md.
/// </summary>
public static unsafe class GameAddrs {
    /// <summary>Number of actor slots in <see cref="Globals.actors"/>, set by the actor table allocator (FUN_00825670).</summary>
    public const nint ACTOR_COUNT = 0x1FC44E0;

    /// <summary>Size of one actor slot (the game prints <c>sizeof(CHR)=880</c>).</summary>
    public const int ACTOR_SIZE = 0x880;

    public static int actor_count => FhUtil.get_at<int>(ACTOR_COUNT);

    /// <summary>The in-use flag is the byte at +2 (Fahrenheit reads it as a ushort).</summary>
    public static bool actor_in_use(Actor* a) => *((byte*)a + 2) != 0;

    /// <summary>Per-actor runtime model object (cleared by the table allocator; found by memory search).</summary>
    public const int ACTOR_MODEL = 0x830;

    /// <summary>
    ///     How far into the runtime model object to look for the mesh instance. The object is a small arena of
    ///     debug-heap sub-blocks (header <c>ABCDEF12, size, align, ...</c>), so the instance's offset depends on
    ///     allocation order: +0x74 for most party members, but up to 0x31DD4 seen for Tidus.
    /// </summary>
    public const int MODEL_SCAN_BYTES = 0x80000;

    /// <summary>Runtime PArray count: bit 31 is a flag (the engine reads <c>count &amp; 0x7FFFFFFF</c>).</summary>
    public static int array_count(nint parray) => (int)(*(uint*)parray & 0x7FFFFFFF);

    /// <summary>True if <paramref name="mesh"/> looks like a loaded PMesh (see docs/re/character-assets.md).</summary>
    public static bool is_mesh(nint mesh, out int joints) {
        joints = 0;
        if ((mesh & 3) != 0 || !Mem.readable(mesh, 0x38)) return false;
        int j = array_count(mesh + 0x18);
        if (j < 2 || j > 1024 || array_count(mesh + 0x20) != j || array_count(mesh + 0x28) != j) return false;
        int segs = array_count(mesh);
        nint parents = Mem.ptr_at(mesh + 0x2C);
        if (segs < 1 || segs > 256 || !Mem.readable(parents, j * 4) || *(int*)parents != -1) return false;
        joints = j;
        return true;
    }

    /// <summary>
    ///     A PMeshInstance at <paramref name="inst"/>: m_mesh (+0) is a valid PMesh and m_currentPose (+8 count,
    ///     +0xC pointer) holds one matrix per joint.
    /// </summary>
    public static bool is_mesh_instance(nint inst, out nint mesh, out int joints, out nint pose) {
        mesh = 0; pose = 0; joints = 0;
        if ((inst & 3) != 0 || !Mem.readable(inst, 0x10)) return false;
        mesh = Mem.ptr_at(inst);
        if (!is_mesh(mesh, out joints) || array_count(inst + 8) != joints) return false;
        pose = Mem.ptr_at(inst + 0xC);
        return (pose & 3) == 0 && Mem.readable(pose, joints * 64);
    }

    // model object -> offsets of every PMeshInstance found inside it (thread-safe: render and game threads both read)
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<nint, int[]> _instance_offsets_by_model = new();

    /// <summary>
    ///     actor -> runtime model object (+0x830) -> its PMeshInstance. A model object can hold several instances
    ///     (all found by one scan, then cached per model object), some of them other actors'. The one whose world
    ///     matrix stands where the actor stands is it. Failing that (the actor was moved this frame and the matrix
    ///     follows on the next update, or it is placed through the pose root): the last one matched for this model
    ///     object, else among the instances not standing where another actor stands, the one whose root joint has
    ///     moved away from the mesh's default pose, otherwise the first. 0 if none.
    /// </summary>
    public static nint actor_mesh_instance(Actor* a) {
        nint model = Mem.ptr_at((nint)a + ACTOR_MODEL);
        if (!Mem.readable(model, 0x10)) return 0;
        // The game's own link (found 2026-12-13): model object +0 = instance count, +4 -> array of PMeshInstance
        // pointers. Checked on all 28 actors of the Calm Lands: each first entry stands where its actor stands.
        if (linked_instance(model) is nint linked) return linked;
        // A scan made while the model is still being built (during a load) finds nothing; caching that kept the actor
        // without a pose until the next room change (A2, Calm Lands). So scan again, at most twice a second, while no
        // cached offset holds a valid instance.
        bool have = _instance_offsets_by_model.TryGetValue(model, out int[]? offsets);
        if (!have || !offsets!.Any(o => is_mesh_instance(model + o, out _, out int j, out _) && j >= 2)) {
            long now = Environment.TickCount64;
            if (!have || !_scanned_at.TryGetValue(model, out long t) || now - t >= 500) {
                offsets = scan_instances(model);
                _instance_offsets_by_model[model] = offsets;
                _scanned_at[model] = now;
            }
        }
        offsets ??= [];
        // The arena can also hold other actors' instances. An instance placed by its world matrix (PMeshInstance +4,
        // translation at floats 8..10 = (-x, -y, z) of the actor's position) is matched to the actor by position.
        if (placed_at(a->chr_pos_vec.X, a->chr_pos_vec.Y, a->chr_pos_vec.Z, model, offsets) is int found) {
            _matched[model] = found;
            return model + found;
        }
        if (_matched.TryGetValue(model, out int last) && is_mesh_instance(model + last, out _, out _, out _)) return model + last;
        var others = new List<Vector3>();
        Actor* actors = Globals.actors;
        for (int i = 0, n = actors == null ? 0 : actor_count; i < n; i++) {
            Actor* o = (Actor*)((byte*)actors + i * ACTOR_SIZE);
            if (o != a && actor_in_use(o)) others.Add(new Vector3(o->chr_pos_vec.X, o->chr_pos_vec.Y, o->chr_pos_vec.Z));
        }
        nint first = 0;
        long own = _own_limit.TryGetValue(model, out long l) ? l : MODEL_SCAN_BYTES;
        foreach (int off in offsets) {
            if (off >= own) break;                                      // past the actor's own block: only by position
            nint inst = model + off;
            if (!is_mesh_instance(inst, out nint mesh, out int joints, out nint pose) || joints < 2) continue;
            if (others.Any(p => placed_at(p.X, p.Y, p.Z, model, [off]) != null)) continue;   // another actor's
            if (first == 0) first = inst;
            float* cur = (float*)(pose + 64);                          // joint 1, translation at 12..14
            float* def = (float*)Mem.ptr_at(mesh + 0x1C) + 16;         // m_defaultPose[1]
            if (!Mem.readable((nint)def, 64)) continue;
            float dx = cur[12] - def[12], dy = cur[13] - def[13], dz = cur[14] - def[14];
            if (dx * dx + dy * dy + dz * dz > 0.25f) return inst;
        }
        return first;
    }

    /// <summary>
    ///     The D3D11 index buffers of a mesh instance's segments (found 2026-12-13 on Tidus): PMesh (instance +0)
    ///     +0 = segment count (bit 31 flag), +4 -> 0x6C-byte segment records, the index buffer at record +0x48 (index
    ///     count at +0x38). Empty if unreadable.
    /// </summary>
    public static nint[] mesh_index_buffers(nint inst) {
        if (inst == 0 || !Mem.readable(inst, 4)) return [];
        nint mesh = Mem.ptr_at(inst);
        if (!Mem.readable(mesh, 8)) return [];
        int n = array_count(mesh);
        nint recs = Mem.ptr_at(mesh + 4);
        if (n <= 0 || n > 256 || !Mem.readable(recs, n * 0x6C)) return [];
        var ibs = new nint[n];
        for (int k = 0; k < n; k++) ibs[k] = Mem.ptr_at(recs + k * 0x6C + 0x48);
        return ibs;
    }

    /// <summary>The first valid instance in the model object's own list (+0 count, +4 pointer array), if any.</summary>
    public static nint? linked_instance(nint model) {
        int n = *(int*)model;
        nint arr = Mem.ptr_at(model + 4);
        if (n < 1 || n > 16 || (arr & 3) != 0 || !Mem.readable(arr, n * 4)) return null;
        for (int k = 0; k < n; k++) {
            nint inst = Mem.ptr_at(arr + k * 4);
            if (is_mesh_instance(inst, out _, out int joints, out _) && joints >= 2) return inst;
        }
        return null;
    }

    private static readonly System.Collections.Concurrent.ConcurrentDictionary<nint, int> _matched = new();   // model object -> offset
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<nint, long> _scanned_at = new();   // model object -> TickCount64
    private static readonly System.Collections.Concurrent.ConcurrentDictionary<nint, long> _own_limit = new();    // model object -> where the next one starts

    /// <summary>The offset of the instance whose world matrix stands at (x, y, z), if any (not for actors at the origin).</summary>
    private static int? placed_at(float x, float y, float z, nint model, int[] offsets) {
        if (x * x + y * y + z * z <= 1) return null;
        foreach (int off in offsets) {
            nint inst = model + off;
            if (!is_mesh_instance(inst, out _, out int joints, out _) || joints < 2) continue;
            float* w = (float*)Mem.ptr_at(inst + 4);
            if (!Mem.readable((nint)w, 48)) continue;
            float dx = -w[8] - x, dy = -w[9] - y, dz = w[10] - z;
            if (dx * dx + dy * dy + dz * dz < 4) return off;
        }
        return null;
    }

    private static int[] scan_instances(nint model) {
        var found = scan_instances(model, out long limit, out _);
        _own_limit[model] = limit;
        return found;
    }

    /// <summary>
    ///     Every instance in the <see cref="MODEL_SCAN_BYTES"/> after <paramref name="model"/>. <paramref name="limit"/>
    ///     is where the next actor's model object starts. The arena is shared, so an actor's instance can lie past
    ///     that: Tidus's sat 0x68D4 into his block, 0x4124 into Yuna's (Calm Lands autosave, 2026-12-13). Instances
    ///     past the limit are only taken when they stand where the actor stands (<see cref="placed_at"/>).
    /// </summary>
    private static int[] scan_instances(nint model, out long limit, out int stopped_at) {
        Mem.reset();
        limit = MODEL_SCAN_BYTES;
        Actor* actors = Globals.actors;
        for (int i = 0, n = actor_count; i < n; i++) {
            long other = (long)(uint)Mem.ptr_at((nint)(&actors[i]) + ACTOR_MODEL) - (uint)model;
            if (other > 0 && other < limit) limit = other;
        }
        var found = new List<int>();
        int off = 0;
        for (; off + 0x10 <= MODEL_SCAN_BYTES && Mem.readable(model + off, 0x10); off += 4)
            if (is_mesh_instance(model + off, out _, out _, out _)) found.Add(off);
        stopped_at = off;
        return found.ToArray();
    }

    /// <summary>Diagnostics: what <see cref="actor_mesh_instance"/> sees for an actor (cached and fresh scans).</summary>
    public static string describe_lookup(Actor* a) {
        nint model = Mem.ptr_at((nint)a + ACTOR_MODEL);
        if (!Mem.readable(model, 0x10)) return $"model object {(uint)model:X8} unreadable";
        string cached = _instance_offsets_by_model.TryGetValue(model, out int[]? c) ? $"{c.Length} cached [{string.Join(" ", c.Take(6).Select(o => o.ToString("X")))}]" : "not cached";
        var fresh = scan_instances(model, out long limit, out int stopped);
        var sb = new System.Text.StringBuilder($"model object {(uint)model:X8}: {cached}; fresh scan {fresh.Length}");
        sb.Append($" (limit {limit:X}, stopped at {stopped:X}):");
        foreach (int off in fresh.Take(8)) {
            is_mesh_instance(model + off, out nint mesh, out int joints, out _);
            float* w = (float*)Mem.ptr_at(model + off + 4);
            string at = Mem.readable((nint)w, 48) ? $"({-w[8]:0.0}, {-w[9]:0.0}, {w[10]:0.0})" : "?";
            sb.Append($" +{off:X} mesh {(uint)mesh:X8} {joints} joints at {at};");
        }
        sb.Append($" actor at ({a->chr_pos_vec.X:0.0}, {a->chr_pos_vec.Y:0.0}, {a->chr_pos_vec.Z:0.0})");
        return sb.ToString();
    }

    /// <summary>Forget cached instance offsets (call on room change: model objects are reallocated).</summary>
    public static void clear_model_cache() { _instance_offsets_by_model.Clear(); _matched.Clear(); _scanned_at.Clear(); _own_limit.Clear(); }
}
