namespace FFXO.Core;

/// <summary>
///     Debug probe: finds Phyre PMeshInstance objects reachable from an actor slot by following pointers two levels
///     deep. A PMeshInstance (0x84 bytes) has m_mesh at +0 and m_currentPose (PArray&lt;PMatrix4&gt;: count, pointer)
///     at +8. Its PMesh has m_meshSegments at +0, m_defaultPose at +0x18 and m_matrixParents at +0x28 (count, pointer),
///     and both counts must equal the current-pose count. See docs/re/character-assets.md.
/// </summary>
public static unsafe class PoseProbe {
    public readonly record struct Hit(int actor_offset, int inner_offset, nint instance, nint mesh, int joints, int segments, nint pose);

    public static bool is_mesh_instance(nint p, out nint mesh, out int joints, out int segments, out nint pose) {
        mesh = 0; joints = 0; segments = 0; pose = 0;
        if (!Mem.readable(p, 0x84)) return false;
        mesh   = (nint)(*(uint*)p);
        joints = (int)*(uint*)(p + 8);
        pose   = (nint)(*(uint*)(p + 0xC));
        if (joints < 4 || joints > 1024 || !Mem.readable(mesh, 0x38) || !Mem.readable(pose, joints * 64)) return false;
        segments = (int)*(uint*)mesh;
        return segments is > 0 and <= 256
            && *(uint*)(mesh + 0x18) == (uint)joints
            && *(uint*)(mesh + 0x28) == (uint)joints
            && Mem.readable((nint)(*(uint*)(mesh + 4)), 4);
    }

    public static List<Hit> scan(nint actor, int actor_size = 0x880, int inner_size = 0x400) {
        Mem.reset();
        var hits = new List<Hit>();
        var seen = new HashSet<nint>();
        for (int off = 0; off < actor_size; off += 4) {
            nint p = (nint)(*(uint*)(actor + off));
            if (!Mem.readable(p, 4)) continue;
            if (is_mesh_instance(p, out nint m, out int j, out int s, out nint pose) && seen.Add(p))
                hits.Add(new Hit(off, -1, p, m, j, s, pose));
            if (!Mem.readable(p, inner_size)) continue;
            for (int inner = 0; inner < inner_size; inner += 4) {
                nint q = (nint)(*(uint*)(p + inner));
                if (is_mesh_instance(q, out m, out j, out s, out pose) && seen.Add(q))
                    hits.Add(new Hit(off, inner, q, m, j, s, pose));
            }
        }
        return hits;
    }

    /// <summary>Calls <paramref name="visit"/> for every committed, readable, writable region (heap data).</summary>
    public static void for_each_data_region(Action<ulong, ulong> visit) {
        ulong addr = 0x10000;
        while (addr < 0xFFFF0000) {
            if (!query(addr, out ulong lo, out ulong size, out uint state, out uint protect, out uint type)) break;
            bool rw = (protect & (0x04 | 0x40)) != 0 && (protect & 0x101) == 0;   // RW or XRW, not guard/no-access
            if (state == 0x1000 && rw) visit(lo, size);
            addr = lo + size;
            if (size == 0) break;
        }
    }

    [System.Runtime.InteropServices.DllImport("kernel32.dll")]
    private static extern bool ReadProcessMemory(nint process, nuint address, byte* buffer, nuint size, out nuint read);

    [System.Runtime.InteropServices.DllImport("kernel32.dll")]
    private static extern nint GetCurrentProcess();

    private const int CHUNK = 1 << 20, OVERLAP = 0x200;   // OVERLAP: at least the largest record a scan reads
    private static byte* _chunk_buf;

    /// <summary>
    ///     Like <see cref="for_each_data_region"/>, but hands out COPIES of the memory (1 MiB chunks with a small
    ///     overlap) made with ReadProcessMemory, which fails instead of faulting if another thread frees the memory
    ///     mid-scan. <paramref name="visit"/> gets the virtual address of the chunk, the copy and its length.
    /// </summary>
    public static void for_each_data_chunk(Action<ulong, nint, int> visit) {
        if (_chunk_buf == null) _chunk_buf = (byte*)System.Runtime.InteropServices.NativeMemory.Alloc(CHUNK + OVERLAP);
        nint self = GetCurrentProcess();
        for_each_data_region((lo, size) => {
            for (ulong off = 0; off < size; off += CHUNK) {
                ulong len = Math.Min((ulong)(CHUNK + OVERLAP), size - off);
                if (!ReadProcessMemory(self, (nuint)(lo + off), _chunk_buf, (nuint)len, out nuint got) || got == 0) continue;
                visit(lo + off, (nint)_chunk_buf, (int)got);
            }
        });
    }

