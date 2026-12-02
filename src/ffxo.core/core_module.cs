namespace FFXO.Core;

/// <summary>
///     Entry module of ffxo.core. For now: proves the mod loads, logs game-state changes,
///     and draws a debug inspector window (toggle with F9).
/// </summary>
[FhLoad(FhGameId.FFX)]
public sealed unsafe class CoreModule : FhModule {
    private bool   _show_inspector = true;
    private bool   _f9_was_down;
    private ulong  _frame_count;
    private float  _last_delta;
    private ushort _last_room_id = ushort.MaxValue;
    private ushort _last_story_progress = ushort.MaxValue;
    private bool   _logged_first_update;
    private bool   _logged_first_imgui;
    private ulong  _actor_log_at_frame = ulong.MaxValue;

    public override bool init(FhModContext mod_context, FileStream global_state_file) {
        _logger.Info($"ffxo.core {mod_context.Manifest.Version} initialising");

        FhApi.Events.Common.GameLoop.PostUpdate  .subscribe(on_post_update);
        FhApi.Events.Common.GameLoop.PostLoadGame.subscribe(on_post_load_game);
        FhApi.Events.Common.GameLoop.PostNewGame .subscribe(_ => _logger.Info("New game started"));
        return true;
    }

    private void on_post_update(Fahrenheit.Events.UpdateLoopEventArgs args) {
        _frame_count++;
        _last_delta = args.delta;
        if (!_logged_first_update) { _logged_first_update = true; _logger.Info("First PostUpdate received"); }

        SaveData* save = Globals.save_data;
        if (save == null) return;

        if (save->current_room_id != _last_room_id) {
            _logger.Info($"Room changed: {_last_room_id} -> {save->current_room_id} (actor slots: {GameAddrs.actor_count})");
            _last_room_id = save->current_room_id;
            _actor_log_at_frame = _frame_count + 60;
        }
        if (_frame_count == _actor_log_at_frame) log_actors();
        if (save->story_progress != _last_story_progress) {
            _logger.Info($"Story progress: {_last_story_progress} -> {save->story_progress}");
            _last_story_progress = save->story_progress;
        }
    }

    private void on_post_load_game(Fahrenheit.Events.SaveLoadEventArgs args) {
        _logger.Info($"Loaded save slot {args.save_slot_idx}");
    }

    public override void render_imgui() {
        if (!_logged_first_imgui) { _logged_first_imgui = true; _logger.Info("First render_imgui call; inspector is drawing"); }
        bool f9_down = ImGui.IsKeyDown(ImGuiKey.F9);
        if (f9_down && !_f9_was_down) _show_inspector = !_show_inspector;
        _f9_was_down = f9_down;
        if (!_show_inspector) return;

        ImGui.SetNextWindowSize(new Vector2(360, 0), ImGuiCond.FirstUseEver);
        if (ImGui.Begin("FFXO Inspector (F9)")) {
            ImGui.Text($"Frame {_frame_count}   dt {_last_delta:0.0000}");
            ImGui.Separator();

            SaveData* save = Globals.save_data;
            if (save != null) {
                ImGui.Text($"Room:           {save->current_room_id} (last {save->last_room_id})");
                ImGui.Text($"Story progress: {save->story_progress}");
                ImGui.Text($"Gil:            {save->gil}");
            }
            ImGui.Text($"Event ID:       {*Globals.event_id}");

            draw_actor_table();
        }
        ImGui.End();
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
