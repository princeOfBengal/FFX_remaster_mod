namespace FFXO.Core;

/// <summary>
///     Debug overlay: draws every placed actor's live skeleton as lines on the ImGui background draw list, projected
///     through camera hypotheses built from the game's static camera matrices (see docs/re/ffx-exe.md, "Camera").
///     Each hypothesis has its own colour; the one that lines up with the characters is the right calibration.
/// </summary>
public static unsafe class BoneOverlay {
    public enum Combo { VP, VPt, InvVP, InvVPt, VtP, VtPt }

    /// <summary>Offline-search candidate (kept for the probes).</summary>
    public readonly record struct Candidate(nint proj, nint view, Combo combo, uint colour, string label, bool flip = false);

    /// <summary>Game space is Y down; flipping Y and Z (180 degrees about X) gives a Y-up space.</summary>
    public static readonly Matrix4x4 FLIP_YZ = Matrix4x4.CreateScale(1, -1, -1);

    public static readonly List<Candidate> candidates = new();
    public static bool enabled;   // debug view, toggled in the inspector

    // static camera (module offsets): projection, camera-to-world, view (world-to-camera)
    public const nint CAM_PROJ = 0x88FC08, CAM_TO_WORLD = 0x88FCFC, CAM_VIEW = 0x88FD3C;

    /// <summary>
    ///     A camera hypothesis. signs: per-axis sign applied to game-space points. view: "view" (world→camera at
    ///     CAM_VIEW) or "inv" (inverse of CAM_TO_WORLD). square_x: use the projection's y-scale for x too.
    ///     flip_y: negate NDC y. Hypotheses are reloaded from fahrenheit/ffxo_overlay.json once a second (debug).
    /// </summary>
    public sealed record Hypothesis(string name, uint colour, Vector3 signs, bool square_x, string view = "view", bool flip_y = false, bool proj_t = true);

    /// <summary>Extra debug hypotheses (empty unless fahrenheit/ffxo_overlay.json exists).</summary>
    public static Hypothesis[] hypotheses = [];

    private static DateTime _cfg_time;
    private static readonly string _cfg_path =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_overlay.json");

