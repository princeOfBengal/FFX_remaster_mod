using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     A location's own copies of game files (plan milestone C2, docs/maps.md "Files of its own"). A location may carry
///     files under <c>maps/&lt;id&gt;/build/&lt;archive path&gt;</c> (made by tools/maps/vpa.py, e.g. its source map's
///     mapout.vpa with a new floor). While that location is the current scene, the game opening that archive path gets
///     the location's file instead.
///     <para>Every game file is opened through Phyre's <c>PStreamFile</c> constructor (offset 0x207BC0, thiscall:
///     <c>(this, path, read_only, p3, p4, p5)</c>), file-size queries included. The struct starts with an OS handle
///     and a VBF file pointer; a loose file is served by opening it with CreateFileW, storing the handle and clearing
///     the VBF pointer. Fahrenheit's EFL loader serves its replacement files the same way and is chained with this
///     hook.</para>
/// </summary>
public static unsafe partial class Maps {
    private const nint STREAM_OPEN = 0x207BC0;

    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    private delegate nint d_open(nint self, byte* path, int read_only, uint p3, uint p4, int p5);
    private static d_open? _h_open, _n_open;

    /// <summary>Log every map and event file the game opens; quest command <c>files on|off</c>.</summary>
    public static bool trace_files;

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern nint CreateFileW(string name, uint access, uint share, nint security, uint disposition, uint flags, nint template);
    private const uint GENERIC_READ = 0x80000000, FILE_SHARE_READ = 1, OPEN_EXISTING = 3, FILE_FLAG_SEQUENTIAL_SCAN = 0x08000000;

    private static bool install_files(FhModule owner) {
        _h_open = h_open;
        return new FhCallHandle<d_open>(new FhCallLocation(STREAM_OPEN, 0)).hook(owner, _h_open);
    }

    /// <summary>"../../../ffx_ps2/ffx/Master/..." or "/FFX_PS2/..." -> "ffx_ps2/ffx/master/...".</summary>
    private static string archive_key(string path) {
        string p = path.Replace('\\', '/').ToLowerInvariant();
        int at = p.IndexOf("ffx_ps2/", StringComparison.Ordinal);
        return at >= 0 ? p[at..] : p.TrimStart('.', '/');
    }

    /// <summary>The files under maps/&lt;id&gt;/build/, by archive path.</summary>
    private static void scan_files(MapDef m) {
        m.files.Clear();
        string root = Path.Combine(dir, m.id, "build");
        if (!Directory.Exists(root)) return;
        foreach (string f in Directory.GetFiles(root, "*", SearchOption.AllDirectories))
            m.files[archive_key(Path.GetRelativePath(root, f))] = f;
    }

    private static nint h_open(nint self, byte* path, int read_only, uint p3, uint p4, int p5) {
        _n_open ??= new FhCallHandle<d_open>(new FhCallLocation(STREAM_OPEN, 0)).chain_from(_h_open!).fnptr;
        var m = current;
        if (path != null && (trace_files || m is { files.Count: > 0 })) {
            string key = archive_key(Marshal.PtrToStringAnsi((nint)path) ?? "");
            if (m != null && read_only != 0 && m.files.TryGetValue(key, out string? file)) {
                nint h = CreateFileW(file, GENERIC_READ, FILE_SHARE_READ, 0, OPEN_EXISTING, FILE_FLAG_SEQUENTIAL_SCAN, 0);
                if (h != -1) {
                    *(nint*)self = h;          // PStreamFile.handle_os
                    *(nint*)(self + 4) = 0;    // PStreamFile.handle_vbf
                    log?.Invoke($"Maps: {m.id} serves its own {key} (scene {scenes})");
                    return self;
                }
                log?.Invoke($"Maps: {m.id}: could not open {file} (error {Marshal.GetLastWin32Error()}); the game's file is used");
            }
            else if (trace_files && (key.Contains("/map/", StringComparison.Ordinal) || key.Contains("/event/", StringComparison.Ordinal)
                                     || key.Contains("/btlmap/", StringComparison.Ordinal) || key.Contains("/battle/", StringComparison.Ordinal)))
                log?.Invoke($"Maps: game opens {key} (scene {scenes}{(m != null ? $", in {m.id}" : "")}, read_only {read_only})");
        }
        return _n_open!(self, path, read_only, p3, p4, p5);
    }
}
