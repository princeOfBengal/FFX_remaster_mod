using System.Text.Json;
using System.Text.Json.Serialization;

namespace FFXO.Core;

/// <summary>
///     One timeline key. <see cref="t"/> is in game frames (30 per second) from the start of the cutscene; which fields are set decides what
///     the key does. Positions are game space (as the inspector shows them: Y points down).
/// </summary>
public sealed class CutsceneKey {
    public int t;

    // screen
    public string? fade;               // "out" (to black) or "in"
    public int frames;                 // duration of a fade or camera move (0 = cut)

    // camera: eye position and look-at target; "reset" hands the camera back to the map
    public float[]? eye, target;
    public bool reset;                 // give the camera back to the map (replays the map's own camera calls)

    // actors (a worker of the current map's event script, e.g. 22 = the man in green in nagi0000)
    public int? worker;
    public float[]? pos;               // place the actor here
    public float? face;                // turn to this yaw (radians)
    public float[]? walk_to;           // walk to this point (the actor's own walk motion and speed)
    public int? motion;                // play this motion id

    // dialogue: a native message window; the clock waits until the player closes it when "wait" is set
    public string? text;
    public int win;
    public int[]? at;                  // window position (x, y); default: the game's
    public bool wait = true;           // also for fades: hold the clock until the fade has finished

    // flow
    public bool end;                   // stop here (otherwise the cutscene ends after the last key)
}

/// <summary>A cutscene: keys on named tracks (screen, camera, actors, dialogue, flow), all on one frame clock.</summary>
public sealed class Cutscene {
    public string id = "";
    public string? map;                // event name the cutscene belongs to, e.g. "nagi0000" (null = any)
    public bool lock_control = true;   // take player control for the duration
    public Dictionary<string, List<CutsceneKey>> tracks = new();

    [JsonIgnore] public string path = "";

    public static readonly JsonSerializerOptions JSON = new() {
        IncludeFields = true, ReadCommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true,
        WriteIndented = true, DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
    };
}

/// <summary>
///     Cutscene director (plan section 6.3, "director-driven"): plays a <see cref="Cutscene"/> by calling the game's
///     own event-script functions through <see cref="Atel"/>, one frame at a time from PostUpdate.
///     <list type="bullet">
///       <item>Screen: Sg 0x4005 fade to black / 0x4004 fade in (frames).</item>
///       <item>Control: Std 0x005E takes player control (also hides the minimap), 0x005D gives it back.</item>
///       <item>Actors: Std 0x0013 setPosition; turning is 0x0028 setRotationTarget1 then 0x0019 startRotation; walking
///       is 0x0015 setDestination, 0x0028 (yaw from 0x001F destinationToYaw), 0x0019, 0x0018 startMotion; Ch 0x5047
///       playActorMotion.</item>
///       <item>Camera: Cam 0x6002 camSetPos (eye) / 0x6020 refSetPos (target), then 0x6010 camMove / 0x602E refMove
///       over N frames, all from the map's camera worker (the only one they take effect from). "reset" and the end of
///       the cutscene replay the map's own camera setup (<see cref="Atel.map_camera"/>).</item>
///       <item>Dialogue: see <see cref="Dialogue"/>.</item>
///     </list>
///     Cutscene files: <c>resources/cutscenes/*.json</c> in the mod folder (from <c>content/cutscenes/</c>), reloaded
///     when they change.
/// </summary>
public static class Cutscenes {
    public static Action<string>? log;
    public static readonly Dictionary<string, Cutscene> all = new();
    private static string _dir = "";
    private static readonly Dictionary<string, DateTime> _stamps = new();

    public static void init(string resources_dir) {
        _dir = Path.Combine(resources_dir, "cutscenes");
        reload();
    }

