using System.Runtime.InteropServices;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>One mod location (content/maps/&lt;id&gt;.json). See docs/maps.md.</summary>
public sealed class MapDef {
    public string id = "";
    public string? display;            // the place's name for the player (quest log, later the location banner)
    public string source = "";         // event whose files are loaded: script, motions, text, and through them the field
    public string? host;               // room the game believes it is in (default: the source's own room)
    public string? note;
    public string? walkmesh;           // OBJ of a new floor, beside this file in <id>/ (tools/maps/vpa.py build)
    public string? map;                // the map whose files are edited (default: from the source event, "nagi0000" -> nagi00)
    public string? script;             // .atel listing of rebuilt workers of the source event (tools/maps/location.py build)
    /// <summary>
    ///     An addition to a game map: not a place of its own but the source event's own map with the location's
    ///     additions (people, exits, chests, ...), set up whenever the game sets up that room plainly. Quests and stages
    ///     see the event's name, and saves record no location. Its host is the source's own room.
    /// </summary>
    public bool addition;
    /// <summary>The location as an airship destination (tools/maps/airship.py builds the NavMap with it).</summary>
    public AirshipDef? airship;
    [System.Text.Json.Serialization.JsonIgnore] public string path = "";
    /// <summary>The location's own copies of game files, by archive path (map_files.cs).</summary>
    [System.Text.Json.Serialization.JsonIgnore] public Dictionary<string, string> files = new();
    /// <summary>The location's chests (build/chests.json; map_chests.cs).</summary>
    [System.Text.Json.Serialization.JsonIgnore] public List<ChestDef> chests = new();
    [System.Text.Json.Serialization.JsonIgnore] public int source_id = -1, host_id = -1;

    /// <summary>A stable number for the mod save block (which holds only ints).</summary>
    public int key {
        get {
            uint h = 2166136261;
            foreach (char c in id) { h ^= c; h *= 16777619; }
            return (int)(h & 0x7FFFFFFF) | 1;
        }
    }
}

/// <summary>A location's "airship" key (docs/maps.md "Airship destinations"). The rest of it is for the build.</summary>
public sealed class AirshipDef {
    /// <summary>"always", or a mod save value's name: the NavMap lists the location while it is not 0.</summary>
    public string listed = "always";
}

/// <summary>
///     Mod locations (plan workstream C, milestone C1). A location is a <b>variant hosted in an existing room</b>: the
///     game only ever sees the host room's id (saves, transitions, sound, the event id checks spread through the
///     exe), while the event files loaded for the scene come from the location's source event. The mod knows which
///     variant is active and keeps it in its save block.
///     <para>Why not new room ids: room id = event id (FUN_0088e070 "TK:Init Scene" passes the room straight to
///     AtelEventSetUp), events are files at fixed slots of archive group 0xC (event id × 0x12), the event-name table
///     has 402 entries, and the current event id (VA 0x12FBC40) is read in about 60 places. A save made in a new room
///     would also not load without the mod. Hosting avoids all of that.</para>
///     <list type="bullet">
///       <item><c>AtelEventSetUp(event)</c> (FUN_00872ef0) loads the event: <c>FUN_0088d2c0(0xC, event × 0x12)</c>
///       reads the file, <c>FUN_008ab7d0(0xC, slot)</c> gives its path, from which the event path ("na/nagi0000")
///       is cut; message text (.bin, .ftc) is then loaded by that path. Only AtelEventSetUp calls the two.</item>
///       <item>While a variant is set up, both are redirected from the host's slot to the source's, so script, text and
///       everything they load (motions, the field map) are the source's.</item>
///       <item><c>AtelSetEventJump2(room, entrance, fade)</c> (FUN_0086ff40) starts a transition (it stores the room in
///       the save struct, FUN_0088ea60); the next scene init sets the event up.</item>
///     </list>
/// </summary>
public static unsafe partial class Maps {
    private const nint EVENT_SETUP = 0x472EF0, EVENT_FILE = 0x48D2C0, EVENT_PATH = 0x4AB7D0, EVENT_JUMP = 0x46FF40,
                       EVENT_NAME = 0x479760;
    private const int EVENT_GROUP = 0xC, EVENT_SLOTS = 0x12;
    public const int EVENT_COUNT = 402;   // entries in /ffx/proj/event/header/eventid.bin

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_setup(int evt);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_file(int group, int slot);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_jump(int room, int entrance, int fade);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_name(uint evt);

    private static d_setup? _h_setup, _n_setup;
    private static d_file? _h_file, _n_file, _h_path, _n_path;
    private static d_jump? _jump;
    private static d_name? _name;

