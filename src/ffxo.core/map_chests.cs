using System.Text.Json;

namespace FFXO.Core;

/// <summary>A chest of a mod location (build/chests.json, written by tools/maps/location.py).</summary>
public sealed class ChestDef {
    public int id { get; set; }               // its number in the location: its worker asks call 0xF000 with it, opens treasure 0x7000 + id
    public string name { get; set; } = "";    // the entity's name: its opened flag is kept as chest.<location>.<name>
    public uint entry { get; set; }           // its contents, a treasure-table entry (type, amount, 16-bit id; little-endian)
    public string contents { get; set; } = "";
    public string? piece { get; set; }        // our equipment (16 bytes, hex, buki_get.bin's layout), given as piece 0
}

/// <summary>
///     Chests of mod locations (plan milestone C2, docs/maps.md "Chests from Blender"). A game chest keeps its "opened"
///     flag in a bit of a map save variable and gives a numbered treasure (battle/kernel/takara.bin). A location's
///     chests keep theirs in the mod's save block instead (<see cref="ModSave"/>, <c>chest.&lt;location&gt;.&lt;name&gt;</c>),
///     so no game save memory is borrowed:
///     <list type="bullet">
///       <item>Call 0xF000(K), in the mod's own call group (map_calls.cs), returns 1 if chest K of the current
///       location was opened. The chest's script tests it where the game's tested its flag.</item>
///       <item>The chest gives treasure 0x7000 + K through the game's own <c>obtainTreasure</c>; the treasure hook
///       (<see cref="Triggers"/>, MsFieldItemGet) puts the chest's entry in place of entry 0 of the loaded treasure
///       table for that one call (so the game's own message and inventory code run), puts entry 0 back, and sets
///       the flag. Equipment of our own goes in place of piece 0 of buki_get.bin the same way (entry type 5, id 0);
///       one of the game's pieces needs no swap (type 5, its number).</item>
///     </list>
/// </summary>
public static unsafe partial class Maps {
    public const int MOD_TREASURE = 0x7000;
    private const nint TAKARA = 0xD35FF4;         // VA 0x1135FF4: the loaded takara.bin
    private const nint BUKI_GET = 0xD35FFC;       // VA 0x1135FFC: the loaded buki_get.bin (equipment of type-5 treasures)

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
        // our equipment: in place of piece 0 of buki_get.bin (same layout of header; 16-byte pieces), which the game
        // reads while it decodes a treasure of type 5 (inside the native call)
        byte[]? piece = null;
        byte* p0 = null;
        if (c.piece != null) {
            piece = Convert.FromHexString(c.piece);
            nint buki = *FhUtil.ptr_at<nint>(BUKI_GET);
            if (piece.Length != 16 || buki == 0 || *(short*)buki < 1 || *(ushort*)(buki + 8) != 0 || *(ushort*)(buki + 12) != 16) {
                log?.Invoke($"Maps: chest {c.id} ({c.name}): the equipment table is not as expected; nothing given");
                return true;
            }
            p0 = (byte*)(buki + *(int*)(buki + 16));
        }
        uint saved = *e0;
        Span<byte> saved_piece = stackalloc byte[16];
        if (p0 != null) {
            new Span<byte>(p0, 16).CopyTo(saved_piece);
            piece!.AsSpan().CopyTo(new Span<byte>(p0, 16));
        }
        *e0 = c.entry;
        try { result = native(0); }
        finally {
            *e0 = saved;
            if (p0 != null) saved_piece.CopyTo(new Span<byte>(p0, 16));
        }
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
