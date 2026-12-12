using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     A location's own encounter table (plan milestone C4, docs/battles.md "Encounter tables"). The game reads
///     <c>battle/kernel/btl.bin</c> once, when the battle system starts (<c>FUN_00781700</c>), and keeps it through
///     three globals that every lookup uses (set by <c>FUN_0079d250</c>): the field records, the field data and the
///     record count. While a location whose build has its own <c>btl.bin</c> is the current scene, those three point
///     into the location's table instead; otherwise they point back at the game's. The game's own buffer pointer
///     (0x112A9C4, freed on reset) is never touched, and our tables are never freed.
/// </summary>
public static unsafe partial class Maps {
    private const nint BTL_RECORDS = 0xD2A9C8, BTL_DATA = 0xD2A9CC, BTL_COUNT = 0xD2A9D0;
    private const string TABLE_KEY = "ffx_ps2/ffx/master/jppc/battle/kernel/btl.bin";

    private static readonly Dictionary<string, (DateTime stamp, nint buf, int size)> _tables = new();
    private static (uint records, uint data, short count) _game_table;
    private static nint _ours;          // the table in place, 0 for the game's

    private static uint* bt_records => FhUtil.ptr_at<uint>(BTL_RECORDS);
    private static uint* bt_data => FhUtil.ptr_at<uint>(BTL_DATA);
    private static short* bt_count => FhUtil.ptr_at<short>(BTL_COUNT);

    private static nint load_table(string file) {
        DateTime stamp = File.GetLastWriteTimeUtc(file);
        if (_tables.TryGetValue(file, out var t) && t.stamp == stamp) return t.buf;
        byte[] bytes = File.ReadAllBytes(file);
        if (bytes.Length < 16 || BitConverter.ToUInt32(bytes, 0) != 2) {
            log?.Invoke($"Maps: {file} is not an encounter table");
            return 0;
        }
        nint buf = Marshal.AllocHGlobal(bytes.Length);
        Marshal.Copy(bytes, 0, buf, bytes.Length);
        _tables[file] = (stamp, buf, bytes.Length);
        return buf;
    }

    private static bool points_into_ours() {
        if (_ours == 0) return false;
        var t = _tables.Values.FirstOrDefault(x => x.buf == _ours);
        uint r = *bt_records;
        return t.buf != 0 && r >= (uint)t.buf && r < (uint)(t.buf + t.size);
    }

    /// <summary>After the current location changed: its encounter table in place, or the game's back.</summary>
    private static void apply_encounters() {
        if (*bt_records == 0) return;                              // the battle system is not set up yet
        if (_ours != 0 && !points_into_ours()) _ours = 0;          // the game set its table up again (a reset)
        if (_ours == 0) _game_table = (*bt_records, *bt_data, *bt_count);
        nint want = 0;
        if (current is { } m && m.files.TryGetValue(TABLE_KEY, out string? f)) want = load_table(f);
        if (want == _ours) return;
        if (want != 0) {
            uint off1 = *(uint*)(want + 4), off2 = *(uint*)(want + 8);
            *bt_records = (uint)(want + (nint)off1);
            *bt_data = (uint)(want + (nint)off2);
            *bt_count = (short)((off2 - off1) / 0x0E);
            log?.Invoke($"Maps: {current!.id} uses its own encounter table");
        }
        else {
            (*bt_records, *bt_data, *bt_count) = _game_table;
            log?.Invoke("Maps: the game's encounter table is back");
        }
        _ours = want;
    }

    /// <summary>The live table's data for a field (quest command <c>btltable &lt;field&gt;</c>), raw bytes.</summary>
    public static void log_table(string field) {
        byte* rec = (byte*)*bt_records;
        byte* data = (byte*)*bt_data;
        int n = *bt_count;
        if (rec == null || data == null) { log?.Invoke("Btl table: not set up"); return; }
        for (int i = 0; i < n; i++) {
            byte* r = rec + i * 0x0E;
            string name = Marshal.PtrToStringAnsi((nint)(r + 6), 6).TrimEnd('\0');
            int z = name.IndexOf('\0');
            if (z >= 0) name = name[..z];
            if (!name.StartsWith(field, StringComparison.OrdinalIgnoreCase)) continue;
            byte* p = data + *(ushort*)(r + 2);
            var sb = new System.Text.StringBuilder();
            for (int k = 0; k < 48; k++) sb.Append($"{p[k]:x2} ");
            log?.Invoke($"Btl table ({(_ours != 0 ? "the location's" : "the game's")}): {name} id 0x{*(ushort*)r:X}: {sb}");
        }
    }
}
