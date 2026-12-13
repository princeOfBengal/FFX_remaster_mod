namespace FFXO.Core;

/// <summary>
///     Cutscene director (plan section 6.3, "director-driven"): plays a <see cref="Cutscene"/> by calling the game's
///     own event-script functions through <see cref="Atel"/>, one frame at a time from PostUpdate.
///     <list type="bullet">
///       <item>Screen: Sg 0x4005 fade to black / 0x4004 fade in (frames).</item>
///       <item>Control: Std 0x005E takes player control (also hides the minimap), 0x005D gives it back.</item>
///       <item>Actors: Std 0x0013 setPosition; turning is 0x0028 setRotationTarget1 then 0x0019 startRotation; walking
///       is 0x0015 setDestination, 0x0028 (yaw from 0x001F destinationToYaw), 0x0019, 0x0018 startMotion.
///       Ch 0x5047 playActorMotion, 0x5049 awaitActorMotion, 0x504B resetActorMotion, 0x504C setActorMotionSpeed
///       (called from worker 0 with the actor's worker index); on the actor's own worker: 0x5079 setNeck,
///       0x507A setNeckFaceActor, 0x507B setNeckFacePoint, 0x5078 textureSetAnim (face), 0x5008 setHidden.
///       Bone poses: <see cref="Poses"/>.</item>
///       <item>Camera: Cam 0x6002 camSetPos (eye) / 0x6020 refSetPos (target), then 0x6010 camMove / 0x602E refMove
///       over N frames, all from the map's camera worker. Shots are framed from the actors' live positions, facing
///       and skeleton height. "reset" and the end replay the map's own camera setup.</item>
///       <item>Dialogue and choices: see <see cref="Dialogue"/> and <see cref="Choice"/>.</item>
///       <item>Audio: <see cref="CutsceneAudio"/>; game sounds: 0x00DF playSfx, 0x0188 fadeoutBgm.</item>
///     </list>
/// </summary>
public static unsafe partial class Cutscenes {
    private sealed class Running {
        public required Cutscene cs;
        public required List<(string track, CutsceneKey key)> keys;   // sorted by t
        public Stage? stage;
        public readonly Dictionary<string, int> cast = new(StringComparer.OrdinalIgnoreCase);   // name -> worker (-1 player)
        public readonly Dictionary<string, int> labels = new(StringComparer.Ordinal);   // label -> index of its key
        public int next, clock;
        public readonly List<Func<bool>> blocking = new();          // steps that hold the clock until they return true
        public readonly List<Func<bool>> tasks = new();             // steps that run alongside (glides, walks not waited on)
        public CutsceneKey? follow;                                 // a shot that keeps framing its subject
        public readonly Dictionary<CutsceneKey, ShotFix> fixes = new();   // how each shot was moved to see past scenery
        public string? jump;                                        // label to jump to once nothing blocks
        public bool camera_used;
        public readonly HashSet<int> looking = new();               // workers whose neck we turned
        public readonly HashSet<int> keep_motion = new();           // workers whose own scripts keep animating them
        public readonly HashSet<int> windows = new();               // message windows the cutscene has opened
        public readonly System.Diagnostics.Stopwatch time = System.Diagnostics.Stopwatch.StartNew();
        public int ticks;                                           // updates while playing (clock + held frames)
    }

    private static Running? _run;
    public static bool playing => _run != null;
    /// <summary>A cutscene has stopped: (id, why). "ended" when it ran to its end. Quests listen for cutscene_end.</summary>
    public static event Action<string, string>? ended;
    public static int clock => _run?.clock ?? 0;
    public static string? current => _run?.cs.id;

    public static bool play(string id) {
        if (!all.TryGetValue(id, out var cs)) { log?.Invoke($"Cutscene {id}: not found"); return false; }
        return play(cs);
    }

    /// <summary>Names a cutscene can use for actors: the stage's cast, then its own (later entries win).</summary>
    public static Dictionary<string, int> cast_of(Cutscene cs) {
        var cast = new Dictionary<string, int>(StringComparer.OrdinalIgnoreCase) { ["player"] = -1 };
        if (stage(cs.map ?? Triggers.event_name) is { } st) foreach (var (n, a) in st.cast) cast[n] = a.worker;
        if (cs.cast != null) foreach (var (n, w) in cs.cast) cast[n] = w;
        // new quest people: their workers are known once they asked whether they are there (this scene)
        if (cs.people != null) foreach (var (n, id) in cs.people) if (QuestPeople.worker(id) is int pw) cast[n] = pw;
        return cast;
    }

    public static bool play(Cutscene cs) {
        if (_run != null) stop("replaced");
        var keys = cs.tracks.SelectMany(t => t.Value.Select(k => (track: t.Key, key: k))).OrderBy(k => k.key.t).ToList();
        var r = new Running { cs = cs, keys = keys, stage = stage(cs.map ?? Triggers.event_name) };
        foreach (var (n, w) in cast_of(cs)) r.cast[n] = w;
        for (int i = 0; i < keys.Count; i++) if (keys[i].key.label is string l) r.labels.TryAdd(l, i);
        _run = r;
        nint w0 = Atel.worker(0);
        var keep = r.keep_motion;
        foreach (string n in cs.keep_motion ?? []) if (worker_named(r, n) is int kw) keep.Add(kw);
        int player = Atel.player_worker();
        void hold(int wi) {   // the cast stops wandering:
            if (!Atel.held.Add(wi)) return;
            Atel.call(0x0077, w0, wi);   // stopWorkerMotion: a walk already under way would otherwise carry on
            Atel.call(0x0078, w0, wi);   // stopWorkerRotation
            // and stands in its idle: its own script would otherwise go on sitting it down, waving, etc. mid-scene
            if (wi != player && !keep.Contains(wi)) { Atel.call(0x504B, w0, wi); Atel.motion_held.Add(wi); }
        }
        foreach (var (_, k) in keys)
            if (k.is_actor && worker_of(r, k, quiet: true) is int wi) hold(wi);
        foreach (string n in cs.hold ?? []) if (worker_named(r, n) is int hw) hold(hw);   // bystanders who would walk into shots
        CutsceneAudio.preload(keys.Select(k => k.key.play ?? k.key.voice).OfType<string>().Distinct());
        foreach (string problem in check(cs)) log?.Invoke($"Cutscene {cs.id}: {problem}");
        if (cs.lock_control) Atel.call(0x005E, w0);
        log?.Invoke($"Cutscene {cs.id}: playing ({keys.Count} keys)");
        return true;
    }

