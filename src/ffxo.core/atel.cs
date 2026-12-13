using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Calls the game's event-script (ATEL) functions from C#, the way the script VM does, so the cutscene director
///     can use the game's own camera, actor, message window and fade code (plan section 6.3, "director-driven").
///     <list type="bullet">
///       <item>Call targets are numbered <c>0xGIII</c>: group G, index I. FUN_00877880(group, table) registers each
///       group's table in an array at VA 0x1328558 (module +0xF28558); FUN_0086d7e0 registers groups 0 Std, 1 Math,
///       4 SgEvent, 5 ChEvent, 6 Camera, 7 Battle, 8 Map, 9 Mn, 0xB Movie, 0xC Debug, 0xD AbilityMap.</item>
///       <item>Each table entry is 16 bytes: init(work, storage, stack), exec(work, storage) -> int,
///       retf(work, storage, stack) -> float, reti(work, storage, stack) -> int (all cdecl; Fahrenheit
///       <c>AtelCallTarget</c>).</item>
///       <item>Arguments go on an <c>AtelStack</c> in call order: the function pops the last one first (Std_064 pops
///       the text id, then the window).</item>
///       <item><c>work</c> is the worker the call acts on (actor functions move that worker's character).
///       <c>storage</c> is the calling thread's 0x14-byte local storage (multi-frame calls keep state there).</item>
///     </list>
///     Names in comments come from FFXDataParser (Karifean/FFXDataParser, ScriptCallTargetLib.java); "?" marks names
///     that file lists as uncertain.
/// </summary>
public static unsafe class Atel {
    private const nint GROUP_TABLES = 0xF28558;   // module offset of the per-group table array (VA 0x1328558)
    private const nint GET_WORKER = 0x46A830;     // FUN_0086a830(worker index) -> worker

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_worker(int worker);
    private static d_worker? _get_worker;

    /// <summary>A call argument: an int or a float, as the script VM pushes them.</summary>
    public readonly record struct Arg(int i, float f, bool is_float) {
        public static implicit operator Arg(int v)   => new(v, 0, false);
        public static implicit operator Arg(float v) => new(0, v, true);
        public override string ToString() => is_float ? $"{f}f" : i.ToString();
    }

    // AtelStack: int size; 20 x 4-byte values; 20 x type bytes (1 int, 2 float, 0xCD none)
    private const int STACK_SIZE = 4 + 80 + 20, STORAGE_SIZE = 0x14;
    private static readonly byte* _stack = (byte*)NativeMemory.AllocZeroed(STACK_SIZE);

    /// <summary>
    ///     The map's camera worker: camera calls (group 6) drive the real camera only from this worker
    ///     (FUN_007bb6a0: worker index == [[VA 0x1325BE8] + 0x18]); from any other worker they set up a private camera.
    /// </summary>
    public static nint camera_worker() {
        nint p = *FhUtil.ptr_at<nint>(0xF25BE8);
        return p == 0 ? 0 : worker(*(ushort*)(p + 0x18));
    }

    /// <summary>
    ///     Workers whose own script may not move or turn them (a cutscene holds them): their walk/turn calls are
    ///     dropped unless they come from <see cref="call"/>. See <see cref="AtelTrace"/>, which owns the hooks.
    /// </summary>
    public static readonly HashSet<int> held = new();

    /// <summary>
    ///     Workers whose motion the director owns (it played one on them): their own script's motion calls
    ///     (playCharMotion and friends) are dropped, so a looping idle script does not cut our motion off.
    /// </summary>
    public static readonly HashSet<int> motion_held = new();
    internal static int _director_depth;

    public static nint worker(int index) {
        _get_worker ??= new FhCallHandle<d_worker>(new FhCallLocation(GET_WORKER, 0)).fnptr;
        return _get_worker!(index);
    }

