using System.Runtime.InteropServices;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     A quest boss fight: <c>content/bosses/&lt;id&gt;.json</c> (docs/quests.md, "Bosses"). Until the mod can add
///     monsters (new models, AI), a boss is an existing battle formation (the stand-in encounter) whose monsters get
///     the boss's name, stats and elements.
/// </summary>
public sealed class BossDef {
    public string id = "";
    public string name = "";                   // shown over the first monster (best effort, see Bosses.apply)
    public string? note;
    public string encounter = "";              // "<btl.bin field name>:<formation>", e.g. "nagi:3", or a raw id "0x00450003"
    public byte transition;                    // screen transition into the battle (Btl +0x105; the game's own values)
    public string? model;                      // a new model (content/models/<model>/): not drawn yet, the stand-in shows
    public List<BossMonster> monsters = new();

    [System.Text.Json.Serialization.JsonIgnore] public string path = "";
}

/// <summary>Overrides for one monster of the formation; unset fields keep the stand-in's values.</summary>
public sealed class BossMonster {
    public int slot;                           // the formation's monster index (0 = the first)
    public string? name;
    public int? hp, mp, overkill;
    public int? strength, defense, magic, magic_defense, agility, luck, evasion, accuracy;
    public List<string>? weak, resist, absorb, immune;   // fire, ice, thunder, water, holy
}

/// <summary>A boss fight started by a quest, followed until it ends.</summary>
public sealed class Fight {
    public required BossDef boss;
    public required uint encounter;
    public ulong asked_at;
    public bool started, ended, over, won;
    public string result = "not started";
    public ulong ended_at;
    public bool applied;
    public int apply_tries;
}

