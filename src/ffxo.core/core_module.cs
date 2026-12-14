namespace FFXO.Core;

/// <summary>
///     Entry module of ffxo.core. For now: proves the mod loads, logs game-state changes,
///     and draws a debug inspector window (toggle with F9).
/// </summary>
[FhLoad(FhGameId.FFX)]
public sealed unsafe class CoreModule : FhModule {
    private bool   _show_inspector;   // F9; hidden by default (hovering an ImGui window blocks game input)
    private bool   _f9_was_down;
    private ulong  _frame_count;
    private float  _last_delta;
    private ushort _last_room_id = ushort.MaxValue;
    private int    _last_scenes = -1;
    private bool   _logged_first_update;
    private int    _last_encounter_level = -1;
    private bool   _logged_first_imgui;
    private ulong  _actor_log_at_frame = ulong.MaxValue;
    private bool   _f8_was_down;
    private ulong  _imgui_frames;
    private ulong  _imgui_frames_at_last_rate;
    private static readonly string _probe_trigger =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_probe.trigger");
    private volatile bool _search_requested;

    public override bool init(FhModContext mod_context, FileStream global_state_file) {
        _logger.Info($"ffxo.core {mod_context.Manifest.Version} initialising");

        bool voice_hook = VoiceLanguage.install(this);
        _logger.Info($"Voice language hook {(voice_hook ? "installed" : "FAILED")}, setting '{VoiceLanguage.setting}'");
        bool menu_hooks = MainMenuExt.install(this);
        MainMenuExt.log = msg => _logger.Info(msg);
        _logger.Info($"Main menu extension hooks {(menu_hooks ? "installed" : "FAILED")}");
        bool settings_hooks = NativeSettings.install(this);
        _logger.Info($"Native settings screen hooks {(settings_hooks ? "installed" : "FAILED")}");
        Triggers.log = msg => _logger.Info(msg);
        ModSave.log  = msg => _logger.Info(msg);
        Triggers.fired += ModSave.count;
        Triggers.fired += t => { if (t.kind == TriggerKind.MapEntered) _logger.Info($"Encounters: {GameSettings.encounter_diag()}"); };
        bool trigger_hooks = Triggers.install(this);
        Quests.log = msg => _logger.Info(msg);
        bool quest_hooks = Quests.install(this);   // quests load from content/quests on the first update
        Bosses.install();
        _logger.Info($"Quest hooks {(quest_hooks ? "installed" : "FAILED")}");
        _logger.Info($"Trigger hooks {(trigger_hooks ? "installed" : "FAILED")}");
        AtelTrace.log = msg => _logger.Info(msg);
        Cutscenes.log = msg => _logger.Info(msg);
        CutsceneAudio.log = msg => _logger.Info(msg);
        Poses.log = msg => _logger.Info(msg);
        Walkmesh.log = msg => _logger.Info(msg);
        Npcs.log = msg => _logger.Info(msg);
        QuestPeople.log = msg => _logger.Info(msg);
        Subtitles.log = msg => _logger.Info(msg);
        Subtitles.install();
        _logger.Info($"Subtitles {(Subtitles.shown ? "on" : "off")}");
        Maps.log = msg => _logger.Info(msg);
        Maps.dir = Path.Combine(mod_context.Paths.ResourcesDir.FullName, "maps");
        _logger.Info($"Map hooks {(Maps.install(this) ? "installed" : "FAILED")}");
        Cutscenes.init(mod_context.Paths.ResourcesDir.FullName);
        bool render = RenderHook.load(mod_context.Paths.ResourcesDir.Parent?.FullName ?? ".");
        _logger.Info($"ffxo_render: {RenderHook.load_note}{(render ? $", test mesh {(RenderHook.enabled ? "on" : "off")}, replacement {(RenderHook.replace ? "on" : "off")}" : "")}");
        _logger.Info($"ATEL trace: {AtelTrace.install(this)} of {AtelTrace.IDS.Length} calls hooked (on; 'trace off' / 'trace all')");
        FhApi.Events.Common.GameLoop.PostUpdate  .subscribe(on_post_update);
        // debug: while the game is paused (no updates), the trigger file is handled on this timer thread instead
        _paused_probe_timer = new System.Threading.Timer(_ => paused_probe_tick(), null, 1000, 500);
        FhApi.Events.Common.GameLoop.PostLoadGame.subscribe(on_post_load_game);
        FhApi.Events.Common.GameLoop.PostNewGame .subscribe(_ => {
            _logger.Info("New game started");
            start_over("new game", announce: true);
        });
        FhApi.Events.Common.GameLoop.PostReturnToTitle.subscribe(_ => start_over("returned to title", announce: false));
        return true;
    }

