using System.Reflection;
using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     Takes the scene camera from what the GPU actually receives: hooks ID3D11DeviceContext::UpdateSubresource and,
///     for character-draw constant buffers (layout from a RenderDoc capture, see docs/re/ffx-exe.md), copies
///     View (rows 4-7) and Projection (rows 8-11). A buffer is accepted when rows 8-11 are a perspective
///     projection and rows 40-43 are the character World matrix diag(-1, -1, 1).
/// </summary>
public static unsafe class GpuCameraHook {
    [UnmanagedFunctionPointer(CallingConvention.StdCall)]
    public delegate void d_UpdateSubresource(nint ctx, nint dst, uint subresource, nint box, nint src, uint row_pitch, uint depth_pitch);

    private const int VTBL_UPDATE_SUBRESOURCE = 48;   // ID3D11DeviceContext
    private const int VTBL_RESOURCE_GET_TYPE  = 7;    // ID3D11Resource::GetType
    private const int VTBL_BUFFER_GET_DESC    = 10;   // ID3D11Buffer::GetDesc
    private const int ROWS_NEEDED = 44;

    private static d_UpdateSubresource? _hook, _next;
    private static nint _target;
    public static ulong seen, accepted;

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
        note = $"UpdateSubresource @ {(uint)_target:X8} hooked";
        return true;
    }

    private static void h_update(nint ctx, nint dst, uint subresource, nint box, nint src, uint row_pitch, uint depth_pitch) {
        try {
            if (box == 0 && src != 0 && dst != 0) inspect(dst, (float*)src);
        }
        catch { /* never let diagnostics break rendering */ }
        _next!(ctx, dst, subresource, box, src, row_pitch, depth_pitch);
    }

    private static void inspect(nint dst, float* cb) {
        nint* vt = *(nint**)dst;
        // only constant buffers with at least ROWS_NEEDED float4 rows
        int dim;
        ((delegate* unmanaged[Stdcall]<nint, int*, void>)vt[VTBL_RESOURCE_GET_TYPE])(dst, &dim);
        if (dim != 1) return;                                       // D3D11_RESOURCE_DIMENSION_BUFFER
        uint* desc = stackalloc uint[6];                            // ByteWidth, Usage, BindFlags, CPUAccess, Misc, Stride
        ((delegate* unmanaged[Stdcall]<nint, uint*, void>)vt[VTBL_BUFFER_GET_DESC])(dst, desc);
        if ((desc[2] & 0x4) == 0 || desc[0] < ROWS_NEEDED * 16) return;   // D3D11_BIND_CONSTANT_BUFFER
        seen++;
        // rows 8-11: [xs 0 0 0] [0 ys 0 0] [0 0 -1 *] [0 0 -1 0]
        float* p = cb + 32;
        if (!(p[0] > 0.1f && p[5] > 0.1f && p[1] == 0 && p[4] == 0 && MathF.Abs(p[10] + 1) < 1e-3f && MathF.Abs(p[14] + 1) < 1e-3f && p[15] == 0)) return;
        // rows 40-43: diag(-1, -1, 1)
        float* w = cb + 160;
        if (!(MathF.Abs(w[0] + 1) < 1e-3f && MathF.Abs(w[5] + 1) < 1e-3f && MathF.Abs(w[10] - 1) < 1e-3f && MathF.Abs(w[15] - 1) < 1e-3f
              && MathF.Abs(w[3]) < 1e-3f && MathF.Abs(w[7]) < 1e-3f && MathF.Abs(w[11]) < 1e-3f)) return;
        accepted++;
        GameCamera.set_from_gpu(cb + 16, p, cb + 12);
    }
}
