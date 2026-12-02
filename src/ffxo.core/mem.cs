using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Safe-ish memory reads for debug probes: checks that a range is committed and readable before touching it.
///     The game is large-address-aware, so addresses use unsigned 64-bit arithmetic: a 32-bit <c>nint</c> is signed
///     and overflows past 0x7FFFFFFF.
/// </summary>
public static unsafe partial class Mem {
    [StructLayout(LayoutKind.Sequential)]
    private struct MEMORY_BASIC_INFORMATION {   // 32-bit layout
        public nuint BaseAddress;
        public nuint AllocationBase;
        public uint  AllocationProtect;
        public nuint RegionSize;
        public uint  State;
        public uint  Protect;
        public uint  Type;
    }

    [LibraryImport("kernel32.dll")]
    private static partial nuint VirtualQuery(nuint address, out MEMORY_BASIC_INFORMATION buffer, nuint length);

    private const uint  MEM_COMMIT        = 0x1000;
    private const uint  READABLE          = 0x02 | 0x04 | 0x08 | 0x20 | 0x40 | 0x80; // R, RW, WC, XR, XRW, XWC
    private const uint  GUARD_OR_NOACCESS = 0x100 | 0x01;
    private const ulong ADDRESS_LIMIT     = 0x1_0000_0000;

    // single-region cache: probes read many nearby addresses
    private static ulong _cached_lo, _cached_hi;

    public static bool readable(nint address, int length) => readable((ulong)(uint)address, length);

    public static bool readable(ulong address, int length) {
        if (address < 0x10000 || length <= 0) return false;
        ulong end = address + (ulong)length;
        if (end > ADDRESS_LIMIT) return false;
        if (address >= _cached_lo && end <= _cached_hi) return true;
        if (VirtualQuery((nuint)address, out var mbi, (nuint)sizeof(MEMORY_BASIC_INFORMATION)) == 0) return false;
        if (mbi.State != MEM_COMMIT || (mbi.Protect & READABLE) == 0 || (mbi.Protect & GUARD_OR_NOACCESS) != 0) return false;
        ulong lo = mbi.BaseAddress, hi = lo + mbi.RegionSize;
        if (end > hi) return false;
        _cached_lo = lo;
        _cached_hi = hi;
        return true;
    }

    /// <summary>Forget the cached region (call at the start of each probe, since memory can be freed between frames).</summary>
    public static void reset() { _cached_lo = _cached_hi = 0; }

    public static nint ptr_at(nint address) => (nint)(*(uint*)address);
}
