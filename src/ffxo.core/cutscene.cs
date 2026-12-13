using System.Text.Json;
using System.Text.Json.Serialization;

namespace FFXO.Core;

/// <summary>
///     A place or a direction, written in JSON as a number (a yaw in radians), a string (a stage mark or a cast
///     member) or <c>[x, y, z]</c> (game space, Y down).
/// </summary>
[JsonConverter(typeof(PlaceJson))]
public sealed class Place {
    public float[]? xyz;
    public string? name;
    public float? yaw;

    public Place() { }
    public Place(float x, float y, float z) { xyz = [x, y, z]; }
    public static Place of_name(string n) => new() { name = n };
    public static Place of_yaw(float y) => new() { yaw = y };
    public Place clone() => new() { xyz = xyz?.ToArray(), name = name, yaw = yaw };
    public override string ToString() => name ?? (yaw is float y ? $"{y:0.00} rad" : xyz is [var a, var b, var c] ? $"({a:0}, {b:0}, {c:0})" : "?");
}

public sealed class PlaceJson : JsonConverter<Place> {
    public override Place? Read(ref Utf8JsonReader r, Type t, JsonSerializerOptions o) {
        switch (r.TokenType) {
            case JsonTokenType.Null: return null;
            case JsonTokenType.Number: return Place.of_yaw(r.GetSingle());
            case JsonTokenType.String: return Place.of_name(r.GetString()!);
            case JsonTokenType.StartArray:
                var v = new List<float>();
                while (r.Read() && r.TokenType != JsonTokenType.EndArray) v.Add(r.GetSingle());
                if (v.Count != 3) throw new JsonException("a position needs [x, y, z]");
                return new Place { xyz = v.ToArray() };
            default: throw new JsonException("expected a yaw, a name or [x, y, z]");
        }
    }

    public override void Write(Utf8JsonWriter w, Place p, JsonSerializerOptions o) {
        if (p.name != null) w.WriteStringValue(p.name);
        else if (p.yaw is float y) w.WriteNumberValue(MathF.Round(y, 3));
        else if (p.xyz != null) { w.WriteStartArray(); foreach (float f in p.xyz) w.WriteNumberValue(MathF.Round(f, 2)); w.WriteEndArray(); }
        else w.WriteNullValue();
    }
}

/// <summary>
///     One timeline key. <see cref="t"/> is in game frames (30 per second) from the start of the cutscene. Which fields
///     are set decides what the key does; one key may do several things at once. Waiting keys (fades, dialogue,
///     choices, and any key with <c>"wait": true</c>) hold the clock, so <c>t</c> counts only frames in which nothing
///     is waited on. Full reference: docs/cutscenes.md.
/// </summary>
public sealed class CutsceneKey {
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public int t;
    public string? note;               // free text for authors

    /// <summary>Duration of whatever the key starts: fade, camera move, glide, pose blend, audio fade (0 = at once).</summary>
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public int frames;
    /// <summary>Hold the clock until the key's action has finished. Default: true for fades, dialogue and choices.</summary>
    public bool? wait;

    // ---- screen
    public string? fade;               // "out" (to black) or "in"

    // ---- camera: explicit eye/target, a named stage camera, or a shot framed on actors
    public float[]? eye, target;
    public string? camera;             // a stage camera preset
    public string? shot;               // extreme_close, close, medium, full, wide, over_shoulder, two_shot
    public string? on, with;           // shot subject (cast name) and second actor (over_shoulder, two_shot)
    public float? angle;               // degrees around the subject from the way it faces (0 front, 90 its left, 180 behind)
    public float? height;              // camera height above the framed point, in units of the subject's height (default 0.05)
    public float? distance;            // override the shot distance (game units)
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool follow;   // keep framing the subject each frame
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool reset;    // give the camera back to the map

    // ---- actors: a cast name (stage or cutscene cast; "player" = the party leader) or a worker index
    public string? actor;
    public int? worker;
    public Place? pos;                 // place the actor (a mark also turns it to the mark's facing)
    public Place? face;                // turn to a yaw, toward a mark, an actor or a point
    public Place? walk_to;             // walk there (the actor's own walk motion and speed)
    public Place? move_to;             // glide there in a straight line over "frames" (no walk motion)
    public Place? look_at;             // head turns toward an actor or point; "none" lets go
    public int? motion;                // play a motion id ((owner chr << 16) | number)
    public string? anim;               // play a motion by its name in the character library
    public float? motion_speed;        // playback speed of the actor's motion (1 = normal)
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool idle;   // back to the default motion
    public string? emotion;            // an emotion preset (character library, else content/characters/default.json)
    public string? expression;         // a named face (character library "faces")
    public int[]? face_tex;            // raw face texture animation (0x5078 textureSetAnim a, b)
    public Dictionary<string, float[]>? pose;   // bone (alias or index) -> extra rotation [x, y, z] degrees, blended in over "frames"
    public string? pose_space;         // "joint" (default): about each joint's own axes; "body": X across the body, Y down, Z front to back
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool pose_clear;
    public bool? hide;