    public static void stop(string why = "stopped") {
        var r = _run;
        if (r == null) return;
        _run = null;
        nint w0 = Atel.worker(0);
        foreach (int wi in Atel.motion_held) Atel.call(0x504B, w0, wi);   // back to their own motion
        foreach (int wi in r.looking) if (Atel.worker(wi) is var w && w != 0) Atel.call(0x5079, w, 0);
        Atel.motion_held.Clear();
        Atel.held.Clear();
        Poses.clear_all();
        CutsceneAudio.close_all();
        if (r.camera_used) Atel.restore_map_camera();
        if (why != "ended") foreach (int win in r.windows) Atel.call(0x006B, w0, win);   // a page or choice left open
        if (r.cs.lock_control) Atel.call(0x005D, w0);
        log?.Invoke($"Cutscene {r.cs.id}: {why} at frame {r.clock} ({r.ticks} updates in {r.time.Elapsed.TotalSeconds:0.00} s)");
        try { ended?.Invoke(r.cs.id, why); }
        catch (Exception e) { log?.Invoke($"Cutscene ended handler threw: {e}"); }
    }

    /// <summary>
    ///     A load, a new game or a return to title while a cutscene plays: forget it without calling the game's
    ///     script functions (the map it was playing in is gone).
    /// </summary>
    public static void abandon(string why) {
        var r = _run;
        if (r == null) return;
        _run = null;
        Atel.motion_held.Clear();
        Atel.held.Clear();
        Poses.clear_all();
        CutsceneAudio.close_all();
        log?.Invoke($"Cutscene {r.cs.id}: abandoned ({why}) at frame {r.clock}");
        try { ended?.Invoke(r.cs.id, why); }
        catch (Exception e) { log?.Invoke($"Cutscene ended handler threw: {e}"); }
    }

    private static ulong _frame;

    /// <summary>Call from PostUpdate (game thread), once per frame.</summary>
    public static void update() {
        _frame++;
        CutsceneAudio.tick();
        Poses.frame();
        var r = _run;
        if (r == null) {
            if (_frame % 60 == 0) reload();   // hot reload: files changed on disk (an editor, a text editor)
            return;
        }
        r.ticks++;
        try {
            r.tasks.RemoveAll(t => t());
            if (r.follow != null) frame_shot(r, r.follow, 1);
            r.blocking.RemoveAll(done => done());
            if (r.blocking.Count > 0) return;   // a dialogue page, a choice or a waited action holds the clock
            for (int jumps = 0; ; ) {
                if (r.jump is string label) {
                    r.jump = null;
                    if (++jumps > 16) { stop("jumping in circles"); return; }
                    if (!jump(r, label)) return;
                }
                if (r.next >= r.keys.Count || r.keys[r.next].key.t > r.clock) break;
                var (track, key) = r.keys[r.next++];
                if (key.end) { stop("ended"); return; }
                run_key(r, track, key);
                if (_run != r) return;
                if (r.blocking.Count > 0) return;   // later keys at the same time wait for this one
            }
            if (r.next >= r.keys.Count && r.tasks.Count == 0) { stop("ended"); return; }
            r.clock++;
        }
        catch (Exception e) { stop($"failed ({e.Message})"); }
    }

    /// <summary>Continues at the label's own key (not at its frame: other keys may share it, the choice among them).</summary>
    private static bool jump(Running r, string label) {
        if (!r.labels.TryGetValue(label, out int i)) { log?.Invoke($"Cutscene {r.cs.id}: no label \"{label}\""); return true; }
        r.next = i;
        r.clock = r.keys[i].key.t;
        log?.Invoke($"Cutscene {r.cs.id}: jump to {label} (frame {r.clock})");
        return true;
    }

    // ------------------------------------------------------------------ actors
    /// <summary>The worker index a key's actor refers to (the party leader's worker for -1), or null.</summary>
    private static int? worker_of(Running r, CutsceneKey k, bool quiet = false) {
        if (k.worker is int w) return w;
        if (k.actor == null) return null;
        return worker_named(r, k.actor, quiet);
    }

    private static int? worker_named(Running r, string name, bool quiet = false) {
        if (!r.cast.TryGetValue(name, out int w)) { if (!quiet) log?.Invoke($"Cutscene {r.cs.id}: nobody called \"{name}\" in the cast"); return null; }
        if (w >= 0) return w;
        int p = Atel.player_worker();
        if (p < 0 && !quiet) log?.Invoke($"Cutscene {r.cs.id}: no worker drives the party leader");
        return p >= 0 ? p : null;
    }

    public static Vector3 pos_of(Actor* a) => new(a->chr_pos_vec.X, a->chr_pos_vec.Y, a->chr_pos_vec.Z);
    private static readonly Vector3 UP = new(0, -1, 0);   // game space: Y points down