    /// <summary>
    ///     Workers in the current event: the word at +0x10 of the event header ([VA 0x1326B28]); FUN_0086a830 checks
    ///     indices against it (an index past the end returns worker 0).
    /// </summary>
    public static int worker_count() {
        nint evt = *FhUtil.ptr_at<nint>(0xF26B28);
        return evt == 0 ? 0 : *(ushort*)(evt + 0x10);
    }

    /// <summary>The worker's actor (CHR) or null: worker +0x9C, as FUN_0086ae80 reads it.</summary>
    /// <remarks>Only pointers into the actor table count: workers without an actor (the camera worker, ...) can hold
    /// anything at +0x9C, and reading through such a value crashed the game (F10 editor, 2026-12-03).</remarks>
    public static Actor* actor_of(nint work) {
        if (work == 0 || !Mem.readable(work + 0x9C, 4)) return null;
        nint a = *(nint*)(work + 0x9C), first = (nint)Globals.actors;
        int n = GameAddrs.actor_count;
        if (first == 0 || n <= 0 || n > 1024) return null;
        long off = (long)a - first;
        return off >= 0 && off < (long)n * GameAddrs.ACTOR_SIZE && off % GameAddrs.ACTOR_SIZE == 0 ? (Actor*)a : null;
    }

    /// <summary>The worker that drives the party leader (actor slot 0), or -1.</summary>
    public static int player_worker() {
        Actor* lead = Globals.actors;
        if (lead == null) return -1;
        for (int i = 0, n = worker_count(); i < n; i++)
            if (actor_of(worker(i)) == lead) return i;
        return -1;
    }

    private static nint* entry(int id) {
        int group = id >> 12, index = id & 0xFFF;
        nint table = FhUtil.ptr_at<nint>(GROUP_TABLES)[group];
        if (table == 0) throw new ArgumentException($"ATEL group {group:X} is not registered");
        return (nint*)(table + index * 16);
    }

    private static byte* push(Arg[] args) {
        if (args.Length > 20) throw new ArgumentException("at most 20 ATEL arguments");
        new Span<byte>(_stack, STACK_SIZE).Clear();
        new Span<byte>(_stack + 84, 20).Fill(0xCD);
        *(int*)_stack = args.Length;
        for (int i = 0; i < args.Length; i++) {
            if (args[i].is_float) { *(float*)(_stack + 4 + i * 4) = args[i].f; _stack[84 + i] = 2; }
            else                  { *(int*)(_stack + 4 + i * 4) = args[i].i;   _stack[84 + i] = 1; }
        }
        return _stack;
    }

    /// <summary>Calls a returning function (reti, else retf as an int) on <paramref name="work"/>.</summary>
    public static int call(int id, nint work, params Arg[] args) {
        _director_depth++;
        try { return call_inner(id, work, args); }
        finally { _director_depth--; }
    }

    private static int call_inner(int id, nint work, Arg[] args) {
        nint* e = entry(id);
        byte* storage = stackalloc byte[STORAGE_SIZE];
        new Span<byte>(storage, STORAGE_SIZE).Clear();
        if (e[3] != 0) return ((delegate* unmanaged[Cdecl]<nint, byte*, byte*, int>)e[3])(work, storage, push(args));
        if (e[2] != 0) return (int)((delegate* unmanaged[Cdecl]<nint, byte*, byte*, float>)e[2])(work, storage, push(args));
        if (e[0] != 0) { ((delegate* unmanaged[Cdecl]<nint, byte*, byte*, void>)e[0])(work, storage, push(args)); return 0; }
        throw new ArgumentException($"ATEL call {id:X4} has no callable entry");
    }

    public static float call_f(int id, nint work, params Arg[] args) {
        nint* e = entry(id);
        byte* storage = stackalloc byte[STORAGE_SIZE];
        new Span<byte>(storage, STORAGE_SIZE).Clear();
        if (e[2] == 0) return call(id, work, args);
        _director_depth++;
        try { return ((delegate* unmanaged[Cdecl]<nint, byte*, byte*, float>)e[2])(work, storage, push(args)); }
        finally { _director_depth--; }
    }

