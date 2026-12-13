using System.Text.Json;
using System.Text.Json.Serialization;

namespace FFXO.Core;

/// <summary>
///     A side quest as the game reads it: <c>content/quests/&lt;id&gt;.json</c>, built by <c>tools/quest/quest.py</c>
///     from an authored source (<c>content/quests/src/&lt;id&gt;.quest.json</c>). The format is described in
///     docs/quests.md. The quest's state is one number in the mod save block, <c>quest.&lt;id&gt;</c>: the index of
///     its current stage. Stage 0 is "not started" (the quest is not in the quest log yet).
/// </summary>
public sealed class QuestDef {
    public string id = "";
    public string title = "";
    public string summary = "";                // quest log, once complete
    public string? note;                       // the creator's description
    public int order;                          // quests are checked in this order (then by id) when two want one NPC
    [JsonPropertyName("requires")] public Cond? requires;   // the quest can only start (leave stage 0) while this holds
    public Dictionary<string, QuestChar> characters = new(StringComparer.OrdinalIgnoreCase);
    public List<QuestStage> stages = new();
    public List<QuestAction> rewards = new();  // run when the quest reaches a stage marked complete

    [JsonIgnore] public string path = "";

    // ---- the quest log's view (native_settings.cs QuestLog, inspector) ----
    public string key => $"quest.{id}";

    /// <summary>
    ///     The index of the quest's current stage. The save holds the stage's id (as <see cref="stage_key"/>), so
    ///     adding or reordering stages keeps players where they are. Older saves hold an index (below 1024). A
    ///     stage the quest no longer has reads as 0, not started (<see cref="stage_lost"/>).
    /// </summary>
    public int stage {
        get {
            int v = ModSave.stage(key);
            if (v <= 0) return 0;
            if (v >= STAGE_KEY_BIT) { int i = stages.FindIndex(s => stage_key(s.id) == v); return i < 0 ? 0 : i; }
            return v < stages.Count ? v : 0;
        }
    }

    /// <summary>The save holds a stage this quest no longer has (renamed or removed).</summary>
    public bool stage_lost => ModSave.stage(key) is var v && v > 0 && stage == 0;

    public void save_stage(int index) =>
        ModSave.set_stage(key, index <= 0 || index >= stages.Count ? 0 : stage_key(stages[index].id));

    private const int STAGE_KEY_BIT = 0x40000000;

    /// <summary>A stage id as a number for the save block (which holds only ints): a hash with bit 30 set.</summary>
    public static int stage_key(string stage_id) {
        uint h = 2166136261;
        foreach (char c in stage_id) { h ^= c; h *= 16777619; }
        return (int)(h & 0x3FFFFFFF) | STAGE_KEY_BIT;
    }
    public QuestStage? current => stages.Count == 0 ? null : stages[stage];
    public bool complete => current is { complete: true } or { failed: true };
    public bool failed => current is { failed: true };
    public bool active => stage > 0 && !complete;
    public string objective => current?.objective ?? "";
    public int index_of(string stage_id) => stages.FindIndex(s => s.id == stage_id);
}

/// <summary>Someone the quest involves. Events and cutscenes use the character's name.</summary>
public sealed class QuestChar {
    public string? map;                        // event name where they are found, e.g. "nagi0000"
    public string? cast;                       // the stage's cast name standing for them (content/stages/<map>.json)
    public int? worker;                        // or a worker index in that map
    public string? display;                    // name shown over their lines
    public string? model;                      // a new model (content/models/<model>/): not drawn yet, see docs/quests.md
    public string? stand_in;                   // whose body plays them until the new model can be drawn (a cast name)
    [JsonPropertyName("new")] public QuestPerson? person;   // a new person of the quest's own, added to the map's script
    public string? note;
}

/// <summary>
///     A character's "new": a person not in the map at all. The map build (tools/maps/location.py) adds them to the
///     script of the map's location or addition; their set-up asks the mod (call 0xF003, QuestPeople) whether they
///     are there, and the mod shows or hides them as the quest moves on. The rest is for the build.
/// </summary>
public sealed class QuestPerson {
    public int model;                          // one of the map's people's models (shown as)
    public float[]? pos;                       // game units
    public float yaw;
    public string[]? lines;                    // their own talk when no quest handler takes it (English)
    public List<string>? stages;               // there only at these stages of the quest (null: at every stage)
    public Cond? when;                         // and only while this holds
}

public sealed class QuestStage {
    public string id = "";
    public string objective = "";              // quest log while the quest is at this stage
    public bool complete;                      // reaching this stage completes the quest (rewards run)
    public bool failed;                        // reaching this stage ends the quest as failed
    public List<QuestHandler> on = new();
}

/// <summary>
///     "When this happens (while the quest is at this stage, and <see cref="cond"/> holds), do these actions."
///     Exactly one event field is set.
/// </summary>
public sealed class QuestHandler {
    // ---- events ----
    public string? talk;                       // the player talks to this character
    public string? touch;                      // the player walks into this character
    public string? enter;                      // the player arrives in this map (event name)
    public string? leave;                      // the player leaves this map
    public int? item;                          // the player gains this item (id; quest.py turns names into ids)
    public int? treasure;                      // the player opens this treasure
    public string? cutscene_end;               // this cutscene has finished (id)
    public bool begin;                         // the quest has just arrived at this stage
    public Cond? when;                         // this condition becomes true (checked twice a second)
    public string? near;                       // the player comes within `radius` of this stage mark (current map's stage)
    public float radius = 12;                  // game units, measured across the ground (X, Z)

    // ---- talk only ----
    public string[]? lines;                    // keep the NPC's own talk, but say these lines instead (swap mode)