    // ---- dialogue: a native message window
    public string? text;               // {LF} new line, {BREAK}{LF} new page
    public string? speaker;            // shown as a coloured first line
    public string? voice;              // audio file played with the line (channel "voice"), stopped when it closes
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public int win;
    public int[]? at;                  // window position x, y, align; default the game's NPC line
    public int? auto;                  // close by itself after this many frames instead of waiting for confirm

    // ---- choice: the game's choice window; the chosen index jumps to branches[i] and/or is stored
    public string[]? choice;
    public string? prompt;
    public string[]? branches;         // labels per option (null entry or missing = carry on)
    public string? store;              // mod save key that receives the chosen index (0-based)

    // ---- flow
    public string? label;
    public string? @goto;              // jump to a label (only when if_flag matches, if given)
    public string? if_flag;            // mod save key to test
    public int? equals;                // value if_flag must have (default: any non-zero)
    public string? set_flag;           // mod save key to set
    public int? value;                 // value for set_flag (default 1)
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool end;

    // ---- audio: files from content/audio (wav, mp3, wma) and the game's own sounds
    public string? play;               // file to play
    public string? channel;            // channel name (default "music"); playing on a busy channel replaces it
    public float? volume;              // 0..1 (scaled by the game's volume settings)
    [JsonIgnore(Condition = JsonIgnoreCondition.WhenWritingDefault)] public bool loop;
    public string? stop;               // channel to stop, or "all"; fades out over "frames"
    public int? sfx;                   // game sound effect id (0x00DF playSfx)
    public int? bgm_fade;              // fade the game's music out over this many frames (0x0188)

    public bool waits(bool by_default) => wait ?? by_default;
    [JsonIgnore] public bool is_actor => actor != null || worker != null;

    public CutsceneKey clone() {
        var k = (CutsceneKey)MemberwiseClone();
        k.eye = eye?.ToArray(); k.target = target?.ToArray(); k.at = at?.ToArray(); k.face_tex = face_tex?.ToArray();
        k.pos = pos?.clone(); k.face = face?.clone(); k.walk_to = walk_to?.clone(); k.move_to = move_to?.clone(); k.look_at = look_at?.clone();
        k.pose = pose?.ToDictionary(e => e.Key, e => e.Value.ToArray());
        k.choice = choice?.ToArray(); k.branches = branches?.ToArray();
        return k;
    }
}

/// <summary>A cutscene: keys on named tracks, all on one frame clock. Track names only group keys for authors.</summary>
public sealed class Cutscene {
    public string id = "";
    public string? note;               // what the cutscene is for
    public string? map;                // event name the cutscene belongs to, e.g. "nagi0000" (null = any)
    public bool lock_control = true;   // take player control for the duration
    public Dictionary<string, int>? cast;   // extra names -> worker (-1 = the party leader); the stage's cast applies too
    public Dictionary<string, string>? people;   // names -> new quest people ("quest.name"), found in game (QuestPeople)
    public List<string>? keep_motion;  // cast names whose own scripts keep animating them (e.g. someone who stays seated)
    public List<string>? hold;         // cast names kept still for the scene without being directed (wanderers nearby)
    public Dictionary<string, List<CutsceneKey>> tracks = new();

    [JsonIgnore] public string path = "";

    public static readonly JsonSerializerOptions JSON = new() {
        IncludeFields = true, ReadCommentHandling = JsonCommentHandling.Skip, AllowTrailingCommas = true,
        WriteIndented = true, DefaultIgnoreCondition = JsonIgnoreCondition.WhenWritingNull,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,   // plain quotes and '+'
    };

    public IEnumerable<CutsceneKey> keys => tracks.Values.SelectMany(l => l);

    /// <summary>Indented JSON with number lists on one line and coordinates rounded to 0.01.</summary>
    public string to_json() {
        foreach (var k in keys)
            foreach (var a in new[] { k.eye, k.target })
                if (a != null) for (int i = 0; i < a.Length; i++) a[i] = MathF.Round(a[i], 2);
        return Json.compact_numbers(JsonSerializer.Serialize(this, JSON));
    }
}

public static class Json {
    /// <summary>Puts arrays of numbers on one line.</summary>
    public static string compact_numbers(string json) =>
        System.Text.RegularExpressions.Regex.Replace(json, @"\[\s*(-?[\d.eE+-]+(?:\s*,\s*-?[\d.eE+-]+)*)\s*\]",
            m => "[" + System.Text.RegularExpressions.Regex.Replace(m.Groups[1].Value, @"\s*,\s*", ", ") + "]");
}

