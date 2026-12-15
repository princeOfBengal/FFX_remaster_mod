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
///     <para>
///     Plan milestone A4: the model is shaded from its textures and material map, on top of the game's own light for
///     the replaced draw (its character constants, read by our pixel shader), so it follows each map, battle and scene.
///     <c>shade …</c> changes the shading live and <c>shade dump</c> logs the game's light (docs/re/ffx-exe.md,
///     "Character shading").
///     </para>
///     <para>
///     Plan milestone A5: the model's hair and cloth chains (joints after the game's skeleton) are simulated by
///     ffxo_render each frame from the game's pose before skinning, and start again at room changes, teleports and
///     camera cuts. <c>physics …</c> changes it live (docs/re/ffx-exe.md, "Hair and cloth physics").
///     </para>
///     <para>
///     Plan milestone A6 (render_hook_face.cs): the game's eye frames are mirrored on our face, with blinks of our own,
///     and the head can turn to look at the camera or another actor. <c>face …</c> (docs/re/ffx-exe.md, "Faces").
///     </para>
/// </summary>
public static unsafe partial class RenderHook {
    [StructLayout(LayoutKind.Sequential)]
    private struct DebugObject {
        public Matrix4x4 model;     // row-vector form, game space (System.Numerics' layout is the HLSL row_major one)
        public Vector4   colour;
    }