    private static readonly Dictionary<(nint, int), float> _heights = new();   // (actor slot, chr id): slots are reused per map
    private static readonly HashSet<(nint, int)> _live_logged = new();         // measured from the live pose only (logged once)

    /// <summary>The actor's height in game units: feet to the highest joint (17 when the skeleton is unreadable).</summary>
    public static float height_of(Actor* a) {
        if (a == null) return 17;
        if (_heights.TryGetValue(((nint)a, a->chr_id), out float h)) return h;
        h = 17;
        nint inst = GameAddrs.actor_mesh_instance(a);
        // The rest pose first: the live one depends on the motion playing (an NPC seated between walks measures half).
        if (inst != 0 && GameAddrs.is_mesh_instance(inst, out nint mesh, out int joints, out _)) {
            var rest = Skeleton.rest_world(mesh);
            var sk = Skeleton.skinned(mesh, rest.Length);
            if (sk.Count >= 4) {
                float lo = sk.Min(j => rest[j].Translation.Y), hi = sk.Max(j => rest[j].Translation.Y);
                if (hi - lo is > 4 and < 60) {
                    h = hi - lo;
                    log?.Invoke($"Cutscenes: chr {a->chr_id} is {h:0.0} units tall");
                    return _heights[((nint)a, a->chr_id)] = h;
                }
            }
        }
        if (inst != 0 && Skeleton.world_pose(inst, out var world, out _) && world.Length > 2) {
            // Some actors carry their placement in the pose root (joints are then near where they stand), others in the
            // instance's world matrix (joints are then around the model origin at their feet; Y down either way).
            // Joints 0 and 1 are root and placement (the bone overlay skips them too); ignore anything far from the body.
            var p = pos_of(a);
            bool placed = false;
            for (int j = 2; j < world.Length && !placed; j++)
                placed = new Vector2(world[j].Translation.X - p.X, world[j].Translation.Z - p.Z).Length() < 20;
            var origin = placed ? p : Vector3.Zero;
            float top = float.MaxValue;
            for (int j = 2; j < world.Length; j++) {
                var t = world[j].Translation;
                if (new Vector2(t.X - origin.X, t.Z - origin.Z).Length() < 20 && t.Y < top) top = t.Y;
            }
            if (origin.Y - top is > 4 and < 60) h = origin.Y - top;
        }
        // Not cached: a posed body measures short (Tidus 14.3 against 15.7 at rest), so the rest pose is tried again
        // next time, once the mesh can be read.
        if (_live_logged.Add(((nint)a, a->chr_id))) log?.Invoke($"Cutscenes: chr {a->chr_id} is about {h:0.0} units tall (no rest pose yet)");
        return h;
    }

    /// <summary>
    ///     Where a <see cref="Place"/> is: [x, y, z]; a stage mark (also returns its facing); a cast member (where it
    ///     stands now). False if it names nothing.
    /// </summary>
    private static bool where(Running r, Place p, out Vector3 pos, out float? yaw) {
        pos = default; yaw = null;
        if (p.xyz is [var x, var y, var z]) { pos = new(x, y, z); return true; }
        if (p.name == null) return false;
        if (r.stage?.marks.TryGetValue(p.name, out var m) == true) { pos = new(m.pos[0], m.pos[1], m.pos[2]); yaw = m.face; return true; }
        if (r.cast.ContainsKey(p.name) && worker_named(r, p.name) is int wi) {
            Actor* a = Atel.actor_of(Atel.worker(wi));
            if (a != null) { pos = pos_of(a); yaw = a->chr_rotation_rad; return true; }
        }
        log?.Invoke($"Cutscene {r.cs.id}: \"{p.name}\" is neither a mark of {r.stage?.map ?? "this map"} nor in the cast");
        return false;
    }

    private static float yaw_to(Vector3 from, Vector3 to) => MathF.Atan2(to.Z - from.Z, to.X - from.X);   // FUN_0088b430

    // flag words map scripts pass (seen in the nagi0000 trace): 0x0019 turn in place / turn while walking, 0x0018 walk
    private const int ROTATE = 0x1003, WALK_ROTATE = 0xD002, WALK = 0xC001;

    private static void turn(nint w, float yaw) {
        Atel.call(0x0028, w, yaw); Atel.call(0x0019, w, 0, ROTATE, 0);
        Actor* a = Atel.actor_of(w);
        if (a != null) _turning[(nint)a] = (yaw, _frame + 60);
    }

    // a turn takes several frames; a shot framed meanwhile (usually in the same key) uses where the actor will face
    private static readonly Dictionary<nint, (float yaw, ulong until)> _turning = new();

    /// <summary>The way an actor faces, or the yaw it is turning to.</summary>
    public static float facing(Actor* a) =>
        _turning.TryGetValue((nint)a, out var t) && _frame < t.until ? t.yaw : a->chr_rotation_rad;