    /// <summary>Loads new or changed cutscene files. Returns how many were (re)loaded.</summary>
    public static int reload() {
        if (!Directory.Exists(_dir)) return 0;
        int n = 0;
        foreach (string f in Directory.GetFiles(_dir, "*.json")) {
            DateTime stamp = File.GetLastWriteTimeUtc(f);
            if (_stamps.TryGetValue(f, out var old) && old == stamp) continue;
            _stamps[f] = stamp;
            try {
                var cs = JsonSerializer.Deserialize<Cutscene>(File.ReadAllText(f), Cutscene.JSON)!;
                if (cs.id == "") cs.id = Path.GetFileNameWithoutExtension(f);
                cs.path = f;
                all[cs.id] = cs;
                n++;
                log?.Invoke($"Cutscene {cs.id}: loaded {cs.tracks.Sum(t => t.Value.Count)} key(s) from {Path.GetFileName(f)}");
            }
            catch (Exception e) { log?.Invoke($"Cutscene file {Path.GetFileName(f)}: {e.Message}"); }
        }
        return n;
    }

    // ---- playback ----
    private sealed class Running {
        public required Cutscene cs;
        public required List<(string track, CutsceneKey key)> keys;   // sorted by t
        public int next, clock;
        public readonly List<Func<bool>> blocking = new();          // steps that hold the clock until they return true
        public bool camera_used;
        public readonly System.Diagnostics.Stopwatch time = System.Diagnostics.Stopwatch.StartNew();
        public int ticks;                                           // updates while playing (clock + held frames)
    }

    private static Running? _run;
    public static bool playing => _run != null;
    public static int clock => _run?.clock ?? 0;
    public static string? current => _run?.cs.id;

    public static bool play(string id) {
        if (!all.TryGetValue(id, out var cs)) { log?.Invoke($"Cutscene {id}: not found"); return false; }
        return play(cs);
    }

    public static bool play(Cutscene cs) {
        if (_run != null) stop("replaced");
        var keys = cs.tracks.SelectMany(t => t.Value.Select(k => (track: t.Key, key: k))).OrderBy(k => k.key.t).ToList();
        _run = new Running { cs = cs, keys = keys };
        foreach (var (_, k) in keys) if (k.worker is int wi) Atel.held.Add(wi);   // the cast stops wandering
        if (cs.lock_control) Atel.call(0x005E, Atel.worker(0));
        log?.Invoke($"Cutscene {cs.id}: playing ({keys.Count} keys)");
        return true;
    }

    public static void stop(string why = "stopped") {
        var r = _run;
        if (r == null) return;
        _run = null;
        Atel.held.Clear();
        if (r.camera_used) Atel.restore_map_camera();
        if (r.cs.lock_control) Atel.call(0x005D, Atel.worker(0));
        log?.Invoke($"Cutscene {r.cs.id}: {why} at frame {r.clock} ({r.ticks} updates in {r.time.Elapsed.TotalSeconds:0.00} s)");
    }

    /// <summary>Call from PostUpdate (game thread), once per frame.</summary>
    public static void update() {
        var r = _run;
        if (r == null) return;
        r.ticks++;
        try {
            r.blocking.RemoveAll(done => done());
            if (r.blocking.Count > 0) return;   // a dialogue page or a waited move holds the clock
            while (r.next < r.keys.Count && r.keys[r.next].key.t <= r.clock) {
                var (track, key) = r.keys[r.next++];
                if (key.end) { stop("ended"); return; }
                run_key(r, track, key);
                if (r.blocking.Count > 0) return;   // later keys at the same time wait for this one
            }
            if (r.next >= r.keys.Count) { stop("ended"); return; }
            r.clock++;
        }
        catch (Exception e) { stop($"failed ({e.Message})"); }
    }

    // flag words map scripts pass (seen in the nagi0000 trace): 0x0019 turn in place / turn while walking, 0x0018 walk
    private const int ROTATE = 0x1003, WALK_ROTATE = 0xD002, WALK = 0xC001;

