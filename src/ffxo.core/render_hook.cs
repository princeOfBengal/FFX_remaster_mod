using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Plan milestone A2: our own drawing inside the game's scene pass, through the native ffxo_render.dll
///     (src/native/ffxo_render). <see cref="GpuCameraHook"/> calls <see cref="on_character_constants"/> when the game
///     uploads a character draw's constants; the game's scene render target, depth buffer and viewport are bound then,
///     so a box drawn there with depth test and write is hidden by whatever is nearer, drawn before it or after.
///     <para>
///     The test object is a lit box of 5 units (50 cm) beside Tidus (chr 1), at the height of his body's middle; it
///     follows him, or stays where it was put ("testmesh here"). Commands (fahrenheit/ffxo_quest.cmd):
///     <c>testmesh on|off|here|follow</c>. On by default in Debug builds.
///     </para>
/// </summary>
public static unsafe class RenderHook {
    [StructLayout(LayoutKind.Sequential)]
    private struct DebugObject {
        public Matrix4x4 model;     // row-vector form, game space (System.Numerics' layout is the HLSL row_major one)
        public Vector4   colour;
    }

    private static delegate* unmanaged[Cdecl]<nint, float*, DebugObject*, int, int> _draw;
    private static delegate* unmanaged[Cdecl]<nint> _status;
    public static string load_note = "not loaded";

#if DEBUG
    public static bool enabled = true;
#else
    public static bool enabled;
#endif
    public static bool pinned;

    private static readonly object _lock = new();
    private static DebugObject _box;
    private static bool _have_box;
    private static int _drawn_frame = -1;
    private static int _frame;                     // counted at Present (render_imgui)
    public static ulong frames_drawn, frames_without_box, draw_errors;
    public static string tidus = "not looked for yet";

    /// <summary>Loads ffxo_render.dll from the mod folder.</summary>
    public static bool load(string mod_dir) {
        string path = Path.Combine(mod_dir, "ffxo_render.dll");
        if (!File.Exists(path)) { load_note = $"{path} not found (scripts/deploy.ps1 builds it)"; return false; }
        if (!NativeLibrary.TryLoad(path, out nint lib)) { load_note = $"{path} would not load"; return false; }
        if (!NativeLibrary.TryGetExport(lib, "ffxo_render_draw", out nint draw) || !NativeLibrary.TryGetExport(lib, "ffxo_render_status", out nint status)) {
            load_note = "exports missing"; return false;
        }
        _draw = (delegate* unmanaged[Cdecl]<nint, float*, DebugObject*, int, int>)draw;
        _status = (delegate* unmanaged[Cdecl]<nint>)status;
        load_note = "loaded";
        return true;
    }

    public static string status => _status == null ? load_note : Marshal.PtrToStringAnsi(_status()) ?? "?";

    /// <summary>Render thread, once per presented frame.</summary>
    public static void on_present() => System.Threading.Interlocked.Increment(ref _frame);

    /// <summary>Game thread (PostUpdate): where the box goes this frame.</summary>
    public static void update() {
        if (!enabled || pinned) return;
        if (!find_tidus(out Vector3 centre, out float yaw)) {
            lock (_lock) _have_box = false;
            return;
        }
        // beside him: facing yaw looks along (cos, 0, sin), so (-sin, 0, cos) is to one side
        var side = new Vector3(-MathF.Sin(yaw), 0, MathF.Cos(yaw));
        var at = centre + side * 9f;
        var box = new DebugObject {
            model = Matrix4x4.CreateScale(5f) * Matrix4x4.CreateRotationY(-yaw) * Matrix4x4.CreateTranslation(at),
            colour = new Vector4(1f, 0.15f, 0.75f, 1f),
        };
        lock (_lock) { _box = box; _have_box = true; }
    }

    /// <summary>Render thread, from the UpdateSubresource hook, for an accepted character constant buffer.</summary>
    public static void on_character_constants(nint ctx) {
        if (!enabled || _draw == null) return;
        int frame = System.Threading.Volatile.Read(ref _frame);
        if (frame == _drawn_frame) return;   // once per frame, at the first character draw
        _drawn_frame = frame;
        DebugObject box;
        lock (_lock) {
            if (!_have_box) { frames_without_box++; return; }
            box = _box;
        }
        if (!GameCamera.try_get(out var clip_from_game, out _)) return;
        int r = _draw(ctx, (float*)&clip_from_game, &box, 1);
        if (r < 0) draw_errors++;
        else frames_drawn++;
    }

    /// <summary>Tidus's slot while his pose can't be read (-1 otherwise); game thread.</summary>
    public static int no_pose_slot = -1;
    private static int _searched_room = -1;

