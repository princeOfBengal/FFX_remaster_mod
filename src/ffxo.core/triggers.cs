using System.Runtime.InteropServices;

namespace FFXO.Core;

public enum TriggerKind {
    MapEntered,      // a = room, b = previous room (-1: a load or a new game, text says which)
    MapLeft,         // a = room left, b = next room, text = name of the place left (event or mod location)
    Interact,        // a = worker index, b = interaction kind (see Triggers.kind_name), c = chr id of the worker
    TreasureOpened,  // a = treasure id
    ItemGained,      // a = item id, b = count gained
    ItemLost,        // a = item id, b = count lost
    GilChanged,      // a = new gil, b = change
    BattleStarted,   // a = field index
    BattleEnded,     // a = battle_end_type (raw), text = its guessed meaning
    StoryProgress,   // a = new value, b = old value
}

/// <summary>One game moment. <see cref="map"/> and <see cref="evt"/> are the room and event name it happened in.</summary>
public readonly record struct Trigger(ulong frame, TriggerKind kind, int a, int b, int c, int map, string evt, string text) {
    public override string ToString() => kind switch {
        TriggerKind.MapEntered     => b < 0 ? $"entered map {a} ({evt}): {text}" : $"entered map {a} ({evt}) from {b}",
        TriggerKind.MapLeft        => $"left map {a} ({text}) for {b}",
        TriggerKind.Interact       => $"{Triggers.kind_name(b)} worker {a} (chr {c}) in {evt}",
        TriggerKind.TreasureOpened => $"opened treasure {a} in {evt}",
        TriggerKind.ItemGained     => $"gained item 0x{a:X4} x{b}",
        TriggerKind.ItemLost       => $"lost item 0x{a:X4} x{b}",
        TriggerKind.GilChanged     => $"gil {a} ({b:+#;-#;0})",
        TriggerKind.BattleStarted  => $"battle started (field {a}) in {evt}",
        TriggerKind.BattleEnded    => $"battle ended: {text} (end type {a})",
        TriggerKind.StoryProgress  => $"story progress {b} -> {a}",
        _                          => $"{kind} {a} {b} {c}",
    };
}

/// <summary>
///     Turns game moments into <see cref="Trigger"/> events for quests and cutscenes (plan milestone B1).
///     <list type="bullet">
///       <item>Interactions: FUN_008764f0(source, worker, kind) (module +0x4764F0) starts a field worker's interaction
///       script. The field code calls it with source 0xFFFF: kind 0/1 when the player presses confirm at the NPC
///       picked by the nearest-talkable scan (FUN_00867xxx, candidate in controller +0x1E8), kinds 3-6 from
///       collision/zone checks. The script entry run is kind + 2 (talk, scout, cross, touch, e06, e07, e08).</item>
///       <item>Treasure: MsFieldItemGet(treasure_id) (+0x398FD0).</item>
///       <item>Map, story progress, inventory, gil and battles are polled once per update from SaveData and Btl.</item>
///     </list>
///     Subscribe with <c>Triggers.fired += t => ...</c>. Handlers run on the game thread.
/// </summary>
public static unsafe class Triggers {
    public static event Action<Trigger>? fired;
    public static Action<string>? log;

    /// <summary>
    ///     Asked before the field starts an NPC's interaction script (worker, kind). Returning true skips the NPC's
    ///     own script (Quests: a quest conversation replaces it); the Interact trigger still fires. The talk caller
    ///     (FUN_008680a0) ignores the result, and a skipped call returns 0 as for an NPC without that script entry.
    /// </summary>
    public static Func<int, int, bool>? intercept;

    public static bool in_battle => _in_battle;

