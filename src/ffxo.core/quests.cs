using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>One step of a quest: what an NPC says while the quest is at <see cref="stage"/>, and what happens after.</summary>
public sealed class QuestStep {
    public required int stage;                  // quest stage this step applies to (0 = not started)
    public string objective = "";               // quest log: what to do while the quest is at this stage
    public required string[] lines;             // replaces the NPC's lines, in order: {LF} line break, {BREAK}{LF} new page.
                                                // A leading {LF} is added: game dialogue always starts with one (text
                                                // before it is drawn as a speaker label, "Name: ...", without a box)
    public int next_stage;                      // stage after the last line
    public (int item, int count)[] give = [];   // items given after the last line
    public string? cutscene;                    // played once the NPC's talk has ended (content/cutscenes/<id>.json)
}

/// <summary>A quest started and advanced by talking to one existing NPC (plan milestone B2).</summary>
public sealed class Quest {
    public required string id;                  // key in the mod save block ("quest.<id>")
    public required string title;
    public required string evt;                 // the NPC's event (map script) name, e.g. "nagi0000"
    public required int worker;                 // the NPC's worker index in that event (set; the inspector can rebind)
    public required QuestStep[] steps;
    public int final_stage;                     // stage at which the quest counts as complete
    public string summary = "";                 // quest log: shown once the quest is complete

    public bool active => stage > 0 && stage < final_stage;
    public bool complete => stage >= final_stage;
    public string objective => steps.FirstOrDefault(s => s.stage == stage)?.objective ?? "";

    public string key => $"quest.{id}";
    public int stage => ModSave.stage(key);
}

