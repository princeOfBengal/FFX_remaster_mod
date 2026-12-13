using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     The subtitle setting (plan D3; docs/re/ffx-exe.md "Voiced lines and subtitles"). With subtitles off, the game's
///     voiced lines are said with no text on screen, and the voice keeps their timing.
///     <list type="bullet">
///       <item>A voiced line in the game's scripts is, in about 7,500 of 8,500 cases: playFieldVoiceLine (0x00D5,
///       queues the voice) → set the window text (0x0064) → show it (0x006A) and wait until it is shown → start the
///       voice (0x00D6) → wait for its end (0x00D9) → close (0x006B). So a text set by a worker that has queued a voice
///       and not yet closed a window or dropped the voice (0x00D7) is that voice's subtitle. Some scripts set and show
///       the text first and queue the voice right after, in the same frame: a worker's text that is still open when
///       it queues a voice is that voice's subtitle too. While the voice plays, the confirm button skips it as
///       before (the script drops the voice and closes the window).</item>
///       <item>Such a text is replaced by an empty one once the game has set it (window +8 and +0xC; +0x16, the
///       option word, to 0). The window still opens, reaches "shown" at once and closes when the script closes it,
///       after the voice. 7,468 of 7,471 voiced lines use the boxless subtitle style, so nothing is left on screen.
///       A text with choices is never hidden.</item>
///       <item>The mod's own cutscene lines with a voice file show no window at all, and end with their voice
///       (<see cref="CutsceneDirector"/>).</item>
///     </list>
///     Setting (<see cref="ModSettings"/>): "subtitles": "on" | "off". Applies at once.
/// </summary>
public static unsafe class Subtitles {
    public static Action<string>? log;

    private static bool? _shown;
    public static bool shown => _shown ??= ModSettings.get("subtitles", "on") != "off";

    public static void set(bool on) {
        _shown = on;
        ModSettings.set("subtitles", on ? "on" : "off");
        log?.Invoke($"Subtitles {(on ? "on" : "off")}");
    }

    private static readonly HashSet<int> _voiced = new();          // workers that queued a voice not yet given a text
    private static readonly Dictionary<int, nint> _recent = new(); // per worker, the text it set since its last close
    private static byte* _blank;
    public static int hidden_count;

    public static void install() => AtelTrace.native_call += on_native_call;

    private static void on_native_call(int id, int worker) {
        switch (id) {
            case 0x00D5:   // playFieldVoiceLine: a voice queued (hooked at its start and its end; both land here)
                // the text-first form: text set, window shown, then the voice queued (all in one frame)
                if (_recent.Remove(worker, out nint text) && !shown && hide(worker, text, open_only: true)) break;
                _voiced.Add(worker);
                break;
            case 0x00D7: _voiced.Remove(worker); break;                                         // voice dropped
            case 0x006B: _voiced.Remove(worker); _recent.Remove(worker); break;                 // a window closed
        }
    }

    /// <summary>
    ///     Called after the game set a window's text (Std 0x0064) for <paramref name="worker"/>; <paramref name="text"/>
    ///     is the pointer the game's text lookup returned.
    /// </summary>
    public static void text_set(int worker, nint text) {
        if (text == 0) return;
        if (_voiced.Remove(worker)) { if (!shown) hide(worker, text, open_only: false); }
        else _recent[worker] = text;
    }

    /// <summary>Empties the windows showing <paramref name="text"/>, unless it offers a choice.</summary>
    private static bool hide(int worker, nint text, bool open_only) {
        if (_blank == null) _blank = (byte*)NativeMemory.AllocZeroed(16);
        int group = *FhUtil.ptr_at<sbyte>(MES_GROUP);
        bool any = false;
        for (int i = 0; i < 8; i++) {
            byte* w = FhUtil.ptr_at<byte>(MES_WIN + (group * 8 + i) * 0x2C);
            if (*(nint*)(w + 8) != text) continue;
            if (open_only && *(short*)(w + 0x14) == 0) continue;   // not open: not this voice's line
            ushort options = *(ushort*)(w + 0x16);
            if ((options & 0x0F00) != 0) continue;   // a choice: the player must see it
            *(nint*)(w + 8) = (nint)_blank;
            *(nint*)(w + 0xC) = (nint)_blank;
            *(ushort*)(w + 0x16) = 0;
            hidden_count++;
            any = true;
            log?.Invoke($"Subtitles: worker {worker}'s voiced line hidden (window {group}:{i}{(open_only ? ", text first" : "")})");
        }
        return any;
    }

    public static void clear() { _voiced.Clear(); _recent.Clear(); }

    private const nint MES_WIN = 0xF26D70, MES_GROUP = 0xF26B82;   // module offsets: window array (stride 0x2C), group byte
}
