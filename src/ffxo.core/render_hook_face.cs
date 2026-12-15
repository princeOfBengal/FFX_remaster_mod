using System.Runtime.InteropServices;
using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     Plan milestone A6, faces (docs/re/ffx-exe.md, "Faces"). The game draws eyes as small textures laid over the face
///     (its face shader's anim layers), not with bones; the mouth is two joints under the head, which our skin follows
///     already. So:
///     <list type="bullet">
///         <item>at the game's face draw (one we hide), ffxo_render copies the eye layers the game binds and lays them
///         over our face the same way, and knows from each texture's pixels which frame it is (open, half, closed, ...);
///         it adds a blink of its own when the game has not blinked for a while;</item>
///         <item>the head can turn to look at the camera or another actor (<see cref="Look"/>): the neck and head turn
///         together, within a cone, easing in and out.</item>
///     </list>
///     Command <c>face …</c> (see <see cref="face_command"/>).
/// </summary>
public static unsafe partial class RenderHook {
    private static delegate* unmanaged[Cdecl]<nint, int, int, int> _face_capture;
    private static delegate* unmanaged[Cdecl]<byte*, float, int> _face_set;
    private static delegate* unmanaged[Cdecl]<void> _face_reset;
    private static delegate* unmanaged[Cdecl]<nint> _face_status;

    private static void load_face_exports(nint lib) {
        if (NativeLibrary.TryGetExport(lib, "ffxo_render_face_capture", out nint fc) && NativeLibrary.TryGetExport(lib, "ffxo_render_face_set", out nint fs)
            && NativeLibrary.TryGetExport(lib, "ffxo_render_face_reset", out nint fr) && NativeLibrary.TryGetExport(lib, "ffxo_render_face_status", out nint fst)) {
            _face_capture = (delegate* unmanaged[Cdecl]<nint, int, int, int>)fc;
            _face_set = (delegate* unmanaged[Cdecl]<byte*, float, int>)fs;
            _face_reset = (delegate* unmanaged[Cdecl]<void>)fr;
            _face_status = (delegate* unmanaged[Cdecl]<nint>)fst;
        }
    }

    /// <summary>Render thread: the game is drawing segment <paramref name="segment"/> of a replaced actor (a draw we hide).</summary>
    private static void face_capture(nint ctx, Replacement r, int segment) {
        if (_face_capture != null && segment >= 0 && r.model >= 0) _face_capture(ctx, r.model, segment);
    }

    public static string face_status {
        get {
            string s = _face_status == null ? "no face exports" : Marshal.PtrToStringAnsi(_face_status()) ?? "?";
            string mode = Look.mode switch { 1 => "the camera", 2 => $"actor {Look.actor}", _ => "nothing" };
            s += $"; look at {mode} (within {Look.max_degrees:0} degrees, neck {Look.neck_share:0.##}, speed {Look.speed:0.#})";
            foreach (var r in _replacements)
                if (r.look != null) s += $"; {r.name}: looking {r.look.weight:0.00}, turned {r.look.degrees:0} degrees, {r.look.frames_looking} frames";
            return s;
        }
    }