/// <summary>A named spot on a stage: position and optional facing.</summary>
public sealed class StageMark {
    public float[] pos = [0, 0, 0];
    public float? face;
    public string? note;
}

public sealed class StageActor {
    public int worker;                 // -1 = the party leader
    public int? chr;                   // character id (for the character library), filled in by the editor
    public string? note;
}

public sealed class StageCamera {
    public float[] eye = [0, 0, 0], target = [0, 0, 0];
    public string? note;
}

/// <summary>
///     What a map offers cutscenes (content/stages/&lt;map&gt;.json): who is there (cast), named places (marks) and
///     camera presets. Authors and the make-cutscene skill write cutscenes against these names.
/// </summary>
public sealed class Stage {
    public string map = "";
    public string? note;
    public Dictionary<string, StageActor> cast = new();
    public Dictionary<string, StageMark> marks = new();
    public Dictionary<string, StageCamera> cameras = new();
    [JsonIgnore] public string path = "";

    public string to_json() => Json.compact_numbers(JsonSerializer.Serialize(this, Cutscene.JSON));
}

/// <summary>
///     What the director knows about one character model (content/characters/*.json): named motions, bone aliases,
///     named faces and emotion presets. <c>chr</c> null is the defaults file (emotions every character can use).
/// </summary>
public sealed class CharacterLib {
    public int? chr;
    public string name = "";
    public string? note;
    public SortedDictionary<string, int> motions = new();
    public SortedDictionary<string, int> bones = new();
    public SortedDictionary<string, int[]> faces = new();
    public SortedDictionary<string, CutsceneKey> emotions = new();
    [JsonIgnore] public string path = "";

    public string to_json() => Json.compact_numbers(JsonSerializer.Serialize(this, Cutscene.JSON));
}

/// <summary>
///     Where cutscene content lives: the mod's <c>resources/&lt;sub&gt;</c>, or, when
///     <c>fahrenheit/ffxo_content_dir.txt</c> names a folder (Debug deploys write the repo's <c>content</c> folder
///     there), its <c>&lt;sub&gt;</c> subfolder, so the editor saves straight into the repo.
/// </summary>
public static class ContentDirs {
    private static string _resources = "", _content = "";

    public static void init(string resources_dir) {
        _resources = resources_dir;
        try {
            string pointer = Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_content_dir.txt");
            if (File.Exists(pointer)) {
                string content = File.ReadAllText(pointer).Trim().Trim('﻿');
                if (Directory.Exists(content)) _content = content;
            }
        }
        catch (IOException) { }
    }

    public static string get(string sub) {
        if (_content != "") {
            string d = Path.Combine(_content, sub);
            Directory.CreateDirectory(d);
            return d;
        }
        return Path.Combine(_resources, sub);
    }
}

/// <summary>
///     Cutscene files, stages and character libraries: loading, hot reload, saving. Playback is in
///     cutscene_director.cs.
/// </summary>
public static partial class Cutscenes {
    public static Action<string>? log;
    public static readonly Dictionary<string, Cutscene> all = new();
    public static readonly Dictionary<string, Stage> stages = new();
    public static readonly List<CharacterLib> characters = new();
    private static readonly Dictionary<string, DateTime> _stamps = new();

    public static string dir => ContentDirs.get("cutscenes");
    public static string stage_dir => ContentDirs.get("stages");
    public static string character_dir => ContentDirs.get("characters");
    public static string audio_dir => ContentDirs.get("audio");

    public static void init(string resources_dir) {
        ContentDirs.init(resources_dir);
        log?.Invoke($"Cutscenes: folder {dir}");
        reload();
    }

    /// <summary>A map's stage. A mod location uses its source's stage unless it has its own (one step only: a source is an event).</summary>
    public static Stage? stage(string? map) =>
        map == null ? null : stages.TryGetValue(map, out var s) ? s :
        Maps.find(map) is { } v && stages.TryGetValue(v.source, out var src) ? src : null;
    public static CharacterLib? character(int chr) => characters.FirstOrDefault(c => c.chr == chr);
    public static CharacterLib? defaults => characters.FirstOrDefault(c => c.chr == null);

    /// <summary>Writes a cutscene back to its file (a new one goes to <see cref="dir"/>/&lt;id&gt;.json).</summary>
    public static string save(Cutscene cs) {
        if (cs.path == "") cs.path = Path.Combine(dir, cs.id + ".json");
        foreach (var list in cs.tracks.Values) list.Sort((a, b) => a.t.CompareTo(b.t));
        write(cs.path, cs.to_json());
        all[cs.id] = cs;
        log?.Invoke($"Cutscene {cs.id}: saved to {cs.path}");
        return cs.path;
    }

