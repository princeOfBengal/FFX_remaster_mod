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
///     <c>testmesh on|off|here|follow</c>. Off by default.
///     </para>
///     <para>
///     Plan milestone A3: a replaced actor (content/models/render/*.json, "chr") has its draws hidden at DrawIndexed and
///     our own .fxm model drawn in place of the first of them each frame, skinned from the game's live pose. Shadow
///     passes are left alone, so the game's shadow of the actor stays. <c>replace on|off</c>; on by default in Debug.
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
    private static delegate* unmanaged[Cdecl]<char*, int> _load_model;
    private static delegate* unmanaged[Cdecl]<nint, float*, int, float*, int, int> _draw_skinned;
    public static string load_note = "not loaded";

    // A2's test box: off by default now that A3 replaces Tidus ("testmesh on" shows it)
    public static bool enabled;
    public static bool pinned;

    // ---- A3: replaced actors
    private sealed class Replacement {
        public string name = "";
        public int chr;
        public int model = -1;                        // ffxo_render model id
        public Matrix4x4[] inverse_bind = [];         // per joint, row-vector form
        public volatile int slot = -1;                // actor slot, set on the game thread
        public volatile nint[] index_buffers = [];    // the D3D index buffers of its mesh's segments, set on the game thread
        public int drawn_frame = -1, failed_frame = -1;
        public float[] bones = [];
        public int skin_frame = -1;                   // render thread: the frame bones were computed for
        public bool skin_ok;
        public ulong frames_replaced, draws_hidden, cutscene_draws_hidden, pose_failures, draw_failures;
        public string pose_note = "";
    }
    private static readonly List<Replacement> _replacements = new();
#if DEBUG
    public static bool replace = true;
#else
    public static bool replace;