    /// <summary>
    ///     "face": the settings and what the eyes show; "face mirror on|off" (the game's eye frames on our face);
    ///     "face blink game|auto|always" (only the game's blinks; ours when the game has not blinked for a while; ours
    ///     always); "face blink_every &lt;min&gt; &lt;max&gt;" (seconds); "face blink_time &lt;seconds&gt;";
    ///     "face look off|camera" or "face look actor &lt;slot&gt;"; "face look_max &lt;degrees&gt;";
    ///     "face look_neck &lt;0..1&gt;" (the neck's share of the turn); "face look_speed &lt;per second&gt;".
    /// </summary>
    public static string face_command(string[] a) {
        var inv = System.Globalization.CultureInfo.InvariantCulture;
        bool num(string s, out float v) => float.TryParse(s, System.Globalization.NumberStyles.Float, inv, out v);
        int set(string name, float v) {
            if (_face_set == null) return -1;
            byte[] n = System.Text.Encoding.ASCII.GetBytes(name + "\0");
            fixed (byte* np = n) return _face_set(np, v);
        }
        string? error = null;
        float x = 0, y = 0;
        if (a.Length == 0) { }
        else if (a.Length == 2 && a[0] == "mirror" && a[1] is "on" or "off") set("mirror", a[1] == "on" ? 1 : 0);
        else if (a.Length == 2 && a[0] == "blink" && a[1] is "game" or "auto" or "always") set("blink", a[1] switch { "game" => 0, "auto" => 1, _ => 2 });
        else if (a.Length == 3 && a[0] == "blink_every" && num(a[1], out x) && num(a[2], out y)) { set("interval_min", x); set("interval_max", y); }
        else if (a.Length == 2 && a[0] == "blink_time" && num(a[1], out x)) set("duration", x);
        else if (a.Length == 2 && a[0] == "look" && a[1] is "off" or "camera") Look.mode = a[1] == "camera" ? 1 : 0;
        else if (a.Length == 3 && a[0] == "look" && a[1] == "actor" && int.TryParse(a[2], out int slot) && slot >= 0) { Look.mode = 2; Look.actor = slot; }
        else if (a.Length == 2 && a[0] == "look_max" && num(a[1], out x)) Look.max_degrees = Math.Clamp(x, 5, 90);   // past 90 the head twists back over the shoulder
        else if (a.Length == 2 && a[0] == "look_neck" && num(a[1], out x)) Look.neck_share = Math.Clamp(x, 0, 1);
        else if (a.Length == 2 && a[0] == "look_speed" && num(a[1], out x)) Look.speed = Math.Clamp(x, 0.5f, 30);
        else error = "face [mirror on|off | blink game|auto|always | blink_every <min> <max> | blink_time <s> | look off|camera | " +
                     "look actor <slot> | look_max <degrees> | look_neck <0..1> | look_speed <per s>]";
        if (_face_set == null) error = (error != null ? error + "; " : "") + "ffxo_render has no face exports";
        return (error != null ? error + "; " : "") + face_status;
    }

    /// <summary>
    ///     A6: the head turned to look at something, on top of the game's pose: the neck takes part of the turn and the
    ///     head the rest, so the eyes (a point in the head's frame) face the target. Only within a cone around where the
    ///     animation points the face; out of it, or with nothing to look at, it eases back to the game's pose. Works on
    ///     the joint world matrices (row-vector form, game space) before the chains are simulated.
    /// </summary>
    public sealed class Look {
        // settings (the "face look…" commands)
        public static volatile int mode;                // 0 off, 1 the camera, 2 an actor
        public static volatile int actor;               // its slot, for mode 2
        public static float max_degrees = 60, neck_share = 0.35f, speed = 5;

        private int _neck, _head;
        private int[] _neck_tree = [], _head_tree = [];   // the game joints each turns (itself and what hangs on it)
        private Vector3 _eye_local, _forward_local;     // in the head joint's frame
        private Quaternion _turn = Quaternion.Identity;
        private long _last;
        public float weight, degrees;
        public ulong frames_looking;

        /// <summary>From the spec's "face" / "look": {"neck": name, "head": name, "eyes": [x, y, z] (model space)}.</summary>
        public static Look? create(JsonElement e, string[] names, int[] parents, Matrix4x4[] ibm, int game, ref string note) {
            int neck = Array.IndexOf(names, e.GetProperty("neck").GetString()), head = Array.IndexOf(names, e.GetProperty("head").GetString());
            if (neck < 0 || head < 0 || neck >= game || head >= game) { note += "; look: neck or head joint not found"; return null; }
            var eyes = e.GetProperty("eyes");
            var p = new Vector3(eyes[0].GetSingle(), eyes[1].GetSingle(), eyes[2].GetSingle());
            int[] tree(int root) {
                var inside = new bool[game];
                inside[root] = true;
                for (int j = root + 1; j < game; j++) inside[j] = parents[j] >= 0 && inside[parents[j]];
                return Enumerable.Range(0, game).Where(j => inside[j]).ToArray();
            }
            var look = new Look {
                _neck = neck, _head = head, _neck_tree = tree(neck), _head_tree = tree(head),
                _eye_local = Vector3.Transform(p, ibm[head]),
                _forward_local = Vector3.Normalize(Vector3.TransformNormal(new Vector3(0, 0, -1), ibm[head])),   // the model faces -Z
            };
            if (Array.IndexOf(look._neck_tree, head) < 0) { note += "; look: the head does not hang on the neck"; return null; }
            return look;
        }