    private static void run_actor(Running r, CutsceneKey k, int wi, int depth = 0) {
        nint w0 = Atel.worker(0), w = Atel.worker(wi);
        Actor* a = Atel.actor_of(w);
        if (w == 0 || a == null) { log?.Invoke($"Cutscene {r.cs.id}: no actor for worker {wi} in this map"); return; }
        bool waits = k.waits(false);

        if (k.pos != null && where(r, k.pos, out var p, out var mark_yaw)) {
            Atel.call(0x0013, w, p.X, p.Y, p.Z);
            if (k.face == null && k.pos.name != null && mark_yaw is float my) turn(w, my);
        }
        if (k.face != null) {
            float? yaw = k.face.yaw;
            if (yaw == null && where(r, k.face, out var fp, out _)) yaw = yaw_to(pos_of(a), fp);
            if (yaw is float y) turn(w, y);
        }
        if (k.walk_to != null && where(r, k.walk_to, out var dest, out _)) {   // destination, face it, start rotating and walking
            Atel.call(0x0015, w, dest.X, dest.Y, dest.Z);
            Atel.call(0x0028, w, Atel.call_f(0x001F, w));
            Atel.call(0x0019, w, 0, WALK_ROTATE, 0);
            Atel.call(0x0018, w, 0, WALK, 0);
            if (waits) {
                int timeout = 30 * 30;
                (r.blocking).Add(() => {
                    var now = pos_of(a);
                    return --timeout <= 0 || new Vector2(now.X - dest.X, now.Z - dest.Z).Length() < 2;
                });
            }
        }
        if (k.move_to != null && where(r, k.move_to, out var to, out _)) {   // glide in a straight line
            var from = pos_of(a);
            int total = Math.Max(k.frames, 1), n = 0;
            Func<bool> glide = () => {
                n++;
                var q = Vector3.Lerp(from, to, Math.Min(n / (float)total, 1));
                Atel.call(0x0013, w, q.X, q.Y, q.Z);
                return n >= total;
            };
            (waits ? r.blocking : r.tasks).Add(glide);
        }

        if (k.look_at != null) {
            if (k.look_at.name is "none" or "") { Atel.call(0x5079, w, 0); r.looking.Remove(wi); }
            else if (k.look_at.name != null && r.cast.ContainsKey(k.look_at.name) && worker_named(r, k.look_at.name) is int tw) {
                Atel.call(0x5079, w, 1); Atel.call(0x507A, w, tw); r.looking.Add(wi);
            }
            else if (where(r, k.look_at, out var lp, out _)) {
                if (k.look_at.name != null) lp += UP * 15;   // a mark is on the floor: look at head height
                Atel.call(0x5079, w, 1); Atel.call(0x507B, w, lp.X, lp.Y, lp.Z); r.looking.Add(wi);
            }
        }

        var lib = character(a->chr_id);
        int? motion = k.motion;
        if (k.anim != null) {
            if (lib?.motions.TryGetValue(k.anim, out int m) == true) motion = m;
            else if (depth == 0) log?.Invoke($"Cutscene {r.cs.id}: chr {a->chr_id} has no motion named \"{k.anim}\" (content/characters)");
        }
        if (motion is int mo) {
            Atel.call(0x5047, w0, wi, mo);
            if (depth == 0) log?.Invoke($"Cutscene {r.cs.id}: worker {wi} motion {Motions.hex(mo)} (now {Motions.hex(Motions.current(a))})");
            Atel.motion_held.Add(wi);
            if (waits) { var await_ = new Atel.Waiting(0x5049, w0, wi); r.blocking.Add(await_.step); }
        }
        if (k.motion_speed is float sp) Atel.call(0x504C, w0, wi, sp);
        if (k.idle) {   // back to standing idle; an actor in keep_motion goes back to its own script's motions
            Atel.call(0x504B, w0, wi);
            if (r.keep_motion.Contains(wi)) Atel.motion_held.Remove(wi);
        }

        int[]? face = k.face_tex;
        if (k.expression != null) {
            if ((lib?.faces.TryGetValue(k.expression, out var f) ?? false) || (defaults?.faces.TryGetValue(k.expression, out f) ?? false)) face = f;
            else if (depth == 0) log?.Invoke($"Cutscene {r.cs.id}: chr {a->chr_id} has no face named \"{k.expression}\"");
        }
        if (face is [var fa, var fb]) Atel.call(0x5078, w, fa, fb);

        if (k.pose_clear) Poses.clear(a, k.frames);
        if (k.pose != null) {
            var joints = new Dictionary<int, Vector3>();
            IReadOnlyDictionary<string, int>? auto = null;
            foreach (var (bone, rot) in k.pose) {
                int j = -1;
                if (lib?.bones.TryGetValue(bone, out int jj) == true) j = jj;
                else if (defaults?.bones.TryGetValue(bone, out jj) == true) j = jj;
                else if (!int.TryParse(bone, out j)) {   // head, neck, chest, spine and the arms: found from the skeleton
                    auto ??= Poses.auto_aliases(a);
                    j = auto.TryGetValue(bone, out jj) ? jj : -1;
                }
                if (j < 0 || rot.Length != 3) {   // presets (depth > 0) name bones a character may not have: skip quietly
                    if (depth == 0) log?.Invoke($"Cutscene {r.cs.id}: chr {a->chr_id} has no bone \"{bone}\"");
                    continue;
                }
                joints[j] = new Vector3(rot[0], rot[1], rot[2]);
            }
            Poses.set(a, joints, k.frames, k.pose_space == "body");
        }
        if (k.hide is bool hide) Atel.call(0x5008, w, hide ? 1 : 0);

        if (k.emotion != null && depth == 0) {
            CutsceneKey? preset = null;
            if (lib?.emotions.TryGetValue(k.emotion, out var e) == true) preset = e;
            else if (defaults?.emotions.TryGetValue(k.emotion, out e) == true) preset = e;
            if (preset == null) log?.Invoke($"Cutscene {r.cs.id}: no emotion \"{k.emotion}\" for chr {a->chr_id} or in the defaults");
            else {
                var applied = preset.clone();
                if (applied.frames == 0) applied.frames = k.frames > 0 ? k.frames : 8;
                applied.wait = false;
                run_actor(r, applied, wi, depth + 1);
                log?.Invoke($"Cutscene {r.cs.id}: {k.emotion} on worker {wi} (chr {a->chr_id}{(lib?.emotions.ContainsKey(k.emotion) == true ? $", {lib.name}'s own" : ", default")})");
            }
        }
    }

    // ------------------------------------------------------------------ camera shots
    /// <summary>How a shot was changed to see past scenery: framed from the other side, and swung around its target (degrees).</summary>
    public readonly record struct ShotFix(bool mirror, float swing);

    /// <summary>Frames a shot from the actors as they stand now, clear of scenery where possible. False if its actors are missing.</summary>
    public static bool compute_shot(string shot, Actor* subject, Actor* other, float? angle, float? height, float? distance,
                                    out Vector3 eye, out Vector3 target) {
        ShotFix? fix = null;
        return compute_shot(shot, subject, other, angle, height, distance, ref fix, out eye, out target);
    }

    /// <summary>
    ///     Frames a shot. When the camera would look through scenery (judged from the map's walkable floor, see
    ///     <see cref="Walkmesh.blocked"/>) or another actor stands in the way, tries the other side (two_shot, over_shoulder) and swings around the target
    ///     of up to 120° (15° for over_shoulder; close and medium shots stay within 75° of the subject's front), and keeps
    ///     the clearest, the least changed among equals.
    ///     <paramref name="fix"/>: null to search (it is set to what was chosen), or a fix to reuse, so a shot that
    ///     follows its subject keeps the side it started on.
    /// </summary>
    public static bool compute_shot(string shot, Actor* subject, Actor* other, float? angle, float? height, float? distance,
                                    ref ShotFix? fix, out Vector3 eye, out Vector3 target) {
        if (fix is ShotFix f) {
            if (!shot_geometry(shot, subject, other, angle, height, distance, f.mirror, out eye, out target)) return false;
            eye = swung(eye, target, f.swing);
            return true;
        }
        if (!shot_geometry(shot, subject, other, angle, height, distance, false, out eye, out target)) return false;
        fix = new ShotFix(false, 0);
        bool two = shot is "over_shoulder" or "two_shot";
        float h = height_of(subject);
        Vector3[] feet = two ? [pos_of(subject), pos_of(other)] : [pos_of(subject)];
        Vector3[] aims = two ? [feet[0] + UP * 0.6f * h, feet[1] + UP * 0.6f * height_of(other)] : [feet[0] + UP * 0.6f * h];
        var crowd = others_near(subject, other, feet[0], 6 * h + (eye - target).Length());
        int score(Vector3 e) => Math.Max(Walkmesh.blocked(e, feet, aims, h, 0.35f * h), 0) + 10 * in_the_way(e, feet, crowd, h);
        int before = score(eye), best = before;
        if (before <= 0) return true;                       // clear (or the floor is unknown and nobody stands in the way)

        var tries = new List<ShotFix>();
        if (two) tries.Add(new(true, 0));
        float[] swings = shot == "over_shoulder" ? [15] : [20, 40, 60, 90, 120];
        foreach (float s in swings)
            foreach (bool m in two ? new[] { false, true } : new[] { false }) { tries.Add(new(m, s)); tries.Add(new(m, -s)); }
        Vector3 best_eye = eye, best_target = target;
        // shots of one face stay in front of it: a swing past about 75 degrees from the front shows the back of the head
        if (shot is "extreme_close" or "close" or "medium") tries.RemoveAll(t => MathF.Abs((angle ?? 0) + t.swing) > 75);
        foreach (var t in tries) {
            if (!shot_geometry(shot, subject, other, angle, height, distance, t.mirror, out var e, out var tg)) continue;
            e = swung(e, tg, t.swing);
            int sc = score(e);
            if (sc >= 0 && sc < best) { best = sc; best_eye = e; best_target = tg; fix = t; if (sc == 0) break; }
        }
        eye = best_eye; target = best_target;
        if (fix is { } c && (c.mirror || c.swing != 0))
            log?.Invoke($"Cutscenes: {shot} moved to see past scenery or people:{(c.mirror ? " other side" : "")}{(c.swing != 0 ? $" swung {c.swing:0}°" : "")} ({before} blocked samples, now {best})");
        return true;
    }

    /// <summary>Where the other actors stand (not the shot's own), within <paramref name="radius"/> of <paramref name="near"/>.</summary>
    private static List<Vector3> others_near(Actor* subject, Actor* other, Vector3 near, float radius) {
        var list = new List<Vector3>();
        Actor* actors = Globals.actors;
        for (int i = 0, n = actors == null ? 0 : GameAddrs.actor_count; i < n; i++) {
            Actor* a = (Actor*)((byte*)actors + i * GameAddrs.ACTOR_SIZE);
            if (a == subject || a == other || !GameAddrs.actor_in_use(a)) continue;
            var p = pos_of(a);
            if (p.LengthSquared() > 1 && Vector3.Distance(p, near) < radius) list.Add(p);
        }
        return list;
    }

    /// <summary>How many of <paramref name="crowd"/> stand between the eye and a person in the shot (within a body's width of the line, on the ground).</summary>
    private static int in_the_way(Vector3 eye, Vector3[] feet, List<Vector3> crowd, float h) {
        int n = 0;
        float r = 0.3f * h;                                  // half a body's width, with some margin
        foreach (var c in crowd)
            foreach (var p in feet) {
                var e = new Vector2(eye.X, eye.Z); var d = new Vector2(p.X, p.Z) - e; var q = new Vector2(c.X, c.Z) - e;
                float len2 = d.LengthSquared();
                if (len2 < 1e-3f) continue;
                float k = Vector2.Dot(q, d) / len2;
                if (k <= 0 || k >= 1 || (1 - k) * MathF.Sqrt(len2) < r) continue;   // behind the camera, or at the person's spot
                if ((q - d * k).Length() < r) { n++; break; }
            }
        return n;
    }

    private static Vector3 swung(Vector3 eye, Vector3 target, float degrees) {
        if (degrees == 0) return eye;
        float r = degrees * MathF.PI / 180, c = MathF.Cos(r), s = MathF.Sin(r);
        var d = eye - target;
        return target + new Vector3(d.X * c - d.Z * s, d.Y, d.X * s + d.Z * c);
    }

    private static bool shot_geometry(string shot, Actor* subject, Actor* other, float? angle, float? height, float? distance,
                                      bool mirror, out Vector3 eye, out Vector3 target) {
        eye = target = default;
        if (subject == null) return false;
        float h = height_of(subject), yaw = facing(subject);
        var s = pos_of(subject);
        float lift = (height ?? 0.05f) * h;
        if (shot is "over_shoulder" or "two_shot") {
            if (other == null) return false;
            float h2 = height_of(other);
            var o = pos_of(other);
            var ab = new Vector3(s.X - o.X, 0, s.Z - o.Z);
            if (ab.LengthSquared() < 0.01f) ab = new Vector3(MathF.Cos(yaw), 0, MathF.Sin(yaw));
            ab = Vector3.Normalize(ab);
            var side = new Vector3(-ab.Z, 0, ab.X) * ((angle ?? 1) < 0 ? -1 : 1) * (mirror ? -1 : 1);
            if (shot == "over_shoulder") {   // behind "with", over its shoulder, looking at "on"
                var shoulder = o + UP * 0.85f * h2;
                eye = shoulder - ab * (distance ?? 0.55f * h2) + side * 0.3f * h2 + UP * lift;
                target = s + UP * 0.85f * h;
            }
            else {                             // both in frame, from the side, as far back as the lens needs
                float hm = MathF.Max(h, h2);
                var mid = (s + o) * 0.5f + UP * 0.7f * hm;
                if (!GameCamera.try_get_fov(out float tx, out float ty)) (tx, ty) = (0.42f, 0.23f);   // nagi0000's lens: 45 x 26 degrees
                float across = new Vector2(s.X - o.X, s.Z - o.Z).Length() * 0.5f + 0.35f * hm;     // half the width to show
                float d = distance ?? MathF.Max(MathF.Max(across / tx, 0.6f * hm / ty) * 1.05f, 1.5f * hm);
                eye = mid + side * d + UP * lift;
                target = mid;
            }
            return true;
        }
        // What each shot shows, as heights over the feet in units of h (lowest to highest joint at rest; that joint is
        // at the jaw: measured in game, the chin is at about 0.97 h and the top of the hair at 1.13 h): the frame's
        // centre and half its height. The distance then follows from the game's lens, so the framing holds on maps
        // with a different field of view.
        (float focus, float half) = shot switch {
            "extreme_close" => (1.04f, 0.12f),   // the face: 0.92 - 1.16 h
            "close" => (0.96f, 0.24f),           // head and shoulders, room above the hair: 0.72 - 1.20 h
            "medium" => (0.84f, 0.39f),          // waist up: 0.45 - 1.23 h
            "full" => (0.6f, 0.68f),             // the whole body: -0.08 - 1.28 h
            "wide" => (0.55f, 1.5f),             // the body small in its surroundings
            _ => (0.84f, 0.39f),
        };
        if (!GameCamera.try_get_fov(out _, out float tan_y)) tan_y = 0.23f;   // nagi0000's lens: 26 degrees high
        float a = yaw + (angle ?? 0) * MathF.PI / 180;
        var dir = new Vector3(MathF.Cos(a), 0, MathF.Sin(a));
        target = s + UP * focus * h;
        eye = target + dir * (distance ?? half * h / tan_y) + UP * lift;
        return true;
    }

    private static bool frame_shot(Running r, CutsceneKey k, int frames) {
        Actor* subject = k.on != null && worker_named(r, k.on) is int sw ? Atel.actor_of(Atel.worker(sw)) : null;
        Actor* other = k.with != null && worker_named(r, k.with) is int ow ? Atel.actor_of(Atel.worker(ow)) : null;
        ShotFix? fix = r.follow == k && r.fixes.TryGetValue(k, out var kept) ? kept : null;   // a followed shot keeps its side
        if (!compute_shot(k.shot!, subject, other, k.angle, k.height, k.distance, ref fix, out var eye, out var target)) {
            log?.Invoke($"Cutscene {r.cs.id}: shot {k.shot} needs \"on\"{(k.shot is "over_shoulder" or "two_shot" ? " and \"with\"" : "")} actors in the cast");
            r.follow = null;
            return false;
        }
        if (fix is ShotFix chosen) r.fixes[k] = chosen;
        set_camera([eye.X, eye.Y, eye.Z], [target.X, target.Y, target.Z], frames);
        if (r.follow != k) log?.Invoke($"Cutscene {r.cs.id}: {k.shot} on {k.on} at {pos_of(subject):0.0}: eye {eye:0.0} target {target:0.0}");
        return true;
    }