#endif
    [ThreadStatic] private static bool _inside_our_draw;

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
        if (NativeLibrary.TryGetExport(lib, "ffxo_render_load_model", out nint lm) && NativeLibrary.TryGetExport(lib, "ffxo_render_draw_skinned", out nint ds)) {
            _load_model = (delegate* unmanaged[Cdecl]<char*, int>)lm;
            _draw_skinned = (delegate* unmanaged[Cdecl]<nint, float*, int, float*, int, int>)ds;
        }
        load_note = "loaded";
        load_models(Path.Combine(mod_dir, "resources", "models"));
        return true;
    }

    /// <summary>Reads the replacement specs (resources/models/*.json, from content/models/render) and their .fxm files.</summary>
    private static void load_models(string dir) {
        if (_load_model == null || !Directory.Exists(dir)) return;
        foreach (string spec in Directory.GetFiles(dir, "*.json")) {
            string fxm = Path.ChangeExtension(spec, ".fxm");
            var r = new Replacement { name = Path.GetFileNameWithoutExtension(spec) };
            try {
                using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(spec));
                r.chr = doc.RootElement.GetProperty("chr").GetInt32();
                if (!File.Exists(fxm)) { load_note += $"; {r.name}: no {Path.GetFileName(fxm)} (tools/render/fxm.py build)"; continue; }
                r.inverse_bind = read_inverse_binds(fxm);
                fixed (char* p = fxm) r.model = _load_model(p);
                r.bones = new float[r.inverse_bind.Length * 16];
                _replacements.Add(r);
                load_note += $"; {r.name}: chr {r.chr}, {r.inverse_bind.Length} joints";
            }
            catch (Exception e) { load_note += $"; {r.name}: {e.Message}"; }
        }
    }

    /// <summary>The inverse bind matrices of an .fxm file (layout: tools/render/fxm.py).</summary>
    private static Matrix4x4[] read_inverse_binds(string path) {
        byte[] d = File.ReadAllBytes(path);
        if (d.Length < 32 || d[0] != 'F' || d[1] != 'X' || d[2] != 'M' || d[3] != '1') throw new InvalidDataException("not an FXM1 file");
        int joints = BitConverter.ToInt32(d, 8);
        var ibm = new Matrix4x4[joints];
        fixed (byte* b = d)
            for (int j = 0; j < joints; j++) ibm[j] = Skeleton.load((float*)(b + 32 + j * 100 + 36));
        return ibm;
    }

    /// <summary>
    ///     Render thread, from the DrawIndexed hook, for a draw whose bound character constants are a scene pass
    ///     (perspective; shadow passes are orthographic and never get here): true if the game's draw is to be skipped.
    ///     A draw is the replaced actor's when it binds one of its mesh's index buffers, in the field, in battle and in
    ///     cutscenes alike. Our model is drawn in place of the first of them each frame; if it can't be (no pose), the
    ///     game's draws stay for that frame.
    /// </summary>
    public static bool on_draw_indexed(nint ctx, bool bare_flip) {
        if (_inside_our_draw || !replace || _draw_skinned == null) return false;
        nint ib = bound_index_buffer(ctx);
        if (ib == 0) return false;
        Replacement? r = null;
        foreach (var c in _replacements)
            if (Array.IndexOf(c.index_buffers, ib) >= 0) { r = c; break; }
        if (r == null) return false;
        int frame = System.Threading.Volatile.Read(ref _frame);
        if (r.failed_frame == frame) return false;
        if (r.drawn_frame != frame) {
            if (!draw_replacement(ctx, r)) { r.failed_frame = frame; return false; }
            r.drawn_frame = frame;
            r.frames_replaced++;
        }
        r.draws_hidden++;
        if (bare_flip) r.cutscene_draws_hidden++;
        return true;
    }

    /// <summary>
    ///     Render thread: the actor's skin matrices (inverse bind x live world, row-vector form, game space) into
    ///     r.bones, once per frame. Read from the game's live pose: when the game thread is a frame ahead of what is
    ///     being drawn, our model is a frame ahead of the game's shadow of it.
    /// </summary>
    private static bool compute_skin(Replacement r) {
        int frame = System.Threading.Volatile.Read(ref _frame);
        if (r.skin_frame == frame) return r.skin_ok;
        r.skin_frame = frame;
        r.skin_ok = false;
        int slot = r.slot;
        Actor* actors = Globals.actors;
        if (slot < 0 || actors == null) { r.pose_note = "no actor"; return false; }
        Actor* a = &actors[slot];
        nint inst = GameAddrs.actor_mesh_instance(a);
        if (inst == 0 || !Skeleton.game_pose(a, inst, out var world, out _)) { r.pose_note = "no pose"; return false; }
        if (world.Length != r.inverse_bind.Length) { r.pose_note = $"game skeleton has {world.Length} joints, the model {r.inverse_bind.Length}"; return false; }
        fixed (float* b = r.bones) {
            var m = (Matrix4x4*)b;
            for (int j = 0; j < world.Length; j++) m[j] = r.inverse_bind[j] * world[j];
        }
        r.skin_ok = true;
        return true;
    }

    private static bool draw_replacement(nint ctx, Replacement r) {
        if (!compute_skin(r)) { r.pose_failures++; return false; }
        if (!GameCamera.try_get(out var clip_from_game, out _)) { r.pose_failures++; r.pose_note = "no camera"; return false; }
        fixed (float* b = r.bones) {
            _inside_our_draw = true;
            int n;
            try { n = _draw_skinned(ctx, (float*)&clip_from_game, r.model, b, r.inverse_bind.Length); }
            finally { _inside_our_draw = false; }
            if (n <= 0) { r.draw_failures++; return false; }
        }
        r.pose_note = "ok";
        return true;
    }

    private const int VTBL_IA_GET_INDEX_BUFFER = 80;   // ID3D11DeviceContext

    private static nint bound_index_buffer(nint ctx) {
        nint ib = 0; uint format, offset;
        ((delegate* unmanaged[Stdcall]<nint, nint*, uint*, uint*, void>)(*(nint**)ctx)[VTBL_IA_GET_INDEX_BUFFER])(ctx, &ib, &format, &offset);
        if (ib != 0) ((delegate* unmanaged[Stdcall]<nint, uint>)(*(nint**)ib)[2])(ib);   // Release: GetIndexBuffer added a reference
        return ib;
    }

    /// <summary>Game thread: where each replaced actor is in the actor table, and its mesh's index buffers.</summary>
    private static void update_replacements() {
        Actor* actors = Globals.actors;
        foreach (var r in _replacements) {
            int found = -1;
            if (actors != null)
                for (int i = 0, n = GameAddrs.actor_count; i < n; i++)
                    if (GameAddrs.actor_in_use(&actors[i]) && actors[i].chr_id == r.chr) { found = i; break; }
            r.slot = found;
            nint[] ibs = found < 0 ? [] : GameAddrs.mesh_index_buffers(GameAddrs.actor_mesh_instance(&actors[found]));
            if (!ibs.AsSpan().SequenceEqual(r.index_buffers)) r.index_buffers = ibs;
        }
    }

    /// <summary>Room change: constant buffers are reallocated.</summary>
    public static void on_room_change() => GpuCameraHook.forget_buffers();

    public static string replacement_status() {
        if (_replacements.Count == 0) return "no replacements";
        return string.Join("; ", _replacements.Select(r =>
            $"{r.name} (chr {r.chr}, slot {r.slot}, {r.index_buffers.Length} index buffers): {r.frames_replaced} frames replaced, " +
            $"{r.draws_hidden} draws hidden ({r.cutscene_draws_hidden} with cutscene constants), {r.pose_failures} pose failures ({r.pose_note}), {r.draw_failures} draw failures"));
    }

    public static string status => _status == null ? load_note : Marshal.PtrToStringAnsi(_status()) ?? "?";

    /// <summary>Render thread, once per presented frame.</summary>
    public static void on_present() => System.Threading.Interlocked.Increment(ref _frame);

    /// <summary>Game thread (PostUpdate): where the box goes this frame.</summary>
    public static void update() {
        update_replacements();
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
        int r;
        _inside_our_draw = true;
        try { r = _draw(ctx, (float*)&clip_from_game, &box, 1); }
        finally { _inside_our_draw = false; }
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

    public static string replace_command(string arg) {
        replace = arg == "on";
        return $"replacement {(replace ? "on" : "off")}: {replacement_status()}";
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