    public static readonly Dictionary<string, MapDef> all = new();
    public static Action<string>? log;
    public static string dir = "";

    /// <summary>The variant the loaded scene is, or null in an ordinary map.</summary>
    public static MapDef? current { get; private set; }
    private static MapDef? _pending;    // set by warp (and by loading a save made in a variant), used by the next scene init
    private static long _pending_since; // a pending variant no scene init took within PENDING_MS is dropped
    private const long PENDING_MS = 30_000;
    private static int _redirect = -1;  // while a variant is set up: the source event id

    /// <summary>
    ///     Scene inits seen. This, not the room id, tells when the map changed: a location and its host room share
    ///     the room id. 0 while the hooks are not installed.
    /// </summary>
    public static int scenes;
    /// <summary>The event the last scene init set up (-1 before the first).</summary>
    public static int scene_event { get; private set; } = -1;
    public static bool installed { get; private set; }
    private static long _last_setup_ms;

    // ================================================================ setup
    public static bool install(FhModule owner) {
        _h_setup = h_setup; _h_file = h_file; _h_path = h_path;
        bool ok = new FhCallHandle<d_setup>(new FhCallLocation(EVENT_SETUP, 0)).hook(owner, _h_setup)
               && new FhCallHandle<d_file>(new FhCallLocation(EVENT_FILE, 0)).hook(owner, _h_file)
               && new FhCallHandle<d_file>(new FhCallLocation(EVENT_PATH, 0)).hook(owner, _h_path)
               && install_files(owner)
               && install_calls(owner);
        installed = ok;
        return ok;
    }

    /// <summary>The game functions this calls. Not in <see cref="install"/>: Fahrenheit refuses calls until every module is initialised.</summary>
    private static void bind() {
        _jump ??= new FhCallHandle<d_jump>(new FhCallLocation(EVENT_JUMP, 0)).fnptr;
        _name ??= new FhCallHandle<d_name>(new FhCallLocation(EVENT_NAME, 0)).fnptr;
    }

    /// <summary>An event name ("nagi0000"): four letters and four digits.</summary>
    public static bool looks_like_event(string name) => System.Text.RegularExpressions.Regex.IsMatch(name, @"^[a-z]{4}\d{4}$");

    public static int reload() {
        if (!Directory.Exists(dir)) return 0;
        all.Clear();
        var loaded = new List<MapDef>();
        foreach (string f in Directory.GetFiles(dir, "*.json")) {
            try {
                var m = JsonSerializer.Deserialize<MapDef>(File.ReadAllText(f), QuestRuntime.JSON)!;
                if (m.id == "") m.id = Path.GetFileNameWithoutExtension(f);
                m.path = f;
                loaded.Add(m);
            }
            catch (Exception e) { log?.Invoke($"maps/{Path.GetFileName(f)}: {e.Message}"); }
        }
        var ids = loaded.Select(m => m.id).ToHashSet();
        foreach (var m in loaded) {
            // a location named like an event would hide that map (warp, stages, quests) and could make stage lookups loop
            if (looks_like_event(m.id) || event_id(m.id) >= 0) { log?.Invoke($"Map {m.id}: skipped, a location cannot have an event's name"); continue; }
            if (ids.Contains(m.source) || (m.host != null && ids.Contains(m.host))) {
                log?.Invoke($"Map {m.id}: skipped, source and host must be events, not other locations"); continue;
            }
            if (m.addition && m.host != null && m.host != m.source) {
                log?.Invoke($"Map {m.id}: skipped, an addition is set up in its source's own room (no \"host\")"); continue;
            }
            if (m.addition && all.Values.FirstOrDefault(o => o.addition && o.source == m.source) is { } other) {
                log?.Invoke($"Map {m.id}: skipped, {other.id} is already the addition to {m.source}"); continue;
            }
            scan_files(m);
            load_chests(m);
            all[m.id] = m;
        }
        resolve();
        return all.Count;
    }

    /// <summary>Event names to ids (needs the game's event-name reader, so after the game started).</summary>
    private static Dictionary<string, int>? _ids;
    public static int event_id(string name) {
        if (_ids == null && installed) bind();
        if (_ids == null && _name != null) {
            var ids = new Dictionary<string, int>();
            for (int i = 0; i < EVENT_COUNT; i++) {
                nint p = _name((uint)i);
                string? n = p == 0 ? null : Marshal.PtrToStringAnsi(p);
                if (!string.IsNullOrEmpty(n)) ids.TryAdd(n, i);
            }
            if (ids.Count > 0) _ids = ids;   // the names may not be loaded yet: ask again next time
        }
        return _ids != null && _ids.TryGetValue(name, out int id) ? id : -1;
    }