public static unsafe class Bosses {
    public static readonly Dictionary<string, BossDef> all = new(StringComparer.OrdinalIgnoreCase);
    public static Action<string>? log => Quests.log;
    public static string dir => ContentDirs.get("bosses");
    public static Fight? current { get; private set; }

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] public delegate int d_battle_label(uint encounter_id, byte arg2, byte transition);
    private const nint BATTLE_LABEL = 0x381C90;   // MsBattleLabelExe (FUN_00781c90)
    private static d_battle_label? _battle_label;

    // Globals.Battle.btl (module offset 0xD2A8D0) fields, as raw offsets: the game is 32-bit, pointers are 4 bytes
    private const nint BTL = 0xD2A8D0;
    private const int BATTLE_STATE = 0x10, BTL_FIELDS = 0xF8, BTL_ENCOUNTERS = 0xFC, BTL_FIELD_COUNT = 0x100,
                      CUR_FIELD = 0x120, CUR_FORMATION = 0x12C, BTL_LOCK = 0x215C;
    private const nint MONSTERS = 0xD34468;        // Chr* array of the battle's monsters (stride 0xF90, ChrRam at +0x540)
    private const int CHR_SIZE = 0xF90, RAM = 0x540;

    private static byte* btl => FhUtil.ptr_at<byte>(BTL);

    public static BossDef? find(string id) => all.TryGetValue(id, out var b) ? b : null;

    public static void install() => Triggers.fired += on_trigger;

    // ================================================================ loading
    private static readonly Dictionary<string, DateTime> _stamps = new();

    public static int reload() {
        string d = dir;
        if (!Directory.Exists(d)) return 0;
        int n = 0;
        foreach (string f in Directory.GetFiles(d, "*.json")) {
            DateTime stamp = File.GetLastWriteTimeUtc(f);
            if (_stamps.TryGetValue(f, out var old) && old == stamp) continue;
            _stamps[f] = stamp;
            try {
                var b = JsonSerializer.Deserialize<BossDef>(File.ReadAllText(f), QuestRuntime.JSON)!;
                if (b.id == "") b.id = Path.GetFileNameWithoutExtension(f);
                b.path = f;
                all[b.id] = b;
                n++;
                log?.Invoke($"Boss {b.id}: loaded \"{b.name}\", stand-in encounter {b.encounter}, {b.monsters.Count} monster override(s)" +
                            (b.model != null ? $"; new model '{b.model}' is not drawn yet" : ""));
            }
            catch (Exception e) { log?.Invoke($"bosses/{Path.GetFileName(f)}: {e.Message}"); }
        }
        return n;
    }

    // ================================================================ btl.bin
    private readonly record struct Field(int index, short id, string name, nint data);

    private static List<Field> fields() {
        var list = new List<Field>();
        nint arr = (nint)(*(uint*)(btl + BTL_FIELDS));
        nint enc = (nint)(*(uint*)(btl + BTL_ENCOUNTERS));
        int count = *(ushort*)(btl + BTL_FIELD_COUNT);
        if (arr == 0 || enc == 0 || count <= 0 || count > 2000) return list;
        for (int i = 0; i < count; i++) {
            byte* f = (byte*)arr + i * 14;   // short id, short data_offset, short, char name[8]
            string name = Marshal.PtrToStringAnsi((nint)(f + 6), 8).TrimEnd('\0', ' ');
            int z = name.IndexOf('\0');
            if (z >= 0) name = name[..z];
            list.Add(new Field(i, *(short*)f, name, enc + *(short*)(f + 2)));
        }
        return list;
    }

    /// <summary>A field's groups: (battlefield, formations). Data: byte total, byte group count, then per group
    /// byte formation count, short battlefield, 2 bytes, then {byte formation, byte weight} per formation.</summary>
    private static List<(short battlefield, byte[] formations)> groups(Field f) {
        var list = new List<(short, byte[])>();
        byte* p = (byte*)f.data;
        int n = p[1];
        byte* g = p + 2;
        for (int i = 0; i < n && i < 64; i++) {
            int fc = g[0];
            var forms = new byte[fc];
            for (int k = 0; k < fc; k++) forms[k] = g[5 + k * 2];
            list.Add((*(short*)(g + 1), forms));
            g += 5 + fc * 2;
        }
        return list;
    }

    /// <summary>"name:formation" (or a raw number) to an encounter id, (field id &lt;&lt; 16) | formation.</summary>
    public static uint? resolve(string encounter, out string why) {
        why = "";
        string e = encounter.Trim();
        if (e.StartsWith("0x", StringComparison.OrdinalIgnoreCase) && uint.TryParse(e[2..], System.Globalization.NumberStyles.HexNumber, null, out uint raw)) return raw;
        if (uint.TryParse(e, out uint dec)) return dec;
        int colon = e.LastIndexOf(':');
        if (colon <= 0 || !int.TryParse(e[(colon + 1)..], out int formation)) { why = "write it as <field>:<formation>"; return null; }
        string name = e[..colon];
        foreach (var f in fields()) {
            if (!string.Equals(f.name, name, StringComparison.OrdinalIgnoreCase)) continue;
            if (!groups(f).Any(g => g.formations.Contains((byte)formation))) { why = $"field {f.name} has no formation {formation}"; return null; }
            return (uint)(ushort)f.id << 16 | (uint)formation;
        }
        why = $"no btl.bin field named '{name}' (the 'battles' command lists them)";
        return null;
    }

    /// <summary>Logs every btl.bin field (or those whose name starts with <paramref name="prefix"/>) with its formations.</summary>
    public static void list_fields(string? prefix) {
        int n = 0;
        foreach (var f in fields()) {
            if (prefix != null && !f.name.StartsWith(prefix, StringComparison.OrdinalIgnoreCase)) continue;
            n++;
            log?.Invoke($"Battles: {f.name} (id {f.id}): " + string.Join("; ", groups(f).Select((g, i) => $"group {i} battlefield {g.battlefield}: {string.Join(",", g.formations)}")));
        }
        log?.Invoke($"Battles: {n} field(s)");
    }

    /// <summary>The battle under way, as "name:formation".</summary>
    public static string current_encounter(out uint id) {
        id = 0;
        nint f = (nint)(*(uint*)(btl + CUR_FIELD));
        nint form = (nint)(*(uint*)(btl + CUR_FORMATION));
        if (f == 0) return "?";
        string name = Marshal.PtrToStringAnsi(f + 6, 8).Split('\0')[0];
        int formation = form == 0 ? -1 : *(byte*)form;
        id = (uint)(ushort)*(short*)f << 16 | (uint)(formation & 0xFF);
        return $"{name}:{formation}";
    }

    // ================================================================ fights
    /// <summary>Starts any fight ("nagi00:3") from the field, as the game's scripted battles start; for testing a
    ///     location's own formations (tools/battle/battles.py). Returns whether it was asked for.</summary>
    public static bool start_encounter(string encounter) {
        uint? enc = resolve(encounter, out string why);
        if (enc == null) { log?.Invoke($"Battle {encounter}: {why}"); return false; }
        if (Triggers.in_battle || btl[BATTLE_STATE] != 0 || btl[BTL_LOCK] == 1) {
            log?.Invoke($"Battle {encounter}: a battle is already under way or pending"); return false;
        }
        _battle_label ??= new FhCallHandle<d_battle_label>(new FhCallLocation(BATTLE_LABEL, 0)).fnptr;
        _battle_label!(enc.Value, 1, 0);
        log?.Invoke($"Battle {encounter}: 0x{enc.Value:X8} requested");
        return true;
    }

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate int d_encount(int map, int group, float distance);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_field_info();
    private const nint ENCOUNT = 0x380D10;        // FUN_00780d10 (MsBattleEncountExe): the random battle check
    private const nint FIELD_INFO = 0x385240;     // FUN_00785240: +4 the map id the encounter table is keyed by
    private static d_encount? _encount;
    private static d_field_info? _field_info;

    /// <summary>
    ///     Runs the game's random battle check as if the party had walked <paramref name="distance"/> in encounter
    ///     group <paramref name="group"/> of the current map: the game's own choice from the encounter table, with its
    ///     weights (quest command <c>encounter &lt;group&gt; [distance]</c>). Returns the check's result (-1: a battle
    ///     was chosen).
    /// </summary>
    public static int test_encounter(int group, float distance) {
        _encount ??= new FhCallHandle<d_encount>(new FhCallLocation(ENCOUNT, 0)).fnptr;
        _field_info ??= new FhCallHandle<d_field_info>(new FhCallLocation(FIELD_INFO, 0)).fnptr;
        nint info = _field_info!();
        int map = info == 0 ? 0 : *(ushort*)(info + 4);
        int r = _encount!(map, group, distance);
        log?.Invoke($"Encounter check: map 0x{map:X}, group {group}, distance {distance}: {(r == -1 ? "a battle was chosen" : "no battle")}");
        return r;
    }

    /// <summary>Starts a boss fight from the field. Returns null when it cannot start.</summary>
    public static Fight? start(string boss_id) {
        reload();
        var b = find(boss_id);
        if (b == null) { log?.Invoke($"Boss {boss_id}: no such boss (content/bosses/{boss_id}.json)"); return null; }
        uint? enc = resolve(b.encounter, out string why);
        if (enc == null) { log?.Invoke($"Boss {b.id}: encounter '{b.encounter}': {why}"); return null; }
        if (Triggers.in_battle || btl[BATTLE_STATE] != 0 || btl[BTL_LOCK] == 1) {
            log?.Invoke($"Boss {b.id}: a battle is already under way or pending"); return null;
        }
        _battle_label ??= new FhCallHandle<d_battle_label>(new FhCallLocation(BATTLE_LABEL, 0)).fnptr;
        _battle_label!(enc.Value, 1, b.transition);
        current = new Fight { boss = b, encounter = enc.Value, asked_at = _frame };
        log?.Invoke($"Boss {b.id}: battle 0x{enc.Value:X8} ({b.encounter}) requested, trigger {btl[0x12]}");
        return current;
    }

    private static ulong _frame;

    private static void on_trigger(Trigger t) {
        if (t.kind == TriggerKind.BattleStarted) {
            string enc = current_encounter(out uint id);
            log?.Invoke($"Battle: encounter {enc} (id 0x{id:X8}); use \"encounter\": \"{enc}\" in a boss file for this fight");
            if (current is { started: false } f) {
                f.started = true;
                f.result = "in battle";
                if (id != f.encounter) log?.Invoke($"Boss {f.boss.id}: the battle is {enc}, not the boss's {f.boss.encounter}; no overrides");
                else f.apply_tries = 1;
            }
        }
        else if (t.kind == TriggerKind.BattleEnded && current is { started: true, ended: false } f) {
            f.ended = true;
            f.ended_at = _frame;
            f.won = t.a == 2;
            f.result = Triggers.battle_end_name(t.a);
            log?.Invoke($"Boss {f.boss.id}: battle ended ({f.result})");
        }
    }

    /// <summary>A load or a return to title: forget the fight (its quest actions were dropped too).</summary>
    public static void abandon(string why) {
        if (current is not { } f) return;
        f.over = true; f.result = why; current = null;
        log?.Invoke($"Boss {f.boss.id}: fight abandoned ({why})");
    }

    /// <summary>Call from PostUpdate.</summary>
    public static void update() {
        _frame++;
        var f = current;
        if (f == null || f.over) return;
        if (!f.started && _frame - f.asked_at > 300) {
            f.over = true; f.result = "did not start"; current = null;
            log?.Invoke($"Boss {f.boss.id}: the battle did not start");
            return;
        }
        if (f.started && !f.ended && f.apply_tries > 0) apply(f);
        if (f.ended && _frame - f.ended_at > 45) { f.over = true; current = null; }   // the field is back
    }

    /// <summary>
    ///     Writes the overrides once the monsters are loaded (max HP set), then checks for about 3 seconds that the
    ///     battle's own setup did not write them back.
    /// </summary>
    private static void apply(Fight f) {
        nint chrs = FhUtil.get_at<nint>(MONSTERS);
        f.apply_tries++;
        bool loaded = chrs != 0 && f.boss.monsters.All(m => *(int*)((byte*)chrs + m.slot * CHR_SIZE + RAM + 0x54) != 0);
        if (!f.applied) {   // write once the monsters are loaded (max HP set)
            if (!loaded) {
                if (f.apply_tries > 600) { f.apply_tries = 0; log?.Invoke($"Boss {f.boss.id}: monsters never loaded; no overrides"); }
                return;
            }
            write_all(f, chrs);
            f.applied = true;
            f.apply_tries = 1;
            log?.Invoke($"Boss {f.boss.id}: overrides written ({string.Join("; ", f.boss.monsters.Select(m => $"slot {m.slot} hp {m.hp}"))})");
            return;
        }
        // then, for about 3 seconds, that the battle's own setup did not write them back
        if (!loaded || f.boss.monsters.All(m => matches((byte*)chrs + m.slot * CHR_SIZE + RAM, m))) {
            if (f.apply_tries > 90) { f.apply_tries = 0; log?.Invoke($"Boss {f.boss.id}: overrides holding"); }
            return;
        }
        log?.Invoke($"Boss {f.boss.id}: overrides were reset by the game, writing them again");
        write_all(f, chrs);
        f.apply_tries = 1;
    }

    private static void write_all(Fight f, nint chrs) {
        for (int i = 0; i < f.boss.monsters.Count; i++) {
            var m = f.boss.monsters[i];
            write((byte*)chrs + m.slot * CHR_SIZE + RAM, m, i == 0 ? m.name ?? f.boss.name : m.name);
        }
    }

    /// <summary>Whether the monster still has every stat and element the override sets (the name is not compared).</summary>
    private static bool matches(byte* ram, BossMonster m) {
        if (m.hp is int hp && *(int*)(ram + 0x54) != hp) return false;
        if (m.mp is int mp && *(int*)(ram + 0x58) != mp) return false;
        if (m.overkill is int ok && *(int*)(ram + 0x64) != ok) return false;
        int?[] stats = [m.strength, m.defense, m.magic, m.magic_defense, m.agility, m.luck, m.evasion, m.accuracy];
        for (int i = 0; i < stats.Length; i++) if (stats[i] is int v && ram[0x68 + i] != (byte)Math.Clamp(v, 0, 255)) return false;
        if (m.absorb != null && ram[0x9A] != elements(m.absorb)) return false;
        if (m.immune != null && ram[0x9B] != elements(m.immune)) return false;
        if (m.resist != null && ram[0x9C] != elements(m.resist)) return false;
        if (m.weak != null && ram[0x9D] != elements(m.weak)) return false;
        return true;
    }

    private static void write(byte* ram, BossMonster m, string? name) {
        if (m.hp is int hp) { *(int*)(ram + 0x54) = hp; *(int*)(ram + 0x5C) = hp; *(int*)(ram + 0x90) = hp; }
        if (m.mp is int mp) { *(int*)(ram + 0x58) = mp; *(int*)(ram + 0x60) = mp; *(int*)(ram + 0x94) = mp; }
        if (m.overkill is int ok) *(int*)(ram + 0x64) = ok;
        int?[] stats = [m.strength, m.defense, m.magic, m.magic_defense, m.agility, m.luck, m.evasion, m.accuracy];
        for (int i = 0; i < stats.Length; i++) if (stats[i] is int v) ram[0x68 + i] = (byte)Math.Clamp(v, 0, 255);
        if (m.absorb != null) ram[0x9A] = elements(m.absorb);
        if (m.immune != null) ram[0x9B] = elements(m.immune);
        if (m.resist != null) ram[0x9C] = elements(m.resist);
        if (m.weak != null) ram[0x9D] = elements(m.weak);
        if (!string.IsNullOrEmpty(name)) {   // ChrRam.name: 40 bytes of game text (unverified that battle menus read it)
            byte[] utf8 = System.Text.Encoding.UTF8.GetBytes(name);
            Span<byte> buf = stackalloc byte[160];
            int len = Math.Min(FhEncoding.encode(utf8, buf, FhLangId.English, FhGameId.FFX), 39);
            for (int i = 0; i < 40; i++) ram[i] = i < len ? buf[i] : (byte)0;
        }
    }

    public static byte elements(IEnumerable<string> names) {
        byte b = 0;
        foreach (string n in names)
            b |= n.ToLowerInvariant() switch {
                "fire" => 1, "ice" or "blizzard" => 2, "thunder" or "lightning" => 4, "water" => 8, "holy" => 16, _ => 0,
            };
        return b;
    }
}