    /// <summary>A multi-frame call (init, then exec every frame until it returns non-zero): keep one per call.</summary>
    public sealed class Waiting {
        private readonly nint _exec, _reti, _work;
        private readonly byte* _storage = (byte*)NativeMemory.AllocZeroed(0x40);   // the calls use up to 0x14; room to spare
        public Waiting(int id, nint work, params Arg[] args) {
            nint* e = entry(id);
            _exec = e[1];
            _reti = e[3];
            _work = work;
            _director_depth++;
            try { if (e[0] != 0) ((delegate* unmanaged[Cdecl]<nint, byte*, byte*, void>)e[0])(work, _storage, push(args)); }
            finally { _director_depth--; }
        }
        /// <summary>True once the call has finished.</summary>
        public bool step() {
            if (_exec == 0) return true;
            _director_depth++;
            try { return ((delegate* unmanaged[Cdecl]<nint, byte*, int>)_exec)(_work, _storage) != 0; }
            finally { _director_depth--; }
        }
        /// <summary>
        ///     After <see cref="step"/> returned true: the call's result, from its reti with the same storage, as the
        ///     VM does (e.g. 0x013B displayFieldChoice returns the chosen line, (short)storage[+4]). 0 if it has none.
        /// </summary>
        public int result() {
            if (_reti == 0) return 0;
            _director_depth++;
            try { return ((delegate* unmanaged[Cdecl]<nint, byte*, byte*, int>)_reti)(_work, _storage, push([])); }
            finally { _director_depth--; }
        }
    }

    public static string describe(int id) {
        nint* e = entry(id);
        return $"{id:X4}: init {e[0]:X} exec {e[1]:X} retf {e[2]:X} reti {e[3]:X}";
    }

    /// <summary>Formats an AtelStack's arguments (before the callee pops them): ints as-is, floats with an f.</summary>
    public static string format_stack(nint stack) {
        if (stack == 0) return "";
        byte* s = (byte*)stack;
        int n = Math.Clamp(*(int*)s, 0, 20);
        var parts = new string[n];
        for (int i = 0; i < n; i++)
            parts[i] = s[84 + i] == 2 ? $"{*(float*)(s + 4 + i * 4):0.###}f" : (*(int*)(s + 4 + i * 4)).ToString();
        return string.Join(", ", parts);
    }

    public static int worker_index(nint work) => work == 0 ? -1 : *(ushort*)(work + 0x2E);

    /// <summary>Copies an AtelStack's arguments (before the callee pops them).</summary>
    public static Arg[] read_stack(nint stack) {
        if (stack == 0) return [];
        byte* s = (byte*)stack;
        int n = Math.Clamp(*(int*)s, 0, 20);
        var args = new Arg[n];
        for (int i = 0; i < n; i++)   // not "?:": a float/int conditional would turn the ints into floats
            args[i] = s[84 + i] == 2 ? new Arg(0, *(float*)(s + 4 + i * 4), true) : new Arg(*(int*)(s + 4 + i * 4), 0, false);
        return args;
    }

    /// <summary>
    ///     The map's own camera setup: the camera worker's camera calls (group 6) in this room, in call order (e.g. nagi0000: refSetAct(0, -1, -13) ties the look-at to an actor, camSetPos places the
    ///     eye). camReset/refReset do not bring that back after a cutscene; replaying these does.
    /// </summary>
    public static readonly List<(int id, Arg[] args)> map_camera = new();
    // the scene the recording belongs to: room and scene init (a mod location shares its host's room id, and a scene
    // set up again records its camera again)
    private static (int room, int scene) _map_camera_scene = (-1, -1);
    private static (int room, int scene) scene_now => (Globals.save_data == null ? -1 : Globals.save_data->current_room_id, Maps.scenes);

    internal static void record_camera(int id, nint work, nint stack) {
        if (_director_depth > 0 || id >> 12 != 6) return;
        nint cam = camera_worker();
        if (cam == 0 || work != cam) return;
        var now = scene_now;
        if (now != _map_camera_scene) { map_camera.Clear(); _map_camera_scene = now; }
        map_camera.Add((id, read_stack(stack)));   // keep the whole sequence: filters are built from several calls
        if (map_camera.Count > 256) map_camera.RemoveRange(0, map_camera.Count - 256);
    }