    private static void resolve() {
        foreach (var m in all.Values) {
            m.source_id = event_id(m.source);
            m.host_id = event_id(m.host ?? m.source);
            if (m.source_id < 0 || m.host_id < 0)
                log?.Invoke($"Map {m.id}: unknown event '{(m.source_id < 0 ? m.source : m.host)}'" + (_ids == null ? " (event names not loaded yet)" : ""));
            else
                log?.Invoke($"Map {m.id}: {m.source} ({m.source_id}) in room {m.host ?? m.source} ({m.host_id})" +
                            (m.display != null ? $", \"{m.display}\"" : "") +
                            (m.files.Count > 0 ? $", own files: {string.Join(", ", m.files.Keys)}" : ""));
        }
    }

    public static MapDef? find(string id) => all.TryGetValue(id, out var m) ? m : null;

    /// <summary>The addition to the game map of room <paramref name="evt"/>, if a location is one.</summary>
    private static MapDef? addition_for(int evt) => all.Values.FirstOrDefault(m => m.addition && m.host_id == evt && m.source_id >= 0);

    /// <summary>The place the player is in as quests see it: the current location, null in a game map (one with an addition too).</summary>
    public static MapDef? place => current is { addition: false } c ? c : null;

    private static void set_pending(MapDef? m) { _pending = m; _pending_since = Environment.TickCount64; }

    // ================================================================ hooks
    private static void h_setup(int evt) {
        scenes++;
        scene_event = evt;
        _last_setup_ms = Environment.TickCount64;
        MapDef? v = null;
        if (_pending is { } p && p.host_id == evt) v = p;
        else if (_pending == null && !_plain_next && current is { } c && c.host_id == evt) v = c;   // set up again in the same room (after a battle, a reload)
        _pending = null;
        _plain_next = false;
        if (v == null || (v.addition && v.host_id != evt)) v = addition_for(evt);   // the game map, with the location's additions if it has some
        current = v is { source_id: >= 0 } ? v : null;
        apply_encounters();
        _redirect = current?.source_id ?? -1;
        Npcs.map_changed();   // the CHR system frees every actor when an event ends
        QuestPeople.scene_changed();   // the new scene's people ask again (call 0xF003) as they are set up
        Subtitles.clear();
        _n_setup ??= new FhCallHandle<d_setup>(new FhCallLocation(EVENT_SETUP, 0)).chain_from(_h_setup!).fnptr;
        try { _n_setup!(evt); }
        finally { _redirect = -1; }
        ModSave.set("map.variant", place?.key ?? 0);   // an addition is the game map: a save there is an ordinary save
        log?.Invoke(current == null ? $"Maps: scene {evt} set up"
            : current.addition ? $"Maps: scene {evt} set up with the additions of {current.id}"
            : $"Maps: scene {evt} set up as {current.id} (files of {current.source})");
    }

    private static int redirect(int group, int slot) =>
        _redirect >= 0 && group == EVENT_GROUP && current != null && slot / EVENT_SLOTS == current.host_id
            ? _redirect * EVENT_SLOTS + slot % EVENT_SLOTS : slot;

    private static nint h_file(int group, int slot) {
        _n_file ??= new FhCallHandle<d_file>(new FhCallLocation(EVENT_FILE, 0)).chain_from(_h_file!).fnptr;
        return _n_file!(group, redirect(group, slot));
    }

    private static nint h_path(int group, int slot) {
        _n_path ??= new FhCallHandle<d_file>(new FhCallLocation(EVENT_PATH, 0)).chain_from(_h_path!).fnptr;
        return _n_path!(group, redirect(group, slot));
    }

    // ================================================================ use
    /// <summary>
    ///     Sends the party to <paramref name="target"/> (a mod location id or an event name) at entrance
    ///     <paramref name="entrance"/>. False if the place is unknown.
    /// </summary>
    public static bool warp(string target, int entrance = 0, bool fade = true) {
        int room;
        if (find(target) is { } m) {
            if (m.host_id < 0 || m.source_id < 0) { m.source_id = event_id(m.source); m.host_id = event_id(m.host ?? m.source); }   // names loaded late
            if (m.host_id < 0 || m.source_id < 0) { log?.Invoke($"Maps: {m.id} has no event to load"); return false; }
            set_pending(m);
            _plain_next = false;
            room = m.host_id;
        }
        else {
            room = event_id(target);
            if (room < 0) { log?.Invoke($"Maps: no place '{target}'"); return false; }
            set_pending(null);
            // into the real room behind a variant: the scene init that follows sees no pending variant and, since
            // the room is the variant's host, would keep the variant; a "plain" request says otherwise
            _plain_next = current != null && current.host_id == room;
        }
        log?.Invoke($"Maps: warp to {target} (room {room}, entrance {entrance})");
        bind();
        _jump!(room, entrance, fade ? 1 : 0);
        return true;
    }