    // ------------------------------------------------------------------ keys
    private static void run_key(Running r, string track, CutsceneKey k) {
        nint w0 = Atel.worker(0);
        if (k.fade != null) {   // the clock waits out the fade (0x400D waitForFade never finishes after a fade to black)
            int frames = Math.Max(k.frames, 1), left = frames;
            Atel.call(k.fade == "out" ? 0x4005 : 0x4004, w0, frames);
            if (k.waits(true)) r.blocking.Add(() => --left <= 0);
        }

        // camera
        bool cam = k.eye != null || k.target != null || k.camera != null || k.shot != null;
        if (cam) {
            if (!r.camera_used) take_camera();
            r.camera_used = true;
            r.follow = null;
            if (k.camera != null) {
                if (r.stage?.cameras.TryGetValue(k.camera, out var c) == true) set_camera(c.eye, c.target, k.frames);
                else log?.Invoke($"Cutscene {r.cs.id}: no camera preset \"{k.camera}\" on this stage");
            }
            if (k.eye != null || k.target != null) set_camera(k.eye, k.target, k.frames);
            if (k.shot != null && frame_shot(r, k, k.frames) && k.follow) {
                int settle = Math.Max(k.frames, 1);
                r.tasks.Add(() => { if (--settle > 0) return false; r.follow = k; return true; });   // follow once the move has landed
            }
            if (k.waits(false) && k.frames > 1) { int left = k.frames; r.blocking.Add(() => --left <= 0); }
        }
        if (k.reset) { Atel.restore_map_camera(); r.camera_used = false; r.follow = null; }

        // actors
        if (k.is_actor && worker_of(r, k) is int wi) run_actor(r, k, wi);

        // audio
        if (k.play != null) {
            string ch = k.channel ?? "music";
            CutsceneAudio.play(ch, k.play, k.volume ?? 1, k.loop, k.frames);
            if (k.waits(false) && !k.loop) r.blocking.Add(() => !CutsceneAudio.busy(ch));
        }
        else if (k.volume is float vol && k.channel != null) CutsceneAudio.set_volume(k.channel, vol, k.frames);
        if (k.stop != null) {
            CutsceneAudio.stop(k.stop, k.frames);
            if (k.waits(false) && k.frames > 0) { int left = k.frames; r.blocking.Add(() => --left <= 0); }
        }
        if (k.sfx is int sfx) Atel.call(0x00DF, w0, sfx);
        if (k.bgm_fade is int bf) Atel.call(0x0188, w0, bf);

        // dialogue
        if (k.text != null) {
            string? voice = k.voice;
            if (voice != null) CutsceneAudio.play("voice", voice, k.volume ?? 1);
            Func<bool> page;
            if (voice != null && !Subtitles.shown) {
                // subtitles off: no window; the line lasts as long as its voice (or its auto frames)
                int left = k.auto ?? 0;
                page = k.auto != null ? () => --left <= 0 : () => !CutsceneAudio.busy("voice");
                log?.Invoke($"Cutscene {r.cs.id}: frame {r.clock} line said without a subtitle");
            }
            else {
                r.windows.Add(k.win);
                page = Dialogue.show(k.win, Dialogue.with_speaker(k.speaker, k.text), k.at, k.auto,
                                     voice != null ? () => CutsceneAudio.stop("voice", 4) : null);
            }
            if (k.waits(true)) r.blocking.Add(page); else r.tasks.Add(page);
        }

        // choice
        if (k.choice is { Length: > 0 } options) {
            r.windows.Add(k.win);
            var choice = Choice.show(k.win, k.prompt, options, k.at);
            r.blocking.Add(() => {
                if (!choice.done()) return false;
                int i = choice.index;
                log?.Invoke($"Cutscene {r.cs.id}: chose {i} \"{(i >= 0 && i < options.Length ? options[i] : "?")}\"");
                if (k.store != null) ModSave.set(k.store, i);
                if (k.branches != null && i >= 0 && i < k.branches.Length && !string.IsNullOrEmpty(k.branches[i])) r.jump = k.branches[i];
                return true;
            });
        }

        // flow
        if (k.set_flag != null) ModSave.set(k.set_flag, k.value ?? 1);
        if (k.@goto != null) {
            bool go = k.if_flag == null || (k.equals is int eq ? ModSave.get(k.if_flag) == eq : ModSave.get(k.if_flag) != 0);
            if (go) r.jump = k.@goto;
        }
        if (k.label == null || cam || k.is_actor || k.text != null) log?.Invoke($"Cutscene {r.cs.id}: frame {r.clock} {track} key done");
    }

