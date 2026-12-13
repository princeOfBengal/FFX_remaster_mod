using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     The mod's own ATEL call group (plan milestone C2, docs/maps.md "Chests from Blender" and "Exits into mod
///     locations"): scripts the mod builds for its locations call these as they call the game's own.
///     <list type="bullet">
///       <item>Call targets are numbered <c>0xGIII</c> (group, index). FUN_00877880(group, table) sets each of the 16
///       group tables at VA 0x1328558; the game registers 0, 1, 4–9, 0xB, 0xC and 0xD and leaves 2, 3, 0xA, 0xE and
///       0xF on a default table, and no game script calls those (all 396 events). The mod registers group 0xF with a
///       table of its own (0x1000 entries), and hooks FUN_00877880 so that a re-registration keeps it.</item>
///       <item>An entry is init, exec, float return, int return (Fahrenheit <c>AtelCallTarget</c>, cdecl). Ours have
///       only the int return, as most of the game's simple calls; each pops its own arguments off the
///       <c>AtelStack</c>.</item>
///     </list>
///     <list type="table">
///       <item><term>0xF000(K)</term><description>1 if chest K of the current location was opened (map_chests.cs).</description></item>
///       <item><term>0xF001(key)</term><description>The next scene is set up as the location with that key
///       (<see cref="MapDef.key"/>), or as the plain room if 0. An exit calls it before 0x0011(room, entrance).</description></item>
///       <item><term>0xF002(key)</term><description>1 if the airship's NavMap lists the location with that key now
///       (its <see cref="AirshipDef.listed"/>: "always", or a mod save value that is not 0); tools/maps/airship.py.</description></item>
///       <item><term>0xF003(key)</term><description>From a new quest person's set-up: the mod learns their worker,
///       and the call returns 1 if they are there now (<see cref="QuestPeople"/>); tools/maps/entities.py absent.</description></item>
///     </list>
/// </summary>
public static unsafe partial class Maps {
    public const int CALL_GROUP = 0xF;
    private const nint GROUP_TABLES = 0xF28558;   // VA 0x1328558: the 16 call-group tables
    private const nint REGISTER_GROUP = 0x477880; // FUN_00877880(group, table): table 0 = the default

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_register(int group, nint table);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate int d_reti(nint work, nint storage, nint stack);
    private static d_register? _h_register, _n_register;
    // kept alive: the game holds pointers to them
    private static readonly d_reti _call_chest_opened = chest_opened, _call_go_to = go_to, _call_listed = airship_listed,
                                   _call_person = person_present;
    private static nint _table;                                      // our group's table: 0x1000 entries of 16 bytes

    internal static bool install_calls(FhModule owner) {
        _table = (nint)NativeMemory.AllocZeroed(0x1000 * 16);
        set_reti(0x000, _call_chest_opened);
        set_reti(0x001, _call_go_to);
        set_reti(0x002, _call_listed);
        set_reti(0x003, _call_person);
        _h_register = h_register;
        bool ok = new FhCallHandle<d_register>(new FhCallLocation(REGISTER_GROUP, 0)).hook(owner, _h_register);
        FhUtil.ptr_at<nint>(GROUP_TABLES)[CALL_GROUP] = _table;      // in case the game registered its groups already
        return ok;
    }

    private static void set_reti(int index, d_reti fn) => ((nint*)_table)[index * 4 + 3] = Marshal.GetFunctionPointerForDelegate(fn);

    private static void h_register(int group, nint table) {
        _n_register ??= new FhCallHandle<d_register>(new FhCallLocation(REGISTER_GROUP, 0)).chain_from(_h_register!).fnptr;
        _n_register!(group, table);
        if (group == CALL_GROUP) FhUtil.ptr_at<nint>(GROUP_TABLES)[CALL_GROUP] = _table;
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

    /// <summary>Call 0xF001(key): the next scene is the location with that key, or the plain room (0).</summary>
    private static int go_to(nint work, nint storage, nint stack) {
        int key = pop_int(stack);
        try {
            var m = key == 0 ? null : all.Values.FirstOrDefault(m => m.key == key);
            if (m != null && (m.host_id < 0 || m.source_id < 0)) { m.source_id = event_id(m.source); m.host_id = event_id(m.host ?? m.source); }
            if (m is { host_id: >= 0, source_id: >= 0 }) {
                set_pending(m);
                _plain_next = false;
                log?.Invoke($"Maps: an exit leads to {m.id} (room {m.host_id})");
            }
            else {
                set_pending(null);
                _plain_next = true;    // the room as the game has it, even if it hosts the current location
                log?.Invoke(key == 0 ? "Maps: an exit leads to a game map" : $"Maps: an exit leads to location key {key}, which this mod does not have; the plain room is used");
            }
            return 1;
        }
        catch (Exception e) { log?.Invoke($"Maps: exit call: {e.Message}"); return 0; }
    }

    /// <summary>Call 0xF002(key): 1 if the NavMap lists the location with that key now.</summary>
    private static int airship_listed(nint work, nint storage, nint stack) {
        int key = pop_int(stack);
        try {
            var m = all.Values.FirstOrDefault(m => m.key == key);
            string? when = m?.airship?.listed;
            bool yes = when != null && (when == "always" || ModSave.get(when) != 0);
            log?.Invoke(m == null ? $"Maps: the NavMap asks for location key {key}, which this mod does not have"
                                  : $"Maps: the NavMap {(yes ? "lists" : "does not list")} {m.id}");
            return yes ? 1 : 0;
        }
        catch (Exception e) { log?.Invoke($"Maps: NavMap call: {e.Message}"); return 0; }
    }

    /// <summary>Call 0xF003(key) from a new quest person's set-up: 1 if they are there now (QuestPeople).</summary>
    private static int person_present(nint work, nint storage, nint stack) {
        int key = pop_int(stack);
        try { return QuestPeople.asked(Atel.worker_index(work), key); }
        catch (Exception e) { log?.Invoke($"Maps: quest person call: {e.Message}"); return 0; }
    }
}
