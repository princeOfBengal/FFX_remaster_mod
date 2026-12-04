using System.Collections.Concurrent;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     In-game cutscene editor (plan section 6.3, "in-game authoring tool"), toggled with F10. Three tabs:
///     <list type="bullet">
///       <item>Timeline: pick, create, play, check and save cutscenes. Edit mode takes control and the camera (fly with
///       W/A/S/D, Q/E, Shift, right mouse). Keys can be added for every kind of action and edited field by field or as
///       JSON; camera keys take the fly camera, shots preview their framing, dialogue and choices preview in game.</item>
///       <item>Stage: the map's cast (names for workers), marks (named places, grabbed from Tidus or an actor) and
///       camera presets (from the fly camera), saved to content/stages/&lt;map&gt;.json.</item>
///       <item>Characters: per character model, browse and play its motions and name them, pose bones live and name
///       aliases, try face settings and look-at, and save emotion presets (content/characters/*.json).</item>
///     </list>
///     ImGui runs on the render thread; anything that calls into the game is queued and run from
///     <see cref="update"/> on the game thread.
/// </summary>
public static unsafe class CutsceneEditor {
    public static bool visible;
    private static bool _f10_was_down;
    private static readonly ConcurrentQueue<Action> _game = new();   // work for the game thread

    // edited cutscene and selection
    private static string? _id;
    private static int _sel = -1;
    private static int _frame;
    private static string _new_id = "new_cutscene";
    private static string _status = "";
    private static string _json = "";
    private static CutsceneKey? _json_of;
    private static List<string> _problems = new();

    // edit mode and fly camera (game space, Y down)
    private static bool _editing, _edit_requested;
    private static Vector3 _eye;
    private static float _yaw, _pitch, _dist = 60;
    private static bool _flip;                        // screen-right is the other way round (worked out from the projection)
    private static bool _camera_dirty;

    // read on the game thread for the UI
    private record struct WorkerInfo(int worker, int chr, Vector3 pos, float rot, float height);
    private static volatile WorkerInfo[] _workers = [];
    private static volatile int _player = -1;
    private static readonly List<Func<bool>> _previews = new();

    // characters tab
    private static int _char_worker = -1;
    private static volatile int[] _char_motions = [];
    private static volatile int _char_current, _char_joints;
    private static volatile Vector3[] _joint_pos = [];   // the chosen actor's joints, in the space the camera matrix takes
    private static bool _show_joints;
    private static string _name = "";
    private static int _joint;
    private static Vector3 _joint_rot;
    private static bool _joint_body;
    private static IReadOnlyDictionary<string, int> _char_auto = new Dictionary<string, int>();
    private static int[] _face = [0, 0];
    private static float _motion_speed = 1;
    private static string _emotion = "happy";
    private static int _last_motion;

    // stage tab
    private static string _mark_name = "mark", _cast_name = "actor", _cam_name = "camera";

    private static Cutscene? cs => _id != null && Cutscenes.all.TryGetValue(_id, out var c) ? c : null;
    private static string map => cs?.map ?? Triggers.event_name ?? "";

    // ---------------------------------------------------------------- game thread
    /// <summary>Call from PostUpdate (game thread).</summary>
    public static void update() {
        while (_game.TryDequeue(out var a)) {
            try { a(); }
            catch (Exception e) { _status = $"failed: {e.Message}"; }
        }
        _previews.RemoveAll(p => p());

        if (_edit_requested != _editing) {
            if (_edit_requested) begin_edit(); else end_edit();
        }
        if (_editing && _camera_dirty && !Cutscenes.playing) {
            _camera_dirty = false;
            var t = _eye + forward() * _dist;
            Cutscenes.set_camera([_eye.X, _eye.Y, _eye.Z], [t.X, t.Y, t.Z], 1);
        }
        if (visible) read_workers();
    }

    private static void begin_edit() {
        if (Cutscenes.playing) Cutscenes.stop("editor");
        _editing = true;
        Atel.call(0x005E, Atel.worker(0));
        Cutscenes.take_camera();
        if (cs is { } c) foreach (int w in cast_workers(c)) Atel.held.Add(w);
        if (!grab_game_camera()) _camera_dirty = true;
        _status = "editing: the camera and Tidus are held";
    }

    private static void end_edit() {
        _editing = false;
        Atel.held.Clear();
        Atel.restore_map_camera();
        Atel.call(0x005D, Atel.worker(0));
        _status = "edit mode off";
    }

    private static IEnumerable<int> cast_workers(Cutscene c) {
        var cast = Cutscenes.cast_of(c);
        foreach (var k in c.keys) {
            if (k.worker is int w) yield return w;
            else if (k.actor != null && cast.TryGetValue(k.actor, out int cw)) yield return cw >= 0 ? cw : Atel.player_worker();
        }
    }

    private static void read_workers() {
        var list = new List<WorkerInfo>();
        int n = Atel.worker_count();
        Actor* lead = Globals.actors;
        int player = -1;
        for (int i = 0; i < n && i < 256; i++) {
            Actor* a = Atel.actor_of(Atel.worker(i));
            if (a == null || !GameAddrs.actor_in_use(a)) continue;
            if (a == lead) player = i;
            list.Add(new WorkerInfo(i, a->chr_id, Cutscenes.pos_of(a), a->chr_rotation_rad, Cutscenes.height_of(a)));
        }
        _workers = list.ToArray();
        _player = player;
        if (_char_worker >= 0) {
            Actor* a = Atel.actor_of(Atel.worker(_char_worker));
            _char_current = Motions.current(a);
            nint inst = a != null ? GameAddrs.actor_mesh_instance(a) : 0;
            nint mesh = 0;
            _char_joints = inst != 0 && GameAddrs.is_mesh_instance(inst, out mesh, out int j, out _) ? j : 0;
            _char_auto = _char_joints > 0 ? Skeleton.auto_aliases(mesh) : new Dictionary<string, int>();
            _joint_pos = _show_joints && inst != 0 && Skeleton.game_pose(a, inst, out var world, out _) ? world.Select(m => m.Translation).ToArray() : [];
        }
    }

    private static WorkerInfo? info(int worker) => _workers.Where(w => w.worker == worker).Select(w => (WorkerInfo?)w).FirstOrDefault();
    private static WorkerInfo? player => _player >= 0 ? info(_player) : null;

    /// <summary>The game's current camera as the fly camera: eye and view direction (render space, X and Y negated).</summary>
    private static bool grab_game_camera() {
        if (!GameCamera.try_get_view(out var view, out var eye_r) || !GameCamera.try_get(out var to_clip, out _)) return false;
        var eye = new Vector3(-eye_r.X, -eye_r.Y, eye_r.Z);
        var f_r = Vector3.Normalize(new Vector3(view.M13, view.M23, view.M33));   // view-space Z axis in world space
        var f = new Vector3(-f_r.X, -f_r.Y, f_r.Z);
        if (Vector4.Transform(new Vector4(eye + f * 10, 1), to_clip).W < 0) f = -f;   // points behind the camera
        _eye = eye;
        _yaw = MathF.Atan2(f.X, f.Z);
        _pitch = MathF.Asin(Math.Clamp(-f.Y, -1, 1));
        if (player is { } p) _dist = Math.Clamp(Vector3.Distance(eye, p.pos), 10, 400);
        _camera_dirty = true;
        return true;
    }

