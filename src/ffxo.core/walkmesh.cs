namespace FFXO.Core;

/// <summary>
///     The current map's walkable floor (the "hit" triangles from the map's .vpa). Read-only, used to keep camera
///     shots out of props and walls: a point with walkable floor under it is open space, a point without is most
///     likely inside scenery. Globals (FFX.exe offsets, 0x40 past the ones commented out in Fahrenheit's
///     <c>Globals.Map</c>, which hold other data in this build): triangles pointer 0xF01A84, triangle count 0xF01A88,
///     vertices pointer 0xF01A8C, scale 0xF01A90, header pointer 0xF01A94 (VpaNavMesh: vertex count at +0xA; the
///     vertices follow the header at +0x20; its float at +0xC is ten times the scale and is not the one to use). A
///     triangle is 16 bytes (three unsigned vertex indices, three neighbour indices, then flags with the collision
///     group in bits 0..6: 0 on most of nagi0000, 49..54 on the rest); a vertex is four shorts (x, y, z, unused),
///     DIVIDED by the scale for game units (nagi0000: scale 15.65; 20 of 21 actors stand on the floor at their own Y,
///     Tidus within 0.01). Checked against where the actors stand when a map is first read.
/// </summary>
public static unsafe class Walkmesh {
    public const nint TRIS = 0xF01A84, TRI_COUNT = 0xF01A88, VERTS = 0xF01A8C, SCALE = 0xF01A90, HEADER = 0xF01A94;
    private const float CELL = 16;

    private struct Tri { public Vector3 a, b, c; public int group; }

    private static nint _tris; private static int _count;
    private static Tri[] _t = [];
    private static Dictionary<(int, int), List<int>> _grid = new();
    private static bool _ok;

    public static Action<string>? log;

    /// <summary>True when the current map's floor was read and matches where the actors stand.</summary>
    public static bool ready { get { refresh(); return _ok; } }

    private static long _retry_at;   // a read that failed (actors not placed yet, the map still loading) is tried again

    private static void refresh() {
        nint tris = FhUtil.get_at<nint>(TRIS);
        int count = FhUtil.get_at<int>(TRI_COUNT);
        if (tris == _tris && count == _count && (_ok || Environment.TickCount64 < _retry_at)) return;
        _tris = tris; _count = count; _ok = false; _t = []; _grid = new();
        _retry_at = Environment.TickCount64 + 1000;
        try { _ok = load(tris, count); }
        catch (Exception e) { log?.Invoke($"Walkmesh: unreadable ({e.Message})"); _ok = false; }
    }

    private static bool load(nint tris, int count) {
        nint verts = FhUtil.get_at<nint>(VERTS), header = FhUtil.get_at<nint>(HEADER);
        if (count <= 0 || count > 200_000 || !Mem.readable(tris, count * 16) || !Mem.readable(header, 0x20)) return false;
        float scale = FhUtil.get_at<float>(SCALE);
        int vcount = *(ushort*)(header + 0xA);
        if (!(scale > 0) || !float.IsFinite(scale) || !Mem.readable(verts, vcount * 8)) return false;
        var t = new Tri[count];
        float f = 1 / scale;
        for (int i = 0; i < count; i++) {
            ushort* ix = (ushort*)(tris + i * 16);
            if (ix[0] >= vcount || ix[1] >= vcount || ix[2] >= vcount) return false;
            t[i] = new Tri { a = vert(verts, ix[0], f), b = vert(verts, ix[1], f), c = vert(verts, ix[2], f), group = *(int*)(tris + i * 16 + 12) & 0x7F };
        }
        var g = build_grid(t);
        var stand = actor_spots();
        int hits = stand.Count(p => floor_in(t, g, p.X, p.Z, p.Y, 4, out _));
        log?.Invoke($"Walkmesh: {count} triangles, {vcount} vertices, scale {scale:0.###}; {hits} of {stand.Count} actors on the floor");
        if (_verbose && stand.Count > 0) log?.Invoke(describe(t, g, stand[0]));
        if (stand.Count > 0 && hits == 0) return false;
        _t = t; _grid = g;
        return true;
    }

    /// <summary>A debugging line: the triangles under a point (brute force and through the grid).</summary>
    private static string describe(Tri[] t, Dictionary<(int, int), List<int>> g, Vector3 p) {
        var under = new List<string>();
        for (int i = 0; i < t.Length && under.Count < 6; i++)
            if (height_at(t[i].a, t[i].b, t[i].c, p.X, p.Z, out float y)) under.Add($"{i}:{y:0.0}");
        g.TryGetValue(((int)MathF.Floor(p.X / CELL), (int)MathF.Floor(p.Z / CELL)), out var cell);
        return $"Walkmesh: at {p:0.0} floor {string.Join(" ", under)}; cell holds {cell?.Count ?? 0}; tri 0 {t[0].a:0.0} {t[0].b:0.0} {t[0].c:0.0}";
    }

    /// <summary>Forget the floor and read it again, logging the triangles under the first actor (quest command "walkmesh").</summary>
    public static void reload() { _tris = 0; _count = -1; _verbose = true; refresh(); _verbose = false; }
    private static bool _verbose;

    private static Vector3 vert(nint verts, int i, float f) {
        short* v = (short*)(verts + i * 8);
        return new Vector3(v[0] * f, v[1] * f, v[2] * f);
    }

