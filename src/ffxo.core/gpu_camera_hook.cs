using System.Reflection;
using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Takes the scene camera from what the GPU actually receives: hooks ID3D11DeviceContext::UpdateSubresource and,
///     for character-draw constant buffers (layout from a RenderDoc capture, see docs/re/ffx-exe.md), copies
///     View (rows 4-7) and Projection (rows 8-11). A buffer is accepted when rows 8-11 are a perspective
///     projection and rows 40-43 are a character World matrix: diag(-1, -1, 1), bare in cutscenes, times the character's
///     upright placement in the field and in battle.
/// </summary>
public static unsafe class GpuCameraHook {
    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    public delegate void d_UpdateSubresource(nint ctx, nint dst, uint subresource, nint box, nint src, uint row_pitch, uint depth_pitch);

    private const int VTBL_UPDATE_SUBRESOURCE = 48;   // ID3D11DeviceContext
    private const int VTBL_RESOURCE_GET_TYPE  = 7;    // ID3D11Resource::GetType
    private const int VTBL_BUFFER_GET_DESC    = 10;   // ID3D11Buffer::GetDesc
    private const int ROWS_NEEDED = 44;

    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    public delegate void d_DrawIndexed(nint ctx, uint index_count, uint start_index, int base_vertex);

    private const int VTBL_DRAW_INDEXED = 12;          // ID3D11DeviceContext

    private static d_UpdateSubresource? _hook, _next;
    private static d_DrawIndexed? _draw_hook, _draw_next;
    private static nint _target;
    public static ulong seen, accepted;

    /// <summary>
    ///     A3: what each character constant buffer last held, set when it is uploaded: a scene pass (perspective,
    ///     upright world), placed or with the bare flip of cutscenes; shadow passes and anything else are not stored.
    ///     The game uploads a batch of them and then draws, binding each to VS slot 0, so a draw is classified by the
    ///     buffer bound there, not by the last upload. Render thread only.
    /// </summary>
    public enum CbKind { None, Placed, BareFlip }
    private static readonly Dictionary<nint, CbKind> _buffers = new();
    private static volatile bool _clear_buffers;
    public static void forget_buffers() => _clear_buffers = true;   // room change: buffers are freed and reallocated

    private const int VTBL_VS_GET_CONSTANT_BUFFERS = 72;

    private static CbKind bound_kind(nint ctx) {
        nint cb = 0;
        ((delegate* unmanaged[Stdcall]<nint, uint, uint, nint*, void>)(*(nint**)ctx)[VTBL_VS_GET_CONSTANT_BUFFERS])(ctx, 0, 1, &cb);
        if (cb == 0) return CbKind.None;
        ((delegate* unmanaged[Stdcall]<nint, uint>)(*(nint**)cb)[2])(cb);   // Release: the context still holds it
        return _buffers.TryGetValue(cb, out var k) ? k : CbKind.None;
    }

    public static bool install(FhModule owner, out string note) {
        note = "";
        nint ctx = 0;
        foreach (var mc in FhApi.Mods.get_modules()) {
            object m = mc.Module;
            if (m.GetType().Name != "FhImguiModule") continue;
            var f = m.GetType().GetField("_ptr_device_ctx", BindingFlags.NonPublic | BindingFlags.Instance);
            if (f?.GetValue(m) is Pointer p) ctx = (nint)Pointer.Unbox(p);
        }
        if (ctx == 0) { note = "device context not found"; return false; }
        _target = ((nint*)*(nint*)ctx)[VTBL_UPDATE_SUBRESOURCE];
        _hook = h_update;
        var handle = new FhCallHandle<d_UpdateSubresource>(new FhCallLocation(_target));
        if (!handle.hook(owner, _hook)) { note = "hook failed"; return false; }
        _next = new FhCallHandle<d_UpdateSubresource>(new FhCallLocation(_target)).chain_from(_hook).fnptr;
        // A3: DrawIndexed, to hide the replaced actor's draws
        nint draw = ((nint*)*(nint*)ctx)[VTBL_DRAW_INDEXED];
        _draw_hook = h_draw_indexed;
        var dh = new FhCallHandle<d_DrawIndexed>(new FhCallLocation(draw));
        if (!dh.hook(owner, _draw_hook)) { note = $"UpdateSubresource @ {(uint)_target:X8} hooked; DrawIndexed hook failed"; return true; }
        _draw_next = new FhCallHandle<d_DrawIndexed>(new FhCallLocation(draw)).chain_from(_draw_hook).fnptr;
        note = $"UpdateSubresource @ {(uint)_target:X8} and DrawIndexed @ {(uint)draw:X8} hooked";
        return true;
    }

    private static void h_draw_indexed(nint ctx, uint index_count, uint start_index, int base_vertex) {
        bool skip = false;
        try {
            if (RenderHook.replace) {
                if (_clear_buffers) { _clear_buffers = false; _buffers.Clear(); }
                var kind = bound_kind(ctx);
                if (kind != CbKind.None) skip = RenderHook.on_draw_indexed(ctx, kind == CbKind.BareFlip);
            }
        }
        catch { /* draw as the game wanted */ }
        if (!skip) _draw_next!(ctx, index_count, start_index, base_vertex);
    }