    private static Vector3 forward() =>
        new(MathF.Sin(_yaw) * MathF.Cos(_pitch), -MathF.Sin(_pitch), MathF.Cos(_yaw) * MathF.Cos(_pitch));

    private static Vector3 right() {
        var r = new Vector3(MathF.Cos(_yaw), 0, -MathF.Sin(_yaw));
        return _flip ? -r : r;
    }

    private static float[] fly_target() { var t = _eye + forward() * _dist; return [t.X, t.Y, t.Z]; }

    /// <summary>Points the fly camera like a key (eye and target).</summary>
    private static void look(float[] eye, float[] target) {
        _eye = new Vector3(eye[0], eye[1], eye[2]);
        var d = new Vector3(target[0], target[1], target[2]) - _eye;
        _dist = Math.Max(d.Length(), 1);
        d /= _dist;
        _yaw = MathF.Atan2(d.X, d.Z);
        _pitch = MathF.Asin(Math.Clamp(-d.Y, -1, 1));
        _camera_dirty = true;
    }

    private static Actor* actor_named(Cutscene c, string? name) {
        if (name == null || !Cutscenes.cast_of(c).TryGetValue(name, out int w)) return null;
        if (w < 0) w = Atel.player_worker();
        return w < 0 ? null : Atel.actor_of(Atel.worker(w));
    }

    private static bool preview_shot(Cutscene c, CutsceneKey k) {
        if (k.shot == null) return false;
        if (!Cutscenes.compute_shot(k.shot, actor_named(c, k.on), actor_named(c, k.with), k.angle, k.height, k.distance, out var e, out var t)) {
            _status = "the shot's actors are not here"; return false;
        }
        look([e.X, e.Y, e.Z], [t.X, t.Y, t.Z]);
        return true;
    }

    /// <summary>Shows the cutscene's state at a frame: camera (moves interpolated), actor positions and facing.</summary>
    private static void preview_at(Cutscene c, int frame) {
        var stage = Cutscenes.stage(c.map);
        float[]? eye = null, target = null;
        foreach (var k in c.keys.Where(k => k.t <= frame).OrderBy(k => k.t)) {
            float[]? ke = k.eye, kt = k.target;
            if (k.camera != null && stage?.cameras.TryGetValue(k.camera, out var sc) == true) { ke = sc.eye; kt = sc.target; }
            if (k.shot != null && Cutscenes.compute_shot(k.shot, actor_named(c, k.on), actor_named(c, k.with), k.angle, k.height, k.distance, out var se, out var st)) {
                ke = [se.X, se.Y, se.Z]; kt = [st.X, st.Y, st.Z];
            }
            if (ke == null && kt == null) continue;
            float f = k.frames <= 1 ? 1 : Math.Clamp((frame - k.t) / (float)k.frames, 0, 1);
            if (ke != null) eye = eye == null ? ke : lerp(eye, ke, f);
            if (kt != null) target = target == null ? kt : lerp(target, kt, f);
        }
        if (eye != null && target != null) look(eye, target);
        var cast = Cutscenes.cast_of(c);
        foreach (var g in c.keys.Where(k => k.is_actor && k.t <= frame).GroupBy(k => k.worker ?? (k.actor != null && cast.TryGetValue(k.actor, out int cw) ? cw : -999))) {
            int wi = g.Key == -1 ? Atel.player_worker() : g.Key;
            if (wi < 0) continue;
            nint w = Atel.worker(wi);
            if (w == 0) continue;
            if (g.LastOrDefault(k => k.pos != null) is { pos: { } p } && resolve(stage, p) is float[] xyz) Atel.call(0x0013, w, xyz[0], xyz[1], xyz[2]);
            if (g.LastOrDefault(k => k.face?.yaw != null) is { face.yaw: float yaw }) { Atel.call(0x0028, w, yaw); Atel.call(0x0019, w, 0, 0x1003, 0); }
        }
    }

    private static float[]? resolve(Stage? stage, Place p) =>
        p.xyz ?? (p.name != null && stage?.marks.TryGetValue(p.name, out var m) == true ? m.pos : null);

    private static float[] lerp(float[] a, float[] b, float f) => [a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f];

    // ---------------------------------------------------------------- render thread (ImGui)
    public static void draw() {
        bool f10 = ImGui.IsKeyDown(ImGuiKey.F10);
        if (f10 && !_f10_was_down) {
            visible = !visible;
            if (visible) ImGui.SetNextWindowCollapsed(false, ImGuiCond.Always);   // a collapsed window from imgui.ini looks like a stray bar
        }
        _f10_was_down = f10;
        if (_editing) fly_input();
        if (!visible) return;

        ImGui.SetNextWindowSize(new Vector2(560, 720), ImGuiCond.FirstUseEver);
        if (ImGui.Begin("Cutscene editor (F10)", ImGuiWindowFlags.NoFocusOnAppearing)) {
            if (ImGui.BeginTabBar("tabs", ImGuiTabBarFlags.None)) {
                if (ImGui.BeginTabItem("Timeline")) { draw_timeline(); ImGui.EndTabItem(); }
                if (ImGui.BeginTabItem("Stage")) { draw_stage(); ImGui.EndTabItem(); }
                if (ImGui.BeginTabItem("Characters")) { draw_characters(); ImGui.EndTabItem(); }
                ImGui.EndTabBar();
            }
            if (_status != "") { ImGui.Separator(); ImGui.TextWrapped(_status); }
        }
        ImGui.End();
    }

    // ================================================================ Timeline
    private static void draw_timeline() {
        draw_header();
        var c = cs;
        if (c == null) return;
        ImGui.Separator();
        draw_edit_bar(c);
        ImGui.Separator();
        draw_keys(c);
        ImGui.Separator();
        var keys = ordered(c);
        if (_sel >= 0 && _sel < keys.Count) draw_key(c, keys[_sel]);
        else draw_add(c);
    }