    /// <summary>Gives the camera back to the map: replays its recorded setup, else camReset/refReset.</summary>
    public static void restore_map_camera() {
        nint cam = camera_worker();
        if (cam == 0) return;
        if (map_camera.Count == 0 || scene_now != _map_camera_scene) { call(0x6088, cam); call(0x6087, cam); return; }
        foreach (var (id, args) in map_camera.ToArray()) call(id, cam, args);
    }
}

/// <summary>
///     Logs calls that map scripts make to chosen ATEL functions (which worker, which arguments; the director's own
///     calls are not logged) so native scenes can be copied: e.g. the
///     message window calls a talk scene makes, or the camera calls of a map's own cutscene. Hooks are installed at
///     init from the static group tables (the game registers them later). Walk/turn calls are logged only with
///     <see cref="all"/>, since wandering NPCs make them constantly.
///     Only init and reti/retf entries are traced (exec runs every frame while a call waits).
/// </summary>
public static unsafe class AtelTrace {
    /// <summary>A hooked call made by a map script (not the director): call id, worker index. Runs inside the call.</summary>
    public static event Action<int, int>? native_call;

    public static bool enabled = true, all;   // all: also the walk/turn calls wandering NPCs make every few seconds
    public static Action<string>? log;
    private static readonly HashSet<int> NOISY = [0x0015, 0x0018, 0x0019, 0x001F, 0x0028];

    // module offsets of the static group tables (the same pointers FUN_00877880 registers at VA 0x1328558)
    private static readonly Dictionary<int, nint> TABLES = new() {
        [0] = 0x850050, [1] = 0x852BE0, [4] = 0x888D88, [5] = 0x8891F8, [6] = 0x843998, [0xC] = 0x852DD8,
    };

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate int d_int(nint work, nint storage, nint stack);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate float d_float(nint work, nint storage, nint stack);
    private static readonly List<Delegate> _keep = new();   // hooked delegates must stay alive

    /// <summary>The calls to trace: message windows, control, fades, actor motion/rotation, camera.</summary>
    public static readonly int[] IDS = [
        0x0013, 0x001F, 0x0015, 0x0016, 0x0018, 0x0019, 0x0028, 0x0034, 0x0035, 0x005D, 0x005E, 0x0065, 0x0066, 0x006A,
        0x006B, 0x007C, 0x0084, 0x0095, 0x0097, 0x013B, 0x00D5, 0x00D7,   // 0x00D5/0x00D7 also for Subtitles
        0x4004, 0x4005, 0x400D, 0x5008, 0x5047, 0x5049, 0x504B, 0x5078, 0x5079, 0x507A, 0x507B, 0x504C,
        0x5000, 0x5002, 0x5005, 0x501A, 0x501B, 0x5032, 0x503F, 0x5040,   // own motion calls (blocked while held)
        0x00DF, 0x0104, 0x0180, 0x0188, 0x007D, 0x00FB,                   // sound, music, choices
        .. Enumerable.Range(0x6000, 0x89),   // every camera call (camSetPos ... camReset)
    ];

    public static int install(FhModule owner) {
        nint module = (nint)FhUtil.ptr_at<byte>(0);
        int hooked = 0;
        var seen = new HashSet<nint>();
        foreach (int id in IDS) {
            if (!TABLES.TryGetValue(id >> 12, out nint table)) continue;
            nint* e = FhUtil.ptr_at<nint>(table + (id & 0xFFF) * 16);
            for (int k = 0; k < 4; k++) {
                if (k == 1 || e[k] == 0 || !seen.Add(e[k])) continue;   // skip exec, empty and shared entries
                if (hook(owner, id, k, e[k] - module)) hooked++;
            }
        }
        return hooked;
    }