    /// <summary>
    ///     Every 4-byte-aligned address of writable memory where a <paramref name="record"/>-byte object could start,
    ///     with a COPY of the bytes there (<see cref="for_each_data_chunk"/>): reading the copy cannot fault when another
    ///     thread frees the memory mid-scan. A raw scan of live memory did, and closed the game (2026-12-04).
    /// </summary>
    private static void for_each_copy(int record, Func<ulong, nint, bool> visit) {
        for_each_data_chunk((va, buf, len) => {
            int last = Math.Min(len - record, CHUNK);   // the next chunk (CHUNK on, OVERLAP back) covers the rest
            for (int off = 0; off < last; off += 4)
                if (!visit(va + (ulong)off, buf + off)) return;
        });
    }

    /// <summary>Copies <paramref name="n"/> bytes at <paramref name="address"/>; false instead of a fault if they are gone.</summary>
    public static bool peek(ulong address, void* dst, int n) =>
        address >= 0x10000 && ReadProcessMemory(GetCurrentProcess(), (nuint)address, (byte*)dst, (nuint)n, out nuint got) && got == (nuint)n;

    private static bool peek32(ulong address, out uint v) { uint t; bool ok = peek(address, &t, 4); v = t; return ok; }

    [System.Runtime.InteropServices.DllImport("kernel32.dll")]
    private static extern nuint VirtualQuery(nuint address, out MBI buffer, nuint length);

    [System.Runtime.InteropServices.StructLayout(System.Runtime.InteropServices.LayoutKind.Sequential)]
    private struct MBI { public nuint Base, AllocBase; public uint AllocProtect; public nuint Size; public uint State, Protect, Type; }

    private static bool query(ulong addr, out ulong lo, out ulong size, out uint state, out uint protect, out uint type) {
        if (VirtualQuery((nuint)addr, out var m, (nuint)sizeof(MBI)) == 0) { lo = size = 0; state = protect = type = 0; return false; }
        lo = m.Base; size = m.Size; state = m.State; protect = m.Protect; type = m.Type;
        return true;
    }

    /// <summary>Sorted table of committed readable regions, for fast pointer checks during whole-memory scans.</summary>
    private sealed class Regions {
        private readonly List<(ulong lo, ulong hi)> _r = new();
        public Regions() {
            ulong addr = 0x10000;
            while (addr < 0xFFFF0000 && query(addr, out ulong lo, out ulong size, out uint state, out uint protect, out _)) {
                bool r = (protect & (0x02 | 0x04 | 0x08 | 0x20 | 0x40 | 0x80)) != 0 && (protect & 0x101) == 0;
                if (state == 0x1000 && r) {
                    if (_r.Count > 0 && _r[^1].hi == lo) _r[^1] = (_r[^1].lo, lo + size); else _r.Add((lo, lo + size));
                }
                if (size == 0) break;
                addr = lo + size;
            }
        }
        public bool ok(uint address, int length) {
            ulong a = address, e = a + (ulong)length;
            int lo = 0, hi = _r.Count - 1;
            while (lo <= hi) {
                int mid = (lo + hi) >> 1;
                if (a < _r[mid].lo) hi = mid - 1; else if (a >= _r[mid].hi) lo = mid + 1; else return e <= _r[mid].hi;
            }
            return false;
        }
    }