    private static void draw_header() {
        if (ImGui.BeginCombo("Cutscene", _id ?? "(choose)", ImGuiComboFlags.None)) {
            foreach (var id in Cutscenes.all.Keys.Order())
                if (ImGui.Selectable(id, id == _id)) { _id = id; _sel = -1; _frame = 0; _problems = new(); }
            ImGui.EndCombo();
        }
        ImGui.InputText("##new_id", ref _new_id, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
        ImGui.SameLine();
        if (ImGui.Button("New") && _new_id.Trim() is { Length: > 0 } nid && !Cutscenes.all.ContainsKey(nid)) {
            var c = new Cutscene { id = nid, map = Triggers.event_name, tracks = new() };
            Cutscenes.all[nid] = c;
            _id = nid; _sel = -1; _frame = 0;
            _status = $"new cutscene {nid} for {c.map} (not saved yet)";
        }
        ImGui.TextDisabled($"Folder: {Cutscenes.dir}");
        var cur = cs;
        if (cur == null) return;
        if (ImGui.Button("Save")) {
            try { _status = $"saved {Cutscenes.save(cur)}"; }
            catch (Exception e) { _status = $"save failed: {e.Message}"; }
        }
        ImGui.SameLine();
        if (ImGui.Button("Play")) { _edit_requested = false; _game.Enqueue(() => Cutscenes.play(cur)); }
        ImGui.SameLine();
        if (ImGui.Button("Play from frame")) {
            _edit_requested = false;
            int from = _frame;
            _game.Enqueue(() => { var copy = trimmed(cur, from); Cutscenes.play(copy); });
        }
        ImGui.SameLine();
        if (ImGui.Button("Stop")) _game.Enqueue(() => Cutscenes.stop());
        ImGui.SameLine();
        if (ImGui.Button("Check")) { _problems = Cutscenes.check(cur); _status = _problems.Count == 0 ? "no problems found" : $"{_problems.Count} problem(s)"; }
        ImGui.Text(Cutscenes.playing ? $"playing {Cutscenes.current} at frame {Cutscenes.clock}" : "");
        foreach (var p in _problems.Take(8)) ImGui.TextColored(new Vector4(1, 0.6f, 0.3f, 1), p);
        string note = cur.note ?? "";
        if (ImGui.InputText("Note", ref note, 512, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null)) cur.note = note == "" ? null : note;
        bool lockc = cur.lock_control;
        if (ImGui.Checkbox("Take player control", ref lockc)) cur.lock_control = lockc;
    }

    /// <summary>A copy that starts at a frame: camera and actor state before it are applied at frame 0.</summary>
    private static Cutscene trimmed(Cutscene c, int from) {
        var copy = new Cutscene { id = c.id, map = c.map, cast = c.cast, lock_control = c.lock_control, note = c.note };
        foreach (var (track, list) in c.tracks) {
            var keep = new List<CutsceneKey>();
            foreach (var k in list) {
                if (k.t >= from) { var nk = k.clone(); nk.t -= from; keep.Add(nk); }
                else if (k.fade == null && k.text == null && k.choice == null && k.play == null && k.sfx == null && k.@goto == null && !k.end) {
                    var nk = k.clone(); nk.t = 0; nk.frames = Math.Min(nk.frames, 1); nk.walk_to = null; nk.wait = false; keep.Add(nk);
                }
            }
            copy.tracks[track] = keep;
        }
        return copy;
    }

    private static void draw_edit_bar(Cutscene c) {
        ImGui.Checkbox("Edit mode (take control and camera)", ref _edit_requested);
        int max = Math.Max(c.keys.Select(k => k.t + Math.Max(k.frames, 0)).DefaultIfEmpty(0).Max() + 60, 120);
        int f = _frame;
        if (ImGui.SliderInt("Frame", ref f, 0, max, "%d", ImGuiSliderFlags.None) && f != _frame) {
            _frame = f;
            if (_editing) _game.Enqueue(() => preview_at(c, _frame));
        }
        ImGui.TextDisabled($"{_frame / 30f:0.00} s at 30 frames per second; waiting keys (fades, dialogue, choices) hold the clock");
        if (!_editing) return;
        ImGui.Text($"Camera eye ({_eye.X:0.0}, {_eye.Y:0.0}, {_eye.Z:0.0})  yaw {_yaw:0.00}  pitch {_pitch:0.00}");
        ImGui.TextDisabled("Fly: W/A/S/D, Q/E down/up, Shift fast, hold right mouse to look");
        float d = _dist;
        if (ImGui.DragFloat("Target distance", ref d, 0.5f, 5, 500, "%.1f", ImGuiSliderFlags.None)) { _dist = d; _camera_dirty = true; }
        if (ImGui.Button("Grab game camera")) _game.Enqueue(() => { if (!grab_game_camera()) _status = "no game camera yet"; });
        ImGui.SameLine();
        ImGui.Checkbox("Flip left/right", ref _flip);
    }

    private static List<(string track, CutsceneKey key)> ordered(Cutscene c) =>
        c.tracks.SelectMany(t => t.Value.Select(k => (t.Key, k))).OrderBy(x => x.k.t).ThenBy(x => x.Key).ToList();

    private static void draw_keys(Cutscene c) {
        var keys = ordered(c);
        if (ImGui.BeginTable("keys", 3, ImGuiTableFlags.Borders | ImGuiTableFlags.RowBg | ImGuiTableFlags.ScrollY | ImGuiTableFlags.SizingFixedFit, new Vector2(0, 200))) {
            ImGui.TableSetupColumn("Frame"); ImGui.TableSetupColumn("Track"); ImGui.TableSetupColumn("Key", ImGuiTableColumnFlags.WidthStretch);
            ImGui.TableHeadersRow();
            for (int i = 0; i < keys.Count; i++) {
                var (track, k) = keys[i];
                ImGui.TableNextRow();
                ImGui.TableNextColumn();
                if (ImGui.Selectable($"{k.t}##k{i}", i == _sel, ImGuiSelectableFlags.SpanAllColumns)) {
                    _sel = i == _sel ? -1 : i;
                    _frame = k.t;
                    if (_editing) _game.Enqueue(() => preview_at(c, k.t));
                }
                ImGui.TableNextColumn(); ImGui.Text(track);
                ImGui.TableNextColumn(); ImGui.Text(summary(k));
            }
            ImGui.EndTable();
        }
        if (_sel >= keys.Count) _sel = -1;
    }

    private static string summary(CutsceneKey k) {
        var parts = new List<string>();
        if (k.label != null) parts.Add($"[{k.label}]");
        if (k.fade != null) parts.Add($"fade {k.fade} {k.frames}f");
        if (k.camera != null) parts.Add($"camera {k.camera}");
        if (k.shot != null) parts.Add($"{k.shot} on {k.on}{(k.with != null ? $" / {k.with}" : "")}{(k.angle is float a ? $" {a:0}°" : "")}{(k.follow ? " follow" : "")}");
        if (k.eye != null) parts.Add($"eye {v(k.eye)}");
        if (k.target != null) parts.Add($"target {v(k.target)}");
        if ((k.eye != null || k.target != null || k.shot != null || k.camera != null) && k.frames > 1) parts.Add($"over {k.frames}f");
        if (k.reset) parts.Add("camera back to map");
        if (k.actor != null) parts.Add(k.actor);
        if (k.worker is int w) parts.Add($"worker {w}");
        if (k.pos != null) parts.Add($"at {k.pos}");
        if (k.face != null) parts.Add($"face {k.face}");
        if (k.walk_to != null) parts.Add($"walk to {k.walk_to}");
        if (k.move_to != null) parts.Add($"glide to {k.move_to}");
        if (k.look_at != null) parts.Add($"look at {k.look_at}");
        if (k.motion is int m) parts.Add($"motion {Motions.hex(m)}");
        if (k.anim != null) parts.Add($"anim {k.anim}");
        if (k.emotion != null) parts.Add($"emotion {k.emotion}");
        if (k.expression != null) parts.Add($"face {k.expression}");
        if (k.pose != null) parts.Add($"pose {string.Join(" ", k.pose.Keys)}");
        if (k.pose_clear) parts.Add("pose clear");
        if (k.idle) parts.Add("idle");
        if (k.speaker != null) parts.Add($"{k.speaker}:");
        if (k.text != null) parts.Add($"\"{(k.text.Length > 40 ? k.text[..40] + "..." : k.text)}\"");
        if (k.choice != null) parts.Add($"choice {string.Join(" / ", k.choice)}");
        if (k.play != null) parts.Add($"play {k.play} on {k.channel ?? "music"}");
        if (k.stop != null) parts.Add($"stop {k.stop}");
        if (k.sfx is int s) parts.Add($"sfx {s}");
        if (k.set_flag != null) parts.Add($"set {k.set_flag}={k.value ?? 1}");
        if (k.@goto != null) parts.Add($"{(k.if_flag != null ? $"if {k.if_flag} " : "")}goto {k.@goto}");
        if (k.wait == true) parts.Add("(wait)");
        if (k.end) parts.Add("end");
        return string.Join(", ", parts);
    }

    private static string v(float[] a) => a.Length == 3 ? $"({a[0]:0}, {a[1]:0}, {a[2]:0})" : "?";

    private static string default_actor(Cutscene c) =>
        c.keys.Select(k => k.actor).OfType<string>().LastOrDefault() ?? Cutscenes.cast_of(c).Keys.FirstOrDefault(n => n != "player") ?? "player";

    private static void draw_add(Cutscene c) {
        ImGui.Text($"Add a key at frame {_frame}:");
        string actor = default_actor(c);
        if (ImGui.Button("Camera (fly camera)")) add(c, "camera", new CutsceneKey { t = _frame, eye = [_eye.X, _eye.Y, _eye.Z], target = fly_target(), frames = 1 });
        ImGui.SameLine();
        if (ImGui.Button("Shot")) add(c, "camera", new CutsceneKey { t = _frame, shot = "medium", on = actor, frames = 1 });
        ImGui.SameLine();
        if (ImGui.Button("Camera back to map")) add(c, "camera", new CutsceneKey { t = _frame, reset = true });
        if (ImGui.Button("Fade out")) add(c, "screen", new CutsceneKey { t = _frame, fade = "out", frames = 15 });
        ImGui.SameLine();
        if (ImGui.Button("Fade in")) add(c, "screen", new CutsceneKey { t = _frame, fade = "in", frames = 15 });
        if (ImGui.Button("Place actor")) {
            var p = player?.pos ?? Vector3.Zero;
            add(c, "actors", new CutsceneKey { t = _frame, actor = actor, pos = new Place(p.X, p.Y, p.Z) });
        }
        ImGui.SameLine();
        if (ImGui.Button("Walk")) { var p = player?.pos ?? Vector3.Zero; add(c, "actors", new CutsceneKey { t = _frame, actor = actor, walk_to = new Place(p.X, p.Y, p.Z) }); }
        ImGui.SameLine();
        if (ImGui.Button("Face")) add(c, "actors", new CutsceneKey { t = _frame, actor = actor, face = Place.of_name("player") });
        ImGui.SameLine();
        if (ImGui.Button("Look at")) add(c, "actors", new CutsceneKey { t = _frame, actor = actor, look_at = Place.of_name("player") });
        if (ImGui.Button("Motion")) add(c, "motion", new CutsceneKey { t = _frame, actor = actor, motion = _last_motion });
        ImGui.SameLine();
        if (ImGui.Button("Emotion")) add(c, "motion", new CutsceneKey { t = _frame, actor = actor, emotion = "happy" });
        ImGui.SameLine();
        if (ImGui.Button("Pose")) add(c, "motion", new CutsceneKey { t = _frame, actor = actor, pose = new() { ["head"] = [0, 0, 0] }, frames = 10 });
        if (ImGui.Button("Dialogue")) add(c, "dialogue", new CutsceneKey { t = _frame, speaker = actor == "player" ? null : actor, text = "New line.{LF}Second line." });
        ImGui.SameLine();
        if (ImGui.Button("Choice")) add(c, "dialogue", new CutsceneKey { t = _frame, prompt = "What do you say?", choice = ["Yes", "No"], branches = ["yes", "no"] });
        if (ImGui.Button("Label")) add(c, "flow", new CutsceneKey { t = _frame, label = "label" });
        ImGui.SameLine();
        if (ImGui.Button("Go to")) add(c, "flow", new CutsceneKey { t = _frame, @goto = "label" });
        ImGui.SameLine();
        if (ImGui.Button("Set flag")) add(c, "flow", new CutsceneKey { t = _frame, set_flag = "flag", value = 1 });
        ImGui.SameLine();
        if (ImGui.Button("End")) add(c, "flow", new CutsceneKey { t = _frame, end = true });
        if (ImGui.Button("Music")) add(c, "audio", new CutsceneKey { t = _frame, play = first_audio() ?? "music.mp3", channel = "music", volume = 0.8f, loop = true, frames = 30 });
        ImGui.SameLine();
        if (ImGui.Button("Stop music")) add(c, "audio", new CutsceneKey { t = _frame, stop = "music", frames = 30 });
        ImGui.SameLine();
        if (ImGui.Button("Game sound")) add(c, "audio", new CutsceneKey { t = _frame, sfx = 0 });
        ImGui.TextDisabled($"Audio files go in {Cutscenes.audio_dir}");
    }

    private static string? first_audio() {
        try { return Directory.Exists(Cutscenes.audio_dir) ? Directory.GetFiles(Cutscenes.audio_dir).Select(Path.GetFileName).FirstOrDefault() : null; }
        catch (IOException) { return null; }
    }

    private static void add(Cutscene c, string track, CutsceneKey k) {
        if (!c.tracks.TryGetValue(track, out var list)) c.tracks[track] = list = new();
        list.Add(k);
        _sel = ordered(c).FindIndex(x => ReferenceEquals(x.key, k));
        _status = $"added a {track} key at frame {k.t} (not saved yet)";
    }

    private static void draw_key(Cutscene c, (string track, CutsceneKey key) sel) {
        var (track, k) = sel;
        var cast = Cutscenes.cast_of(c);
        ImGui.Text($"{track} key");
        ImGui.InputInt("Frame##t", ref k.t, 1, 10, ImGuiInputTextFlags.None);
        k.t = Math.Max(k.t, 0);
        ImGui.InputInt("Frames (duration)", ref k.frames, 1, 10, ImGuiInputTextFlags.None);
        k.frames = Math.Max(k.frames, 0);

        if (k.eye != null || k.target != null) {
            k.eye ??= [0, 0, 0];
            k.target ??= [0, 0, 0];
            fixed (float* e = k.eye) ImGui.DragFloat3("Eye", e, 0.5f, 0, 0);
            fixed (float* t = k.target) ImGui.DragFloat3("Target", t, 0.5f, 0, 0);
            if (ImGui.Button("Set from fly camera")) { k.eye = [_eye.X, _eye.Y, _eye.Z]; k.target = fly_target(); }
            ImGui.SameLine();
            if (ImGui.Button("Fly camera to key")) { var e = k.eye; var t = k.target; _game.Enqueue(() => look(e, t)); }
        }
        if (k.shot != null) {
            string[] shots = ["extreme_close", "close", "medium", "full", "wide", "over_shoulder", "two_shot"];
            combo("Shot", shots, ref k.shot!);
            string on = k.on ?? "";
            combo("On", cast.Keys.ToArray(), ref on); k.on = on == "" ? null : on;
            if (k.shot is "over_shoulder" or "two_shot") { string with = k.with ?? ""; combo("With", cast.Keys.ToArray(), ref with); k.with = with == "" ? null : with; }
            float angle = k.angle ?? 0, height = k.height ?? 0.05f;
            if (ImGui.DragFloat("Angle (deg)", ref angle, 1, -180, 180, "%.0f", ImGuiSliderFlags.None)) k.angle = angle;
            if (ImGui.DragFloat("Height (x subject)", ref height, 0.01f, -2, 3, "%.2f", ImGuiSliderFlags.None)) k.height = height;
            ImGui.Checkbox("Follow the subject", ref k.follow);
            if (ImGui.Button("Preview shot")) { var key = k; _game.Enqueue(() => { if (!_editing) _edit_requested = true; preview_shot(c, key); }); }
            ImGui.SameLine();
            if (ImGui.Button("Bake to eye/target")) {
                var key = k;
                _game.Enqueue(() => { if (preview_shot(c, key)) { key.eye = [_eye.X, _eye.Y, _eye.Z]; key.target = fly_target(); key.shot = null; key.on = key.with = null; key.angle = key.height = key.distance = null; key.follow = false; } });
            }
        }
        if (k.is_actor) {
            string actor = k.actor ?? "";
            if (combo("Actor", cast.Keys.ToArray(), ref actor)) { k.actor = actor; k.worker = null; }
            int wi = k.worker ?? (k.actor != null && cast.TryGetValue(k.actor, out int cw) ? (cw < 0 ? _player : cw) : -1);
            var now = wi >= 0 ? info(wi) : null;
            ImGui.TextDisabled(now is { } a ? $"worker {wi} (chr {a.chr}) now at ({a.pos.X:0.0}, {a.pos.Y:0.0}, {a.pos.Z:0.0}), facing {a.rot:0.00}" : "actor not found in this map");
            edit_place("Position", ref k.pos, now?.pos, c);
            edit_place("Walk to", ref k.walk_to, null, c);
            edit_place("Glide to", ref k.move_to, null, c);
            edit_place("Face", ref k.face, null, c);
            edit_place("Look at", ref k.look_at, null, c);
        }
        if (k.text != null) {
            string speaker = k.speaker ?? "";
            if (ImGui.InputText("Speaker", ref speaker, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null)) k.speaker = speaker == "" ? null : speaker;
            string text = k.text;
            if (ImGui.InputTextMultiline("Text", ref text, 2048, new Vector2(0, 60), ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null)) k.text = text;
            ImGui.TextDisabled("{LF} new line, {BREAK}{LF} new page");
            ImGui.InputInt("Window", ref k.win, 1, 1, ImGuiInputTextFlags.None);
            if (ImGui.Button("Preview line")) {
                var line = Dialogue.with_speaker(k.speaker, k.text); int win = k.win; string? voice = k.voice; int? auto = k.auto;
                _game.Enqueue(() => { if (voice != null) CutsceneAudio.play("voice", voice); _previews.Add(Dialogue.show(win, line, null, auto, () => CutsceneAudio.stop("voice", 4))); });
            }
        }
        if (k.choice != null) {
            string opts = string.Join("\n", k.choice);
            if (ImGui.InputTextMultiline("Options (one per line)", ref opts, 1024, new Vector2(0, 60), ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null))
                k.choice = opts.Split('\n').Select(s => s.TrimEnd('\r')).Where(s => s != "").ToArray();
            if (ImGui.Button("Preview choice")) {
                var key = k;
                _game.Enqueue(() => { var ch = Choice.show(key.win, key.prompt, key.choice!, key.at); _previews.Add(() => { if (!ch.done()) return false; _status = $"chose {ch.index}"; return true; }); });
            }
        }
        if (k.play != null && ImGui.Button("Preview audio")) { var key = k; _game.Enqueue(() => CutsceneAudio.play(key.channel ?? "music", key.play!, key.volume ?? 1, false, key.frames)); }
        if (k.play != null) { ImGui.SameLine(); if (ImGui.Button("Stop audio")) _game.Enqueue(() => CutsceneAudio.stop("all", 0)); }
        if (k.is_actor && (k.motion != null || k.anim != null || k.emotion != null || k.pose != null || k.look_at != null || k.expression != null || k.face_tex != null)
            && ImGui.Button("Try on actor")) {
            var key = k;
            _game.Enqueue(() => {
                var temp = new Cutscene { id = "_try", map = c.map, cast = c.cast, lock_control = false, tracks = new() { ["try"] = [key.clone()] } };
                temp.tracks["try"][0].t = 0;
                temp.tracks["try"].Add(new CutsceneKey { t = 1 });
                Cutscenes.play(temp);
            });
        }

        // every field, as JSON
        if (!ReferenceEquals(_json_of, k)) { _json_of = k; _json = Json.compact_numbers(JsonSerializer.Serialize(k, Cutscene.JSON)); }
        ImGui.Text("All fields (JSON):");
        ImGui.InputTextMultiline("##json", ref _json, 8192, new Vector2(0, 140), ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
        if (ImGui.Button("Apply JSON")) {
            try {
                var nk = JsonSerializer.Deserialize<CutsceneKey>(_json, Cutscene.JSON)!;
                var list = c.tracks[track];
                list[list.IndexOf(k)] = nk;
                _json_of = nk;
                _sel = ordered(c).FindIndex(x => ReferenceEquals(x.key, nk));
                _status = "key replaced (not saved yet)";
            }
            catch (Exception e) { _status = $"JSON: {e.Message}"; }
        }
        ImGui.SameLine();
        if (ImGui.Button("Refresh JSON")) _json_of = null;

        if (ImGui.Button("Duplicate")) add(c, track, k.clone());
        ImGui.SameLine();
        if (ImGui.Button("Delete")) { c.tracks[track].Remove(k); _sel = -1; _status = "key deleted (not saved yet)"; }
        ImGui.SameLine();
        if (ImGui.Button("Deselect (add keys)")) _sel = -1;
    }

    private static bool combo(string label, string[] items, ref string value) {
        bool changed = false;
        if (ImGui.BeginCombo(label, value == "" ? "(none)" : value, ImGuiComboFlags.None)) {
            foreach (var it in items)
                if (ImGui.Selectable(it, it == value)) { value = it; changed = true; }
            ImGui.EndCombo();
        }
        return changed;
    }

    /// <summary>A place field: off, a name (mark or actor), a point, or (Face only) a yaw.</summary>
    private static void edit_place(string label, ref Place? p, Vector3? grab, Cutscene c) {
        bool has = p != null;
        if (ImGui.Checkbox($"{label}##has{label}", ref has)) p = has ? (grab is Vector3 g ? new Place(g.X, g.Y, g.Z) : Place.of_name("player")) : null;
        if (p == null) return;
        ImGui.SameLine();
        var names = Cutscenes.cast_of(c).Keys.Concat(Cutscenes.stage(c.map)?.marks.Keys ?? Enumerable.Empty<string>()).Append("none").ToArray();
        string name = p.name ?? "";
        ImGui.SetNextItemWidth(120);
        if (combo($"##name{label}", names, ref name)) { p.name = name; p.xyz = null; p.yaw = null; }
        ImGui.SameLine();
        if (ImGui.Button($"Point##{label}")) { var at = player?.pos ?? Vector3.Zero; p.name = null; p.yaw = null; p.xyz = [at.X, at.Y, at.Z]; }
        if (label == "Face") { ImGui.SameLine(); if (ImGui.Button($"Yaw##{label}")) { p.name = null; p.xyz = null; p.yaw = 0; } }
        if (p.xyz != null) {
            fixed (float* f = p.xyz) ImGui.DragFloat3($"##{label}xyz", f, 0.5f, 0, 0);
            if (player is { } pl) { ImGui.SameLine(); if (ImGui.Button($"= Tidus##{label}")) p.xyz = [pl.pos.X, pl.pos.Y, pl.pos.Z]; }
            if (grab is Vector3 gv) { ImGui.SameLine(); if (ImGui.Button($"= actor##{label}")) p.xyz = [gv.X, gv.Y, gv.Z]; }
        }
        if (p.yaw is float y && ImGui.DragFloat($"##{label}yaw", ref y, 0.01f, -MathF.PI, MathF.PI, "%.2f rad", ImGuiSliderFlags.None)) p.yaw = y;
    }

    // ================================================================ Stage
    private static void draw_stage() {
        string m = map;
        if (m == "") { ImGui.Text("No map loaded."); return; }
        var st = Cutscenes.stage(m);
        ImGui.Text($"Stage {m}{(st == null ? " (no file yet)" : "")}");
        if (st == null) {
            if (ImGui.Button("Create stage file")) { st = new Stage { map = m }; Cutscenes.stages[m] = st; }
            return;
        }
        string note = st.note ?? "";
        if (ImGui.InputText("Note##stage", ref note, 512, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null)) st.note = note == "" ? null : note;
        if (ImGui.Button("Save stage")) {
            try { _status = $"saved {Cutscenes.save(st)}"; }
            catch (Exception e) { _status = $"save failed: {e.Message}"; }
        }

        if (ImGui.CollapsingHeader("Cast", ImGuiTreeNodeFlags.DefaultOpen)) {
            foreach (var (name, a) in st.cast.ToList()) {
                var now = a.worker < 0 ? player : info(a.worker);
                ImGui.Text($"{name}: worker {(a.worker < 0 ? "player" : a.worker)}{(a.chr is int ch ? $", chr {ch}" : "")}{(now == null ? " (not here)" : "")}{(a.note != null ? $" - {a.note}" : "")}");
                ImGui.SameLine();
                if (ImGui.SmallButton($"x##cast{name}")) st.cast.Remove(name);
            }
            ImGui.InputText("Name##castname", ref _cast_name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            ImGui.TextDisabled("Actors here (nearest Tidus first); click to add under that name:");
            var tidus = player?.pos ?? Vector3.Zero;
            if (ImGui.BeginTable("near", 4, ImGuiTableFlags.Borders | ImGuiTableFlags.ScrollY | ImGuiTableFlags.SizingFixedFit, new Vector2(0, 140))) {
                ImGui.TableSetupColumn("Worker"); ImGui.TableSetupColumn("Chr"); ImGui.TableSetupColumn("Distance"); ImGui.TableSetupColumn("Position", ImGuiTableColumnFlags.WidthStretch);
                ImGui.TableHeadersRow();
                foreach (var w in _workers.OrderBy(w => Vector3.Distance(w.pos, tidus))) {
                    ImGui.TableNextRow();
                    ImGui.TableNextColumn();
                    string label = w.worker == _player ? $"{w.worker} (player)" : w.worker.ToString();
                    if (ImGui.Selectable($"{label}##near{w.worker}", false, ImGuiSelectableFlags.SpanAllColumns) && _cast_name.Trim() != "")
                        st.cast[_cast_name.Trim()] = new StageActor { worker = w.worker == _player ? -1 : w.worker, chr = w.chr };
                    ImGui.TableNextColumn(); ImGui.Text(w.chr.ToString());
                    ImGui.TableNextColumn(); ImGui.Text($"{Vector3.Distance(w.pos, tidus):0}");
                    ImGui.TableNextColumn(); ImGui.Text($"({w.pos.X:0}, {w.pos.Y:0}, {w.pos.Z:0}) h {w.height:0}");
                }
                ImGui.EndTable();
            }
        }

        if (ImGui.CollapsingHeader("Marks", ImGuiTreeNodeFlags.DefaultOpen)) {
            foreach (var (name, mk) in st.marks.ToList()) {
                ImGui.Text($"{name}: {v(mk.pos)}{(mk.face is float f ? $" facing {f:0.00}" : "")}{(mk.note != null ? $" - {mk.note}" : "")}");
                ImGui.SameLine();
                if (ImGui.SmallButton($"Tidus here##m{name}") && _player >= 0) { var p = mk.pos; float? y = mk.face; int pw = _player; _game.Enqueue(() => { nint w = Atel.worker(pw); Atel.call(0x0013, w, p[0], p[1], p[2]); if (y is float yy) { Atel.call(0x0028, w, yy); Atel.call(0x0019, w, 0, 0x1003, 0); } }); }
                ImGui.SameLine();
                if (ImGui.SmallButton($"x##m{name}")) st.marks.Remove(name);
            }
            ImGui.InputText("Name##markname", ref _mark_name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            if (ImGui.Button("Mark where Tidus stands") && player is { } pl && _mark_name.Trim() != "")
                st.marks[_mark_name.Trim()] = new StageMark { pos = [MathF.Round(pl.pos.X, 1), MathF.Round(pl.pos.Y, 1), MathF.Round(pl.pos.Z, 1)], face = MathF.Round(pl.rot, 2) };
            ImGui.SameLine();
            if (ImGui.Button("Mark at the camera target") && _mark_name.Trim() != "") { var t = fly_target(); st.marks[_mark_name.Trim()] = new StageMark { pos = t }; }
        }

        if (ImGui.CollapsingHeader("Cameras", ImGuiTreeNodeFlags.DefaultOpen)) {
            foreach (var (name, cam) in st.cameras.ToList()) {
                ImGui.Text($"{name}: eye {v(cam.eye)} target {v(cam.target)}");
                ImGui.SameLine();
                if (ImGui.SmallButton($"Fly here##c{name}")) { var e = cam.eye; var t = cam.target; _game.Enqueue(() => { if (!_editing) _edit_requested = true; look(e, t); }); }
                ImGui.SameLine();
                if (ImGui.SmallButton($"x##c{name}")) st.cameras.Remove(name);
            }
            ImGui.InputText("Name##camname", ref _cam_name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            if (ImGui.Button("Save the fly camera as a preset") && _cam_name.Trim() != "")
                st.cameras[_cam_name.Trim()] = new StageCamera { eye = [_eye.X, _eye.Y, _eye.Z], target = fly_target() };
            if (!_editing) ImGui.TextDisabled("Turn on edit mode (Timeline tab) to fly the camera.");
        }
    }

    // ================================================================ Characters
    private static void draw_characters() {
        var c = cs;
        var cast = c != null ? Cutscenes.cast_of(c) : new Dictionary<string, int> { ["player"] = -1 };
        string current = _char_worker < 0 ? "(choose)" : $"worker {_char_worker}";
        if (ImGui.BeginCombo("Actor##char", current, ImGuiComboFlags.None)) {
            foreach (var (n, w) in cast) {
                int wi = w < 0 ? _player : w;
                if (ImGui.Selectable($"{n} (worker {wi})", wi == _char_worker)) select_char(wi);
            }
            foreach (var w in _workers)
                if (ImGui.Selectable($"worker {w.worker}, chr {w.chr}##cw{w.worker}", w.worker == _char_worker)) select_char(w.worker);
            ImGui.EndCombo();
        }
        if (_char_worker < 0 || info(_char_worker) is not { } a) { ImGui.Text("Choose an actor in this map."); return; }
        var lib = Cutscenes.character(a.chr);
        ImGui.Text($"chr {a.chr}, {_char_joints} joints, height {a.height:0.0}; library: {(lib == null ? "none yet" : lib.name)}");
        if (lib == null) {
            ImGui.InputText("Name##libname", ref _name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            ImGui.SameLine();
            if (ImGui.Button("Create library") && _name.Trim() != "") { lib = new CharacterLib { chr = a.chr, name = _name.Trim() }; Cutscenes.characters.Add(lib); }
            return;
        }
        if (ImGui.Button("Save library")) {
            try { _status = $"saved {Cutscenes.save(lib)}"; }
            catch (Exception e) { _status = $"save failed: {e.Message}"; }
        }
        int wk = _char_worker;
        ImGui.SameLine();
        if (ImGui.Button("Hold this actor")) _game.Enqueue(() => Atel.held.Add(wk));
        ImGui.SameLine();
        if (ImGui.Button("Release all")) _game.Enqueue(() => { Atel.held.Clear(); Atel.motion_held.Clear(); Poses.clear_all(); });

        if (ImGui.CollapsingHeader("Motions", ImGuiTreeNodeFlags.DefaultOpen)) {
            string cur_name = lib.motions.FirstOrDefault(m => m.Value == _char_current).Key ?? "";
            ImGui.Text($"Playing now: {Motions.hex(_char_current)} {cur_name}");
            ImGui.InputText("Motion name", ref _name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            ImGui.SameLine();
            if (ImGui.Button("Name the playing motion") && _name.Trim() != "") lib.motions[_name.Trim()] = _char_current;
            if (ImGui.DragFloat("Speed", ref _motion_speed, 0.01f, 0, 4, "%.2f", ImGuiSliderFlags.None)) { float sp = _motion_speed; _game.Enqueue(() => Atel.call(0x504C, Atel.worker(0), wk, sp)); }
            if (ImGui.Button("Back to its own motion")) _game.Enqueue(() => { Atel.call(0x504B, Atel.worker(0), wk); Atel.motion_held.Remove(wk); });
            ImGui.SameLine();
            if (ImGui.Button("List loaded motions")) _game.Enqueue(() => { _char_motions = Motions.available(Atel.actor_of(Atel.worker(wk))).ToArray(); _status = $"{_char_motions.Length} motions"; });
            if (ImGui.BeginTable("motions", 3, ImGuiTableFlags.Borders | ImGuiTableFlags.ScrollY | ImGuiTableFlags.SizingFixedFit, new Vector2(0, 160))) {
                ImGui.TableSetupColumn("Motion"); ImGui.TableSetupColumn("Name", ImGuiTableColumnFlags.WidthStretch); ImGui.TableSetupColumn("");
                ImGui.TableHeadersRow();
                foreach (int m in _char_motions) {
                    ImGui.TableNextRow();
                    ImGui.TableNextColumn();
                    if (ImGui.Selectable($"{Motions.hex(m)}##mo{m}", m == _char_current, ImGuiSelectableFlags.SpanAllColumns)) {
                        _last_motion = m;
                        _game.Enqueue(() => { Atel.call(0x5047, Atel.worker(0), wk, m); Atel.motion_held.Add(wk); Atel.held.Add(wk); });
                    }
                    ImGui.TableNextColumn(); ImGui.Text(lib.motions.FirstOrDefault(x => x.Value == m).Key ?? "");
                    ImGui.TableNextColumn();
                    if (ImGui.SmallButton($"name##n{m}") && _name.Trim() != "") lib.motions[_name.Trim()] = m;
                }
                ImGui.EndTable();
            }
            ImGui.TextDisabled("Click a motion to play it; type a name and press \"name\" to keep it.");
            foreach (var (n, m) in lib.motions.ToList()) {
                if (ImGui.SmallButton($"{n}##play{n}")) { int mm = m; _last_motion = m; _game.Enqueue(() => { Atel.call(0x5047, Atel.worker(0), wk, mm); Atel.motion_held.Add(wk); Atel.held.Add(wk); }); }
                ImGui.SameLine();
                ImGui.TextDisabled(Motions.hex(m));
                ImGui.SameLine();
                if (ImGui.SmallButton($"x##delm{n}")) lib.motions.Remove(n);
            }
        }

        _show_joints = ImGui.CollapsingHeader("Bones");
        if (_show_joints) {
            ImGui.SliderInt("Joint", ref _joint, 0, Math.Max(_char_joints - 1, 0), "%d", ImGuiSliderFlags.None);
            draw_joints();
            ImGui.TextDisabled("Dots mark the joints on screen; the ringed one is the joint chosen above.");
            string alias = lib.bones.FirstOrDefault(b => b.Value == _joint).Key ?? "";
            string auto = _char_auto.FirstOrDefault(b => b.Value == _joint).Key ?? "";
            ImGui.TextDisabled(alias != "" ? $"alias \"{alias}\"" : auto != "" ? $"found as \"{auto}\" (automatic)" : "no alias");
            if (_char_auto.Count > 0)
                ImGui.TextDisabled("Found on this skeleton: " + string.Join(", ", _char_auto.Select(e => $"{e.Key} {e.Value}")));
            bool body_changed = ImGui.Checkbox("Body axes (X across, Y down, Z front to back)", ref _joint_body);
            if (ImGui.DragFloat3("Rotation (deg)", ref _joint_rot, 0.5f, -180, 180, "%.1f", ImGuiSliderFlags.None) || body_changed) {
                int j = _joint; var rot = _joint_rot; bool body = _joint_body;
                _game.Enqueue(() => Poses.set(Atel.actor_of(Atel.worker(wk)), new Dictionary<int, Vector3> { [j] = rot }, 0, body));
            }
            if (ImGui.Button("Clear pose")) { _joint_rot = Vector3.Zero; _game.Enqueue(() => Poses.clear(Atel.actor_of(Atel.worker(wk)), 6)); }
            ImGui.InputText("Bone alias", ref _name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            ImGui.SameLine();
            if (ImGui.Button("Name this joint") && _name.Trim() != "") lib.bones[_name.Trim()] = _joint;
            ImGui.TextDisabled("Common aliases: head, neck, spine, chest, l_arm, r_arm, l_forearm, r_forearm, l_hand, r_hand.");
            foreach (var (n, j) in lib.bones.ToList()) { ImGui.Text($"{n} = {j}"); ImGui.SameLine(); if (ImGui.SmallButton($"x##b{n}")) lib.bones.Remove(n); }
        }

        if (ImGui.CollapsingHeader("Face and head")) {
            ImGui.InputInt2("Face (textureSetAnim a, b)", ref _face[0], ImGuiInputTextFlags.None);
            ImGui.SameLine();
            if (ImGui.Button("Apply##face")) { int fa = _face[0], fb = _face[1]; _game.Enqueue(() => Atel.call(0x5078, Atel.worker(wk), fa, fb)); }
            ImGui.InputText("Face name", ref _name, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            ImGui.SameLine();
            if (ImGui.Button("Keep face") && _name.Trim() != "") lib.faces[_name.Trim()] = [_face[0], _face[1]];
            foreach (var (n, f) in lib.faces.ToList()) { ImGui.Text($"{n} = [{f[0]}, {f[1]}]"); ImGui.SameLine(); if (ImGui.SmallButton($"x##f{n}")) lib.faces.Remove(n); }
            if (ImGui.Button("Look at Tidus") && _player >= 0) { int pw = _player; _game.Enqueue(() => { nint w = Atel.worker(wk); Atel.call(0x5079, w, 1); Atel.call(0x507A, w, pw); }); }
            ImGui.SameLine();
            if (ImGui.Button("Look at the camera target")) { var t = fly_target(); _game.Enqueue(() => { nint w = Atel.worker(wk); Atel.call(0x5079, w, 1); Atel.call(0x507B, w, t[0], t[1], t[2]); }); }
            ImGui.SameLine();
            if (ImGui.Button("Stop looking")) _game.Enqueue(() => Atel.call(0x5079, Atel.worker(wk), 0));
        }

        if (ImGui.CollapsingHeader("Emotions")) {
            ImGui.TextDisabled("An emotion is a preset of motion, face, pose and look-at, applied by \"emotion\" keys.");
            ImGui.InputText("Emotion", ref _emotion, 64, ImGuiInputTextFlags.None, (ImGuiInputTextCallback?)null);
            if (ImGui.Button("Save from what this actor shows now")) {
                int j = _joint; var rot = _joint_rot; int motion = _char_current; int[] face = [_face[0], _face[1]];
                var preset = new CutsceneKey { motion = motion, face_tex = face, frames = 8 };
                if (rot != Vector3.Zero) preset.pose = new() { [lib.bones.FirstOrDefault(b => b.Value == j).Key ?? j.ToString()] = [rot.X, rot.Y, rot.Z] };
                lib.emotions[_emotion.Trim()] = preset;
                _status = $"emotion {_emotion} saved for {lib.name} (save the library to keep it)";
            }
            foreach (var (n, e) in lib.emotions.ToList()) {
                if (ImGui.SmallButton($"{n}##try{n}")) {
                    var key = e.clone(); key.worker = wk; key.t = 0; key.wait = false;
                    _game.Enqueue(() => Cutscenes.play(new Cutscene { id = "_try", lock_control = false, tracks = new() { ["try"] = [key, new CutsceneKey { t = 1 }] } }));
                }
                ImGui.SameLine();
                ImGui.TextDisabled(Json.compact_numbers(JsonSerializer.Serialize(e, Cutscene.JSON)).Replace("\n", " ").Replace("  ", ""));
                ImGui.SameLine();
                if (ImGui.SmallButton($"x##e{n}")) lib.emotions.Remove(n);
            }
            if (Cutscenes.defaults is { } d) ImGui.TextDisabled($"Default emotions (every character): {string.Join(", ", d.emotions.Keys)}");
        }
    }

    private static void draw_joints() {
        var pts = _joint_pos;
        if (pts.Length == 0 || !GameCamera.try_get(out var cam, out _)) return;
        var dl = ImGui.GetForegroundDrawList();
        var size = ImGui.GetIO().DisplaySize;
        for (int j = 0; j < pts.Length; j++) {
            if (!BoneOverlay.to_screen(pts[j], cam, size, out var sp)) continue;
            if (j == _joint) { dl.AddCircle(sp, 9, 0xFF00FFFF, 16, 2.5f); dl.AddText(sp + new Vector2(11, -8), 0xFF00FFFF, j.ToString()); }
            else dl.AddCircleFilled(sp, 2.5f, 0xC0FFFFFF, 8);
        }
    }

    private static void select_char(int worker) {
        _char_worker = worker;
        _char_motions = [];
        _joint = 0; _joint_rot = Vector3.Zero;
        int wk = worker;
        _game.Enqueue(() => _char_motions = Motions.available(Atel.actor_of(Atel.worker(wk))).ToArray());
    }

    /// <summary>Fly camera input (render thread): keys and right-mouse look, applied on the next game frame.</summary>
    private static void fly_input() {
        var io = ImGui.GetIO();
        float dt = Math.Clamp(io.DeltaTime, 0, 0.1f);
        if (!io.WantCaptureMouse && ImGui.IsMouseDown(ImGuiMouseButton.Right)) {
            var md = io.MouseDelta;
            if (md != Vector2.Zero) {
                _yaw += (_flip ? -1 : 1) * md.X * 0.004f;
                _pitch = Math.Clamp(_pitch - md.Y * 0.004f, -1.5f, 1.5f);
                _camera_dirty = true;
            }
        }
        if (io.WantCaptureKeyboard) return;
        float speed = (io.KeyShift ? 240 : 60) * dt;
        var move = Vector3.Zero;
        if (ImGui.IsKeyDown(ImGuiKey.W)) move += forward();
        if (ImGui.IsKeyDown(ImGuiKey.S)) move -= forward();
        if (ImGui.IsKeyDown(ImGuiKey.D)) move += right();
        if (ImGui.IsKeyDown(ImGuiKey.A)) move -= right();
        if (ImGui.IsKeyDown(ImGuiKey.E)) move += new Vector3(0, -1, 0);   // up is -Y
        if (ImGui.IsKeyDown(ImGuiKey.Q)) move += new Vector3(0, 1, 0);
        if (move != Vector3.Zero) { _eye += move * speed; _camera_dirty = true; }
    }
}