    // ------------------------------------------------------------------ checks (also run by the editor)
    /// <summary>Problems a cutscene has before it plays: unknown names, labels, files, presets.</summary>
    public static List<string> check(Cutscene cs) {
        var problems = new List<string>();
        var st = stage(cs.map ?? Triggers.event_name);
        var cast = cast_of(cs);
        var labels = cs.keys.Where(k => k.label != null).Select(k => k.label!).ToHashSet();
        void place(Place? p, string what, int t) {
            if (p?.name is string n && n != "none" && !cast.ContainsKey(n) && st?.marks.ContainsKey(n) != true)
                problems.Add($"frame {t}: {what} \"{n}\" is neither a mark nor in the cast");
        }
        foreach (var k in cs.keys) {
            if (k.actor != null && !cast.ContainsKey(k.actor)) problems.Add($"frame {k.t}: actor \"{k.actor}\" is not in the cast");
            foreach (var n in new[] { k.on, k.with }) if (n != null && !cast.ContainsKey(n)) problems.Add($"frame {k.t}: shot actor \"{n}\" is not in the cast");
            place(k.pos, "pos", k.t); place(k.face, "face", k.t); place(k.walk_to, "walk_to", k.t); place(k.move_to, "move_to", k.t); place(k.look_at, "look_at", k.t);
            if (k.camera != null && st?.cameras.ContainsKey(k.camera) != true) problems.Add($"frame {k.t}: no camera preset \"{k.camera}\"");
            if (k.@goto != null && !labels.Contains(k.@goto)) problems.Add($"frame {k.t}: goto \"{k.@goto}\" has no label");
            if (k.branches != null) foreach (var b in k.branches) if (!string.IsNullOrEmpty(b) && !labels.Contains(b)) problems.Add($"frame {k.t}: branch \"{b}\" has no label");
            foreach (var f in new[] { k.play, k.voice }) if (f != null && !File.Exists(CutsceneAudio.resolve(f))) problems.Add($"frame {k.t}: no audio file {f} in {audio_dir}");
            if (k.shot != null && k.on == null) problems.Add($"frame {k.t}: shot {k.shot} needs \"on\"");
        }
        return problems;
    }
}