/// <summary>
///     Quest runner. When the player talks to a quest NPC (Triggers: Interact, kind talk/scout), the NPC's own
///     script still runs, but the text of its next lines is replaced with the quest's. That keeps the game's
///     native dialogue box, placement and pacing.
///     <list type="bullet">
///       <item>Script function Std 0x064 (VA 0x857870, "set window text": pops window and text id) looks the text
///       up with FUN_0086bf30(text_id) (cdecl, returns the encoded text) and stores it in the message window
///       (+8 / +0xC). While our hook of 0x064 runs for the quest NPC's worker, the hooked lookup returns the quest
///       line instead. The window's option word (+0x16: 0x0080 page breaks, 0x0N00 choices) is set to match.</item>
///       <item>Game dialogue always starts with {LF}: text before the first {LF} is drawn as a speaker label in a
///       boxless subtitle style, so a leading {LF} is added to quest lines.</item>
///       <item>Items are given with MsSaveItemUse(item, +count) (VA 0x790550), which adds to the inventory.</item>
///     </list>
/// </summary>
public static unsafe class Quests {
    public static readonly List<Quest> all = new();
    public static Action<string>? log;

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_atel_fn(nint work, nint storage, nint stack);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate nint d_text(int text_id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_item_add(uint item, int amount);

    private const nint SET_TEXT = 0x457870, TEXT_LOOKUP = 0x46BF30, ITEM_ADD = 0x390550;
    private static d_atel_fn? _h_set_text, _n_set_text;
    private static d_text? _h_lookup, _n_lookup;
    private static d_item_add? _item_add;

    private sealed class Active {
        public required Quest quest;
        public required QuestStep step;
        public int line;
        public long started;
    }

    private static Active? _active;
    internal static nint _inject;   // while set, the text lookup returns this (quest lines, cutscene dialogue)
    private static readonly Dictionary<string, nint> _encoded = new();

    public static bool install(FhModule owner) {
        _h_set_text = h_set_text; _h_lookup = h_lookup;
        Triggers.fired += on_trigger;
        AtelTrace.native_call += on_native_call;
        return new FhCallHandle<d_atel_fn>(new FhCallLocation(SET_TEXT, 0)).hook(owner, _h_set_text)
            && new FhCallHandle<d_text>(new FhCallLocation(TEXT_LOOKUP, 0)).hook(owner, _h_lookup);
    }

    public static void add(Quest q) => all.Add(q);

    private static void on_trigger(Trigger t) {
        if (t.kind != TriggerKind.Interact || t.b is not (0 or 1)) return;
        foreach (var q in all) {
            if (q.evt != t.evt || q.worker != t.a) continue;
            var step = q.steps.FirstOrDefault(s => s.stage == q.stage);
            if (step == null) continue;   // nothing to say at this stage: the NPC talks as usual
            _active = new Active { quest = q, step = step, started = Environment.TickCount64 };
            log?.Invoke($"Quest {q.id}: talking to {q.evt} worker {q.worker} at stage {q.stage}, {step.lines.Length} line(s)");
            return;
        }
    }

    private static int h_set_text(nint work, nint storage, nint stack) {
        _n_set_text ??= new FhCallHandle<d_atel_fn>(new FhCallLocation(SET_TEXT, 0)).chain_from(_h_set_text!).fnptr;
        if (AtelTrace.enabled) log?.Invoke($"ATEL w{Atel.worker_index(work)} 0064.reti({Atel.format_stack(stack)})");
        var a = _active;
        if (a != null && Environment.TickCount64 - a.started > 20000) {   // the NPC never spoke (shop, cutscene...)
            log?.Invoke($"Quest {a.quest.id}: no dialogue from the NPC, cancelled");
            _active = a = null;
        }
        bool ours = a != null && work != 0 && *(ushort*)(work + 0x2E) == a.quest.worker && a.line < a.step.lines.Length;
        if (!ours) return _n_set_text!(work, storage, stack);

        nint text = _inject = encoded(a!.step.lines[a.line]);
        int result;
        try { result = _n_set_text!(work, storage, stack); }
        finally { _inject = 0; }
        set_options(text, a.step.lines[a.line].Contains("{BREAK}") ? (ushort)0x0080 : (ushort)0);
        a.line++;
        if (a.line == a.step.lines.Length) finish(a);
        return result;
    }

    private static nint h_lookup(int text_id) {
        _n_lookup ??= new FhCallHandle<d_text>(new FhCallLocation(TEXT_LOOKUP, 0)).chain_from(_h_lookup!).fnptr;
        nint original = _n_lookup!(text_id);   // keep its side effects (current text id, voice lookup)
        return _inject != 0 ? _inject : original;
    }

    // a cutscene waiting for the quest NPC's talk to end: the NPC's script gives control back (Std 0x005D) last
    private static (string id, int worker)? _cutscene_after_talk;
    private static bool _cutscene_ready;

    private static void on_native_call(int id, int worker) {
        if (id == 0x005D && _cutscene_after_talk is { } c && c.worker == worker) _cutscene_ready = true;
    }

    private static void finish(Active a) {
        _active = null;
        if (a.step.cutscene != null) _cutscene_after_talk = (a.step.cutscene, a.quest.worker);
        _item_add ??= new FhCallHandle<d_item_add>(new FhCallLocation(ITEM_ADD, 0)).fnptr;
        foreach (var (item, count) in a.step.give) {
            _item_add!((uint)item, count);
            log?.Invoke($"Quest {a.quest.id}: gave item 0x{item:X4} x{count}");
        }
        ModSave.set_stage(a.quest.key, a.step.next_stage);
        log?.Invoke($"Quest {a.quest.id}: stage {a.step.stage} -> {a.step.next_stage}");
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

    // ---- automation: a command file (fahrenheit/ffxo_quest.cmd) read every 30 updates, then deleted ----
    private static ulong _frame;
    private static readonly string _cmd_file =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_quest.cmd");

    /// <summary>Call from PostUpdate.</summary>
    public static void update() {
        _frame++;
        if (_cutscene_ready && _cutscene_after_talk is { } c) {   // the talk has ended: play on the next frame
            _cutscene_ready = false;
            _cutscene_after_talk = null;
            Cutscenes.reload();
            Cutscenes.play(c.id);
        }
        if (_frame % 30 == 0 && File.Exists(_cmd_file)) run_commands();
    }

    private static void run_commands() {
        string[] lines;
        try { lines = File.ReadAllLines(_cmd_file); File.Delete(_cmd_file); }
        catch (IOException) { return; }
        foreach (string raw in lines) {
            string l = raw.Trim();
            if (l == "reset") {   // all quests back to "not started"
                foreach (var q in all) ModSave.set_stage(q.key, 0);
                log?.Invoke("Quest cmd: all quests reset to stage 0");
            }
            else if (l.StartsWith("atel ")) {   // "atel <id hex> <worker> [args]": call a script function (1.5 = float)
                string[] p = l.Split(' ', StringSplitOptions.RemoveEmptyEntries);
                try {
                    int id = Convert.ToInt32(p[1], 16), w = int.Parse(p[2]);
                    var inv = System.Globalization.CultureInfo.InvariantCulture;
                    var args = p.Skip(3).Select(x => x.Contains('.') ? (Atel.Arg)float.Parse(x, inv) : (Atel.Arg)int.Parse(x)).ToArray();
                    nint work = Atel.worker(w);
                    int r = Atel.call(id, work, args);
                    log?.Invoke($"Quest cmd: {l} -> {r} (worker {w} = {work:X}; {Atel.describe(id)})");
                }
                catch (Exception e) { log?.Invoke($"Quest cmd: {l} failed: {e.Message}"); }
            }
            else if (l == "walkmesh") Walkmesh.reload();   // read the map's floor again and log it
            else if (l.StartsWith("cs try ")) {   // "cs try {key json}": play one key now (actor names from the map's stage)
                try {
                    var key = System.Text.Json.JsonSerializer.Deserialize<CutsceneKey>(l[7..], Cutscene.JSON)!;
                    key.t = 0;
                    Cutscenes.play(new Cutscene { id = "_try", map = Triggers.event_name, lock_control = false,
                        tracks = new() { ["try"] = [key, new CutsceneKey { t = 1 }] } });
                }
                catch (Exception e) { log?.Invoke($"Quest cmd: cs try: {e.Message}"); }
            }
            else if (l.StartsWith("motions ")) {   // "motions <worker>": the actor's chr, playing motion and loadable motions
                if (int.TryParse(l[8..].Trim(), out int wi)) {
                    Actor* a = Atel.actor_of(Atel.worker(wi));
                    if (a == null) log?.Invoke($"Quest cmd: worker {wi} has no actor");
                    else {
                        var ids = Motions.available(a);
                        log?.Invoke($"Quest cmd: worker {wi} chr {a->chr_id} plays {Motions.hex(Motions.current(a))}; owners {string.Join(",", Motions.owners(a))}; {ids.Count} motions: {string.Join(" ", ids.Select(Motions.hex))}");
                    }
                }
            }
            else if (l.StartsWith("cs ")) {   // "cs <id>" plays a cutscene (files reloaded first), "cs stop"
                string id = l[3..].Trim();
                if (id == "stop") Cutscenes.stop();
                else { Cutscenes.reload(); Cutscenes.play(id); }
            }
            else if (l is "trace on" or "trace off" or "trace all") {   // log the ATEL calls in AtelTrace.IDS
                AtelTrace.enabled = l != "trace off";
                AtelTrace.all = l == "trace all";
                log?.Invoke($"Quest cmd: {l}");
            }
            else if (l.StartsWith("stage ")) {   // "stage <quest id> <n>": set a quest's stage
                string[] p = l.Split(' ');
                if (p.Length == 3 && int.TryParse(p[2], out int st)) ModSave.set_stage($"quest.{p[1]}", st);
                log?.Invoke($"Quest cmd: {l}");
            }
            else if (l.StartsWith("enc ") && int.TryParse(l[4..], out int enc)) {   // "enc 0|1|2": live encounter level
                GameSettings.encounter_level = enc;
                log?.Invoke($"Quest cmd: {l}");
            }
            else if (l.StartsWith("line ")) {   // "line <stage> <text>": replace that step's first line (experiments)
                string[] parts = l.Split(' ', 3);
                if (parts.Length == 3 && int.TryParse(parts[1], out int st))
                    foreach (var q in all)
                        foreach (var step in q.steps.Where(s => s.stage == st)) step.lines[0] = parts[2];
                log?.Invoke($"Quest cmd: {l}");
            }
        }
    }

    public static string describe(Quest q) =>
        q.stage >= q.final_stage ? "complete" : q.stage == 0 ? "not started" : $"stage {q.stage}";
}

/// <summary>The B2 "hello quest": talk to an NPC, get a line and an item; the stage survives save/load.</summary>
public static class HelloQuest {
    public const int ITEM_ELIXIR = 0x2008;

    public static Quest create(string evt, int worker) => new() {
        id = "hello", title = "A Small Kindness", evt = evt, worker = worker, final_stage = 2,
        summary = "A traveler at the Calm Lands travel agency gave you an Elixir.",
        steps = [
            new QuestStep {
                stage = 0, next_stage = 1, give = [(ITEM_ELIXIR, 1)],
                objective = "Talk to the man in green at the Calm Lands travel agency.",
                lines = ["You look like you've come a long way.{LF}Here, take this. It might help.{BREAK}{LF}Received an Elixir!"],
            },
            new QuestStep {
                stage = 1, next_stage = 2,
                objective = "Thank the man in green at the Calm Lands travel agency.",
                cutscene = "hello_farewell",
                lines = ["Back already? I hope the Elixir serves you well.{LF}Safe travels, guardian."],
            },
        ],
    };
}
