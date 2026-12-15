using System.Runtime.InteropServices;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     Side quest runner (docs/quests.md). Quests are data: <c>content/quests/*.json</c> (see <see cref="QuestDef"/>),
///     loaded at start and reloaded when the files change. Each quest is at one stage; the stage's handlers say what
///     happens when the player talks to someone, enters a map, gains an item, finishes a cutscene, wins a boss fight,
///     or when a condition becomes true. Their actions run one at a time on a single queue, waiting for cutscenes,
///     dialogue and fights to finish.
///     <list type="bullet">
///       <item>Talk, scene mode (the default): the NPC's own talk script is skipped (Triggers.intercept) and the
///       handler's actions run, usually a conversation cutscene.</item>
///       <item>Talk, swap mode (<c>lines</c>): the NPC's own script runs but its lines are replaced. Std 0x064
///       (VA 0x857870, "set window text") looks the text up with FUN_0086bf30(text_id); while our hook of 0x064 runs
///       for the quest NPC's worker, the hooked lookup returns the quest line. The window's option word (+0x16:
///       0x0080 page breaks, 0x0N00 choices) is set to match. The actions run once the NPC's script gives control
///       back (Std 0x005D).</item>
///       <item>Game dialogue always starts with {LF}: text before the first {LF} is drawn as a speaker label in a
///       boxless subtitle style, so a leading {LF} is added to quest lines.</item>
///       <item>Items: MsSaveItemUse(item, amount) (VA 0x790550) adds (negative: removes).</item>
///     </list>
/// </summary>
public static unsafe class Quests {
    public static readonly List<QuestDef> all = new();
    public static Action<string>? log;

    public static string dir => ContentDirs.get("quests");

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_atel_fn(nint work, nint storage, nint stack);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate nint d_text(int text_id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_item_add(uint item, int amount);

    private const nint SET_TEXT = 0x457870, TEXT_LOOKUP = 0x46BF30, ITEM_ADD = 0x390550;
    private static d_atel_fn? _h_set_text, _n_set_text;
    private static d_text? _h_lookup, _n_lookup;
    private static d_item_add? _item_add;

    internal static nint _inject;   // while set, the text lookup returns this (quest lines, cutscene dialogue)
    private static readonly Dictionary<string, nint> _encoded = new();

    public static bool install(FhModule owner) {
        _h_set_text = h_set_text; _h_lookup = h_lookup;
        Triggers.fired += on_trigger;
        Triggers.intercept = intercept_talk;
        Cutscenes.ended += on_cutscene_ended;
        AtelTrace.native_call += on_native_call;
        return new FhCallHandle<d_atel_fn>(new FhCallLocation(SET_TEXT, 0)).hook(owner, _h_set_text)
            && new FhCallHandle<d_text>(new FhCallLocation(TEXT_LOOKUP, 0)).hook(owner, _h_lookup);
    }

    public static QuestDef? find(string id) => all.FirstOrDefault(q => q.id == id);

    // ================================================================ loading
    private static readonly Dictionary<string, DateTime> _stamps = new();

    /// <summary>Loads new or changed quest files. Returns how many were (re)loaded.</summary>
    public static int reload() {
        string d = dir;
        if (!Directory.Exists(d)) return 0;
        int n = 0;
        var seen = new HashSet<string>();
        foreach (string f in Directory.GetFiles(d, "*.json")) {
            seen.Add(f);
            DateTime stamp = File.GetLastWriteTimeUtc(f);
            if (_stamps.TryGetValue(f, out var old) && old == stamp) continue;
            _stamps[f] = stamp;
            try {
                var q = JsonSerializer.Deserialize<QuestDef>(File.ReadAllText(f), QuestRuntime.JSON)!;
                if (q.id == "") q.id = Path.GetFileNameWithoutExtension(f);
                q.path = f;
                q.characters = new(q.characters, StringComparer.OrdinalIgnoreCase);
                all.RemoveAll(o => o.id == q.id || o.path == f);
                all.Add(q);
                n++;
                foreach (string p in problems(q)) log?.Invoke($"Quest {q.id}: {p}");
                log?.Invoke($"Quest {q.id}: loaded \"{q.title}\", {q.stages.Count} stages, at stage {q.stage} ({q.current?.id})");
                if (q.stage_lost) log?.Invoke($"Quest {q.id}: the save is at a stage this quest no longer has; it reads as not started");
            }
            catch (Exception e) { log?.Invoke($"quests/{Path.GetFileName(f)}: {e.Message}"); }
        }
        foreach (var gone in all.Where(q => !seen.Contains(q.path)).ToList()) { all.Remove(gone); _stamps.Remove(gone.path); }
        all.Sort((a, b) => a.order != b.order ? a.order.CompareTo(b.order) : string.CompareOrdinal(a.id, b.id));
        return n;
    }

    /// <summary>What the runtime cannot resolve (quest.py checks much more, ahead of time).</summary>
    public static List<string> problems(QuestDef q) {
        var list = new List<string>();
        if (q.stages.Count == 0) list.Add("no stages");
        var ids = new HashSet<string>();
        foreach (var s in q.stages) if (!ids.Add(s.id)) list.Add($"stage '{s.id}' twice");
        foreach (var (name, c) in q.characters) {
            if (c.model != null) list.Add($"{name} uses new model '{c.model}': new models are not drawn yet; {(c.stand_in ?? c.cast ?? "nobody")} plays them");
        }
        foreach (var s in q.stages)
            foreach (var h in s.on) {
                foreach (var a in h.actions) {
                    if (a.@goto != null && q.index_of(a.@goto) < 0) list.Add($"stage {s.id}: goto unknown stage '{a.@goto}'");
                    if (a.cutscene != null && !Cutscenes.all.ContainsKey(a.cutscene)) list.Add($"stage {s.id}: no cutscene '{a.cutscene}'");
                    if (a.fight != null && Bosses.find(a.fight) == null) list.Add($"stage {s.id}: no boss '{a.fight}'");
                }
                if ((h.talk ?? h.touch) is string who && !q.characters.ContainsKey(who)) list.Add($"stage {s.id}: unknown character '{who}'");
            }
        return list;
    }

    /// <summary>Map and worker of a quest character: its own worker, or its cast entry (or stand-in) in the map's stage.</summary>
    public static (string? map, int worker) locate(QuestDef q, string name) {
        if (!q.characters.TryGetValue(name, out var c)) return (null, -2);
        if (c.person != null) return (c.map, QuestPeople.worker(QuestPeople.id(q, name)) ?? -2);   // a new person: learned in game
        if (c.worker is int w) return (c.map, w);
        string? cast = c.stand_in ?? c.cast ?? name;
        if (Cutscenes.stage(c.map) is { } st && st.cast.TryGetValue(cast, out var a)) return (c.map, a.worker);
        return (c.map, -2);
    }

    internal static int stage_index(string quest, string stage) => find(quest)?.index_of(stage) ?? -1;

    private static bool holds(QuestDef q, Cond? c) => c == null || c.test(stage_index);

    /// <summary>A handler may run: its quest is startable (or started), its condition holds, and a "once" has not run.</summary>
    private static bool may_run(QuestDef q, QuestHandler h) =>
        (q.stage > 0 || holds(q, q.requires)) && holds(q, h.cond) && !(h.once && ModSave.flag(once_key(q, h)));

    private static string once_key(QuestDef q, QuestHandler h) {
        var s = q.current!;
        return $"{q.id}.once.{s.id}.{s.on.IndexOf(h)}";
    }

    // ================================================================ action queue
    private sealed class Job {
        public required QuestDef quest;
        public required List<QuestAction> actions;
        public required string why;
        public int next;
        public Func<bool>? waiting;            // the current action holds the queue until this returns true
        public bool abort;                     // stop this list (a fight not won)
    }

    private static readonly LinkedList<Job> _jobs = new();
    public static bool busy => _jobs.Count > 0;
    /// <summary>A swap-mode talk is under way, or its actions wait for the NPC's script to give control back.</summary>
    public static bool talking => _swap != null || _after_talk != null;
    public static string? running => _jobs.First?.Value is { } j ? $"{j.quest.id}: {j.why} (action {j.next}/{j.actions.Count})" : null;

    private static void run(QuestDef q, QuestHandler h, string why) {
        if (h.once) ModSave.set_flag(once_key(q, h));
        enqueue(q, h.actions, $"{q.current?.id}: {why}");
    }

    private static void enqueue(QuestDef q, List<QuestAction> actions, string why, bool first = false) {
        if (actions.Count == 0) return;
        var job = new Job { quest = q, actions = actions, why = why };
        if (first) _jobs.AddFirst(job); else _jobs.AddLast(job);
        log?.Invoke($"Quest {q.id}: {why} -> {actions.Count} action(s)");
    }

    /// <summary>After a save was loaded: quests whose saved stage no longer exists.</summary>
    public static void after_load() {
        foreach (var q in all.Where(q => q.stage_lost))
            log?.Invoke($"Quest {q.id}: the save is at a stage this quest no longer has; it reads as not started");
    }

    /// <summary>Drops pending actions (a load, a return to title).</summary>
    public static void clear(string why) {
        if (_jobs.Count > 0) log?.Invoke($"Quests: {_jobs.Count} pending action list(s) dropped ({why})");
        _jobs.Clear();
        _swap = null;
        _after_talk = null;
        _when_state.Clear();
        _enter_check_at = 0;
    }

    /// <summary>Drops one quest's queued actions and talk state (its reset).</summary>
    private static void forget(string quest, string why) {
        int n = 0;
        for (var node = _jobs.First; node != null; ) {
            var next = node.Next;
            if (node.Value.quest.id == quest) { _jobs.Remove(node); n++; }
            node = next;
        }
        if (n > 0) log?.Invoke($"Quest {quest}: {n} pending action list(s) dropped ({why})");
        if (_swap?.quest.id == quest) _swap = null;
        if (_after_talk?.s.quest.id == quest) _after_talk = null;
        _when_state.RemoveWhere(k => k.StartsWith(quest + "|"));
    }

    private static void step_jobs() {
        for (int guard = 0; guard < 32 && _jobs.First is { } node; guard++) {
            var j = node.Value;
            if (j.waiting != null) {
                bool done;
                try { done = j.waiting(); }
                catch (Exception e) { log?.Invoke($"Quest {j.quest.id}: wait failed ({e.Message})"); done = true; }
                if (!done) return;
                j.waiting = null;
            }
            if (j.abort || j.next >= j.actions.Count) { _jobs.Remove(node); continue; }
            var a = j.actions[j.next++];
            if (!holds(j.quest, a.cond)) continue;
            try { act(j, a); }
            catch (Exception e) { log?.Invoke($"Quest {j.quest.id}: {a.describe()} failed: {e.Message}"); }
            if (j.waiting != null) return;   // blocking action: the next frame checks it
        }
    }

    private static void act(Job j, QuestAction a) {
        var q = j.quest;
        log?.Invoke($"Quest {q.id}: {a.describe()}");
        if (a.cutscene is string cs) {
            Cutscenes.reload();
            if (!Cutscenes.play(cs)) return;
            j.waiting = () => Cutscenes.current != cs;
        }
        else if (a.message is string text) {
            var m = new Cutscene { id = $"_{q.id}_message", map = Triggers.event_name, lock_control = true,
                tracks = new() { ["dialogue"] = [new CutsceneKey { text = text, speaker = a.speaker, voice = a.voice }] } };
            if (!Cutscenes.play(m)) return;
            j.waiting = () => Cutscenes.current != m.id;
        }
        else if (a.@goto is string to) goto_stage(q, to);
        else if (a.give is int gi) item_add(gi, Math.Max(a.count, 1));
        else if (a.take is int ti) item_add(ti, -Math.Min(Math.Max(a.count, 1), QuestRuntime.item_count(ti)));
        else if (a.gil is int g) {
            SaveData* save = Globals.save_data;
            if (save != null) save->gil = (uint)Math.Clamp((long)save->gil + g, 0, 999_999_999);
        }
        else if (a.set is string sk) ModSave.set(sk, a.value ?? 1);
        else if (a.clear is string ck) ModSave.set(ck, 0);
        else if (a.add is string ak) ModSave.add(ak, a.value ?? 1);
        else if (a.wait is int frames) { int left = frames; j.waiting = () => --left <= 0; }
        else if (a.warp is string place) {
            // the next scene init, then a second and a half for the map's own setup (workers, the event id, the fade
            // in), so the actions after it find the new map ready; give up after 30 s
            int before = Maps.scenes, left = 30 * 30, settle = 45;
            if (!Maps.warp(place, a.entrance)) { j.abort = true; return; }
            j.waiting = () => {
                if (--left <= 0) { log?.Invoke($"Quest {q.id}: warp to {place}: no new scene after 30 s"); return true; }
                return Maps.scenes != before && !Triggers.in_battle && --settle <= 0;
            };
        }
        else if (a.log != null) { }
        else if (a.fight is string boss) {
            var fight = Bosses.start(boss);
            if (fight == null) { j.abort = true; return; }
            j.waiting = () => {
                if (!fight.over) return false;
                if (!fight.won) { j.abort = true; log?.Invoke($"Quest {q.id}: fight {boss} {fight.result}; the rest of '{j.why}' is skipped"); }
                return true;
            };
        }
    }

    private static void item_add(int item, int amount) {
        if (amount == 0) return;
        _item_add ??= new FhCallHandle<d_item_add>(new FhCallLocation(ITEM_ADD, 0)).fnptr;
        int before = QuestRuntime.item_count(item);
        _item_add!((uint)item, amount);
        log?.Invoke($"Quests: item 0x{item:X4} {amount:+#;-#} ({before} -> {QuestRuntime.item_count(item)})");
    }

    /// <summary>Moves a quest to a stage: completes it (rewards) or runs the stage's "begin" handlers.</summary>
    public static void goto_stage(QuestDef q, string stage_id) {
        int i = q.index_of(stage_id);
        if (i < 0) { log?.Invoke($"Quest {q.id}: no stage '{stage_id}'"); return; }
        int from = q.stage;
        q.save_stage(i);
        _when_state.RemoveWhere(k => k.StartsWith(q.id + "|"));
        var s = q.stages[i];
        log?.Invoke($"Quest {q.id}: stage {q.stages[from].id} -> {s.id}{(s.complete ? " (complete)" : s.failed ? " (failed)" : "")}");
        if (s.complete) enqueue(q, q.rewards, "rewards");
        foreach (var h in s.on.Where(h => h.begin && may_run(q, h))) run(q, h, "begin");
    }

    // ================================================================ events
    private static IEnumerable<(QuestDef q, QuestHandler h)> handlers() {
        foreach (var q in all) {
            if (q.current is not { } s || s.complete || s.failed) continue;
            foreach (var h in s.on) yield return (q, h);
        }
    }

    private static bool is_character(QuestDef q, string name, string evt, int worker) {
        var (map, w) = locate(q, name);
        return w == worker && (map == null || string.Equals(map, evt, StringComparison.OrdinalIgnoreCase));
    }

    /// <summary>Before the NPC's own talk script: a scene-mode talk handler takes the interaction over.</summary>
    private static bool intercept_talk(int worker, int kind) {
        if (kind is not (0 or 1) || busy || Cutscenes.playing) return false;
        string evt = Triggers.event_name;
        foreach (var (q, h) in handlers()) {
            if (h.talk == null || h.lines != null || !is_character(q, h.talk, evt, worker) || !may_run(q, h)) continue;
            run(q, h, $"talk {h.talk}");
            return true;
        }
        return false;
    }

    private static void on_trigger(Trigger t) {
        switch (t.kind) {
            case TriggerKind.Interact when t.b is 0 or 1:   // swap mode: the NPC's own talk is under way
                if (busy || Cutscenes.playing) return;
                foreach (var (q, h) in handlers()) {
                    if (h.talk == null || h.lines == null || !is_character(q, h.talk, t.evt, t.a) || !may_run(q, h)) continue;
                    _swap = new Swap { quest = q, handler = h, worker = t.a, started = Environment.TickCount64 };
                    log?.Invoke($"Quest {q.id}: talking to {t.evt} worker {t.a} at stage {q.current?.id}, {h.lines.Length} line(s)");
                    return;
                }
                break;
            case TriggerKind.Interact when t.b == 3:
                foreach (var (q, h) in handlers().ToList())
                    if (h.touch != null && is_character(q, h.touch, t.evt, t.a) && may_run(q, h)) run(q, h, $"touch {h.touch}");
                break;
            case TriggerKind.MapEntered:
                _map = t.evt;                    // checked again below: the event id may follow a few frames later
                _enter_check_at = _frame + 30;
                break;
            case TriggerKind.MapLeft: {
                string left = t.text != "" ? t.text : _map;
                foreach (var (q, h) in handlers().ToList())
                    if (h.leave != null && string.Equals(h.leave, left, StringComparison.OrdinalIgnoreCase) && may_run(q, h)) run(q, h, $"leave {h.leave}");
                break;
            }
            case TriggerKind.ItemGained:
                foreach (var (q, h) in handlers().ToList())
                    if (h.item == t.a && may_run(q, h)) run(q, h, $"item 0x{t.a:X4}");
                break;
            case TriggerKind.TreasureOpened:
                foreach (var (q, h) in handlers().ToList())
                    if (h.treasure == t.a && may_run(q, h)) run(q, h, $"treasure {t.a}");
                break;
        }
    }

    private static void on_cutscene_ended(string id, string why) {
        if (why != "ended") return;   // stopped, replaced or failed: it has not finished
        foreach (var (q, h) in handlers().ToList())
            if (h.cutscene_end == id && may_run(q, h)) run(q, h, $"cutscene_end {id}");
    }

    private static ulong _enter_check_at;
    private static string _map = "";

    private static void check_enter() {
        _enter_check_at = 0;
        string evt = Triggers.event_name;
        _map = evt;
        foreach (var (q, h) in handlers().ToList())
            if (h.enter != null && string.Equals(h.enter, evt, StringComparison.OrdinalIgnoreCase) && may_run(q, h)) run(q, h, $"enter {evt}");
    }

    // "when" handlers fire as their condition turns true (once per stage visit while it stays true)
    private static readonly HashSet<string> _when_state = new();

    private static void poll_when() {
        if (busy || Cutscenes.playing || Triggers.in_battle) return;
        Vector3? player = null;
        foreach (var (q, h) in handlers().ToList()) {
            if (h.when == null && h.near == null) continue;
            string key = $"{q.id}|{q.stage}|{q.current!.on.IndexOf(h)}";
            bool now = (h.when == null || holds(q, h.when)) && (h.near == null || is_near(h.near, h.radius, ref player)) && may_run(q, h);
            if (now && _when_state.Add(key)) run(q, h, h.near != null ? $"near {h.near}" : "when");
            else if (!now) _when_state.Remove(key);
        }
    }

    private static bool is_near(string mark, float radius, ref Vector3? player) {
        if (Cutscenes.stage(Triggers.event_name) is not { } st || !st.marks.TryGetValue(mark, out var m)) return false;
        if (player == null) {
            Actor* a = Globals.actors;   // actor slot 0: the party leader
            if (a == null || !GameAddrs.actor_in_use(a)) return false;
            player = Cutscenes.pos_of(a);
        }
        var p = player.Value;
        return new Vector2(p.X - m.pos[0], p.Z - m.pos[2]).Length() <= radius;
    }

    // ================================================================ swap mode (the NPC's own talk, our lines)
    private sealed class Swap {
        public required QuestDef quest;
        public required QuestHandler handler;
        public required int worker;
        public int line;
        public long started;
    }

    private static Swap? _swap;
    private static (Swap s, long at)? _after_talk;   // lines said: actions wait for the NPC's script to give control back

    private static int h_set_text(nint work, nint storage, nint stack) {
        _n_set_text ??= new FhCallHandle<d_atel_fn>(new FhCallLocation(SET_TEXT, 0)).chain_from(_h_set_text!).fnptr;
        if (AtelTrace.enabled) log?.Invoke($"ATEL w{Atel.worker_index(work)} 0064.reti({Atel.format_stack(stack)})");
        var a = _swap;
        if (a != null && Environment.TickCount64 - a.started > 20000) {   // the NPC never spoke (shop, cutscene...)
            log?.Invoke($"Quest {a.quest.id}: no dialogue from the NPC, cancelled");
            _swap = a = null;
        }
        string[] lines = a?.handler.lines ?? [];
        bool ours = a != null && work != 0 && *(ushort*)(work + 0x2E) == a.worker && a.line < lines.Length;
        if (!ours) {
            _last_lookup = 0;
            int r = _n_set_text!(work, storage, stack);
            if (_inject == 0) Subtitles.text_set(Atel.worker_index(work), _last_lookup);   // not a line of ours
            return r;
        }

        if (a!.line == 0 && a.handler.once && a.quest.current?.on.Contains(a.handler) == true) ModSave.set_flag(once_key(a.quest, a.handler));
        nint text = _inject = encoded(lines[a.line]);
        int result;
        try { result = _n_set_text!(work, storage, stack); }
        finally { _inject = 0; }
        set_options(text, lines[a.line].Contains("{BREAK}") ? (ushort)0x0080 : (ushort)0);
        a.line++;
        if (a.line == lines.Length) { _swap = null; _after_talk = (a, Environment.TickCount64); }
        return result;
    }

    private static nint h_lookup(int text_id) {
        _n_lookup ??= new FhCallHandle<d_text>(new FhCallLocation(TEXT_LOOKUP, 0)).chain_from(_h_lookup!).fnptr;
        nint original = _n_lookup!(text_id);   // keep its side effects (current text id, voice lookup)
        _last_lookup = original;
        return _inject != 0 ? _inject : original;
    }

    private static nint _last_lookup;   // what the game's lookup returned during the last set-text call

    private static bool _talk_over;

    private static void on_native_call(int id, int worker) {
        if (id == 0x005D && _after_talk is { } t && t.s.worker == worker) _talk_over = true;
    }

    private static void check_after_talk() {
        if (_after_talk is not { } t) return;
        // the NPC's script hands control back with Std 0x005D; if it never does, go on after two minutes
        if (!_talk_over && Environment.TickCount64 - t.at < 120_000) return;
        _talk_over = false;
        _after_talk = null;
        run(t.s.quest, t.s.handler, $"talk {t.s.handler.talk} (after the NPC's lines)");
    }

    /// <summary>
    ///     The window's option word (+0x16) is copied from the original line's text table entry: 0x0080 when the
    ///     text has page breaks ({BREAK}), 0x0N00 for N choices. Set it to match the quest line instead.
    /// </summary>
    internal static void set_options(nint text, ushort options) {
        int group = *FhUtil.ptr_at<sbyte>(MES_GROUP);
        for (int i = 0; i < 8; i++) {
            byte* w = FhUtil.ptr_at<byte>(MES_WIN + (group * 8 + i) * 0x2C);
            if (*(nint*)(w + 8) != text) continue;
            ushort opt = *(ushort*)(w + 0x16);
            if (opt != options) { *(ushort*)(w + 0x16) = options; log?.Invoke($"Quest: window {group}:{i} options 0x{opt:X4} -> 0x{options:X4}"); }
        }
    }

    internal static nint encoded(string text) {
        if (_encoded.TryGetValue(text, out nint p)) return p;
        string body = text.StartsWith("{LF}") || text.StartsWith("{TIME") ? text : "{LF}" + text;
        byte[] utf8 = System.Text.Encoding.UTF8.GetBytes(body);
        int size = utf8.Length * 4 + 16;
        byte* buf = (byte*)NativeMemory.AllocZeroed((nuint)size);
        FhEncoding.encode(utf8, new Span<byte>(buf, size - 1), FhLangId.English, FhGameId.FFX);
        return _encoded[text] = (nint)buf;
    }

    private const nint MES_WIN = 0xF26D70, MES_GROUP = 0xF26B82;   // module offsets: window array (stride 0x2C), group byte

    // ================================================================ per frame
    private static ulong _frame;
    private static readonly string _cmd_file =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_quest.cmd");

    /// <summary>Call from PostUpdate, after Triggers.update.</summary>
    public static void update() {
        _frame++;
        if (_frame == 2) { Bosses.reload(); Maps.reload(); reload(); }
        Maps.update();
        Npcs.update();
        QuestPeople.update();
        check_after_talk();
        if (_enter_check_at != 0 && _frame >= _enter_check_at) check_enter();
        step_jobs();
        if (_frame % 15 == 0) poll_when();
        if (_frame % 60 == 0 && !busy) { Bosses.reload(); reload(); }   // hot reload
        Bosses.update();
        if (_frame % 30 == 0 && File.Exists(_cmd_file)) run_commands();
    }

    // ---- automation: a command file (fahrenheit/ffxo_quest.cmd) read every 30 updates, then deleted ----
    private static void run_commands() {
        string[] lines;
        try { lines = File.ReadAllLines(_cmd_file); File.Delete(_cmd_file); }
        catch (IOException) { return; }
        foreach (string raw in lines) {
            string l = raw.Trim();
            try { command(l); }
            catch (Exception e) { log?.Invoke($"Quest cmd: {l} failed: {e.Message}"); }
        }
    }

    private static void command(string l) {
        string[] p = l.Split(' ', StringSplitOptions.RemoveEmptyEntries);
        if (p.Length == 0) return;
        switch (p[0]) {
            case "reset" when p.Length == 1:   // all quests back to "not started"
                foreach (var q in all) q.save_stage(0);
                clear("reset");
                log?.Invoke("Quest cmd: all quests reset to stage 0");
                return;
            case "reset":   // "reset <quest>": one quest, and its own save values ("<quest>.*")
                if (find(p[1]) is { } rq) {
                    rq.save_stage(0);
                    foreach (string k in ModSave.values.Keys.Where(k => k.StartsWith(rq.id + ".")).ToList()) ModSave.set(k, 0);
                    forget(rq.id, "reset");
                    log?.Invoke($"Quest cmd: {rq.id} reset");
                }
                return;
            case "stage" when p.Length == 3:   // "stage <quest> <stage id or index>": jump (runs rewards / begin handlers)
                if (find(p[1]) is { } sq) {
                    string sid = int.TryParse(p[2], out int si) && si >= 0 && si < sq.stages.Count ? sq.stages[si].id : p[2];
                    goto_stage(sq, sid);
                }
                log?.Invoke($"Quest cmd: {l}");
                return;
            case "quests":   // every quest's state and what its stage listens for
                foreach (var q in all)
                    log?.Invoke($"Quest {q.id} \"{q.title}\": stage {q.stage} {q.current?.id} ({(q.complete ? (q.failed ? "failed" : "complete") : q.active ? "active" : "not started")}); " +
                                $"listens: {string.Join(", ", q.current?.on.Select(h => h.describe()) ?? [])}");
                log?.Invoke($"Quests: {(running ?? "idle")}");
                return;
            case "fight" when p.Length == 2: Bosses.start(p[1]); return;   // start a boss fight now
            case "battle" when p.Length == 2: Bosses.start_encounter(p[1]); return;   // start any fight now ("nagi00:3")
            case "btltable" when p.Length == 2: Maps.log_table(p[1]); return;   // the live encounter table's bytes for a field
            case "encounter" when p.Length >= 2 && int.TryParse(p[1], out int eg):   // "encounter <group> [distance]": the game's random battle check
                Bosses.test_encounter(eg, p.Length > 2 && float.TryParse(p[2], System.Globalization.CultureInfo.InvariantCulture, out float ed) ? ed : 5000f);
                return;
            case "talk" when p.Length >= 2: {   // "talk <worker or quest character> [kind]": as if the player talked to them
                int w = int.TryParse(p[1], out int n) ? n : all.Select(q => locate(q, p[1]).worker).FirstOrDefault(x => x >= 0, -1);
                if (w < 0) { log?.Invoke($"Quest cmd: no worker for '{p[1]}'"); return; }
                int r = Triggers.interact(w, p.Length > 2 ? int.Parse(p[2]) : 0);
                log?.Invoke($"Quest cmd: talk worker {w} -> {r}");
                return;
            }
            case "battles": Bosses.list_fields(p.Length > 1 ? p[1] : null); return;   // btl.bin fields, groups, formations
            case "atel": {   // "atel <id hex> <worker> [args]": call a script function (1.5 = float)
                int id = Convert.ToInt32(p[1], 16), w = int.Parse(p[2]);
                var inv = System.Globalization.CultureInfo.InvariantCulture;
                var args = p.Skip(3).Select(x => x.Contains('.') ? (Atel.Arg)float.Parse(x, inv) : (Atel.Arg)int.Parse(x)).ToArray();
                nint work = Atel.worker(w);
                int r = Atel.call(id, work, args);
                log?.Invoke($"Quest cmd: {l} -> {r} (worker {w} = {work:X}; {Atel.describe(id)})");
                return;
            }
            case "walkmesh": Walkmesh.reload(); return;   // read the map's floor again and log it
            case "spawn" when p.Length >= 2: {   // EXPERIMENT "spawn <model hex> [x y z]": an actor of no event worker
                int model = Convert.ToInt32(p[1], 16);
                Vector3 at;
                if (p.Length >= 5) at = new(float.Parse(p[2], System.Globalization.CultureInfo.InvariantCulture), float.Parse(p[3], System.Globalization.CultureInfo.InvariantCulture), float.Parse(p[4], System.Globalization.CultureInfo.InvariantCulture));
                else {   // beside the party leader (actor slot 0)
                    Actor* lead = Globals.actors;
                    if (lead == null || !GameAddrs.actor_in_use(lead)) { log?.Invoke("Quest cmd: no party leader; give x y z"); return; }
                    at = Cutscenes.pos_of(lead) + new Vector3(12, 0, 0);
                }
                Npcs.spawn(model, at);
                return;
            }
            case "despawn": Npcs.despawn_all(); return;
            case "people": log?.Invoke($"Quest cmd: {QuestPeople.describe()}"); return;   // new quest people of this scene
            case "subtitles" when p.Length == 2:   // "subtitles on|off": the Settings screen's Subtitles row
                Subtitles.set(p[1] == "on"); log?.Invoke($"Quest cmd: subtitles {(Subtitles.shown ? "on" : "off")}, {Subtitles.hidden_count} line(s) hidden so far"); return;
            case "testmesh" when p.Length == 2:   // "testmesh on|off|here|follow": the A2 test box beside Tidus
                log?.Invoke($"Quest cmd: {RenderHook.command(p[1])}"); return;
            case "replace" when p.Length == 2:   // "replace on|off": A3, Tidus drawn by our own skinned model
                log?.Invoke($"Quest cmd: {RenderHook.replace_command(p[1])}"); return;
            case "physics":   // "physics [on|off | reset | debug on|off | wind x y z | <group> <setting> <value>]": A5, hair and cloth
                log?.Invoke($"Quest cmd: {RenderHook.physics_command(p[1..])}"); return;
            case "face":   // "face [mirror on|off | blink game|auto|always | look off|camera | look actor <slot> | ...]": A6, eyes and look-at
                log?.Invoke($"Quest cmd: {RenderHook.face_command(p[1..])}"); return;
            case "shade":   // "shade [<setting> <value> | view <name> | dump | reset]": A4, how our models are shaded
                log?.Invoke($"Quest cmd: {RenderHook.shade_command(p[1..])}"); return;
            case "files" when p.Length == 2:   // "files on|off": log every map and event file the game opens
                Maps.trace_files = p[1] == "on"; log?.Invoke($"Quest cmd: file trace {(Maps.trace_files ? "on" : "off")}"); return;
            case "maps": Maps.reload(); log?.Invoke($"Quest cmd: {Maps.describe()}"); return;
            case "warp" when p.Length >= 2:   // "warp <location or event name> [entrance]"
                Maps.warp(p[1], p.Length > 2 && int.TryParse(p[2], out int ent) ? ent : 0);
                return;
            case "where" when p.Length == 2 && int.TryParse(p[1], out int ww): {   // "where <worker>": its actor's position
                Actor* a = Atel.actor_of(Atel.worker(ww));
                log?.Invoke(a == null ? $"Quest cmd: worker {ww} has no actor"
                                      : $"Quest cmd: worker {ww} (chr {a->chr_id}) at {Cutscenes.pos_of(a):0.0}");
                return;
            }
            case "motions" when p.Length == 2 && int.TryParse(p[1], out int wi): {   // the actor's chr, motion, loadable motions
                Actor* a = Atel.actor_of(Atel.worker(wi));
                if (a == null) { log?.Invoke($"Quest cmd: worker {wi} has no actor"); return; }
                var ids = Motions.available(a);
                log?.Invoke($"Quest cmd: worker {wi} chr {a->chr_id} plays {Motions.hex(Motions.current(a))}; owners {string.Join(",", Motions.owners(a))}; {ids.Count} motions: {string.Join(" ", ids.Select(Motions.hex))}");
                return;
            }
            case "cs" when p.Length > 2 && p[1] == "try": {   // "cs try {key json}": play one key now
                var key = JsonSerializer.Deserialize<CutsceneKey>(l[7..], Cutscene.JSON)!;
                key.t = 0;
                Cutscenes.play(new Cutscene { id = "_try", map = Triggers.event_name, lock_control = false,
                    tracks = new() { ["try"] = [key, new CutsceneKey { t = 1 }] } });
                return;
            }
            case "cs" when p.Length == 2:   // "cs <id>" plays a cutscene (files reloaded first), "cs stop"
                if (p[1] == "stop") Cutscenes.stop();
                else { Cutscenes.reload(); Cutscenes.play(p[1]); }
                return;
            case "trace" when p.Length == 2:   // "trace on|off|all": log the ATEL calls in AtelTrace.IDS
                AtelTrace.enabled = p[1] != "off";
                AtelTrace.all = p[1] == "all";
                log?.Invoke($"Quest cmd: {l}");
                return;
            case "enc" when p.Length == 2 && int.TryParse(p[1], out int enc):   // "enc 0|1|2": live encounter level
                GameSettings.encounter_level = enc;
                log?.Invoke($"Quest cmd: {l}");
                return;
            case "set" when p.Length >= 2:   // "set <key> [value]": a save value
                ModSave.set(p[1], p.Length > 2 ? int.Parse(p[2]) : 1);
                log?.Invoke($"Quest cmd: {l}");
                return;
        }
        log?.Invoke($"Quest cmd: unknown '{l}'");
    }

    public static string describe(QuestDef q) =>
        q.failed ? "failed" : q.complete ? "complete" : q.stage == 0 ? "not started" : $"stage {q.stage} ({q.current?.id})";
}