/// <summary>
///     A dialogue page in a native message window, exactly as nagi0000's NPC script shows one (ATEL trace):
///     Std 0x0065 position (win, x, y, align) = (0, 256, 448, 4); 0x0066 (win, 1) style; 0x0064 set text (win, text id:
///     our hook of the text lookup returns the cutscene's line); 0x006A open (win, 0); 0x007C wait (win) until the
///     player confirms; 0x006B close (win); 0x0084 wait (win, 1) until it has closed.
/// </summary>
public static class Dialogue {
    public static readonly int[] DEFAULT_AT = [256, 448, 4];   // x, y, align of the traced NPC line

    /// <summary>The speaker's name as a coloured first line (the colour codes the game's own titled windows use).</summary>
    public static string with_speaker(string? speaker, string text) =>
        string.IsNullOrEmpty(speaker) ? text : $"{{COLOR:43}}{speaker}{{COLOR:41}}{{LF}}{text}";

    /// <summary>
    ///     Shows a page and returns a step that is true once it has closed: after the player confirms, or after
    ///     <paramref name="auto"/> frames.
    /// </summary>
    public static Func<bool> show(int win, string text, int[]? at, int? auto = null, Action? on_close = null) {
        nint w0 = Atel.worker(0);
        at ??= DEFAULT_AT;
        Atel.call(0x0065, w0, win, at[0], at[1], at.Length > 2 ? at[2] : 4);
        Atel.call(0x0066, w0, win, 1);
        nint encoded = Quests.encoded(text);
        Quests._inject = encoded;
        try { Atel.call(0x0064, w0, win, 0); }
        finally { Quests._inject = 0; }
        Quests.set_options(encoded, text.Contains("{BREAK}") ? (ushort)0x0080 : (ushort)0);
        Atel.call(0x006A, w0, win, 0);
        var confirm = auto == null ? new Atel.Waiting(0x007C, w0, win) : null;
        int left = auto ?? 0;
        Atel.Waiting? closing = null;
        return () => {
            if (closing == null) {
                if (confirm != null ? !confirm.step() : --left > 0) return false;
                Atel.call(0x006B, w0, win);
                on_close?.Invoke();
                closing = new Atel.Waiting(0x0084, w0, win, 1);
            }
            return closing.step();
        };
    }
}