    private static void h_update(nint ctx, nint dst, uint subresource, nint box, nint src, uint row_pitch, uint depth_pitch) {
        try {
            if (box == 0 && src != 0 && dst != 0) inspect(ctx, dst, (float*)src);
        }
        catch { /* never let diagnostics break rendering */ }
        _next!(ctx, dst, subresource, box, src, row_pitch, depth_pitch);
    }

    // Diagnostics for buffers that fail the filter (A2: the Calm Lands field accepted none). A sample is taken when the
    // string is empty; core_module logs and clears them.
    public static ulong rejected_projection, rejected_world, accepted_bare_flip;
    public static readonly Dictionary<uint, ulong> sizes_seen = new();
    public static string sample_projection = "", sample_world = "";

    private static string rows(float* cb, int first, int count) {
        var sb = new System.Text.StringBuilder();
        for (int r = first; r < first + count; r++) {
            float* q = cb + r * 4;
            sb.Append($" r{r}[{q[0]:G5} {q[1]:G5} {q[2]:G5} {q[3]:G5}]");
        }
        return sb.ToString();
    }

    private static void inspect(nint ctx, nint dst, float* cb) {
        nint* vt = *(nint**)dst;
        // only constant buffers with at least ROWS_NEEDED float4 rows
        int dim;
        ((delegate* unmanaged[Stdcall]<nint, int*, void>)vt[VTBL_RESOURCE_GET_TYPE])(dst, &dim);
        if (dim != 1) return;                                       // D3D11_RESOURCE_DIMENSION_BUFFER
        uint* desc = stackalloc uint[6];                            // ByteWidth, Usage, BindFlags, CPUAccess, Misc, Stride
        ((delegate* unmanaged[Stdcall]<nint, uint*, void>)vt[VTBL_BUFFER_GET_DESC])(dst, desc);
        if ((desc[2] & 0x4) == 0 || desc[0] < ROWS_NEEDED * 16) return;   // D3D11_BIND_CONSTANT_BUFFER
        seen++;
        lock (sizes_seen) { sizes_seen.TryGetValue(desc[0], out ulong n); sizes_seen[desc[0]] = n + 1; }
        // character draw constants are about 7 KB (6992-7136 bytes)
        bool character_sized = desc[0] >= 4096;
        if (character_sized) {
            if (_clear_buffers) { _clear_buffers = false; _buffers.Clear(); }
            _buffers.Remove(dst);
        }
        // rows 8-11: [xs 0 0 0] [0 ys 0 0] [0 0 -1 *] [0 0 -1 0]
        float* p = cb + 32;
        if (!(p[0] > 0.1f && p[5] > 0.1f && p[1] == 0 && p[4] == 0 && MathF.Abs(p[10] + 1) < 1e-3f && MathF.Abs(p[14] + 1) < 1e-3f && p[15] == 0)) {
            rejected_projection++;
            if (sample_projection.Length == 0) sample_projection = $"size {desc[0]}:{rows(cb, 3, 9)}{rows(cb, 40, 4)}";
            return;
        }
        // rows 40-43: a character world matrix, diag(-1, -1, 1) times an upright placement. In cutscenes such as the
        // campfire opening it is the bare flip (placement is in the bone palette); in the field and in battle it holds
        // the character's facing and position: [c 0 s tx] [0 -1 0 ty] [s 0 -c tz] [0 0 0 1] (xz block a reflection).
        float* w = cb + 160;
        bool upright = MathF.Abs(w[1]) < 1e-3f && MathF.Abs(w[4]) < 1e-3f && MathF.Abs(w[5] + 1) < 1e-3f && MathF.Abs(w[6]) < 1e-3f && MathF.Abs(w[9]) < 1e-3f
                       && w[12] == 0 && w[13] == 0 && w[14] == 0 && MathF.Abs(w[15] - 1) < 1e-3f
                       && MathF.Abs(w[0] * w[0] + w[2] * w[2] - 1) < 1e-2f && MathF.Abs(w[0] * w[10] - w[2] * w[8] + 1) < 1e-2f;
        if (!upright) {
            rejected_world++;
            if (sample_world.Length == 0 && desc[0] >= 4096) sample_world = $"size {desc[0]}:{rows(cb, 40, 4)}";
            return;
        }
        bool bare_flip = w[3] == 0 && w[7] == 0 && w[11] == 0 && MathF.Abs(w[0] + 1) < 1e-3f;
        if (bare_flip) accepted_bare_flip++;
        accepted++;
        if (character_sized) _buffers[dst] = bare_flip ? CbKind.BareFlip : CbKind.Placed;
        GameCamera.set_from_gpu(cb + 16, p, cb + 12);
        RenderHook.on_character_constants(ctx);   // A2: our own drawing, while the game's scene targets are bound
    }
}