    private static readonly string[] KIND = ["init", "exec", "retf", "reti"];

    // scripts that poll a call every frame repeat the same line: log it once, then how often it repeated
    private static string? _last;
    private static int _repeats;
    private static void emit(string line) {
        if (line == _last) { _repeats++; return; }
        if (_repeats > 0) log?.Invoke($"ATEL   (previous line x{_repeats + 1})");
        _last = line; _repeats = 0;
        log?.Invoke(line);
    }

    // a worker's own motion calls and how many arguments each pops (FFXDataParser names): playCharMotion 0x5000,
    // playCharMotion2 0x5002, resetMotion 0x5005, playCharMotionPortion 0x501A, playCharMotion3 0x501B,
    // playDefaultCharMotion 0x5032, playCharMotion4 0x503F, playCharMotion5 0x5040
    private static readonly Dictionary<int, int> MOTION_SELF = new() {
        [0x5000] = 1, [0x5002] = 1, [0x5005] = 0, [0x501A] = 5, [0x501B] = 1, [0x5032] = 0, [0x503F] = 1, [0x5040] = 1,
    };

    private static bool quiet(int id) => NOISY.Contains(id) || MOTION_SELF.ContainsKey(id);

    /// <summary>A held worker's own walk/turn (or motion) call: pop its arguments (as the callee would) and skip it.</summary>
    private static bool blocked(int id, nint work, nint stack) {
        if (Atel._director_depth > 0) return false;
        int argc;
        if (NOISY.Contains(id)) {
            if (Atel.held.Count == 0 || !Atel.held.Contains(Atel.worker_index(work))) return false;
            // the script VM expects the callee to have popped its arguments: setDestination / startMotion /
            // startRotation take 3, setRotationTarget1 1, destinationToYaw none
            argc = id switch { 0x0015 or 0x0018 or 0x0019 => 3, 0x0028 => 1, _ => 0 };
        }
        else if (MOTION_SELF.TryGetValue(id, out argc)) {
            if (Atel.motion_held.Count == 0 || !Atel.motion_held.Contains(Atel.worker_index(work))) return false;
        }
        else return false;
        if (stack != 0) *(int*)stack = Math.Max(0, *(int*)stack - argc);
        return true;
    }

    private static bool hook(FhModule owner, int id, int kind, nint offset) {
        string tag = $"{id:X4}.{KIND[kind]}";
        if (kind == 2) {
            d_float? next = null, h = null;
            h = (work, storage, stack) => {
                if (blocked(id, work, stack)) return 0f;
                if (enabled && Atel._director_depth == 0 && (all || !quiet(id))) emit($"ATEL w{Atel.worker_index(work)} {tag}({Atel.format_stack(stack)})");
                next ??= new FhCallHandle<d_float>(new FhCallLocation(offset, 0)).chain_from(h!).fnptr;
                return next!(work, storage, stack);
            };
            _keep.Add(h);
            return new FhCallHandle<d_float>(new FhCallLocation(offset, 0)).hook(owner, h);
        }
        else {
            d_int? next = null, h = null;
            h = (work, storage, stack) => {
                if (blocked(id, work, stack)) return 0;
                Atel.record_camera(id, work, stack);
                if (Atel._director_depth == 0) native_call?.Invoke(id, Atel.worker_index(work));
                if (enabled && Atel._director_depth == 0 && (all || !quiet(id))) emit($"ATEL w{Atel.worker_index(work)} {tag}({Atel.format_stack(stack)})");
                next ??= new FhCallHandle<d_int>(new FhCallLocation(offset, 0)).chain_from(h!).fnptr;
                int r = next!(work, storage, stack);
                if (enabled && Atel._director_depth == 0 && kind == 3 && id is 0x0097 or 0x013B or 0x007D or 0x00FB) log?.Invoke($"ATEL   -> {r}");
                return r;
            };
            _keep.Add(h);
            return new FhCallHandle<d_int>(new FhCallLocation(offset, 0)).hook(owner, h);
        }
    }
}
