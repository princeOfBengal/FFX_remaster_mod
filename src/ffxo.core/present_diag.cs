using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Diagnostic for "Fahrenheit's Present hook fires only once": inspects the swapchain Fahrenheit bound to (via
///     reflection on its ImGui module), where its vtable's Present/Present1 point, their first bytes, and which
///     overlay-type modules are loaded.
/// </summary>
public static unsafe partial class PresentDiag {
    [LibraryImport("kernel32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static partial bool GetModuleHandleExW(uint flags, nint address, out nint module);

    [LibraryImport("kernel32.dll", StringMarshalling = StringMarshalling.Utf16)]
    private static partial uint GetModuleFileNameW(nint module, [Out] char[] buffer, uint size);

    private const uint FROM_ADDRESS = 0x4, UNCHANGED_REFCOUNT = 0x2;

    public static string module_of(nint address) {
        if (!GetModuleHandleExW(FROM_ADDRESS | UNCHANGED_REFCOUNT, address, out nint mod)) return "?";
        var buf = new char[260];
        uint n = GetModuleFileNameW(mod, buf, 260);
        return $"{Path.GetFileName(new string(buf, 0, (int)n))}+{(long)address - (long)mod:X}";
    }

    public static string bytes(nint address, int n) =>
        Mem.readable(address, n) ? string.Join(" ", Enumerable.Range(0, n).Select(i => ((byte*)address)[i].ToString("X2"))) : "unreadable";

    public static nint fahrenheit_swapchain(out string note) {
        note = "";
        foreach (var ctx in FhApi.Mods.get_modules()) {
            object m = ctx.Module;
            if (m.GetType().Name != "FhImguiModule") continue;
            var f = m.GetType().GetField("_ptr_swapchain", BindingFlags.NonPublic | BindingFlags.Instance);
            if (f == null) { note = "field _ptr_swapchain not found"; return 0; }
            object? v = f.GetValue(m);
            return v is Pointer p ? (nint)Pointer.Unbox(p) : 0;
        }
        note = "FhImguiModule not found";
        return 0;
    }

    public static IEnumerable<string> report() {
        nint sc = fahrenheit_swapchain(out string note);
        if (sc == 0) { yield return $"swapchain: none ({note})"; yield break; }
        nint vtbl = Mem.ptr_at(sc);
        yield return $"swapchain {(uint)sc:X8}, vtable {(uint)vtbl:X8} in {module_of(vtbl)}";
        foreach (int slot in new[] { 8, 13, 22 }) {
            nint fn = Mem.ptr_at(vtbl + slot * 4);
            yield return $"  vtbl[{slot}] {(uint)fn:X8} in {module_of(fn)}: {bytes(fn, 12)}";
        }
        var interesting = new[] { "overlay", "hdr", "rtss", "discord", "nvspcap", "special", "dxgi", "d3d11", "reshade", "obs", "medal", "fps", "gameinput", "nvidia", "igo", "uplay", "epic" };
        var mods = Process.GetCurrentProcess().Modules.Cast<ProcessModule>()
            .Where(m => interesting.Any(k => m.ModuleName.Contains(k, StringComparison.OrdinalIgnoreCase)))
            .Select(m => $"{m.ModuleName}@{(uint)m.BaseAddress:X8}");
        yield return $"modules: {string.Join(", ", mods)}";
    }
}
