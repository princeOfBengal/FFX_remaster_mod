namespace FFXO.Core;

/// <summary>
///     The game's scene camera, as the renderer uses it for character draws (confirmed against a RenderDoc capture:
///     the per-draw constant buffer holds View, Projection and World = diag(-1, -1, 1)).
///     <para>
///     The static matrices in FFX.exe are shared scratch: other passes (UI, post) overwrite them later in the frame,
///     so they are sampled on the GAME thread (PostUpdate), where they hold the scene camera, and only accepted when
///     they look like one. Module offsets: projection +0x88FC08, camera-to-world +0x88FCFC, view +0x88FD3C.
///     </para>
///     Mapping game-space points (live pose joints, Y down) to the screen, in row-vector form:
///     <c>clip = p · World · View · Projectionᵀ</c>, World = diag(-1, -1, 1).
/// </summary>
public static unsafe class GameCamera {
    public const nint PROJ = 0x88FC08, CAM_TO_WORLD = 0x88FCFC, VIEW = 0x88FD3C;

    public static readonly Matrix4x4 WORLD = Matrix4x4.CreateScale(-1, -1, 1);

    private static readonly object _lock = new();
    private static Matrix4x4 _view, _proj;
    private static Vector3 _eye;
    private static bool _valid;
    public static ulong samples, accepted;

    /// <summary>Call from PostUpdate (game thread).</summary>
    public static void sample() {
        samples++;
        if (from_gpu) return;   // the GPU-side camera (GpuCameraHook) is authoritative once it has delivered
        float* p = FhUtil.ptr_at<float>(PROJ), v = FhUtil.ptr_at<float>(VIEW), c = FhUtil.ptr_at<float>(CAM_TO_WORLD);
        // perspective projection: x/y scales, w = -z, infinite far plane
        if (!(p[0] > 0.1f && p[5] > 0.1f && MathF.Abs(p[11] + 1) < 1e-3f && MathF.Abs(p[15]) < 1e-3f)) return;
        Matrix4x4 V = Skeleton.load(v), C = Skeleton.load(c);
        // view must be the inverse of camera-to-world, and not the trivial axis flip other passes leave behind
        if (!Matrix4x4.Invert(C, out var Ci) || !close(Ci, V, 1e-2f)) return;
        var eye = C.Translation;
        if (eye.LengthSquared() < 4f) return;
        lock (_lock) {
            _view = V; _proj = Matrix4x4.Transpose(Skeleton.load(p)); _eye = eye; _valid = true;   // memory copy is the transpose of the GPU rows
        }
        accepted++;
    }

    private static bool _from_gpu;

    /// <summary>
    ///     From a character-draw constant buffer (render thread): view rows 4-7 and projection rows 8-11 are row-major
    ///     for column vectors, so they are transposed into the row-vector form used here.
    /// </summary>
    public static void set_from_gpu(float* view_rows, float* proj_rows, float* eye_row) {
        Matrix4x4 V = Skeleton.load(view_rows), P = Skeleton.load(proj_rows);
        lock (_lock) {
            _view = Matrix4x4.Transpose(V);
            _proj = P;                 // try_get transposes it again: rows-as-stored for column vectors
            _eye = new Vector3(eye_row[0], eye_row[1], eye_row[2]);
            _valid = true;
            _from_gpu = true;
        }
    }

    public static bool from_gpu { get { lock (_lock) return _from_gpu; } }

    public static bool try_get(out Matrix4x4 world_to_clip, out Vector3 eye) {
        lock (_lock) {
            world_to_clip = WORLD * _view * Matrix4x4.Transpose(_proj);
            eye = _eye;
            return _valid;
        }
    }

    /// <summary>The view matrix (row-vector form, render space) and eye, for tools that need the view direction.</summary>
    public static bool try_get_view(out Matrix4x4 view, out Vector3 eye) {
        lock (_lock) {
            view = _view;
            eye = _eye;
            return _valid;
        }
    }

    /// <summary>
    ///     Half the field of view as tangents (horizontal, vertical), from the sampled projection's x and y scales.
    ///     False until a scene camera was sampled.
    /// </summary>
    public static bool try_get_fov(out float tan_half_x, out float tan_half_y) {
        lock (_lock) {
            tan_half_x = _proj.M11 > 0.1f ? 1 / _proj.M11 : 0;
            tan_half_y = _proj.M22 > 0.1f ? 1 / _proj.M22 : 0;
            return _valid && tan_half_x > 0 && tan_half_y > 0;
        }
    }

    private static bool close(Matrix4x4 a, Matrix4x4 b, float tol) {
        for (int r = 0; r < 4; r++)
            for (int k = 0; k < 4; k++)
                if (MathF.Abs(a[r, k] - b[r, k]) > tol * MathF.Max(1, MathF.Abs(b[r, k]))) return false;
        return true;
    }
}