    /// <summary>Every PMeshInstance-shaped object in writable memory, any joint count, as (address, joints, segments).</summary>
    public static List<(nint inst, int joints, int segments)> find_all_instances() {
        var regions = new Regions();
        var found = new List<(nint, int, int)>();
        uint* m = stackalloc uint[11];
        for_each_copy(0x84, (va, c) => {
            // runtime PArray counts carry a flag in bit 31 (the engine reads `count & 0x7FFFFFFF`)
            uint joints = *(uint*)(c + 8) & 0x7FFFFFFF;
            if (joints < 4 || joints > 1024) return true;
            uint mesh = *(uint*)c, pose = *(uint*)(c + 0xC);
            if (!regions.ok(mesh, 0x38) || !regions.ok(pose, (int)joints * 64) || !peek(mesh, m, 44)) return true;
            uint segs = m[0] & 0x7FFFFFFF;
            if (segs == 0 || segs > 256 || (m[6] & 0x7FFFFFFF) != joints || (m[10] & 0x7FFFFFFF) != joints || !regions.ok(m[1], 4)) return true;
            found.Add(((nint)va, (int)joints, (int)segs));
            return true;
        });
        return found;
    }

    /// <summary>
    ///     Every PMesh-shaped object in writable memory: m_defaultPose (+0x18), m_matrixNames (+0x20) and
    ///     m_matrixParents (+0x28) have the same count, all array pointers are 4-byte aligned and readable,
    ///     and the segment count is sane.
    /// </summary>
    public static List<(nint mesh, int joints, int segments)> find_meshes() {
        var regions = new Regions();
        var found = new List<(nint, int, int)>();
        int[] parents = new int[1024];
        for_each_copy(0x38, (va, p) => {
            // runtime PArray counts carry a flag in bit 31 (the engine reads `count & 0x7FFFFFFF`)
            uint j = *(uint*)(p + 0x18) & 0x7FFFFFFF;
            if (j < 2 || j > 1024 || (*(uint*)(p + 0x20) & 0x7FFFFFFF) != j || (*(uint*)(p + 0x28) & 0x7FFFFFFF) != j) return true;
            uint segs = *(uint*)p & 0x7FFFFFFF;
            if (segs == 0 || segs > 256) return true;
            uint segp = *(uint*)(p + 4), posep = *(uint*)(p + 0x1C), namep = *(uint*)(p + 0x24), parp = *(uint*)(p + 0x2C);
            if (((segp | posep | namep | parp) & 3) != 0) return true;
            if (!regions.ok(segp, (int)segs * 0x6C) || !regions.ok(posep, (int)j * 64) || !regions.ok(parp, (int)j * 4)) return true;
            fixed (int* par = parents) if (!peek(parp, par, (int)j * 4)) return true;
            if (parents[0] != -1) return true;                       // the root comes first
            bool ok = true;
            for (int k = 1; k < j && ok; k++) ok = parents[k] >= -1 && parents[k] < k;
            if (ok) found.Add(((nint)va, (int)j, (int)segs));
            return true;
        });
        return found;
    }

    /// <summary>
    ///     PCameraPerspective-shaped objects: near (+180) in (0, 100], far (+184) in (near, 1e7), aspect (+336) in
    ///     [1, 3], FOV (+340, radians) in [0.05, 3]. Layout from the class descriptors in .dae.phyre files.
    /// </summary>
    public static List<nint> find_cameras() {
        var found = new List<nint>();
        for_each_copy(0x158, (va, p) => {
            {
                float aspect = *(float*)(p + 336);
                if (!(aspect >= 1f && aspect <= 3f)) return true;
                float fov = *(float*)(p + 340), near = *(float*)(p + 180), far = *(float*)(p + 184);
                if (!(fov >= 0.05f && fov <= 3f) || !(near > 0f && near <= 100f) || !(far > near && far < 1e7f)) return true;
                // m_projectionMatrix (+48, column-major) must be the perspective matrix those values describe
                float* pm = (float*)(p + 48);
                float ys = 1f / MathF.Tan(fov * 0.5f), xs = ys / aspect;
                bool persp = MathF.Abs(pm[5] - ys) < 0.02f * ys && MathF.Abs(pm[0] - xs) < 0.02f * xs
                          && MathF.Abs(MathF.Abs(pm[11]) - 1f) < 1e-3f && MathF.Abs(pm[15]) < 1e-3f;
                if (persp) found.Add((nint)va);
                return true;
            }
        });
        return found;
    }