    [JsonPropertyName("if")] public Cond? cond;
    [JsonPropertyName("do")] public List<QuestAction> actions = new();
    public bool once;                          // only the first time (remembered in the save)
    public string? note;

    public string describe() =>
        talk != null ? $"talk {talk}" : touch != null ? $"touch {touch}" : enter != null ? $"enter {enter}" :
        leave != null ? $"leave {leave}" : item != null ? $"item 0x{item:X4}" : treasure != null ? $"treasure {treasure}" :
        cutscene_end != null ? $"cutscene_end {cutscene_end}" : begin ? "begin" : when != null ? "when" : near != null ? $"near {near}" : "?";
}

/// <summary>One thing a quest does. Exactly one main field is set; <see cref="cond"/> skips it when false.</summary>
public sealed class QuestAction {
    public string? cutscene;                   // play this cutscene and wait for it to end
    public string? message;                    // show one dialogue page (with speaker/voice) and wait for it to close
    public string? speaker;
    public string? voice;
    public string? @goto;                      // move the quest to this stage
    public int? give, take;                    // add / remove an item (id), count times
    public int count = 1;
    public int? gil;                           // add (or with a negative number, take) gil
    public string? set;                        // set a save value (value, default 1)
    public string? clear;                      // set a save value to 0
    public string? add;                        // add value (default 1) to a save value
    public int? value;
    public string? fight;                      // start this boss fight (content/bosses/<id>.json); later actions wait for a win
    public int? wait;                          // frames
    public string? warp;                       // go to this place (a mod location id or an event name); later actions wait for it
    public int entrance;                       // with warp: the entrance (the place's own entrance list)
    public string? log;                        // a line in the mod log (debugging)
    [JsonPropertyName("if")] public Cond? cond;

    public string describe() =>
        cutscene != null ? $"cutscene {cutscene}" : message != null ? $"message \"{message}\"" : @goto != null ? $"goto {@goto}" :
        give != null ? $"give 0x{give:X4} x{count}" : take != null ? $"take 0x{take:X4} x{count}" : gil != null ? $"gil {gil:+#;-#;0}" :
        set != null ? $"set {set}={value ?? 1}" : clear != null ? $"clear {clear}" : add != null ? $"add {add} {value ?? 1:+#;-#;0}" :
        fight != null ? $"fight {fight}" : warp != null ? $"warp {warp} entrance {entrance}" : wait != null ? $"wait {wait}" : log != null ? $"log {log}" : "?";
}

/// <summary>
///     A condition. Every field that is set must hold. Save values ("flags") are the mod save block's named numbers:
///     cutscene choices (<c>store</c>), <c>set_flag</c> keys and quest actions all write them.
/// </summary>
public sealed class Cond {
    public string? flag;                       // value != 0
    public string? not_flag;                   // value == 0
    [JsonPropertyName("value")] public string? value_of;   // with eq / gte / lte
    public int? eq, gte, lte;
    public int? story_gte, story_lt;           // story progress (SaveData +0xBEC)
    public int? has;                           // item id, at least `count`
    public int count = 1;
    public int? lacks;                         // item id, fewer than `count`
    public int? gil_gte;
    public string? quest_done;                 // another quest is complete
    public string? quest;                      // another quest is at stage `at`
    public string? at;
    public string? map;                        // the current map (event name)
    public List<Cond>? all, any;
    public Cond? not;

    public bool test(Func<string, string, int> quest_stage_index) {
        if (flag != null && ModSave.get(flag) == 0) return false;
        if (not_flag != null && ModSave.get(not_flag) != 0) return false;
        if (value_of != null) {
            int v = ModSave.get(value_of);
            if (eq is int e && v != e) return false;
            if (gte is int g && v < g) return false;
            if (lte is int l && v > l) return false;
            if (eq == null && gte == null && lte == null && v == 0) return false;
        }
        if (story_gte is int sg && QuestRuntime.story < sg) return false;
        if (story_lt is int sl && QuestRuntime.story >= sl) return false;
        if (has is int h && QuestRuntime.item_count(h) < count) return false;
        if (lacks is int lk && QuestRuntime.item_count(lk) >= count) return false;
        if (gil_gte is int gg && QuestRuntime.gil < gg) return false;
        if (quest_done != null && !(Quests.find(quest_done)?.complete ?? false)) return false;
        if (quest != null && at != null && quest_stage_index(quest, at) is var want && (want < 0 || Quests.find(quest)?.stage != want)) return false;
        if (map != null && !string.Equals(Triggers.event_name, map, StringComparison.OrdinalIgnoreCase)) return false;
        if (all != null && !all.All(c => c.test(quest_stage_index))) return false;
        if (any != null && !any.Any(c => c.test(quest_stage_index))) return false;
        if (not != null && not.test(quest_stage_index)) return false;
        return true;
    }
}

/// <summary>Game state the quest runner reads.</summary>
public static unsafe class QuestRuntime {
    public static int story => Globals.save_data == null ? 0 : Globals.save_data->story_progress;
    public static uint gil => Globals.save_data == null ? 0 : Globals.save_data->gil;

    /// <summary>How many of an item the party holds (inventory ids at SaveData +0x3ECC, counts at +0x40CC).</summary>
    public static int item_count(int item) {
        SaveData* save = Globals.save_data;
        if (save == null) return 0;
        ushort* ids = (ushort*)((byte*)save + 0x3ECC);
        byte* counts = (byte*)save + 0x40CC;
        int n = 0;
        for (int i = 0; i < 0x100; i++) if (ids[i] == item) n += counts[i];
        return n;
    }

    public static readonly JsonSerializerOptions JSON = new() {
        IncludeFields = true, ReadCommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true,
        PropertyNameCaseInsensitive = true,
    };
}