    /// <summary>
    ///     After a save was loaded: the variant it was made in. Usually the scene init that follows sets it up. If the
    ///     game set the scene up just before the mod block was read (as the plain host room), the scene is loaded
    ///     again as the variant, and the party leader put back where the save had them.
    /// </summary>
    public static void after_load() {
        int key = ModSave.get("map.variant");
        // an addition the scene was just set up with stays: it is the game map, whatever the save says
        current = current is { addition: true } a && scene_event == a.host_id ? a : null;
        apply_encounters();
        _restore = null;
        _reload_in = 0;
        _plain_next = false;
        var m = key == 0 ? null : all.Values.FirstOrDefault(m => m.key == key);
        if (key != 0) log?.Invoke(m != null ? $"Maps: the save was made in {m.id}" : "Maps: the save was made in a location this mod no longer has");
        if (m == null) { set_pending(null); return; }
        bool set_up_already = scene_event == m.host_id && Environment.TickCount64 - _last_setup_ms < 3000;
        if (set_up_already) { set_pending(null); _reload_variant = m; _reload_in = 30; }
        else set_pending(m);
    }

    private static bool _plain_next;
    private static MapDef? _reload_variant;
    private static int _reload_in;   // updates until the scene is loaded again as _reload_variant
    /// <summary>Where the party leader stood when a save's scene is loaded again as its variant.</summary>
    private sealed class Restore {
        public required MapDef variant;
        public required int scene_before;   // Maps.scenes when the reload was asked for
        public required Vector3 pos;
        public required float yaw;
        public int waited, settled;         // updates waiting for the scene init, then updates since it
    }
    private static Restore? _restore;

    /// <summary>Every update: drops a variant request no scene took, and finishes reloading a save's scene as its variant.</summary>
    public static void update() {
        if ((_pending != null || _plain_next) && Environment.TickCount64 - _pending_since > PENDING_MS) {
            log?.Invoke($"Maps: no scene was set up for {_pending?.id ?? "the plain room"} within {PENDING_MS / 1000} s; request dropped");
            _pending = null;
            _plain_next = false;
        }
        if (_reload_in > 0 && --_reload_in == 0 && _reload_variant is { } v) {
            _reload_variant = null;
            Actor* lead = Globals.actors;
            if ((current == null || current.addition) && scene_event == v.host_id && lead != null && GameAddrs.actor_in_use(lead)) {
                log?.Invoke($"Maps: the scene was set up before the save's location was known; loading it again as {v.id}");
                _restore = new Restore { variant = v, scene_before = scenes, pos = Cutscenes.pos_of(lead), yaw = lead->chr_rotation_rad };
                if (!warp(v.id, 0, fade: false)) _restore = null;
            }
        }
        if (_restore is not { } r) return;
        if (scenes == r.scene_before) {   // the scene init has not happened yet
            if (++r.waited > 900) { log?.Invoke("Maps: the reload never happened"); _restore = null; }
            return;
        }
        if (current != r.variant) { _restore = null; return; }
        if (++r.settled < 30) return;     // let the map's own setup place everyone first
        _restore = null;
        int pw = Atel.player_worker();
        nint w = pw < 0 ? 0 : Atel.worker(pw);
        if (w == 0) { log?.Invoke("Maps: no worker drives the party leader; left at the entrance"); return; }
        Atel.call(0x0013, w, r.pos.X, r.pos.Y, r.pos.Z);
        Atel.call(0x0028, w, r.yaw); Atel.call(0x0019, w, 0, 0x1003, 0);
        log?.Invoke($"Maps: party leader put back at {r.pos:0.0}");
    }

    /// <summary>Lists locations for the command file.</summary>
    public static string describe() =>
        all.Count == 0 ? "no mod locations" :
        string.Join("; ", all.Values.Select(m => $"{m.id}: {(m.addition ? "additions to " + m.source : $"{m.source} in {m.host ?? m.source}")}" + (m == current ? " (here)" : "")));
}