    private static void reload_config() {
        try {
            if (!File.Exists(_cfg_path)) return;
            var t = File.GetLastWriteTimeUtc(_cfg_path);
            if (t == _cfg_time) return;
            _cfg_time = t;
            using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(_cfg_path));
            var list = new List<Hypothesis>();
            foreach (var e in doc.RootElement.EnumerateArray()) {
                var sg = e.GetProperty("signs");
                list.Add(new Hypothesis(
                    e.GetProperty("name").GetString() ?? "?",
                    Convert.ToUInt32(e.GetProperty("colour").GetString(), 16),
                    new Vector3(sg[0].GetSingle(), sg[1].GetSingle(), sg[2].GetSingle()),
                    e.TryGetProperty("square_x", out var sq) && sq.GetBoolean(),
                    e.TryGetProperty("view", out var vw) ? vw.GetString() ?? "view" : "view",
                    e.TryGetProperty("flip_y", out var fy) && fy.GetBoolean(),
                    !e.TryGetProperty("proj_t", out var pt) || pt.GetBoolean()));
            }
            hypotheses = list.ToArray();
        }
        catch (Exception) { /* keep the previous set while the file is being written */ }
    }

    private static readonly uint[] PALETTE = { 0xFF00FFFF, 0xFFFF00FF, 0xFF00FF00, 0xFFFF8000, 0xFF0080FF, 0xFFFFFFFF };
    public static uint colour(int i) => PALETTE[i % PALETTE.Length];

    public static Matrix4x4 matrix(Candidate c) {
        if (!Mem.readable(c.proj, 64) || !Mem.readable(c.view, 64)) return default;
        Matrix4x4 P = Skeleton.load((float*)c.proj), V = Skeleton.load((float*)c.view);
        Matrix4x4.Invert(V, out var Vi);
        Matrix4x4 pre = c.flip ? FLIP_YZ : Matrix4x4.Identity;
        return pre * (c.combo switch {
            Combo.VP     => V * P,
            Combo.VPt    => V * Matrix4x4.Transpose(P),
            Combo.InvVP  => Vi * P,
            Combo.InvVPt => Vi * Matrix4x4.Transpose(P),
            Combo.VtP    => Matrix4x4.Transpose(V) * P,
            _            => Matrix4x4.Transpose(V) * Matrix4x4.Transpose(P),
        });
    }

    /// <summary>World (game units) → clip matrix for a hypothesis, from the live static camera.</summary>
    public static Matrix4x4 matrix(Hypothesis h) {
        float* pp = FhUtil.ptr_at<float>(CAM_PROJ);
        Matrix4x4 P = Skeleton.load(pp), V;
        if (h.view == "inv") Matrix4x4.Invert(Skeleton.load(FhUtil.ptr_at<float>(CAM_TO_WORLD)), out V);
        else V = Skeleton.load(FhUtil.ptr_at<float>(CAM_VIEW));
        if (h.square_x) P.M11 = P.M22;
        Matrix4x4 m = Matrix4x4.CreateScale(h.signs) * V * (h.proj_t ? Matrix4x4.Transpose(P) : P);
        return h.flip_y ? m * Matrix4x4.CreateScale(1, -1, 1) : m;
    }

    public static string last_stats = "";
    private static int _frames;

    public static void draw() {
        if (!enabled) return;
        bool stats = ++_frames % 300 == 0;
        if (_frames % 60 == 0) reload_config();
        var sb = stats ? new System.Text.StringBuilder() : null;
        var dl   = ImGui.GetBackgroundDrawList();
        if (stats) {
            float* pp = FhUtil.ptr_at<float>(CAM_PROJ), vp = FhUtil.ptr_at<float>(CAM_VIEW);
            sb!.Append($"base {(long)(System.Diagnostics.Process.GetCurrentProcess().MainModule?.BaseAddress ?? 0):X8} display {ImGui.GetIO().DisplaySize} proj@{(nint)pp:X8} [{pp[0]:0.###},{pp[5]:0.###},{pp[11]:0.###},{pp[14]:0.###}] view@{(nint)vp:X8} t({vp[12]:0.##},{vp[13]:0.##},{vp[14]:0.##})");
        }
        var size = ImGui.GetIO().DisplaySize;
        Actor* actors = Globals.actors;
        if (actors == null) return;
        int n = GameAddrs.actor_count;
        if (GameCamera.try_get(out var cam, out _)) {
            int lines = 0;
            for (int i = 0; i < n; i++) {
                Actor* a = &actors[i];
                if (!GameAddrs.actor_in_use(a)) continue;
                nint inst = GameAddrs.actor_mesh_instance(a);
                if (inst == 0 || !Skeleton.game_pose(a, inst, out var world, out var parents)) continue;
                for (int j = 2; j < world.Length; j++) {
                    int p = parents[j];
                    if (p < 1) continue;
                    if (to_screen(world[j].Translation, cam, size, out var s0) && to_screen(world[p].Translation, cam, size, out var s1)) {
                        dl.AddLine(s0, s1, 0xFF40FF40, 2f);
                        lines++;
                    }
                }
            }
            if (stats) sb!.Append($" camera lines {lines} (samples {GameCamera.samples}, accepted {GameCamera.accepted})");
        }
        else if (stats) sb!.Append(" camera: no valid sample yet");
        for (int hi = 0; hi < hypotheses.Length; hi++) {
            var h = hypotheses[hi];
            Matrix4x4 m = matrix(h);
            dl.AddText(new Vector2(12, 300 + 18 * hi), h.colour, h.name);
            for (int i = 0; i < n; i++) {
                Actor* a = &actors[i];
                if (!GameAddrs.actor_in_use(a)) continue;
                nint inst = GameAddrs.actor_mesh_instance(a);
                if (inst == 0 || !Skeleton.game_pose(a, inst, out var world, out var parents)) { sb?.Append($" s{i}:noinst"); continue; }
                int drawn = 0;
                for (int j = 2; j < world.Length; j++) {
                    int p = parents[j];
                    if (p < 1) continue;
                    if (to_screen(world[j].Translation, m, size, out var s0) && to_screen(world[p].Translation, m, size, out var s1)) {
                        dl.AddLine(s0, s1, h.colour, 2f);
                        drawn++;
                    }
                }
                if (sb != null) {
                    var c = Vector4.Transform(new Vector4(world[1].Translation, 1), m);
                    sb.Append($" H{hi}s{i}:{drawn} j1clip({c.X:0.0},{c.Y:0.0},{c.W:0.0})");
                }
            }
        }
        if (sb != null) last_stats = sb.ToString();
    }

    public static void flush_stats() { }

    public static bool to_screen(Vector3 world, Matrix4x4 m, Vector2 size, out Vector2 screen) {
        var clip = Vector4.Transform(new Vector4(world, 1), m);
        screen = default;
        if (clip.W <= 1e-4f) return false;
        float x = clip.X / clip.W, y = clip.Y / clip.W;
        if (MathF.Abs(x) > 2 || MathF.Abs(y) > 2) return false;
        screen = new Vector2((x + 1) * 0.5f * size.X, (1 - y) * 0.5f * size.Y);
        return true;
    }
}