    /// <summary>A new game or a return to title: an empty mod save block, and nothing left running from before.</summary>
    private static void start_over(string why, bool announce) {
        ModSave.reset(why);
        Maps.after_load();
        Triggers.resync(announce_map: announce, why: why);
        Cutscenes.abandon(why);
        Bosses.abandon(why);
        Npcs.map_changed();
        Quests.clear(why);
    }

    private System.Threading.Timer? _paused_probe_timer;
    private long _last_update_ticks;
    private int  _probe_running;
    private bool _probe_on_timer;

    private void paused_probe_tick() {
        if (!File.Exists(_probe_trigger)) return;
        if (Environment.TickCount64 - System.Threading.Interlocked.Read(ref _last_update_ticks) < 1000) return;   // updates running: game thread handles it
        if (System.Threading.Interlocked.Exchange(ref _probe_running, 1) == 1) return;
        try {
            try { File.Delete(_probe_trigger); } catch (IOException) { }
            _logger.Info("Probe: game paused, running on timer thread");
            _probe_on_timer = true;
            log_actors(); probe_poses(); global_pose_search();
        }
        catch (Exception e) { _logger.Error($"Paused probe failed: {e}"); }
        finally { _probe_on_timer = false; System.Threading.Interlocked.Exchange(ref _probe_running, 0); }
    }

    private void on_post_update(Fahrenheit.Events.UpdateLoopEventArgs args) {
        System.Threading.Interlocked.Exchange(ref _last_update_ticks, Environment.TickCount64);
        GameCamera.sample();
        RenderHook.update();
        MainMenuExt.update();
        Triggers.update();
        while (_game_actions.TryDequeue(out var act)) act();   // inspector buttons that change game state
        Quests.update();
        Cutscenes.update();
        CutsceneEditor.update();
        _frame_count++;
        if (_frame_count == 300) {
            foreach (var line in PresentDiag.report()) _logger.Info($"PresentDiag: {line}");
            _logger.Info("Settings: " + string.Join(", ", Enumerable.Range(0, GameSettings.KEYS.Length).Select(k => $"{GameSettings.KEYS[k]}={GameSettings.describe(k)}")));
            _logger.Info($"Language manager region {GameSettings.region}; voice setRegion called with {VoiceLanguage.game_region}, applied {VoiceLanguage.applied_region}, " +
                         $"voice object {(uint)VoiceLanguage.voice_object:X8} uses {(VoiceLanguage.uses_us_voice is bool us ? (us ? "US" : "JP") : "?")} banks");
            bool ok = GpuCameraHook.install(this, out string note);
            _logger.Info($"GpuCameraHook: {(ok ? "ok" : "failed")} - {note}");
        }
        if (_frame_count % 300 == 0 && BoneOverlay.last_stats.Length > 0) { _logger.Info($"Overlay: {BoneOverlay.last_stats}; gpu cb seen {GpuCameraHook.seen} accepted {GpuCameraHook.accepted} from_gpu {GameCamera.from_gpu}"); BoneOverlay.last_stats = ""; }
        if (_frame_count % 600 == 0) { _logger.Info($"Rate: {_imgui_frames - _imgui_frames_at_last_rate} render_imgui calls in the last 600 updates"); _imgui_frames_at_last_rate = _imgui_frames; }
        if (_frame_count % 600 == 300 && RenderHook.enabled)
            _logger.Info($"Test mesh: {RenderHook.frames_drawn} frames drawn, {RenderHook.frames_without_box} without a box, {RenderHook.draw_errors} errors; " +
                         $"Tidus {RenderHook.tidus}; in battle {Triggers.in_battle}; ffxo_render: {RenderHook.status}");
        if (_frame_count % 600 == 300 && RenderHook.enabled && RenderHook.no_pose_slot >= 0) {
            try { foreach (var line in RenderHook.lookup_report()) _logger.Info($"Tidus lookup: {line}"); }
            catch (Exception e) { _logger.Info($"Tidus lookup failed: {e.Message}"); }
        }
        if (_frame_count % 600 == 300 && RenderHook.replace)
            _logger.Info($"Replacement: {RenderHook.replacement_status()}; in battle {Triggers.in_battle}; ffxo_render: {RenderHook.status}");
        if (RenderHook.poll_game_light() is { } light)
            foreach (string line in light) _logger.Info($"Game light: {line}");
        if (_frame_count % 600 == 300 && (RenderHook.enabled || RenderHook.replace)) {
            string sizes;
            lock (GpuCameraHook.sizes_seen) sizes = string.Join(", ", GpuCameraHook.sizes_seen.OrderByDescending(kv => kv.Value).Take(6).Select(kv => $"{kv.Key} B x{kv.Value}"));
            _logger.Info($"Camera buffers: seen {GpuCameraHook.seen}, accepted {GpuCameraHook.accepted} ({GpuCameraHook.accepted_bare_flip} with the bare flip), rejected projection {GpuCameraHook.rejected_projection}, " +
                         $"rejected world {GpuCameraHook.rejected_world}; sizes {sizes}; room {(Globals.save_data == null ? -1 : Globals.save_data->current_room_id)}");
            if (GpuCameraHook.sample_projection.Length > 0) { _logger.Info($"Camera buffer, projection rejected: {GpuCameraHook.sample_projection}"); GpuCameraHook.sample_projection = ""; }
            if (GpuCameraHook.sample_world.Length > 0) { _logger.Info($"Camera buffer, world rejected: {GpuCameraHook.sample_world}"); GpuCameraHook.sample_world = ""; }
        }
        _last_delta = args.delta;
        if (!_logged_first_update) {
            _logged_first_update = true;
            _logger.Info("First PostUpdate received");
        }
        GameSettings.sync_encounter_level();
        if (GameSettings.encounter_level != _last_encounter_level) {
            _logger.Info($"Encounter level: {_last_encounter_level} -> {GameSettings.encounter_level} (event {*Globals.event_id}, EncounterRate setting {GameSettings.raw(GameSettings.K_ENCOUNTER_RATE)})");
            _last_encounter_level = GameSettings.encounter_level;
        }

        SaveData* save = Globals.save_data;
        if (save == null) return;

        // model objects are allocated again for every scene, including a mod location set up in its host's room
        if (save->current_room_id != _last_room_id || Maps.scenes != _last_scenes) {
            _logger.Info($"Room changed: {_last_room_id} -> {save->current_room_id}, scene {Maps.scenes} (actor slots: {GameAddrs.actor_count})");
            _last_room_id = save->current_room_id;
            _last_scenes = Maps.scenes;
            GameAddrs.clear_model_cache();
            RenderHook.on_room_change();
            _actor_log_at_frame = _frame_count + 60;
        }
        if (_frame_count == _actor_log_at_frame) { log_actors(); probe_poses(); }
        if (_frame_count == _actor_log_at_frame + 30) resample_poses();
        if (_frame_count % 30 == 0 && File.Exists(_probe_trigger)) {   // automation: drop this file to run the probes
            try { File.Delete(_probe_trigger); } catch (IOException) { }
            _search_requested = true;
        }
        if (_search_requested) {   // F8 or trigger file (debug): run the probes on the game thread
            _search_requested = false;
            log_actors(); probe_poses(); global_pose_search();
            _actor_log_at_frame = _frame_count;   // resample_poses fires 30 frames later
        }
    }