/// <summary>
///     A choice, shown the way the game's own choices are (ATEL trace of the load screen, memochek): Std 0x0065
///     position, 0x0066 (win, 1), 0x0064 set text, 0x006A open with mode 2, then 0x007D awaitPlayerDialogueChoice(win),
///     whose reti returns the picked option (0-based). The text entry's option word is the option count &lt;&lt; 8
///     (nagi0000's choice texts: 0x0200, 0x0300, 0x0400); without it the window takes no input.
///     Text: <c>{TIME:00}[{COLOR:43}prompt{COLOR:41}{LF}]{CHOICE:00}first{LF}{CHOICE:01}second...</c>.
///     (Std 0x013B displayFieldChoice is another way in, but our window took no input that way.)
/// </summary>
public sealed class Choice {
    private readonly Atel.Waiting _wait;
    private readonly int _win;
    private Atel.Waiting? _closing;
    public int index = -1;

    public static string text_of(string? prompt, string[] options) {
        var sb = new System.Text.StringBuilder("{TIME:00}");
        if (!string.IsNullOrEmpty(prompt)) sb.Append("{COLOR:43}").Append(prompt).Append("{COLOR:41}{LF}");
        for (int i = 0; i < options.Length; i++) {
            if (i > 0) sb.Append("{LF}");
            sb.Append($"{{CHOICE:{i:D2}}}").Append(options[i]);
        }
        return sb.ToString();
    }

    private Choice(Atel.Waiting wait, int win) { _wait = wait; _win = win; }

    public static Choice show(int win, string? prompt, string[] options, int[]? at) {
        nint w0 = Atel.worker(0);
        at ??= Dialogue.DEFAULT_AT;
        Atel.call(0x0065, w0, win, at[0], at[1], at.Length > 2 ? at[2] : 4);
        Atel.call(0x0066, w0, win, 1);
        nint encoded = Quests.encoded(text_of(prompt, options));
        Quests._inject = encoded;
        try { Atel.call(0x0064, w0, win, 0); }
        finally { Quests._inject = 0; }
        Quests.set_options(encoded, (ushort)(options.Length << 8));
        Atel.call(0x006A, w0, win, 2);
        return new Choice(new Atel.Waiting(0x007D, w0, win), win);
    }

    /// <summary>True once the player has picked and the window has closed; <see cref="index"/> holds the pick.</summary>
    public bool done() {
        if (_closing == null) {
            if (!_wait.step()) return false;
            index = _wait.result();
            nint w0 = Atel.worker(0);
            Atel.call(0x006B, w0, _win);
            _closing = new Atel.Waiting(0x0084, w0, _win, 1);
        }
        return _closing.step();
    }
}
