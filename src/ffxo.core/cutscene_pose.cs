namespace FFXO.Core;

/// <summary>
///     Bone posing on top of the playing motion: per joint, an extra rotation blended in and out over a number of
///     frames. Applied every game frame in PostUpdate, after the game has evaluated the motions and before the frame is
///     drawn (seen working in game 2026-12-03): the joint's LOCAL matrix in m_currentPose (see <see cref="Skeleton"/>)
///     becomes <c>R * local</c>. Rotations are degrees about X, Y, Z: of the joint's own axes, or in body space (the
///     model's axes: X across the body, Y down, Z front to back), which the joint's rest orientation turns into its own
///     axes, so one preset means the same on every skeleton.
///     If the game has not re-posed a joint since our last write (no motion playing), the original matrix we kept is
///     used again, so the rotation never accumulates.
/// </summary>
public static unsafe class Poses {
    public static Action<string>? log;

    private sealed class Bone {
        public Vector3 from, to;            // degrees
        public int left, total;
        public bool clearing;
        public Matrix4x4 base_pose, written;
        public bool has_written;
        public Matrix4x4? body;             // rest orientation of the joint in model space, for body-space rotations
        public Vector3 now => total <= 0 ? to : Vector3.Lerp(from, to, 1 - left / (float)total);
    }

    private static readonly Dictionary<nint, Dictionary<int, Bone>> _actors = new();
    private static readonly object _lock = new();

    public static bool any { get { lock (_lock) return _actors.Count > 0; } }

    /// <summary>Call once per game frame (PostUpdate, game thread).</summary>
    public static void frame() => tick();

    /// <summary>Blends the given joints to the given rotations over <paramref name="frames"/>; <paramref name="body"/>: in body space.</summary>
    public static void set(Actor* a, IReadOnlyDictionary<int, Vector3> joints, int frames, bool body = false) {
        if (a == null) return;
        Matrix4x4[] rest = [];
        if (body) {
            nint inst = GameAddrs.actor_mesh_instance(a);
            if (inst == 0 || !GameAddrs.is_mesh_instance(inst, out nint mesh, out _, out _)) return;
            rest = Skeleton.rest_world(mesh);
        }
        lock (_lock) set_locked(a, joints, frames, body, rest);
    }

    private static void set_locked(Actor* a, IReadOnlyDictionary<int, Vector3> joints, int frames, bool body, Matrix4x4[] rest) {
        if (!_actors.TryGetValue((nint)a, out var bones)) _actors[(nint)a] = bones = new();
        foreach (var (j, rot) in joints) {
            if (body && (j < 0 || j >= rest.Length)) continue;
            if (!bones.TryGetValue(j, out var b)) bones[j] = b = new Bone();
            Matrix4x4? frame = null;
            if (body) { var m = rest[j]; m.Translation = Vector3.Zero; frame = m; }
            b.from = b.body.HasValue == frame.HasValue ? b.now : Vector3.Zero;   // switching spaces: start the blend afresh
            b.body = frame;
            b.to = rot; b.left = b.total = Math.Max(frames, 0); b.clearing = false;
        }
    }

    /// <summary>Blends every overridden joint of the actor back to the motion's pose.</summary>
    public static void clear(Actor* a, int frames) {
        lock (_lock) {
            if (a == null || !_actors.TryGetValue((nint)a, out var bones)) return;
            foreach (var b in bones.Values) { b.from = b.now; b.to = Vector3.Zero; b.left = b.total = Math.Max(frames, 0); b.clearing = true; }
        }
    }

    /// <summary>The aliases <see cref="Skeleton.auto_aliases"/> finds on the actor's skeleton (empty if none).</summary>
    public static IReadOnlyDictionary<string, int> auto_aliases(Actor* a) {
        nint inst = a == null ? 0 : GameAddrs.actor_mesh_instance(a);
        return inst != 0 && GameAddrs.is_mesh_instance(inst, out nint mesh, out _, out _) ? Skeleton.auto_aliases(mesh) : new Dictionary<string, int>();
    }

    public static void clear_all() { lock (_lock) _actors.Clear(); }

    /// <summary>The current extra rotation of a joint (for the editor).</summary>
    public static Vector3? get(Actor* a, int joint) {
        lock (_lock) return a != null && _actors.TryGetValue((nint)a, out var bones) && bones.TryGetValue(joint, out var b) ? b.now : null;
    }

    private static Matrix4x4 rotation(Vector3 deg) {
        const float R = MathF.PI / 180;
        return Matrix4x4.CreateRotationX(deg.X * R) * Matrix4x4.CreateRotationY(deg.Y * R) * Matrix4x4.CreateRotationZ(deg.Z * R);
    }

    private static bool same(in Matrix4x4 a, in Matrix4x4 b) {
        for (int i = 0; i < 4; i++) for (int k = 0; k < 4; k++) if (MathF.Abs(a[i, k] - b[i, k]) > 1e-4f) return false;
        return true;
    }

    private static void store(float* m, in Matrix4x4 v) {
        m[0] = v.M11; m[1] = v.M12; m[2] = v.M13; m[3] = v.M14;
        m[4] = v.M21; m[5] = v.M22; m[6] = v.M23; m[7] = v.M24;
        m[8] = v.M31; m[9] = v.M32; m[10] = v.M33; m[11] = v.M34;
        m[12] = v.M41; m[13] = v.M42; m[14] = v.M43; m[15] = v.M44;
    }

    private static void tick() { lock (_lock) tick_locked(); }

    private static void tick_locked() {
        if (_actors.Count == 0) return;
        foreach (var (ap, bones) in _actors.ToList()) {
            Actor* a = (Actor*)ap;
            nint inst = GameAddrs.actor_in_use(a) ? GameAddrs.actor_mesh_instance(a) : 0;
            if (inst == 0 || !GameAddrs.is_mesh_instance(inst, out _, out int joints, out nint pose)) { _actors.Remove(ap); continue; }
            foreach (var (j, b) in bones.ToList()) {
                if (j < 0 || j >= joints) { bones.Remove(j); continue; }
                float* m = (float*)(pose + j * 64);
                var cur = Skeleton.load(m);
                if (!(b.has_written && same(cur, b.written))) b.base_pose = cur;   // the game re-posed it this frame
                if (b.left > 0) b.left--;
                var rot = rotation(b.now);
                if (b.body is Matrix4x4 f) rot = f * rot * Matrix4x4.Transpose(f);   // W R W^-1: a model-space turn about the joint
                var result = rot * b.base_pose;
                store(m, result);
                b.written = result; b.has_written = true;
                if (b.clearing && b.left == 0) { store(m, b.base_pose); bones.Remove(j); }
            }
            if (bones.Count == 0) _actors.Remove(ap);
        }
    }
}
