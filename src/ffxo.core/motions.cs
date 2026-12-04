namespace FFXO.Core;

/// <summary>
///     The motions an actor can play (see docs/re/ffx-exe.md, "Motions"). A motion id is
///     <c>(owner chr id &lt;&lt; 16) | motion number</c>. FUN_00837ac0 (behind 0x5047 playActorMotion) accepts an owner
///     that is the actor's own chr id (CHR +0) or one of the shared bundles its model lists: when model +0x70 bit 0 is
///     set, <c>short count</c> at model +0x110 and pointers at [model +0x114]; otherwise [model +0x10C] → int count at
///     +4 and pointers from +0x10. Each pointer leads to an object whose first short is the owner id. The model is
///     [CHR +0x1C4].
///     The motion numbers of an owner come from the loaded-motion list at VA 0x13011D8: nodes {+0 set, +4 short owner,
///     +8 next set of that owner, +0xC next node}; a set has a short count at +8 and entries at [+0xC], 0x10 bytes
///     each, the motion number in the first ushort.
/// </summary>
public static unsafe class Motions {
    private const nint MOTION_LIST = 0xF011D8;

    public static int owner_of(int motion) => (motion >> 16) & 0xFFFF;
    public static int number_of(int motion) => motion & 0xFFFF;
    public static string hex(int motion) => $"0x{motion:X8}";

    /// <summary>The motion the actor plays now (CHR +0x72C).</summary>
    public static int current(Actor* a) => a == null ? 0 : *(int*)((byte*)a + 0x72C);

    /// <summary>Owner ids the actor may use: its own chr id first, then its model's shared bundles.</summary>
    public static List<int> owners(Actor* a) {
        var list = new List<int>();
        if (a == null) return list;
        list.Add(*(ushort*)a);
        nint model = *(nint*)((byte*)a + 0x1C4);
        if (!Mem.readable(model, 0x118)) return list;
        int count; nint ptrs;
        if ((*(byte*)(model + 0x70) & 1) != 0) { count = *(short*)(model + 0x110); ptrs = *(nint*)(model + 0x114); }
        else {
            nint bundle = *(nint*)(model + 0x10C);
            if (!Mem.readable(bundle, 0x10)) return list;
            count = *(int*)(bundle + 4); ptrs = bundle + 0x10;
        }
        if (count <= 0 || count > 64 || !Mem.readable(ptrs, count * 4)) return list;
        for (int i = 0; i < count; i++) {
            nint o = *(nint*)(ptrs + i * 4);
            if (Mem.readable(o, 2)) { int id = *(short*)o; if (!list.Contains(id)) list.Add(id); }
        }
        return list;
    }

    /// <summary>The loaded motion numbers of an owner, sorted.</summary>
    public static List<int> numbers(int owner) {
        var found = new SortedSet<int>();
        nint node = *FhUtil.ptr_at<nint>(MOTION_LIST);
        for (int guard = 0; node != 0 && guard < 4096 && Mem.readable(node, 0x10); guard++) {
            if (*(short*)(node + 4) == owner) {
                // this node's set, then the owner's further sets (+8 chain)
                for (nint n = node, g2 = 0; n != 0 && g2 < 256 && Mem.readable(n, 0x10); g2++, n = *(nint*)(n + 8))
                    read_set(*(nint*)n, found);
            }
            node = *(nint*)(node + 0xC);
        }
        return found.ToList();
    }

    private static void read_set(nint set, SortedSet<int> into) {
        if (!Mem.readable(set, 0x10)) return;
        int count = *(short*)(set + 8);
        nint entries = *(nint*)(set + 0xC);
        if (count <= 0 || count > 2048 || !Mem.readable(entries, count * 0x10)) return;
        for (int i = 0; i < count; i++) into.Add(*(ushort*)(entries + i * 0x10));
    }

    /// <summary>Every motion id the actor can play, owner by owner.</summary>
    public static List<int> available(Actor* a) {
        var ids = new List<int>();
        foreach (int o in owners(a)) foreach (int n in numbers(o)) ids.Add(o << 16 | n);
        return ids;
    }
}