    /// <summary>
    ///     Diagnostics, game thread, while Tidus's pose can't be read: what the instance lookup sees, and once per room a
    ///     search of all writable memory for mesh instances standing near him (world matrix or pose root within 30 units),
    ///     with the actor model object each lies in.
    /// </summary>
    public static List<string> lookup_report() {
        var report = new List<string>();
        int slot = no_pose_slot;
        Actor* actors = Globals.actors;
        if (slot < 0 || actors == null) return report;
        Actor* a = &actors[slot];
        report.Add(GameAddrs.describe_lookup(a));
        int room = Globals.save_data == null ? -1 : Globals.save_data->current_room_id;
        if (room == _searched_room) return report;
        var p = new Vector3(a->chr_pos_vec.X, a->chr_pos_vec.Y, a->chr_pos_vec.Z);
        if (!(p.Length() < 1e5f)) return report;   // the actor table is being rebuilt
        var all = PoseProbe.find_all_instances();
        if (all.Count > 0) _searched_room = room;  // a search during a load finds nothing: try again later
        var lines = new List<string>();
        foreach (var (inst, joints, segs) in all) {
            if (!GameAddrs.is_mesh_instance(inst, out nint mesh, out _, out nint pose)) continue;
            float* w = (float*)Mem.ptr_at(inst + 4);
            var at = Mem.readable((nint)w, 48) ? new Vector3(-w[8], -w[9], w[10]) : new Vector3(float.NaN);
            var root = PoseProbe.joint_translation(pose, Math.Min(1, joints - 1));
            bool near = Vector3.Distance(at, p) < 30 || Vector3.Distance(root, p) < 30;
            if (!near) continue;
            string owner = "no actor's model object";
            for (int i = 0, n = GameAddrs.actor_count; i < n; i++) {
                nint m = Mem.ptr_at((nint)(&actors[i]) + GameAddrs.ACTOR_MODEL);
                if (m != 0 && (uint)inst >= (uint)m && (uint)inst < (uint)m + GameAddrs.MODEL_SCAN_BYTES)
                    owner = $"slot {i} (chr {actors[i].chr_id}) model object +{(uint)inst - (uint)m:X}";
            }
            lines.Add($"{(uint)inst:X8}: {joints} joints, {segs} segments, mesh {(uint)mesh:X8}, world at ({at.X:0.0}, {at.Y:0.0}, {at.Z:0.0}), joint 1 at ({root.X:0.0}, {root.Y:0.0}, {root.Z:0.0}); in {owner}");
        }
        report.Add($"memory search: {all.Count} mesh instances, {lines.Count} near Tidus at ({p.X:0.0}, {p.Y:0.0}, {p.Z:0.0})");
        report.AddRange(lines.Take(12).Select(l => "  " + l));
        return report;
    }

    public static string command(string arg) {
        switch (arg) {
            case "on": enabled = true; pinned = false; break;
            case "off": enabled = false; break;
            case "here": enabled = true; update(); pinned = true; break;
            case "follow": enabled = true; pinned = false; break;
        }
        return $"test mesh {(enabled ? pinned ? "on, staying put" : "on, following Tidus" : "off")}";
    }

    /// <summary>Tidus's body centre (mean of his joints, game space) and facing, from the live pose.</summary>
    private static bool find_tidus(out Vector3 centre, out float yaw) {
        centre = default; yaw = 0;
        Actor* actors = Globals.actors;
        if (actors == null) { tidus = "no actor table"; return false; }
        int n = GameAddrs.actor_count;
        for (int i = 0; i < n; i++) {
            Actor* a = &actors[i];
            if (!GameAddrs.actor_in_use(a) || a->chr_id != 1) continue;
            yaw = a->chr_rotation_rad;
            no_pose_slot = -1;
            nint inst = GameAddrs.actor_mesh_instance(a);
            if (inst != 0 && Skeleton.game_pose(a, inst, out var world, out _) && world.Length >= 3) {
                var sum = Vector3.Zero;
                for (int j = 1; j < world.Length; j++) sum += world[j].Translation;
                centre = sum / (world.Length - 1);
                tidus = $"slot {i} at ({centre.X:0.0}, {centre.Y:0.0}, {centre.Z:0.0}) from his pose";
                return true;
            }
            // no readable pose (e.g. while a load is still building his model): his feet plus half his height
            // (about 18 units, Y down)
            no_pose_slot = i;
            centre = new Vector3(a->chr_pos_vec.X, a->chr_pos_vec.Y - 9f, a->chr_pos_vec.Z);
            tidus = $"slot {i} at ({centre.X:0.0}, {centre.Y:0.0}, {centre.Z:0.0}) from his position ({(inst == 0 ? "no mesh instance" : "pose unreadable")})";
            return true;
        }
        tidus = "not in the actor table";
        return false;
    }
}