    private void on_post_load_game(Fahrenheit.Events.SaveLoadEventArgs args) {
        _logger.Info($"Loaded save slot {args.save_slot_idx}");
        Triggers.resync(announce_map: true);
        ModSave.after_load(args.save_slot_idx);
        Maps.after_load();
        Cutscenes.abandon("loaded a save");
        Bosses.abandon("loaded a save");
        Npcs.map_changed();
        Quests.clear("loaded a save");
        Quests.after_load();
    }

    public override void save_local_state(FileStream local_state_file) => ModSave.write(local_state_file);

    public override void load_local_state(FileStream local_state_file, FhLocalStateInfo local_state_info) {
        _logger.Info($"Mod save block written by ffxo.core {local_state_info.Version}");
        ModSave.read(local_state_file);
    }

    public override void render_imgui() {
        RenderHook.on_present();
        try { render_imgui_inner(); }
        catch (Exception e) { if (_imgui_errors++ < 5) _logger.Error($"render_imgui threw: {e}"); }
    }

    private int _imgui_errors;

    private void render_imgui_inner() {
        if (!_logged_first_imgui) { _logged_first_imgui = true; _logger.Info("First render_imgui call; inspector is drawing"); }
        bool f8_down = ImGui.IsKeyDown(ImGuiKey.F8);
        if (f8_down && !_f8_was_down) _search_requested = true;
        _f8_was_down = f8_down;
        if (++_imgui_frames % 600 == 1) {   // diagnostic: is ImGui producing anything? (draw data is last frame's)
            var io = ImGui.GetIO();
            var dd = ImGui.GetDrawData();
            bool has_dd = !dd.IsNull;
            _logger.Info($"ImGui diag: ctx {(nint)ImGui.GetCurrentContext().Handle:X}, display {io.DisplaySize.X}x{io.DisplaySize.Y}, " +
                         $"fps {io.Framerate:0}, last draw data: {(has_dd ? $"{dd.CmdLists.Size} lists, {dd.TotalVtxCount} vtx, valid {dd.Valid}" : "none")}; " +
                         $"overlay {BoneOverlay.enabled} ({BoneOverlay.candidates.Count} candidates)");
        }
        BoneOverlay.draw();
        CutsceneEditor.draw();   // F10
        bool f9_down = ImGui.IsKeyDown(ImGuiKey.F9);
        if (f9_down && !_f9_was_down) _show_inspector = !_show_inspector;
        _f9_was_down = f9_down;
        if (!_show_inspector) return;

        ImGui.SetNextWindowSize(new Vector2(360, 0), ImGuiCond.FirstUseEver);
        if (ImGui.Begin("FFXO Inspector (F9)", ImGuiWindowFlags.NoFocusOnAppearing | ImGuiWindowFlags.NoNav | ImGuiWindowFlags.NoBringToFrontOnFocus)) {
            ImGui.Text($"Frame {_frame_count}   dt {_last_delta:0.0000}");
            ImGui.Separator();

            SaveData* save = Globals.save_data;
            if (save != null) {
                ImGui.Text($"Room:           {save->current_room_id} (last {save->last_room_id})");
                ImGui.Text($"Story progress: {save->story_progress}");
                ImGui.Text($"Gil:            {save->gil}");
                ImGui.TextWrapped($"Encounters:     {GameSettings.encounter_diag()}");
            }
            ImGui.Text($"Event ID:       {*Globals.event_id}");
            ImGui.Checkbox("Bone overlay (debug)", ref BoneOverlay.enabled);
            if (ImGui.CollapsingHeader("Settings###settings")) {
                for (int k = 0; k < GameSettings.KEYS.Length; k++) ImGui.Text($"{GameSettings.KEYS[k],-16} {GameSettings.describe(k)}");
                ImGui.Text($"Region {GameSettings.region}; voice {VoiceLanguage.describe} (setting {VoiceLanguage.setting})");
            }

            draw_triggers();
            draw_quests();
            draw_mod_save();
            draw_actor_table();
        }
        ImGui.End();
    }