    public const int HISTORY = 64;
    public static readonly LinkedList<Trigger> recent = new();

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_interact(int source, int worker, int kind);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate uint d_treasure(int treasure_id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate nint d_worker(int worker);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate nint d_event_name(uint event_id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate uint d_battle_check();

    private const nint INTERACT = 0x4764F0, TREASURE = 0x398FD0, GET_WORKER = 0x46A830, EVENT_NAME = 0x479760,
                       BATTLE_CHECK = 0x380C90, BATTLE_END_TYPE = 0xD2C9F1, BTL_FIELD_IDX = 0xD2A8D0 + 0x1986;

    private static d_interact? _h_interact, _n_interact;
    private static d_treasure? _h_treasure, _n_treasure;
    private static d_worker? _get_worker;
    private static d_event_name? _event_name;
    private static d_battle_check? _battle_check;

    private static ulong _frame;
    private static bool _synced;
    private static ushort _room = ushort.MaxValue, _story;
    private static uint _gil, _gil_before;
    private static ulong _gil_changed_at;
    private static readonly int[] _inventory = new int[0x10000];   // count per item id
    private static readonly int[] _scratch = new int[0x10000];
    private static readonly List<int> _touched = new();
    private static bool _in_battle;
    private static readonly Dictionary<int, long> _last_seen = new();
    private static bool _announce_map;
    private static string _announce_text = "";
    private static ulong _announce_at;
    // the place: room plus mod location (a location and its host room share the room id, so a change of place is
    // seen at the scene init, Maps.scenes, and only from the room id when the map hooks are missing)
    private static string? _variant;
    private static int _scenes_seen;
    private static ulong _room_changed_at;
    private static string _place_name = "";
    private static ulong _rename_at;
    private static int _battle_end_type;

    public static bool install(FhModule owner) {
        _h_interact = h_interact; _h_treasure = h_treasure;
        return new FhCallHandle<d_interact>(new FhCallLocation(INTERACT, 0)).hook(owner, _h_interact)
            && new FhCallHandle<d_treasure>(new FhCallLocation(TREASURE, 0)).hook(owner, _h_treasure);
    }

    // function pointers cannot be resolved during module init: fetch them on first use
    private static void resolve() {
        _get_worker   ??= new FhCallHandle<d_worker>(new FhCallLocation(GET_WORKER, 0)).fnptr;
        _event_name   ??= new FhCallHandle<d_event_name>(new FhCallLocation(EVENT_NAME, 0)).fnptr;
        _battle_check ??= new FhCallHandle<d_battle_check>(new FhCallLocation(BATTLE_CHECK, 0)).fnptr;
    }

    /// <summary>Starts an interaction as the field does when the player presses confirm at an NPC (tests).</summary>
    public static int interact(int worker, int kind = 0) =>
        new FhCallHandle<d_interact>(new FhCallLocation(INTERACT, 0)).fnptr(0xFFFF, worker, kind);

    public static string kind_name(int kind) => kind switch {
        0 => "talk", 1 => "scout", 2 => "cross", 3 => "touch", 4 => "e06", 5 => "e07", 6 => "e08", _ => $"kind {kind}",
    };

    /// <summary>The current event (map script) name, e.g. "bjyt0400"; in a mod location, the location's id (not for an addition to a game map).</summary>
    public static string event_name {
        get {
            if (Maps.place is { } v) return v.id;   // a game map with additions is still the game map
            try {
                nint p = _event_name == null ? 0 : _event_name((uint)*Globals.event_id);
                return p == 0 ? "?" : Marshal.PtrToStringAnsi(p) ?? "?";
            }
            catch (Exception) { return "?"; }
        }
    }

    public static int current_map => Globals.save_data == null ? -1 : Globals.save_data->current_room_id;

    private static void fire(TriggerKind kind, int a, int b = 0, int c = 0, string text = "") {
        var t = new Trigger(_frame, kind, a, b, c, current_map, event_name, text);
        recent.AddFirst(t);
        while (recent.Count > HISTORY) recent.RemoveLast();
        log?.Invoke($"Trigger: {t}");
        try { fired?.Invoke(t); }
        catch (Exception e) { log?.Invoke($"Trigger handler threw: {e}"); }
    }

    private static int h_interact(int source, int worker, int kind) {
        _n_interact ??= new FhCallHandle<d_interact>(new FhCallLocation(INTERACT, 0)).chain_from(_h_interact!).fnptr;
        bool skip = false;
        if (source == 0xFFFF && (kind is 0 or 1) && intercept != null) {
            try { skip = intercept(worker, kind); }
            catch (Exception e) { log?.Invoke($"Trigger intercept threw: {e}"); }
        }
        int result = skip ? 0 : _n_interact!(source, worker, kind);
        if (skip) log?.Invoke($"Trigger: worker {worker}'s own {kind_name(kind)} script skipped (taken over)");
        // From the field code only (scripts asking other workers pass their own index). Contact checks call this
        // every frame while two things touch (party members following the player, zones), so only the start of
        // contact counts: a (worker, kind) pair fires again only after 250 ms without a call.
        long now = Environment.TickCount64;
        int key = worker << 8 | kind;
        bool continuing = _last_seen.TryGetValue(key, out long seen) && now - seen < 250;
        _last_seen[key] = now;
        if (source == 0xFFFF && !continuing) {
            int chr = -1;
            try {
                resolve();
                nint w = _get_worker!(worker);
                if (w != 0) chr = *(ushort*)(w + 0xA8);
            }
            catch (Exception) { }
            fire(TriggerKind.Interact, worker, kind, chr);
        }
        return result;
    }

    private static uint h_treasure(int treasure_id) {
        _n_treasure ??= new FhCallHandle<d_treasure>(new FhCallLocation(TREASURE, 0)).chain_from(_h_treasure!).fnptr;
        // a mod location's chest (treasure 0x7000 + its number): its contents through the game's code, see map_chests.cs
        if (!Maps.chest_treasure(treasure_id, id => _n_treasure!(id), out uint result))
            result = _n_treasure!(treasure_id);
        fire(TriggerKind.TreasureOpened, treasure_id);
        return result;
    }

    /// <summary>
    ///     Forget the snapshot (after a load, new game or return to title) so the jump is not reported as item and gil
    ///     changes. With <paramref name="announce_map"/> (a load), the map the save starts in fires MapEntered with
    ///     previous room -1.
    /// </summary>
    public static void resync(bool announce_map = false, string why = "loaded a save") {
        _synced = false; _announce_map = announce_map; _announce_text = why;
    }

    /// <summary>Call once per game update (PostUpdate).</summary>
    public static void update() {
        _frame++;
        resolve();
        SaveData* save = Globals.save_data;
        if (save == null) return;

        if (!_synced) {
            _room = save->current_room_id;
            _story = save->story_progress;
            _gil = save->gil;
            _gil_changed_at = 0;
            snapshot_inventory(save, _inventory);
            _synced = true;
            _last_seen.Clear();
            _announce_at = _announce_map ? _frame + 30 : 0;   // the event id updates a few frames after the load
            _announce_map = false;
            _scenes_seen = Maps.scenes;
            _variant = Maps.place?.id;
            _room_changed_at = 0;
            _place_name = event_name;
            return;
        }

        if (_announce_at != 0) {   // a load or a new game: the place it starts in is announced once it has settled
            _room = save->current_room_id;
            _scenes_seen = Maps.scenes;
            _variant = Maps.place?.id;
            if (_frame >= _announce_at) {
                _announce_at = 0;
                fire(TriggerKind.MapEntered, _room, -1, text: _announce_text);
                _place_name = event_name;
            }
        }
        else {
            bool room_changed = save->current_room_id != _room;
            if (!room_changed) _room_changed_at = 0;
            else if (_room_changed_at == 0) _room_changed_at = _frame;
            bool scene = Maps.scenes != _scenes_seen;
            // the room id is written when the transition starts, the scene init comes later; without map hooks (or
            // if no scene init follows) the room id alone decides
            bool room_only = room_changed && (!Maps.installed || _frame - _room_changed_at > 90);
            if (scene || room_only) {
                _scenes_seen = Maps.scenes;
                string? variant = Maps.place?.id;
                if (room_changed || variant != _variant) {
                    ushort old = _room;
                    _room = save->current_room_id;
                    _variant = variant;
                    _room_changed_at = 0;
                    _last_seen.Clear();
                    fire(TriggerKind.MapLeft, old, _room, text: _place_name);
                    fire(TriggerKind.MapEntered, _room, old);
                    _place_name = event_name;
                    _rename_at = _frame + 30;
                }
            }
            if (_rename_at != 0 && _frame >= _rename_at) { _rename_at = 0; _place_name = event_name; }   // the event id may follow late
        }
        if (save->story_progress != _story) {
            ushort old = _story;
            _story = save->story_progress;
            fire(TriggerKind.StoryProgress, _story, old);
        }
        // the victory screen counts gil up a few per frame: report once it has been still for 20 updates
        if (save->gil != _gil) {
            if (_gil_changed_at == 0) _gil_before = _gil;
            _gil = save->gil;
            _gil_changed_at = _frame;
        }
        else if (_gil_changed_at != 0 && _frame - _gil_changed_at >= 20) {
            _gil_changed_at = 0;
            if (_gil != _gil_before) fire(TriggerKind.GilChanged, (int)_gil, (int)((long)_gil - _gil_before));
        }
        diff_inventory(save);

        bool in_battle = _battle_check != null && _battle_check() != 0;
        if (in_battle) {
            if (!_in_battle) { _battle_end_type = 0; fire(TriggerKind.BattleStarted, *FhUtil.ptr_at<ushort>(BTL_FIELD_IDX)); }
            int end = *FhUtil.ptr_at<byte>(BATTLE_END_TYPE);
            if (end != 0) _battle_end_type = end;
        }
        else if (_in_battle) {
            fire(TriggerKind.BattleEnded, _battle_end_type, text: battle_end_name(_battle_end_type));
        }
        _in_battle = in_battle;
    }

    // battle_end_type: 1 = game over (Fahrenheit reset module), 2 = victory (seen in game); 3 = escape is a guess
    public static string battle_end_name(int t) => t switch { 0 => "unknown", 1 => "defeat", 2 => "victory", 3 => "escape", _ => $"type {t}" };

    private static void snapshot_inventory(SaveData* save, int[] into) {
        foreach (int id in _touched) into[id] = 0;
        _touched.Clear();
        ushort* ids = (ushort*)((byte*)save + 0x3ECC);
        byte* counts = (byte*)save + 0x40CC;
        for (int i = 0; i < 0x100; i++) {
            if (ids[i] == 0 || ids[i] == 0xFF || counts[i] == 0) continue;
            into[ids[i]] += counts[i];
            _touched.Add(ids[i]);
        }
    }

    private static readonly List<int> _scratch_ids = new();

    private static void diff_inventory(SaveData* save) {
        ushort* ids = (ushort*)((byte*)save + 0x3ECC);
        byte* counts = (byte*)save + 0x40CC;
        _scratch_ids.Clear();
        for (int i = 0; i < 0x100; i++) {
            if (ids[i] == 0 || ids[i] == 0xFF || counts[i] == 0) continue;
            if (_scratch[ids[i]] == 0) _scratch_ids.Add(ids[i]);
            _scratch[ids[i]] += counts[i];
        }
        var changes = new List<(int id, int delta)>();
        foreach (int id in _scratch_ids) if (_scratch[id] != _inventory[id]) changes.Add((id, _scratch[id] - _inventory[id]));
        foreach (int id in _touched) if (_scratch[id] == 0 && _inventory[id] != 0) changes.Add((id, -_inventory[id]));
        foreach (int id in _scratch_ids) _scratch[id] = 0;
        if (changes.Count == 0) return;
        snapshot_inventory(save, _inventory);
        if (changes.Count > 8) return;   // a whole new inventory (load, new game): not a pickup
        foreach (var (id, delta) in changes)
            fire(delta > 0 ? TriggerKind.ItemGained : TriggerKind.ItemLost, id, Math.Abs(delta));
    }
}