    private static void run_key(Running r, string track, CutsceneKey k) {
        nint w0 = Atel.worker(0);
        if (k.fade != null) {   // the clock waits out the fade (0x400D waitForFade never finishes after a fade to black)
            int frames = Math.Max(k.frames, 1), left = frames;
            Atel.call(k.fade == "out" ? 0x4005 : 0x4004, w0, frames);
            if (k.wait) r.blocking.Add(() => --left <= 0);
        }
        nint cam = Atel.camera_worker();
        if (cam == 0) cam = w0;
        if (k.eye != null || k.target != null) {
            if (!r.camera_used) { Atel.call(0x600F, cam); Atel.call(0x602D, cam); }   // drop the map's camera limits
            r.camera_used = true;
            int frames = Math.Max(k.frames, 1);
            if (k.eye is [var ex, var ey, var ez]) { Atel.call(0x6002, cam, ex, ey, ez); Atel.call(0x6010, cam, frames); }
            if (k.target is [var tx, var ty, var tz]) { Atel.call(0x6020, cam, tx, ty, tz); Atel.call(0x602E, cam, frames); }
        }
        if (k.reset) { Atel.restore_map_camera(); r.camera_used = false; }
        if (k.worker is int wi) {
            nint w = Atel.worker(wi);
            if (w == 0) { log?.Invoke($"Cutscene {r.cs.id}: no worker {wi} in this map"); return; }
            if (k.pos is [var x, var y, var z]) Atel.call(0x0013, w, x, y, z);
            if (k.face is float yaw) {   // as map scripts turn an NPC: rotation target, then start the rotation
                Atel.call(0x0028, w, yaw);
                Atel.call(0x0019, w, 0, ROTATE, 0);
            }
            if (k.walk_to is [var dx, var dy, var dz]) {   // destination, face it, start rotating and walking
                Atel.call(0x0015, w, dx, dy, dz);
                Atel.call(0x0028, w, Atel.call_f(0x001F, w));
                Atel.call(0x0019, w, 0, WALK_ROTATE, 0);
                Atel.call(0x0018, w, 0, WALK, 0);
            }
            if (k.motion is int m) Atel.call(0x5047, w0, wi, m);
        }
        if (k.text != null) {
            var page = Dialogue.show(k.win, k.text, k.at);
            if (k.wait) r.blocking.Add(page);
        }
        log?.Invoke($"Cutscene {r.cs.id}: frame {r.clock} {track} key done");
    }
}

/// <summary>
///     A dialogue page in a native message window, exactly as nagi0000's NPC script shows one (ATEL trace):
///     Std 0x0065 position (win, x, y, align) = (0, 256, 448, 4); 0x0066 (win, 1) style; 0x0064 set text (win, text id:
///     our hook of the text lookup returns the cutscene's line); 0x006A open (win, 0); 0x007C wait (win) until the
///     player confirms; 0x006B close (win); 0x0084 wait (win, 1) until it has closed.
/// </summary>
public static class Dialogue {
    public static readonly int[] DEFAULT_AT = [256, 448, 4];   // x, y, align of the traced NPC line

    /// <summary>Shows a page and returns a step that is true once the player has closed it.</summary>
    public static Func<bool> show(int win, string text, int[]? at) {
        nint w0 = Atel.worker(0);
        at ??= DEFAULT_AT;
        Atel.call(0x0065, w0, win, at[0], at[1], at.Length > 2 ? at[2] : 4);
        Atel.call(0x0066, w0, win, 1);
        nint encoded = Quests.encoded(text);
        Quests._inject = encoded;
        try { Atel.call(0x0064, w0, win, 0); }
        finally { Quests._inject = 0; }
        Quests.set_options(encoded, text.Contains("{BREAK}") ? (ushort)0x0080 : (ushort)0);
        Atel.call(0x006A, w0, win, 0);
        var confirm = new Atel.Waiting(0x007C, w0, win);
        Atel.Waiting? closing = null;
        return () => {
            if (closing == null) {
                if (!confirm.step()) return false;
                Atel.call(0x006B, w0, win);
                closing = new Atel.Waiting(0x0084, w0, win, 1);
            }
            return closing.step();
        };
    }
}