    /// <summary>
    ///     Perspective projection matrices (16 floats): only elements 0, 5, 10 and the w-terms (11 and 14) are
    ///     non-zero, one w-term is exactly ±1 and the other is not, and 1 &lt;= e5/e0 &lt;= 3 (aspect).
    /// </summary>
    public static List<nint> find_projections() {
        var found = new List<nint>();
        for_each_data_chunk((va, buf, len) => {
            float* p0 = (float*)buf, end = (float*)(buf + len) - 16;
            for (float* p = p0; p < end; p++) {
                if (!(p[0] > 0.05f && p[0] < 50f) || !(p[5] > 0.05f && p[5] < 50f)) continue;
                if (p[1] != 0 || p[2] != 0 || p[3] != 0 || p[4] != 0 || p[6] != 0 || p[7] != 0 || p[8] != 0 || p[9] != 0 || p[12] != 0 || p[13] != 0 || p[15] != 0) continue;
                bool w11 = MathF.Abs(MathF.Abs(p[11]) - 1f) < 1e-4f && p[14] != 0;
                bool w14 = MathF.Abs(MathF.Abs(p[14]) - 1f) < 1e-4f && p[11] != 0;
                float aspect = p[5] / p[0];
                if ((w11 || w14) && aspect >= 1f && aspect <= 3f && p[10] != 0) {
                    nint addr = (nint)(va + (ulong)((byte*)p - (byte*)p0));
                    if (found.Count == 0 || found[^1] != addr) found.Add(addr);
                }
            }
        });
        return found.Distinct().ToList();
    }

    /// <summary>4x4 matrices near <paramref name="center"/> whose upper 3x3 is a rotation and last column is (0,0,0,1).</summary>
    public static List<nint> find_view_matrices_near(nint center, int radius) {
        var found = new List<nint>();
        for (nint a = center - radius; a <= center + radius; a += 4) {
            if (!Mem.readable(a, 64)) continue;
            float* m = (float*)a;
            if (MathF.Abs(m[15] - 1f) > 1e-4f || MathF.Abs(m[3]) > 1e-4f || MathF.Abs(m[7]) > 1e-4f || MathF.Abs(m[11]) > 1e-4f) continue;
            var r0 = new Vector3(m[0], m[1], m[2]); var r1 = new Vector3(m[4], m[5], m[6]); var r2 = new Vector3(m[8], m[9], m[10]);
            if (MathF.Abs(r0.Length() - 1) > 1e-3f || MathF.Abs(r1.Length() - 1) > 1e-3f || MathF.Abs(r2.Length() - 1) > 1e-3f) continue;
            if (MathF.Abs(Vector3.Dot(r0, r1)) > 1e-3f || MathF.Abs(Vector3.Dot(r0, r2)) > 1e-3f) continue;
            if (m[0] == 1 && m[5] == 1 && m[10] == 1) continue;   // identity is uninformative
            found.Add(a);
        }
        return found;
    }

    /// <summary>Every PMeshInstance in writable memory whose current pose has <paramref name="joints"/> matrices.</summary>
    public static List<nint> find_instances(int joints) {
        Mem.reset();
        var found = new List<nint>();
        for_each_copy(0x84, (va, p) => {
            if (*(uint*)(p + 8) == (uint)joints && is_mesh_instance((nint)va, out _, out _, out _, out _)) found.Add((nint)va);
            return true;
        });
        return found;
    }

    /// <summary>Addresses (4-byte aligned) in writable memory that hold the value <paramref name="target"/>.</summary>
    public static List<nint> find_referrers(nint target, int max = 64) {
        var found = new List<nint>();
        uint v = (uint)target;
        for_each_data_chunk((va, buf, len) => {
            if (found.Count >= max) return;
            uint* p = (uint*)buf, end = (uint*)(buf + (len & ~3));
            for (uint* q = p; q < end && found.Count < max; q++)
                if (*q == v) { nint a = (nint)(va + (ulong)((byte*)q - (byte*)p)); if (!found.Contains(a)) found.Add(a); }
        });
        return found;
    }

    public static Vector3 joint_translation(nint pose, int joint) {
        float* m = (float*)(pose + joint * 64);
        return new Vector3(m[12], m[13], m[14]);
    }
}
