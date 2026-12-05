using System.Runtime.InteropServices;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>A chest of a mod location (build/chests.json, written by tools/maps/location.py).</summary>
public sealed class ChestDef {
    public int id { get; set; }               // its number in the location: its worker asks call 0xF000 with it, opens treasure 0x7000 + id
    public string name { get; set; } = "";    // the entity's name: its opened flag is kept as chest.<location>.<name>
    public uint entry { get; set; }           // its contents, a treasure-table entry (type, amount, 16-bit id; little-endian)
    public string contents { get; set; } = "";
}

/// <summary>
///     Chests of mod locations (plan milestone C2, docs/maps.md "Chests from Blender"). A game chest keeps its "opened"
///     flag in a bit of a map save variable and gives a numbered treasure (battle/kernel/takara.bin). A location's
///     chests keep theirs in the mod's save block instead (<see cref="ModSave"/>, <c>chest.&lt;location&gt;.&lt;name&gt;</c>),
///     so no game save memory is borrowed:
///     <list type="bullet">
///       <item>The mod registers its own ATEL call group 0xF (unused by the game: FUN_00877880(group, table) sets each
///       of the 16 group tables at VA 0x1328558, and the game leaves 2, 3, 0xA, 0xE and 0xF on a default table). Call
///       0xF000 (int, one argument K) returns 1 if chest K of the current location was opened. The chest's script
///       tests it where the game's tested its flag.</item>
///       <item>The chest gives treasure 0x7000 + K through the game's own <c>obtainTreasure</c>; the treasure hook
///       (<see cref="Triggers"/>, MsFieldItemGet) puts the chest's entry in place of entry 0 of the loaded treasure
///       table for that one call (so the game's own message and inventory code run), puts entry 0 back, and sets
///       the flag.</item>
///     </list>
/// </summary>
public static unsafe partial class Maps {
    public const int CHEST_GROUP = 0xF, MOD_TREASURE = 0x7000;
    private const nint GROUP_TABLES = 0xF28558;   // VA 0x1328558: the 16 call-group tables
    private const nint REGISTER_GROUP = 0x477880; // FUN_00877880(group, table): table 0 = the default
    private const nint TAKARA = 0xD35FF4;         // VA 0x1135FF4: the loaded takara.bin

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_register(int group, nint table);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate int d_reti(nint work, nint storage, nint stack);
    private static d_register? _h_register, _n_register;
    private static readonly d_reti _chest_opened = chest_opened;   // kept alive: the game holds a pointer to it
    private static nint _table;                                      // our group's table: 0x1000 entries of 16 bytes

    internal static bool install_chests(FhModule owner) {
        _table = (nint)NativeMemory.AllocZeroed(0x1000 * 16);
        ((nint*)_table)[3] = Marshal.GetFunctionPointerForDelegate(_chest_opened);   // 0xF000: reti
        _h_register = h_register;
        bool ok = new FhCallHandle<d_register>(new FhCallLocation(REGISTER_GROUP, 0)).hook(owner, _h_register);
        FhUtil.ptr_at<nint>(GROUP_TABLES)[CHEST_GROUP] = _table;     // in case the game registered its groups already
        return ok;
    }

    private static void h_register(int group, nint table) {
        _n_register ??= new FhCallHandle<d_register>(new FhCallLocation(REGISTER_GROUP, 0)).chain_from(_h_register!).fnptr;
        _n_register!(group, table);
        if (group == CHEST_GROUP) FhUtil.ptr_at<nint>(GROUP_TABLES)[CHEST_GROUP] = _table;
    }

    /// <summary>Pops an int argument off an AtelStack (int size; 20 values at +4; 20 type bytes at +0x54: 1 int, 2 float).</summary>
    private static int pop_int(nint stack) {
        int n = *(int*)stack;
        if (n <= 0) return 0;
        int i = n - 1;
        byte type = *(byte*)(stack + 0x54 + i);
        int v = type == 2 ? (int)*(float*)(stack + 4 + 4 * i) : *(int*)(stack + 4 + 4 * i);
        *(byte*)(stack + 0x54 + i) = 0xCD;
        *(int*)stack = i;
        return v;
    }

    private static string chest_key(MapDef m, ChestDef c) => $"chest.{m.id}.{c.name}";

    /// <summary>Call 0xF000(K): 1 if chest K of the current location was opened.</summary>
    private static int chest_opened(nint work, nint storage, nint stack) {
        int k = pop_int(stack);
        try {
            var m = current;
            var c = m?.chests.FirstOrDefault(c => c.id == k);
            if (m == null || c == null) { log?.Invoke($"Maps: chest {k} asked about outside a location that has it"); return 0; }
            bool opened = ModSave.flag(chest_key(m, c));
            log?.Invoke($"Maps: chest {k} ({c.name}) of {m.id}: {(opened ? "opened" : "not opened")}");
            return opened ? 1 : 0;
        }
        catch (Exception e) { log?.Invoke($"Maps: chest {k}: {e.Message}"); return 0; }
    }

    /// <summary>
    ///     For the treasure hook: if treasure_id is a chest of the current location, give its contents through the
    ///     game's own treasure code (<paramref name="native"/>, MsFieldItemGet) and mark it opened.
    /// </summary>
    public static bool chest_treasure(int treasure_id, Func<int, uint> native, out uint result) {
        result = 0;
        var m = current;
        if (m == null || treasure_id < MOD_TREASURE) return false;
        var c = m.chests.FirstOrDefault(c => c.id == treasure_id - MOD_TREASURE);
        if (c == null) return false;
        // takara.bin: u16 range count at +0; ranges from +8 (u16 first, last, entry size, ?; i32 data offset); entry 0
        nint table = *FhUtil.ptr_at<nint>(TAKARA);
        if (table == 0 || *(short*)table < 1 || *(ushort*)(table + 8) != 0 || *(ushort*)(table + 12) != 4) {
            log?.Invoke($"Maps: chest {c.id} ({c.name}): the treasure table is not as expected; nothing given");
            return true;
        }
        uint* e0 = (uint*)(table + *(int*)(table + 16));
        uint saved = *e0;
        *e0 = c.entry;
        try { result = native(0); }
        finally { *e0 = saved; }
        ModSave.set_flag(chest_key(m, c));
        log?.Invoke($"Maps: chest {c.id} ({c.name}) of {m.id} opened: {c.contents}");
        return true;
    }

    /// <summary>The location's chests, from build/chests.json (none if the file is missing).</summary>
    private static void load_chests(MapDef m) {
        m.chests.Clear();
        string f = Path.Combine(dir, m.id, "build", "chests.json");
        if (!File.Exists(f)) return;
        try {
            m.chests.AddRange(JsonSerializer.Deserialize<List<ChestDef>>(File.ReadAllText(f)) ?? []);
        }
        catch (Exception e) { log?.Invoke($"Map {m.id}: build/chests.json: {e.Message}"); }
    }
}