    private static delegate* unmanaged[Cdecl]<nint, float*, DebugObject*, int, int> _draw;
    private static delegate* unmanaged[Cdecl]<nint> _status;
    private static delegate* unmanaged[Cdecl]<char*, int> _load_model;
    private static delegate* unmanaged[Cdecl]<nint, float*, int, float*, int, int> _draw_skinned;
    private static delegate* unmanaged[Cdecl]<float*, int, void> _set_shading;
    private static delegate* unmanaged[Cdecl]<float*, int, int> _get_shading;
    private static delegate* unmanaged[Cdecl]<void> _capture_constants;
    private static delegate* unmanaged[Cdecl]<int, void> _set_capture_stage;
    private static delegate* unmanaged[Cdecl]<float*, int, int> _read_constants;
    private static delegate* unmanaged[Cdecl]<int, float*, int, float*, float*, int> _simulate;
    private static delegate* unmanaged[Cdecl]<byte*, byte*, float, int> _physics_set;
    private static delegate* unmanaged[Cdecl]<void> _physics_reset;
    private static delegate* unmanaged[Cdecl]<nint> _physics_status;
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
        public int[] parents = [];
        public int game_joints;                       // the first ones are the game's skeleton; the rest are our chains (A5)
        public Matrix4x4[] world = [];                // render thread: this frame's joint world matrices, game space
        public volatile int slot = -1;                // actor slot, set on the game thread
        public volatile nint[] index_buffers = [];    // the D3D index buffers of its mesh's segments, set on the game thread
        public int drawn_frame = -1, failed_frame = -1;
        public float[] bones = [];
        public int skin_frame = -1;                   // render thread: the frame bones were computed for
        public bool skin_ok;
        public ulong frames_replaced, draws_hidden, cutscene_draws_hidden, pose_failures, draw_failures, physics_failures;
        public string pose_note = "";
        public Look? look;                            // A6: how its head turns to look at something (render_hook_face.cs)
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
        if (NativeLibrary.TryGetExport(lib, "ffxo_render_set_shading", out nint ss) && NativeLibrary.TryGetExport(lib, "ffxo_render_get_shading", out nint gs)
            && NativeLibrary.TryGetExport(lib, "ffxo_render_capture_game_constants", out nint cc) && NativeLibrary.TryGetExport(lib, "ffxo_render_read_game_constants", out nint rc)) {
            _set_shading = (delegate* unmanaged[Cdecl]<float*, int, void>)ss;
            _get_shading = (delegate* unmanaged[Cdecl]<float*, int, int>)gs;
            _capture_constants = (delegate* unmanaged[Cdecl]<void>)cc;
            _read_constants = (delegate* unmanaged[Cdecl]<float*, int, int>)rc;
        }
        if (NativeLibrary.TryGetExport(lib, "ffxo_render_set_capture_stage", out nint cs))
            _set_capture_stage = (delegate* unmanaged[Cdecl]<int, void>)cs;
        if (NativeLibrary.TryGetExport(lib, "ffxo_render_simulate", out nint sim) && NativeLibrary.TryGetExport(lib, "ffxo_render_physics_set", out nint pset)
            && NativeLibrary.TryGetExport(lib, "ffxo_render_physics_reset", out nint pres) && NativeLibrary.TryGetExport(lib, "ffxo_render_physics_status", out nint pst)) {
            _simulate = (delegate* unmanaged[Cdecl]<int, float*, int, float*, float*, int>)sim;
            _physics_set = (delegate* unmanaged[Cdecl]<byte*, byte*, float, int>)pset;
            _physics_reset = (delegate* unmanaged[Cdecl]<void>)pres;
            _physics_status = (delegate* unmanaged[Cdecl]<nint>)pst;
        }
        load_face_exports(lib);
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
                string[] names;
                (r.inverse_bind, r.parents, r.game_joints, names) = read_joints(fxm);
                if (doc.RootElement.TryGetProperty("face", out var face) && face.TryGetProperty("look", out var look))
                    r.look = Look.create(look, names, r.parents, r.inverse_bind, r.game_joints, ref load_note);
                fixed (char* p = fxm) r.model = _load_model(p);
                r.bones = new float[r.inverse_bind.Length * 16];
                r.world = new Matrix4x4[r.inverse_bind.Length];
                _replacements.Add(r);
                load_note += $"; {r.name}: chr {r.chr}, {r.game_joints} game joints + {r.inverse_bind.Length - r.game_joints} of ours";
            }
            catch (Exception e) { load_note += $"; {r.name}: {e.Message}"; }
        }
    }

    /// <summary>The inverse bind matrices, parents and names of an .fxm file's joints, and how many are the game's (layout: tools/render/fxm.py).</summary>
    private static (Matrix4x4[], int[], int, string[]) read_joints(string path) {
        byte[] d = File.ReadAllBytes(path);
        if (d.Length < 32 || d[0] != 'F' || d[1] != 'X' || d[2] != 'M' || d[3] != '4') throw new InvalidDataException("not an FXM4 file (tools/render/fxm.py build)");
        int joints = BitConverter.ToInt32(d, 8), game = BitConverter.ToInt32(d, 28);
        if (d.Length < 32 + joints * 100 || game <= 0 || game > joints) throw new InvalidDataException("bad joint table");
        var ibm = new Matrix4x4[joints];
        var parents = new int[joints];
        var names = new string[joints];
        fixed (byte* b = d)
            for (int j = 0; j < joints; j++) {
                byte* at = b + 32 + j * 100;
                int len = 0;
                while (len < 32 && at[len] != 0) len++;
                names[j] = System.Text.Encoding.UTF8.GetString(at, len);
                parents[j] = *(int*)(at + 32);
                ibm[j] = Skeleton.load((float*)(at + 36));
            }
        return (ibm, parents, game, names);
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
        face_capture(ctx, r, Array.IndexOf(r.index_buffers, ib));   // A6: if it is the face, what its eyes show
        return true;
    }

    /// <summary>
    ///     Render thread: the actor's skin matrices (inverse bind x live world, row-vector form, game space) into
    ///     r.bones, once per frame. Read from the game's live pose: when the game thread is a frame ahead of what is
    ///     being drawn, our model is a frame ahead of the game's shadow of it.
    /// </summary>
    private static bool compute_skin(Replacement r, Matrix4x4 clip_from_game, Vector3 eye) {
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
        if (world.Length != r.game_joints) { r.pose_note = $"game skeleton has {world.Length} joints, the model {r.game_joints}"; return false; }
        Array.Copy(world, r.world, world.Length);
        // A6: the head turned towards what it looks at (before the chains, so the hair follows it)
        r.look?.apply(r.world, Vector3.Transform(eye, GameCamera.WORLD));   // the camera's eye is in render space; WORLD is its own inverse
        // A5: our chain joints after the game's, posed by the hair and cloth simulation (or rigidly on their parents)
        if (r.world.Length > r.game_joints) {
            int posed = -1;
            if (_simulate != null)
                fixed (Matrix4x4* w = r.world) posed = _simulate(r.model, (float*)w, r.world.Length, (float*)&clip_from_game, (float*)&eye);
            if (posed < 0) {
                for (int j = r.game_joints; j < r.world.Length; j++) {
                    Matrix4x4.Invert(r.inverse_bind[j], out var bind);
                    r.world[j] = bind * r.inverse_bind[r.parents[j]] * r.world[r.parents[j]];
                }
                if (_simulate != null) r.physics_failures++;
            }
        }
        fixed (float* b = r.bones) {
            var m = (Matrix4x4*)b;
            for (int j = 0; j < r.world.Length; j++) m[j] = r.inverse_bind[j] * r.world[j];
        }
        r.skin_ok = true;
        return true;
    }

    private static bool draw_replacement(nint ctx, Replacement r) {
        if (!GameCamera.try_get(out var clip_from_game, out var eye)) { r.pose_failures++; r.pose_note = "no camera"; return false; }
        if (!compute_skin(r, clip_from_game, eye)) { r.pose_failures++; return false; }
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

    /// <summary>Room change: constant buffers are reallocated, and hair and cloth start again where the animation puts them.</summary>
    public static void on_room_change() {
        GpuCameraHook.forget_buffers();
        if (_physics_reset != null) _physics_reset();
        if (_face_reset != null) _face_reset();
        foreach (var r in _replacements) r.look?.reset();
    }

    public static string replacement_status() {
        if (_replacements.Count == 0) return "no replacements";
        return string.Join("; ", _replacements.Select(r =>
            $"{r.name} (chr {r.chr}, slot {r.slot}, {r.index_buffers.Length} index buffers): {r.frames_replaced} frames replaced, " +
            $"{r.draws_hidden} draws hidden ({r.cutscene_draws_hidden} with cutscene constants), {r.pose_failures} pose failures ({r.pose_note}), {r.draw_failures} draw failures, " +
            $"{r.physics_failures} frames with rigid chains")) + "; " + physics_status + "; " + face_status;
    }

    public static string physics_status => _physics_status == null ? "no physics exports" : Marshal.PtrToStringAnsi(_physics_status()) ?? "?";

    // ---- A5: hair and cloth
    private static readonly string[] PHYSICS_GLOBALS = ["wind_x", "wind_y", "wind_z", "gust", "hz", "teleport", "cut_distance", "cut_degrees"];

    /// <summary>
    ///     "physics": the settings and counts; "physics on|off"; "physics debug on|off" (boxes at the chain joints and
    ///     around the colliders); "physics reset"; "physics wind &lt;x&gt; &lt;y&gt; &lt;z&gt;" (game units/s², Y down);
    ///     "physics &lt;global&gt; &lt;value&gt;" (gust, hz, teleport, cut_distance, cut_degrees);
    ///     "physics &lt;group|all&gt; &lt;setting&gt; &lt;value&gt;" (stiffness, damping, gravity, follow, radius, limit, wind).
    /// </summary>
    public static string physics_command(string[] a) {
        if (_physics_set == null || _physics_reset == null) return "ffxo_render has no physics exports";
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        int set(string group, string name, float v) {
            byte[] g = System.Text.Encoding.ASCII.GetBytes(group + "\0"), n = System.Text.Encoding.ASCII.GetBytes(name + "\0");
            fixed (byte* gp = g) fixed (byte* np = n) return _physics_set(gp, np, v);
        }
        bool num(string s, out float v) => float.TryParse(s, System.Globalization.NumberStyles.Float, inv, out v);
        string? error = null;
        if (a.Length == 1 && a[0] is "on" or "off") set("", "enabled", a[0] == "on" ? 1 : 0);
        else if (a.Length == 1 && a[0] == "reset") _physics_reset();
        else if (a.Length == 2 && a[0] == "debug" && a[1] is "on" or "off") set("", "debug", a[1] == "on" ? 1 : 0);
        else if (a.Length == 4 && a[0] == "wind") {
            if (num(a[1], out float x) && num(a[2], out float y) && num(a[3], out float z)) { set("", "wind_x", x); set("", "wind_y", y); set("", "wind_z", z); }
            else error = "wind takes three numbers";
        }
        else if (a.Length == 2 && Array.IndexOf(PHYSICS_GLOBALS, a[0]) >= 0) {
            if (num(a[1], out float v)) set("", a[0], v); else error = $"{a[1]} is not a number";
        }
        else if (a.Length == 3) {
            if (!num(a[2], out float v)) error = $"{a[2]} is not a number";
            else {
                int n = set(a[0], a[1], v);
                if (n < 0) error = $"no setting {a[1]}: stiffness, damping, gravity, follow, radius, limit, wind";
                else if (n == 0) error = $"no chains in group {a[0]} (or none loaded yet: is the model drawn?)";
            }
        }
        else if (a.Length != 0) error = "physics [on|off | reset | debug on|off | wind <x> <y> <z> | <global> <value> | <group|all> <setting> <value>]";
        return (error != null ? error + "; " : "") + physics_status;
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

    // ---- A4: shading
    private static readonly string[] SHADE_NAMES = ["shape", "specular", "subsurface", "hair", "exposure", "key", "view", "fog"];
    private static readonly float[] SHADE_DEFAULTS = [0.6f, 1f, 1f, 1f, 1f, 1f, 0f, 1f];
    private static readonly string[] VIEWS = ["shaded", "albedo", "material", "light", "normals", "game", "facing"];
    private static bool _capture_pending;
    private static int _capture_polls;

    /// <summary>
    ///     "shade": the settings; "shade &lt;setting&gt; &lt;value&gt;" (shape, specular, subsurface, hair, exposure, key 0|1,
    ///     fog 0|1); "shade view shaded|albedo|material|light|normals|game|facing" ("game" = the game's own formula, to compare; "facing" = how far each point faces the camera);
    ///     "shade reset"; "shade dump [vs|ps]" logs the game's light for the replaced character (at our next draw, the
    ///     constants our shader reads, or the game's vertex or pixel shader buffer).
    /// </summary>
    public static string shade_command(string[] a) {
        if (_set_shading == null || _get_shading == null) return "ffxo_render has no shading exports";
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        float* p = stackalloc float[8];
        _get_shading(p, 8);
        if (a.Length == 1 && a[0] == "reset") {
            for (int i = 0; i < 8; i++) p[i] = SHADE_DEFAULTS[i];
            _set_shading(p, 8);
        }
        else if (a.Length >= 1 && a[0] == "dump" && (a.Length == 1 || a[1] is "vs" or "ps")) {
            if (_capture_constants == null) return "ffxo_render has no capture export";
            if (_set_capture_stage != null) _set_capture_stage(a.Length == 1 ? 0 : a[1] == "vs" ? 1 : 2);
            _capture_constants();
            _capture_pending = true;
            _capture_polls = 0;
            return "the game's light for the replaced character goes to the log at our next draw (Game light: ...)";
        }
        else if (a.Length == 2) {
            int i = Array.IndexOf(SHADE_NAMES, a[0]);
            float v;
            if (i < 0) return $"no setting {a[0]}: {string.Join(", ", SHADE_NAMES)}";
            if (a[0] == "view" && Array.IndexOf(VIEWS, a[1]) is int view && view >= 0) v = view;
            else if (!float.TryParse(a[1], System.Globalization.NumberStyles.Float, inv, out v)) return $"{a[1]} is not a number";
            p[i] = v;
            _set_shading(p, 8);
        }
        else if (a.Length != 0) return "shade [<setting> <value> | view <name> | reset | dump]";
        var parts = new List<string>();
        for (int i = 0; i < 8; i++)
            parts.Add(SHADE_NAMES[i] == "view" ? $"view {VIEWS[Math.Clamp((int)p[i], 0, VIEWS.Length - 1)]}" : string.Create(inv, $"{SHADE_NAMES[i]} {p[i]:0.###}"));
        return "shading: " + string.Join(", ", parts);
    }

    /// <summary>
    ///     Game thread, every update: once a "shade dump" capture has arrived, the game's light for the replaced character,
    ///     decoded (phyrechrlitshader $Globals; layout in docs/re/ffx-exe.md). Null while there is nothing to log.
    /// </summary>
    public static List<string>? poll_game_light() {
        if (!_capture_pending || _read_constants == null) return null;
        float[] f = new float[4096];
        int n;
        fixed (float* b = f) n = _read_constants(b, f.Length);
        if (n == 0) {
            if (++_capture_polls < 600) return null;
            _capture_pending = false;
            return ["nothing captured in 600 updates: our model was not drawn (replace on? the replaced character in view?)"];
        }
        _capture_pending = false;
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        string v3(int r) => string.Create(inv, $"({f[r * 4]:0.###}, {f[r * 4 + 1]:0.###}, {f[r * 4 + 2]:0.###})");
        string col(int r, int k, int rows = 3) =>
            "(" + string.Join(", ", Enumerable.Range(0, rows).Select(i => f[(r + i) * 4 + k].ToString("0.###", inv))) + ")";
        float x(int r, int k) => f[r * 4 + k];
        var lines = new List<string>();
        var level = new Vector3(x(26, 0) + x(30, 0) + x(31, 0) * x(31, 3), x(26, 1) + x(30, 1) + x(31, 1) * x(31, 3), x(26, 2) + x(30, 2) + x(31, 2) * x(31, 3));
        lines.Add(string.Create(inv, $"{n * 4} bytes; eye {v3(3)}; level ({level.X:0.###}, {level.Y:0.###}, {level.Z:0.###}) = scene ambient {v3(26)} + character ambient {v3(30)} + shade colour {v3(31)} x {x(31, 3):0.###}"));
        lines.Add("key lights (LgtMatVec / LgtMatClr columns): " + string.Join("; ", Enumerable.Range(0, 4).Select(k =>
            string.Create(inv, $"{k}: direction {col(32, k)} colour {col(36, k)} x {x(39, k):0.###}"))));
        lines.Add(string.Create(inv, $"fog: colour {v3(27)}, near {x(27, 3):0.##}, far {x(28, 0):0.##}, curve {x(28, 1):0.###}, limit {x(28, 2):0.###}; time {x(28, 3):0.##}; background {v3(29)}"));
        int t = n / 4 - 18;
        if (t > 84) {
            lines.Add("FFX rig (ffxLvMatrix rows, ffxLcMatrix columns): " + string.Join("; ", Enumerable.Range(0, 4).Select(k =>
                string.Create(inv, $"{k}: {v3(t + k)} w {x(t + k, 3):0.###} colour {col(t + 4, k, 4)}"))) +
                string.Create(inv, $"; ffxcharlight {x(t + 8, 0):0.###}, ffxshade {x(t + 8, 1):0.###} {x(t + 8, 2):0.###} {x(t + 8, 3):0.###}"));
            lines.Add("point lights (LvMatrix columns, intensity row, LcMatrix columns): " + string.Join("; ", Enumerable.Range(0, 4).Select(k =>
                string.Create(inv, $"{k}: at {col(t + 9, k)} x {x(t + 12, k):0.###} colour {col(t + 13, k, 4)}"))) +
                string.Create(inv, $"; charlight {x(t + 17, 0):0.###}"));
        }
        Vector3 vrow(int r) => new(x(r, 0), x(r, 1), x(r, 2));
        Vector3 cam = -(x(4, 3) * vrow(4) + x(5, 3) * vrow(5) + x(6, 3) * vrow(6));
        lines.Add(string.Create(inv, $"camera from the View rows ({cam.X:0.###}, {cam.Y:0.###}, {cam.Z:0.###}); View rows {v4(4)} {v4(5)} {v4(6)} {v4(7)}; ViewInverse rows {v4(20)} {v4(21)} {v4(22)} {v4(23)}; World rows {v4(40)} {v4(41)} {v4(42)} {v4(43)}"));
        string v4(int r) => string.Create(inv, $"({f[r * 4]:0.###}, {f[r * 4 + 1]:0.###}, {f[r * 4 + 2]:0.###}, {f[r * 4 + 3]:0.###})");
        lines.Add($"clrScaleFactor {v4(63)}, ambientlt {v4(64)}");
        // With 80 bone matrices (the 6464-byte bone block ends at row 404) the material block follows at fixed rows.
        if (n * 4 is 7008 or 7040 or 7072 or 7104 or 7136 or 7168 or 7200)
            lines.Add(string.Create(inv, $"Light0 (row 415, if this layout has it): direction {v3(415)} (length {new Vector3(x(415, 0), x(415, 1), x(415, 2)).Length():0.###}), colour {v3(416)}"));
        if (n / 4 > 418)
            lines.Add(string.Create(inv, $"material (80-bone layouts): MaterialColour {v4(404)}, emissive {v4(406)}, fgEff {v3(407)}, vertex colour origin {v4(408)} modify {v4(409)} height {x(410, 0):0.##} gradient {x(410, 1):0.###}; rows 416-418 {v4(416)} {v4(417)} {v4(418)}"));
        return lines;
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