        public void reset() { _turn = Quaternion.Identity; weight = 0; _last = 0; }

        /// <summary>Render thread: turns the neck and head in <paramref name="world"/> towards the target.</summary>
        public void apply(Matrix4x4[] world, Vector3 camera) {
            long now = System.Diagnostics.Stopwatch.GetTimestamp();
            float dt = _last == 0 ? 0 : Math.Clamp((float)((now - _last) / (double)System.Diagnostics.Stopwatch.Frequency), 0, 0.1f);
            _last = now;
            if (mode == 0 && weight < 1e-3f) { weight = 0; degrees = 0; return; }
            Matrix4x4 H = world[_head];
            Vector3 eye = Vector3.Transform(_eye_local, H), forward = Vector3.Normalize(Vector3.TransformNormal(_forward_local, H));
            bool want = false;
            Quaternion target = _turn;
            if (target_point(camera, out Vector3 at)) {
                Vector3 d = at - eye;
                if (d.Length() > 0.5f) {
                    d = Vector3.Normalize(d);
                    float angle = MathF.Acos(Math.Clamp(Vector3.Dot(forward, d), -1, 1));
                    if (angle <= max_degrees * MathF.PI / 180) { want = true; target = from_to(forward, d); }
                }
            }
            float k = 1 - MathF.Exp(-speed * dt);
            weight += ((want ? 1 : 0) - weight) * k;
            _turn = Quaternion.Slerp(_turn, target, k);
            var whole = Quaternion.Slerp(Quaternion.Identity, _turn, weight);
            degrees = 2 * MathF.Acos(Math.Clamp(MathF.Abs(whole.W), 0, 1)) * 180 / MathF.PI;
            if (degrees < 0.05f) return;
            frames_looking++;
            // the neck takes its share about its own joint; the head the rest about its own (whole = neck, then head)
            var neck = Quaternion.Slerp(Quaternion.Identity, whole, neck_share);
            turn(world, _neck_tree, world[_neck].Translation, neck);
            turn(world, _head_tree, world[_head].Translation, whole * Quaternion.Inverse(neck));
        }

        private static bool target_point(Vector3 camera, out Vector3 at) {
            at = camera;
            if (mode == 1) return true;
            if (mode != 2) return false;
            Actor* actors = Globals.actors;
            int slot = actor;
            if (actors == null || slot >= GameAddrs.actor_count || !GameAddrs.actor_in_use(&actors[slot])) return false;
            Vector4 p = actors[slot].chr_pos_vec;
            at = new Vector3(p.X, p.Y - 16, p.Z);   // about eye height (Y down)
            return true;
        }

        private static Quaternion from_to(Vector3 a, Vector3 b) {
            Vector3 axis = Vector3.Cross(a, b);
            float s = axis.Length(), c = Vector3.Dot(a, b);
            if (s < 1e-6f) return Quaternion.Identity;
            return Quaternion.CreateFromAxisAngle(axis / s, MathF.Atan2(s, c));
        }

        private static void turn(Matrix4x4[] world, int[] joints, Vector3 pivot, Quaternion q) {
            var m = Matrix4x4.CreateTranslation(-pivot) * Matrix4x4.CreateFromQuaternion(q) * Matrix4x4.CreateTranslation(pivot);
            foreach (int j in joints) world[j] *= m;
        }
    }
}