    private readonly List<(int slot, PoseProbe.Hit hit, Vector3 j0, Vector3 j1)> _pose_hits = new();

    private void probe_poses() {
        _pose_hits.Clear();
        Actor* actors = Globals.actors;
        int    count  = actors == null ? 0 : GameAddrs.actor_count;
        for (int i = 0; i < count; i++) {
            Actor* a = &actors[i];
            if (!GameAddrs.actor_in_use(a)) continue;
            nint model = Mem.ptr_at((nint)a + GameAddrs.ACTOR_MODEL);
            nint inst  = GameAddrs.actor_mesh_instance(a);
            Vector4 ap = a->chr_pos_vec;
            if (inst == 0) { _logger.Info($"PoseChain slot {i} chr {a->chr_id:X}: model {(uint)model:X8}, no mesh instance"); continue; }
            nint mesh = Mem.ptr_at(inst);
            int joints = Mem.readable(mesh, 0x38) ? GameAddrs.array_count(mesh + 0x18) : -1;
            int segs   = Mem.readable(mesh, 0x38) ? GameAddrs.array_count(mesh) : -1;
            int pose_n = GameAddrs.array_count(inst + 8);
            nint pose  = Mem.ptr_at(inst + 0xC);
            var words  = Enumerable.Range(0, 12).Select(k => (*(uint*)(inst + k * 4)).ToString("X8"));
            _logger.Info($"PoseChain slot {i} chr {a->chr_id:X} inst at model+{(long)inst - (long)model:X} pos ({ap.X:0.0},{ap.Y:0.0},{ap.Z:0.0}): model {(uint)model:X8} inst {(uint)inst:X8} " +
                         $"mesh {(uint)mesh:X8} ({joints}j/{segs}s) currentPose {pose_n} @ {(uint)pose:X8}; inst words {string.Join(" ", words)}");
            if (pose_n > 1 && Mem.readable(pose, pose_n * 64)) {
                var h = new PoseProbe.Hit(GameAddrs.ACTOR_MODEL, (int)(inst - model), inst, mesh, pose_n, segs, pose);
                Vector3 j0 = PoseProbe.joint_translation(pose, 0), j1 = PoseProbe.joint_translation(pose, 1);
                _pose_hits.Add((i, h, j0, j1));
                var tr = Enumerable.Range(0, Math.Min(6, pose_n)).Select(j => PoseProbe.joint_translation(pose, j)).Select(v => $"({v.X:0.00},{v.Y:0.00},{v.Z:0.00})");
                _logger.Info($"PoseChain slot {i}: joint translations {string.Join(" ", tr)}");
            }
        }
    }