    private static List<Vector3> actor_spots() {
        var spots = new List<Vector3>();
        Actor* actors = Globals.actors;
        for (int i = 0, n = actors == null ? 0 : GameAddrs.actor_count; i < n; i++) {
            Actor* a = (Actor*)((byte*)actors + i * GameAddrs.ACTOR_SIZE);
            if (!GameAddrs.actor_in_use(a)) continue;
            var p = new Vector3(a->chr_pos_vec.X, a->chr_pos_vec.Y, a->chr_pos_vec.Z);
            if (p.LengthSquared() > 1) spots.Add(p);
        }
        return spots;
    }

    private static Dictionary<(int, int), List<int>> build_grid(Tri[] t) {
        var g = new Dictionary<(int, int), List<int>>();
        for (int i = 0; i < t.Length; i++) {
            float x0 = MathF.Min(t[i].a.X, MathF.Min(t[i].b.X, t[i].c.X)), x1 = MathF.Max(t[i].a.X, MathF.Max(t[i].b.X, t[i].c.X));
            float z0 = MathF.Min(t[i].a.Z, MathF.Min(t[i].b.Z, t[i].c.Z)), z1 = MathF.Max(t[i].a.Z, MathF.Max(t[i].b.Z, t[i].c.Z));
            int cx0 = (int)MathF.Floor(x0 / CELL), cx1 = (int)MathF.Floor(x1 / CELL), cz0 = (int)MathF.Floor(z0 / CELL), cz1 = (int)MathF.Floor(z1 / CELL);
            if ((long)(cx1 - cx0 + 1) * (cz1 - cz0 + 1) > 4096) continue;   // a broken triangle
            for (int cx = cx0; cx <= cx1; cx++)
                for (int cz = cz0; cz <= cz1; cz++) {
                    if (!g.TryGetValue((cx, cz), out var l)) g[(cx, cz)] = l = new();
                    l.Add(i);
                }
        }
        return g;
    }

    /// <summary>Floor height at (x, z) nearest <paramref name="near_y"/> within <paramref name="tolerance"/> (any collision group).</summary>
    private static bool floor_in(Tri[] t, Dictionary<(int, int), List<int>> g, float x, float z, float near_y, float tolerance, out float y) {
        y = 0;
        if (!g.TryGetValue(((int)MathF.Floor(x / CELL), (int)MathF.Floor(z / CELL)), out var l)) return false;
        bool found = false; float best = float.MaxValue;
        foreach (int i in l) {
            ref Tri tr = ref t[i];
            if (!height_at(tr.a, tr.b, tr.c, x, z, out float h)) continue;
            float d = MathF.Abs(h - near_y);
            if (d <= tolerance && d < best) { best = d; y = h; found = true; }
        }
        return found;
    }

    private static bool height_at(Vector3 a, Vector3 b, Vector3 c, float x, float z, out float y) {
        y = 0;
        float d = (b.Z - c.Z) * (a.X - c.X) + (c.X - b.X) * (a.Z - c.Z);
        if (MathF.Abs(d) < 1e-6f) return false;
        float u = ((b.Z - c.Z) * (x - c.X) + (c.X - b.X) * (z - c.Z)) / d;
        float v = ((c.Z - a.Z) * (x - c.X) + (a.X - c.X) * (z - c.Z)) / d;
        float w = 1 - u - v;
        const float e = -1e-3f;
        if (u < e || v < e || w < e) return false;
        y = u * a.Y + v * b.Y + w * c.Y;
        return true;
    }

    /// <summary>Walkable floor at (x, z) within <paramref name="tolerance"/> of height <paramref name="near_y"/> (Y down).</summary>
    public static bool floor_at(float x, float z, float near_y, float tolerance, out float y) {
        y = 0;
        return ready && floor_in(_t, _grid, x, z, near_y, tolerance, out y);
    }

    /// <summary>
    ///     How much of the view from <paramref name="eye"/> to the points in <paramref name="feet"/> (where people
    ///     stand) runs over no walkable floor, sampled every 2 units along the ground, skipping the
    ///     <paramref name="skip"/> units around each person (an NPC may stand behind a counter, off the walkable floor).
    ///     A sample counts as open when there is floor under it no higher than the line of sight and not far below
    ///     the people's feet. 0 is a clear view; -1 if the floor is unknown.
    /// </summary>
    public static int blocked(Vector3 eye, ReadOnlySpan<Vector3> feet, ReadOnlySpan<Vector3> aims, float h, float skip) {
        if (!ready) return -1;
        int bad = 0;
        for (int i = 0; i < feet.Length; i++) {
            Vector3 p = feet[i], aim = aims[i];
            float len = new Vector2(p.X - eye.X, p.Z - eye.Z).Length();
            int n = Math.Max(1, (int)(len / 2));
            for (int s = 0; s <= n; s++) {
                float k = s / (float)n;
                if ((1 - k) * len < skip) break;
                float x = eye.X + (p.X - eye.X) * k, z = eye.Z + (p.Z - eye.Z) * k;
                float sight = eye.Y + (aim.Y - eye.Y) * k;   // the line of sight's height here (Y down)
                // floor anywhere from the sight line down to well below the feet
                float lo = sight, hi = p.Y + 2.5f * h, mid = (lo + hi) / 2;
                if (!(hi > lo) || !floor_in(_t, _grid, x, z, mid, (hi - lo) / 2, out _)) bad++;
            }
        }
        return bad;
    }
}
