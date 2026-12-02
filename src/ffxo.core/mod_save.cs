using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     The mod's own save block, stored next to each game save through Fahrenheit local state
///     (CoreModule.save_local_state / load_local_state: fahrenheit/state/&lt;slot&gt;/ffxo.core/...).
///     Holds quest flags, counters and quest stages (plan milestone B1). Everything is a named int:
///     <list type="bullet">
///       <item>flags: 0/1 values, e.g. "rikku_letter_read"</item>
///       <item>counters: e.g. "stats.talks"</item>
///       <item>stages: one per quest, e.g. "quest.hello" = 2</item>
///     </list>
///     A save made before the mod existed has no block: loading it resets everything to empty.
/// </summary>
public static class ModSave {
    public const int VERSION = 1;

    public static readonly SortedDictionary<string, int> values = new(StringComparer.Ordinal);
    public static readonly SortedDictionary<string, int> stages = new(StringComparer.Ordinal);

    public static string status = "empty (no save loaded)";
    private static bool _loaded_since_load_request;

    public static Action<string>? log;

    public static int get(string key) => values.TryGetValue(key, out int v) ? v : 0;
    public static void set(string key, int value) { if (value == 0) values.Remove(key); else values[key] = value; }
    public static int add(string key, int delta = 1) { int v = get(key) + delta; set(key, v); return v; }
    public static bool flag(string key) => get(key) != 0;
    public static void set_flag(string key, bool on = true) => set(key, on ? 1 : 0);

    public static int stage(string quest) => stages.TryGetValue(quest, out int v) ? v : 0;
    public static void set_stage(string quest, int stage) { if (stage == 0) stages.Remove(quest); else stages[quest] = stage; }

    public static void reset(string why) {
        values.Clear();
        stages.Clear();
        status = $"empty ({why})";
    }

    public static void write(FileStream file) {
        file.SetLength(0);   // Fahrenheit opens the state file without truncating it
        using (var w = new Utf8JsonWriter(file, new JsonWriterOptions { Indented = true })) {
            w.WriteStartObject();
            w.WriteNumber("version", VERSION);
            w.WriteStartObject("values");
            foreach (var (k, v) in values) w.WriteNumber(k, v);
            w.WriteEndObject();
            w.WriteStartObject("stages");
            foreach (var (k, v) in stages) w.WriteNumber(k, v);
            w.WriteEndObject();
            w.WriteEndObject();
        }
        file.Flush();
        status = $"saved {values.Count} values, {stages.Count} quest stages";
        log?.Invoke($"ModSave: {status}");
    }

    public static void read(FileStream file) {
        values.Clear();
        stages.Clear();
        _loaded_since_load_request = true;
        try {
            if (file.Length == 0) { status = "empty (save has an empty mod block)"; return; }
            using var doc = JsonDocument.Parse(file);
            var root = doc.RootElement;
            int version = root.TryGetProperty("version", out var ver) ? ver.GetInt32() : 0;
            if (root.TryGetProperty("values", out var vals))
                foreach (var p in vals.EnumerateObject()) values[p.Name] = p.Value.GetInt32();
            if (root.TryGetProperty("stages", out var sts))
                foreach (var p in sts.EnumerateObject()) stages[p.Name] = p.Value.GetInt32();
            status = $"loaded {values.Count} values, {stages.Count} quest stages (block version {version})";
        }
        catch (Exception e) {
            values.Clear();
            stages.Clear();
            status = $"empty (mod block unreadable: {e.GetType().Name})";
        }
        log?.Invoke($"ModSave: {status}");
    }

    /// <summary>Call from PostLoadGame: Fahrenheit skips load_local_state when the save has no mod block.</summary>
    public static void after_load(int slot) {
        if (!_loaded_since_load_request) reset($"slot {slot} has no mod block");
        _loaded_since_load_request = false;
        log?.Invoke($"ModSave after loading slot {slot}: {status}");
    }

    /// <summary>Feeds a few counters from triggers, so the block has something to show before quests exist.</summary>
    public static void count(Trigger t) {
        switch (t.kind) {
            case TriggerKind.Interact when t.b is 0 or 1: add("stats.talks"); break;
            case TriggerKind.TreasureOpened:              add("stats.treasures"); break;
            case TriggerKind.BattleEnded:                 add($"stats.battles_end_{t.a}"); break;
            case TriggerKind.MapEntered:                  add("stats.map_changes"); break;
        }
    }
}
