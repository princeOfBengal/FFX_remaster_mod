namespace FFXO.Core;

/// <summary>
///     New quest people (plan B4, docs/quests.md "New people"): a quest character with <c>"new"</c> is a person the
///     map build adds to the script of the location or addition of their map (tools/maps/location.py, entities.py).
///     Each is a real worker of the map: the game's own talk range, turning, collision and talk dispatch apply, so
///     quest talk handlers and cutscenes direct them as they do the map's own people.
///     <list type="bullet">
///       <item>Their set-up ends with call 0xF003(key) (map_calls.cs): the mod records which worker asked (worker
///       numbers depend on the map's other additions, so they are learned here, per scene) and answers whether they
///       are there now. If not, the script hides them as the game's people leave a scene: talk and touch off
///       (0x0035 with 0 and 1), no collision (0x500F 1), hidden (0x5008 1).</item>
///       <item>As the quest moves on, the mod shows or hides them with the same calls (<see cref="update"/>), when
///       no quest actions, cutscene or talk are under way, so nobody vanishes mid-conversation. That also covers a
///       save loaded after the scene was set up (the mod's save block is read after the set-up).</item>
///       <item>The key is FNV-1a over the UTF-16 id <c>"&lt;quest&gt;.&lt;character&gt;"</c>, 31 bits, odd
///       (as <see cref="MapDef.key"/>).</item>
///     </list>
/// </summary>
public static class QuestPeople {
    public static Action<string>? log;

    private static readonly Dictionary<string, int> _workers = new(StringComparer.OrdinalIgnoreCase);   // id -> worker, this scene
    private static readonly Dictionary<string, bool> _shown = new(StringComparer.OrdinalIgnoreCase);    // id -> shown now
    private static ulong _tick;

    public static string id(QuestDef q, string name) => $"{q.id}.{name}";

    public static int key(string id) {
        uint h = 2166136261;
        foreach (char c in id) { h ^= c; h *= 16777619; }
        return (int)(h & 0x7FFFFFFF) | 1;
    }

    /// <summary>The worker of a new quest person in this scene, if they asked (their map is set up).</summary>
    public static int? worker(string id) => _workers.TryGetValue(id, out int w) ? w : null;

    private static (QuestDef q, string name, QuestPerson p)? find(Func<string, bool> match) {
        foreach (var q in Quests.all)
            foreach (var (name, c) in q.characters)
                if (c.person is { } p && match(id(q, name))) return (q, name, p);
        return null;
    }

    /// <summary>Whether a new person is there now: at one of their stages (if given) and their condition holds.</summary>
    public static bool present(QuestDef q, QuestPerson p) {
        if (p.stages is { Count: > 0 } st && !st.Contains(q.current?.id ?? "")) return false;
        return p.when == null || p.when.test(Quests.stage_index);
    }

    /// <summary>Call 0xF003(key) from a new person's set-up: records the worker; 1 if they are there now.</summary>
    internal static int asked(int worker_index, int k) {
        var f = find(i => key(i) == k);
        if (f is not { } x) {
            log?.Invoke($"Quest people: worker {worker_index} asks for person key {k}, which no loaded quest has; hidden");
            return 0;
        }
        string pid = id(x.q, x.name);
        bool yes = present(x.q, x.p);
        _workers[pid] = worker_index;
        _shown[pid] = yes;
        log?.Invoke($"Quest people: {pid} is worker {worker_index}, {(yes ? "there" : "not there")} (stage {x.q.current?.id})");
        return yes ? 1 : 0;
    }

    /// <summary>A scene is being set up: the workers of the last one are gone.</summary>
    public static void scene_changed() { _workers.Clear(); _shown.Clear(); }

    /// <summary>Twice a second: show or hide each new person of this scene whose presence changed.</summary>
    public static void update() {
        if (_workers.Count == 0 || ++_tick % 15 != 0) return;
        if (Quests.busy || Quests.talking || Cutscenes.playing || Triggers.in_battle) return;
        foreach (var (pid, wi) in _workers.ToList()) {
            var f = find(i => string.Equals(i, pid, StringComparison.OrdinalIgnoreCase));
            bool want = f is { } x && present(x.q, x.p);   // a quest no longer loaded: hidden
            if (_shown.TryGetValue(pid, out bool now) && now == want) continue;
            if (!show(wi, want)) continue;
            _shown[pid] = want;
            log?.Invoke($"Quest people: {pid} (worker {wi}) {(want ? "comes" : "leaves")}" +
                        (f is { } y ? $" (stage {y.q.current?.id})" : " (its quest is gone)"));
        }
    }

    /// <summary>The game's way of letting a person leave or come back (see the class notes).</summary>
    private static bool show(int wi, bool on) {
        nint w = Atel.worker(wi);
        if (w == 0) return false;
        int interaction = on ? 0x0034 : 0x0035;   // enableFieldInteraction / disableFieldInteraction
        Atel.call(interaction, w, 0);
        Atel.call(interaction, w, 1);
        Atel.call(0x500F, w, on ? 0 : 1);         // ?setCollisionDisabled
        Atel.call(0x5008, w, on ? 0 : 1);         // ?setHidden
        return true;
    }

    public static string describe() =>
        _workers.Count == 0 ? "no new quest people in this scene"
            : string.Join("; ", _workers.Select(kv => $"{kv.Key}: worker {kv.Value}, {(_shown.GetValueOrDefault(kv.Key) ? "there" : "hidden")}"));
}