    public static string save(Stage s) {
        if (s.path == "") s.path = Path.Combine(stage_dir, s.map + ".json");
        write(s.path, s.to_json());
        stages[s.map] = s;
        return s.path;
    }

    public static string save(CharacterLib c) {
        if (c.path == "") c.path = Path.Combine(character_dir, (c.chr is int id ? $"chr{id:D4}_" : "") + (c.name == "" ? "default" : c.name.ToLowerInvariant()) + ".json");
        write(c.path, c.to_json());
        if (!characters.Contains(c)) characters.Add(c);
        return c.path;
    }

    private static void write(string path, string json) {
        Directory.CreateDirectory(Path.GetDirectoryName(path)!);
        File.WriteAllText(path, json + "\n");
        _stamps[path] = File.GetLastWriteTimeUtc(path);   // our own write: no reload
    }

    /// <summary>Loads new or changed files (cutscenes, stages, characters). Returns how many were (re)loaded.</summary>
    public static int reload() {
        int n = 0;
        n += load_dir(dir, f => {
            var cs = JsonSerializer.Deserialize<Cutscene>(File.ReadAllText(f), Cutscene.JSON)!;
            if (cs.id == "") cs.id = Path.GetFileNameWithoutExtension(f);
            cs.path = f;
            all[cs.id] = cs;
            log?.Invoke($"Cutscene {cs.id}: loaded {cs.keys.Count()} key(s) from {Path.GetFileName(f)}");
        });
        n += load_dir(stage_dir, f => {
            var s = JsonSerializer.Deserialize<Stage>(File.ReadAllText(f), Cutscene.JSON)!;
            if (s.map == "") s.map = Path.GetFileNameWithoutExtension(f);
            s.path = f;
            stages[s.map] = s;
            log?.Invoke($"Stage {s.map}: {s.cast.Count} cast, {s.marks.Count} marks, {s.cameras.Count} cameras");
        });
        n += load_dir(character_dir, f => {
            var c = JsonSerializer.Deserialize<CharacterLib>(File.ReadAllText(f), Cutscene.JSON)!;
            c.path = f;
            characters.RemoveAll(o => o.path == f || (o.chr == c.chr && o.chr != null));
            characters.Add(c);
            log?.Invoke($"Character {(c.chr is int id ? id.ToString() : "defaults")} {c.name}: {c.motions.Count} motions, {c.bones.Count} bones, {c.emotions.Count} emotions");
        });
        // files deleted on disk are forgotten (entries made in game and not saved yet have no path)
        bool gone(string path) => path != "" && !File.Exists(path);
        foreach (var id in all.Where(e => gone(e.Value.path)).Select(e => e.Key).ToList()) { _stamps.Remove(all[id].path); all.Remove(id); log?.Invoke($"Cutscene {id}: file deleted, forgotten"); }
        foreach (var m in stages.Where(e => gone(e.Value.path)).Select(e => e.Key).ToList()) { _stamps.Remove(stages[m].path); stages.Remove(m); }
        foreach (var c in characters.Where(c => gone(c.path)).ToList()) { _stamps.Remove(c.path); characters.Remove(c); }
        return n;
    }

    private static int load_dir(string d, Action<string> load) {
        if (!Directory.Exists(d)) return 0;
        int n = 0;
        foreach (string f in Directory.GetFiles(d, "*.json")) {
            DateTime stamp = File.GetLastWriteTimeUtc(f);
            if (_stamps.TryGetValue(f, out var old) && old == stamp) continue;
            _stamps[f] = stamp;
            try { load(f); n++; }
            catch (Exception e) { log?.Invoke($"{Path.GetFileName(d)}/{Path.GetFileName(f)}: {e.Message}"); }
        }
        return n;
    }

    // ---- camera, shared with the editor ----
    /// <summary>Drops the map's camera limits (filters), which would otherwise clamp cutscene cameras.</summary>
    public static void take_camera() {
        nint cam = Atel.camera_worker();
        if (cam == 0) return;
        Atel.call(0x600F, cam); Atel.call(0x602D, cam);
    }

    /// <summary>Moves the camera eye and look-at target over <paramref name="frames"/> (1 = cut).</summary>
    public static void set_camera(float[]? eye, float[]? target, int frames) {
        nint cam = Atel.camera_worker();
        if (cam == 0) return;
        frames = Math.Max(frames, 1);
        if (eye is [var ex, var ey, var ez]) { Atel.call(0x6002, cam, ex, ey, ez); Atel.call(0x6010, cam, frames); }
        if (target is [var tx, var ty, var tz]) { Atel.call(0x6020, cam, tx, ty, tz); Atel.call(0x602E, cam, frames); }
    }
}
