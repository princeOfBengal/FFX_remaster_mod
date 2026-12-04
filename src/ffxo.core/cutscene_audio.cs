using System.Runtime.InteropServices;
using System.Text;

namespace FFXO.Core;

/// <summary>
///     Cutscene audio: files supplied ahead of time (content/audio, or the mod's resources/audio) played on named
///     channels through Windows MCI (winmm, the "mpegvideo" device: wav, mp3, wma). Volumes are 0..1, scaled by the
///     game's Master and Music (or Voice, for the "voice" channel) settings, 0..100 each, and silenced by Mute.
///     Call everything from the game thread.
/// </summary>
public static class CutsceneAudio {
    public static Action<string>? log;

    [DllImport("winmm.dll", CharSet = CharSet.Unicode, EntryPoint = "mciSendStringW")]
    private static extern int mci(string command, StringBuilder? ret, int ret_len, nint callback);

    private sealed class Channel {
        public required string name, alias, file;
        public float volume;          // what the cutscene asked for (0..1)
        public float level;           // current fade level (0..1)
        public float fade_from, fade_to;
        public int fade_left, fade_total;
        public bool stop_after_fade;
    }

    private static readonly Dictionary<string, Channel> _channels = new(StringComparer.OrdinalIgnoreCase);
    private static readonly Dictionary<string, string> _open = new(StringComparer.OrdinalIgnoreCase);   // full path -> alias
    private static int _next_alias;

    public static string resolve(string file) => Path.IsPathRooted(file) ? file : Path.Combine(Cutscenes.audio_dir, file);

    private static string? open(string file) {
        string path = resolve(file);
        if (_open.TryGetValue(path, out string? a)) return a;
        if (!File.Exists(path)) { log?.Invoke($"Audio: no file {path}"); return null; }
        string alias = $"ffxo_audio{_next_alias++}";
        int err = mci($"open \"{path}\" type mpegvideo alias {alias}", null, 0, 0);
        if (err != 0) { log?.Invoke($"Audio: cannot open {path} (MCI error {err})"); return null; }
        _open[path] = alias;
        return alias;
    }

    /// <summary>Opens files before they are needed, so the first play does not hitch.</summary>
    public static void preload(IEnumerable<string> files) { foreach (var f in files) open(f); }

    private static float game_scale(string channel) {
        int master = GameSettings.raw(5), music = GameSettings.raw(7), voice = GameSettings.raw(6), mute = GameSettings.raw(4);
        if (mute == 1) return 0;
        float m = master is >= 0 and <= 100 ? master / 100f : 1;
        int c = channel.Equals("voice", StringComparison.OrdinalIgnoreCase) ? voice : music;
        return m * (c is >= 0 and <= 100 ? c / 100f : 1);
    }

    private static void apply_volume(Channel c) =>
        mci($"setaudio {c.alias} volume to {(int)Math.Clamp(c.volume * c.level * game_scale(c.name) * 1000, 0, 1000)}", null, 0, 0);

    /// <summary>Plays a file on a channel (replacing what that channel played), fading in over <paramref name="fade"/> frames.</summary>
    public static bool play(string channel, string file, float volume = 1, bool loop = false, int fade = 0) {
        stop(channel, 0);
        string? alias = open(file);
        if (alias == null) return false;
        var c = new Channel { name = channel, alias = alias, file = file, volume = Math.Clamp(volume, 0, 1), level = fade > 0 ? 0 : 1 };
        if (fade > 0) { c.fade_from = 0; c.fade_to = 1; c.fade_left = c.fade_total = fade; }
        _channels[channel] = c;
        apply_volume(c);
        int err = mci($"play {alias} from 0{(loop ? " repeat" : "")}", null, 0, 0);
        if (err != 0) { log?.Invoke($"Audio: cannot play {file} (MCI error {err})"); _channels.Remove(channel); return false; }
        log?.Invoke($"Audio: {channel} plays {file}{(loop ? " (loop)" : "")}");
        return true;
    }

    /// <summary>Stops a channel ("all" for every channel), fading out over <paramref name="fade"/> frames.</summary>
    public static void stop(string channel, int fade) {
        foreach (var c in _channels.Values.Where(c => channel == "all" || c.name.Equals(channel, StringComparison.OrdinalIgnoreCase)).ToList()) {
            if (fade <= 0) { mci($"stop {c.alias}", null, 0, 0); _channels.Remove(c.name); continue; }
            c.fade_from = c.level; c.fade_to = 0; c.fade_left = c.fade_total = fade; c.stop_after_fade = true;
        }
    }

    public static bool busy(string channel) => _channels.ContainsKey(channel);

    public static void set_volume(string channel, float volume, int fade) {
        if (!_channels.TryGetValue(channel, out var c)) return;
        if (fade <= 0) { c.volume = volume; apply_volume(c); return; }
        // fade the level from the current volume to the new one
        float now = c.volume * c.level;
        c.volume = Math.Max(volume, 0.0001f);
        c.level = now / c.volume;
        c.fade_from = c.level; c.fade_to = 1; c.fade_left = c.fade_total = fade; c.stop_after_fade = false;
    }

    private static readonly StringBuilder _status = new(32);

    /// <summary>Call once per game frame: fades, and channels whose file has finished.</summary>
    public static void tick() {
        if (_channels.Count == 0) return;
        foreach (var c in _channels.Values.ToList()) {
            if (c.fade_left > 0) {
                c.fade_left--;
                float f = 1 - c.fade_left / (float)c.fade_total;
                c.level = c.fade_from + (c.fade_to - c.fade_from) * f;
                apply_volume(c);
                if (c.fade_left == 0 && c.stop_after_fade) { mci($"stop {c.alias}", null, 0, 0); _channels.Remove(c.name); continue; }
            }
            _status.Clear();
            if (mci($"status {c.alias} mode", _status, _status.Capacity, 0) == 0 && _status.ToString() == "stopped") _channels.Remove(c.name);
        }
    }

    /// <summary>Stops everything and closes the files (end of a cutscene).</summary>
    public static void close_all() {
        _channels.Clear();
        foreach (string alias in _open.Values) mci($"close {alias}", null, 0, 0);
        _open.Clear();
    }
}