    /// <summary>Whole-memory search for Tidus-like mesh instances (79 joints) and what points at them.</summary>
    private void global_pose_search() {
        int joints_dummy = 0;
        var sw = System.Diagnostics.Stopwatch.StartNew();
        Actor* actors = Globals.actors;
        ulong table_lo = (uint)(nint)actors, table_hi = table_lo + (ulong)(GameAddrs.actor_count * GameAddrs.ACTOR_SIZE);
        string where(nint a) {
            ulong u = (uint)a;
            if (u >= table_lo && u < table_hi) { ulong rel = u - table_lo; return $"ACTOR slot {rel / 0x880} +{rel % 0x880:X}"; }
            return $"{u:X8}";
        }
        var meshes = _probe_on_timer ? new List<(nint mesh, int joints, int segments)>() : PoseProbe.find_meshes();
        _logger.Info($"PoseSearch: {meshes.Count} meshes ({sw.ElapsedMilliseconds} ms): " +
                     string.Join(", ", meshes.GroupBy(x => (x.joints, x.segments)).OrderBy(g => g.Key.joints)
                                             .Select(g => $"{g.Count()}x({g.Key.joints}j/{g.Key.segments}s)")));
        // camera candidates, scored by how many live joints they project on screen
        var points = new List<Vector3>();
        for (int i = 0; i < GameAddrs.actor_count; i++) {
            Actor* ac = &actors[i];
            if (!GameAddrs.actor_in_use(ac)) continue;
            nint inst = GameAddrs.actor_mesh_instance(ac);
            if (inst == 0 || !Skeleton.world_pose(inst, out var world, out _) || world.Length < 2) continue;
            {
                float* lw = (float*)Mem.ptr_at(inst + 4);
                if (Mem.readable((nint)lw, 48))
                    _logger.Info($"L2W slot {i}: {string.Join(" ", Enumerable.Range(0, 12).Select(k => lw[k].ToString("0.###")))}; j1 world {world[1].Translation}");
            }
            // only actors placed in the scene: joint 1 moved away from the mesh's default pose
            nint mesh = Mem.ptr_at(inst);
            float* dp = (float*)Mem.ptr_at(mesh + 0x1C) + 16;
            if (!Skeleton.world_pose(inst, out var mw, out _) || Vector3.Distance(mw[1].Translation, new Vector3(dp[12], dp[13], dp[14])) < 0.5f) continue;
            points.AddRange(world.Select(w => w.Translation));
        }
        var projs = PoseProbe.find_projections();
        // raw dump for offline fitting: projections with nearby view-like matrices, actors' model-space joints and l2w
        {
            var raw = new System.Text.StringBuilder("{\"cams\":[");
            string mat(nint a, int n) => "[" + string.Join(",", Enumerable.Range(0, n).Select(k => ((float*)a)[k].ToString("R", System.Globalization.CultureInfo.InvariantCulture))) + "]";
            bool firstc = true;
            foreach (nint pj in projs.Take(64)) {
                raw.Append(firstc ? "" : ",").Append($"{{\"proj\":{(uint)pj},\"P\":{mat(pj, 16)},\"views\":[");
                firstc = false;
                bool fv = true;
                foreach (nint vw in PoseProbe.find_view_matrices_near(pj, 0x400)) { raw.Append(fv ? "" : ",").Append($"{{\"addr\":{(uint)vw},\"V\":{mat(vw, 16)}}}"); fv = false; }
                raw.Append("]}");
            }
            raw.Append("],\"actors\":[");
            bool firsta = true;
            for (int i = 0; i < GameAddrs.actor_count; i++) {
                Actor* ac = &actors[i];
                if (!GameAddrs.actor_in_use(ac)) continue;
                nint inst = GameAddrs.actor_mesh_instance(ac);
                if (inst == 0 || !Skeleton.world_pose(inst, out var mw, out var par)) continue;
                nint lw = Mem.ptr_at(inst + 4);
                string l2w = Mem.readable(lw, 64) ? mat(lw, 16) : "null";
                string joints = "[" + string.Join(",", mw.Select(w => $"[{w.M41.ToString("R", System.Globalization.CultureInfo.InvariantCulture)},{w.M42.ToString("R", System.Globalization.CultureInfo.InvariantCulture)},{w.M43.ToString("R", System.Globalization.CultureInfo.InvariantCulture)}]")) + "]";
                Vector4 ap = ac->chr_pos_vec;
                raw.Append(firsta ? "" : ",").Append($"{{\"slot\":{i},\"chr\":{ac->chr_id},\"pos\":[{ap.X},{ap.Y},{ap.Z}],\"l2w\":{l2w},\"parents\":[{string.Join(",", par)}],\"joints\":{joints}}}");
                firsta = false;
            }
            raw.Append("]}");
            File.WriteAllText(Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_raw.json"), raw.ToString());
        }
        _logger.Info($"Camera: {projs.Count} projection matrices, {points.Count} joint points");
        // score = fraction of joints on screen, but only if they also spread out (rejects degenerate matrices)
        float score(Matrix4x4 m) {
            if (points.Count == 0) return 0;
            int on = 0; float minx = 9, maxx = -9, miny = 9, maxy = -9;
            foreach (var pt in points) {
                var c = Vector4.Transform(new Vector4(pt, 1), m);
                if (c.W <= 1e-4f) continue;
                float x = c.X / c.W, y = c.Y / c.W;
                if (MathF.Abs(x) > 1f || MathF.Abs(y) > 1f) continue;
                on++; minx = MathF.Min(minx, x); maxx = MathF.Max(maxx, x); miny = MathF.Min(miny, y); maxy = MathF.Max(maxy, y);
            }
            bool spread = maxx - minx > 0.3f && maxy - miny > 0.2f;
            return spread ? (float)on / points.Count : 0;
        }
        var results = new List<(float s, BoneOverlay.Candidate c)>();
        foreach (nint pj in projs.Take(64)) {
            foreach (nint vw in PoseProbe.find_view_matrices_near(pj, 0x400)) {
                foreach (BoneOverlay.Combo combo in Enum.GetValues<BoneOverlay.Combo>()) {
                    foreach (bool flip in new[] { false, true }) {
                        var cand = new BoneOverlay.Candidate(pj, vw, combo, 0, "", flip);
                        float sc = score(BoneOverlay.matrix(cand));
                        if (sc > 0.2f) results.Add((sc, cand));
                    }
                }
            }
        }
        BoneOverlay.candidates.Clear();
        var dump = new System.Text.StringBuilder("[");
        foreach (var (sc, c0) in results.OrderByDescending(r => r.s).Take(6)) {
            float* pf = (float*)c0.proj, vf = (float*)c0.view;
            int idx = BoneOverlay.candidates.Count;
            long mb = (long)(System.Diagnostics.Process.GetCurrentProcess().MainModule?.BaseAddress ?? 0);
            string rel(nint a) { long o = (long)(uint)a - mb; return o >= 0 && o < 0x3000000 ? $"FFX+{o:X}" : $"{(uint)a:X8}"; }
            string label = $"#{idx} proj {rel(c0.proj)} view {rel(c0.view)} {c0.combo}{(c0.flip ? " flipYZ" : "")} {sc:P0}";
            var cand = c0 with { colour = BoneOverlay.colour(idx), label = label };
            BoneOverlay.candidates.Add(cand);
            _logger.Info($"Camera {label}; P {string.Join(" ", Enumerable.Range(0, 16).Select(k => pf[k].ToString("0.###")))}; " +
                         $"V {string.Join(" ", Enumerable.Range(0, 16).Select(k => vf[k].ToString("0.###")))}");
            // projected bones for offline plotting over a screenshot
            Matrix4x4 m = BoneOverlay.matrix(cand);
            var size = new Vector2(1920, 1080);
            dump.Append(idx == 0 ? "" : ",").Append($"{{\"label\":\"{label}\",\"lines\":[");
            bool first = true;
            for (int i = 0; i < GameAddrs.actor_count; i++) {
                Actor* ac = &actors[i];
                if (!GameAddrs.actor_in_use(ac)) continue;
                nint inst = GameAddrs.actor_mesh_instance(ac);
                if (inst == 0 || !Skeleton.world_pose(inst, out var world, out var parents)) continue;
                for (int j = 1; j < world.Length; j++) {
                    if (parents[j] < 0) continue;
                    if (!BoneOverlay.to_screen(world[j].Translation, m, size, out var s0) || !BoneOverlay.to_screen(world[parents[j]].Translation, m, size, out var s1)) continue;
                    dump.Append(first ? "" : ",").Append($"[{i},{s0.X:0},{s0.Y:0},{s1.X:0},{s1.Y:0}]");
                    first = false;
                }
            }
            dump.Append("]}");
        }
        dump.Append(']');
        File.WriteAllText(Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_proj.json"), dump.ToString());
        // (camera search no longer forces the overlay on; toggle it in the inspector)

        // live instances: referrers of each mesh that are valid PMeshInstances; which actor's model object holds them?
        var models = new List<(int slot, uint model)>();
        for (int i = 0; i < GameAddrs.actor_count; i++)
            if (GameAddrs.actor_in_use(&actors[i])) models.Add((i, (uint)Mem.ptr_at((nint)(&actors[i]) + GameAddrs.ACTOR_MODEL)));
        foreach (var (mesh, joints, segs) in meshes.Where(x => x.joints >= 40)) {
            var live = new List<string>();
            foreach (nint r in PoseProbe.find_referrers(mesh, 32)) {
                if (!GameAddrs.is_mesh_instance(r, out _, out _, out nint pose)) continue;
                var owner = models.Where(m => m.model <= (uint)r).OrderByDescending(m => m.model).FirstOrDefault();
                string own = owner.model == 0 ? "no model below" : $"slot {owner.slot} model {owner.model:X8}+{(uint)r - owner.model:X}";
                Vector3 j1 = PoseProbe.joint_translation(pose, 1);
                live.Add($"{(uint)r:X8} ({own}; j1 {j1.X:0.00},{j1.Y:0.00},{j1.Z:0.00})");
            }
            _logger.Info($"LiveInst: mesh {(uint)mesh:X8} ({joints}j/{segs}s): {(live.Count == 0 ? "none" : string.Join(" | ", live))}");
        }

        // referrers of each mesh, ignoring this thread's stack (the probe's own locals live there)
        nint stack_probe = (nint)(&joints_dummy);
        var refs_by_mesh = new Dictionary<nint, List<nint>>();
        foreach (var (mesh, joints, segs) in meshes.Where(x => x.joints >= 40)) {
            var refs = PoseProbe.find_referrers(mesh, 24).Where(r => Math.Abs((long)(uint)r - (uint)stack_probe) > 0x100000).ToList();
            refs_by_mesh[mesh] = refs;
            _logger.Info($"PoseSearch: mesh {(uint)mesh:X8} ({joints}j/{segs}s) referrers: {string.Join(", ", refs.Select(r => ((uint)r).ToString("X8")))}");
        }
        string? near(uint v) {
            foreach (var (mesh, refs) in refs_by_mesh)
                foreach (nint r in refs) {
                    long d = (long)v - (uint)r;
                    if (d >= -0x100 && d <= 0x100) return $"mesh {(uint)mesh:X8} ref {(uint)r:X8}{d:+#;-#;+0}";
                }
            return null;
        }
        int count = 0; // link scan done (actor+0x830 -> +0x50); kept for reference
        for (int i = 0; i < count; i++) {
            Actor* a = &actors[i];
            if (!GameAddrs.actor_in_use(a)) continue;
            var hits = new List<string>();
            for (int off = 0; off < GameAddrs.ACTOR_SIZE; off += 4) {
                uint v = *(uint*)((byte*)a + off);
                if (near(v) is string n1) hits.Add($"+{off:X} {v:X8} ~ {n1}");
                if (!Mem.readable((nint)v, 0x200)) continue;
                for (int k = 0; k < 0x200; k += 4) {
                    uint w = *(uint*)(nuint)(v + (uint)k);
                    if (near(w) is string n2) hits.Add($"+{off:X} -> {v:X8}+{k:X} {w:X8} ~ {n2}");
                }
            }
            _logger.Info($"PoseLink: slot {i} chr {a->chr_id:X}: {(hits.Count == 0 ? "no link" : string.Join(" | ", hits.Distinct().Take(12)))}");
        }
        _logger.Info($"PoseSearch: done in {sw.ElapsedMilliseconds} ms");
    }

    private void resample_poses() {
        foreach (var (slot, h, j0_old, j1_old) in _pose_hits) {
            if (!Mem.readable(h.pose, h.joints * 64)) { _logger.Info($"PoseProbe slot {slot}: pose {h.pose:X8} no longer readable"); continue; }
            Vector3 j0 = PoseProbe.joint_translation(h.pose, 0), j1 = PoseProbe.joint_translation(h.pose, 1);
            _logger.Info($"PoseProbe slot {slot} +30 frames: j0 ({j0.X:0.00},{j0.Y:0.00},{j0.Z:0.00}) j1 ({j1.X:0.00},{j1.Y:0.00},{j1.Z:0.00}); " +
                         $"j0 moved {Vector3.Distance(j0, j0_old):0.000}, j1 moved {Vector3.Distance(j1, j1_old):0.000}");
        }
    }

    private void log_actors() {
        Actor* actors = Globals.actors;
        int    count  = actors == null ? 0 : GameAddrs.actor_count;
        var    sb     = new System.Text.StringBuilder();
        for (int i = 0; i < count; i++) {
            Actor* a = &actors[i];
            if (!GameAddrs.actor_in_use(a)) continue;
            Vector4 p = a->chr_pos_vec;
            sb.Append($" [{i}] chr {a->chr_id} @ ({p.X:0.0}, {p.Y:0.0}, {p.Z:0.0});");
        }
        _logger.Info($"Room {_last_room_id}: {count} actor slots, in use:{sb}");
    }

    private static void draw_triggers() {
        if (!ImGui.CollapsingHeader($"Triggers ({Triggers.recent.Count})###triggers", ImGuiTreeNodeFlags.DefaultOpen)) return;
        ImGui.Text($"Map {Triggers.current_map} ({Triggers.event_name})");
        int shown = 0;
        foreach (var t in Triggers.recent) {
            if (shown++ >= 16) break;
            ImGui.TextWrapped($"{t.frame,7}  {t}");
        }
    }

    private static void draw_quests() {
        if (!ImGui.CollapsingHeader($"Quests ({Quests.all.Count})###quests", ImGuiTreeNodeFlags.DefaultOpen)) return;
        ImGui.TextDisabled($"Folder: {Quests.dir}");
        ImGui.Text(Quests.running is string r ? $"Running: {r}" : "Idle");
        foreach (var q in Quests.all) {
            ImGui.Text($"{q.title}: {Quests.describe(q)}");
            if (q.current is { } s) ImGui.TextDisabled($"  listens: {string.Join(", ", s.on.Select(h => h.describe()))}");
            if (ImGui.Button($"Reset###reset_{q.id}")) { var rq = q; _game_actions.Enqueue(() => rq.save_stage(0)); }
            if (q.stage + 1 < q.stages.Count) {
                ImGui.SameLine();
                if (ImGui.Button($"Next stage ({q.stages[q.stage + 1].id})###next_{q.id}")) { var nq = q; _game_actions.Enqueue(() => Quests.goto_stage(nq, nq.stages[nq.stage + 1].id)); }
            }
        }
    }

    private static readonly System.Collections.Concurrent.ConcurrentQueue<Action> _game_actions = new();

    private static void draw_mod_save() {
        if (!ImGui.CollapsingHeader("Mod save block###modsave", ImGuiTreeNodeFlags.DefaultOpen)) return;
        ImGui.TextWrapped(ModSave.status);
        foreach (var (k, v) in ModSave.values) ImGui.Text($"{k,-24} {v}");
        foreach (var (k, v) in ModSave.stages) ImGui.Text($"{k,-24} stage {v}");
        if (ModSave.values.Count == 0 && ModSave.stages.Count == 0) ImGui.TextDisabled("(no values)");
        // changes go through the game thread (the save block is not thread-safe)
        if (ImGui.Button("+1 test.counter")) _game_actions.Enqueue(() => ModSave.add("test.counter"));
        ImGui.SameLine();
        if (ImGui.Button("Clear")) _game_actions.Enqueue(() => ModSave.reset("cleared in inspector"));
    }

    private static void draw_actor_table() {
        Actor* actors = Globals.actors;
        int    count  = actors == null ? 0 : GameAddrs.actor_count;
        if (count < 0 || count > 1024) { ImGui.Text($"Actor count looks wrong: {count}"); return; }

        int in_use = 0;
        for (int i = 0; i < count; i++) if (GameAddrs.actor_in_use(&actors[i])) in_use++;

        if (!ImGui.CollapsingHeader($"Actors: {in_use} in use / {count} slots###actors", ImGuiTreeNodeFlags.DefaultOpen)) return;
        if (!ImGui.BeginTable("actors", 3, ImGuiTableFlags.Borders | ImGuiTableFlags.RowBg | ImGuiTableFlags.SizingFixedFit)) return;
        ImGui.TableSetupColumn("slot");
        ImGui.TableSetupColumn("chr");
        ImGui.TableSetupColumn("position");
        ImGui.TableHeadersRow();
        for (int i = 0; i < count; i++) {
            Actor* a = &actors[i];
            if (!GameAddrs.actor_in_use(a)) continue;
            Vector4 p = a->chr_pos_vec;
            ImGui.TableNextRow();
            ImGui.TableNextColumn(); ImGui.Text($"{i}");
            ImGui.TableNextColumn(); ImGui.Text($"{a->chr_id}");
            ImGui.TableNextColumn(); ImGui.Text($"{p.X:0.0}, {p.Y:0.0}, {p.Z:0.0}");
        }
        ImGui.EndTable();
    }
}
