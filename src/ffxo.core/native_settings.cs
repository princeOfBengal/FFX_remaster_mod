using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     The Settings and Quit Game screens, drawn and driven by the game's own Config screen (menu 0xA): we swap its
///     option list for ours while it is open, so the page looks and behaves exactly like the native Config page
///     (docs/re/ffx-exe.md, "Config screen").
///     <list type="bullet">
///       <item>Option list: pointer array at +0x146A44C, count at +0x146A448, cursor (byte) at +0x146A444. Rows share
///       740 px of height; values sit at x = 750 + i * 420, so a row shows at most 3 values.</item>
///       <item>Option record (0x2C bytes): +4 value count, +8 current value, +0xC enabled (1), +0x10 load(obj),
///       +0x14 changed(obj) (cdecl), +0x18 ushort label id, then per value {ushort label id, ushort 0}.</item>
///       <item>Text ids resolve through FUN_008dc9b0 (label) and FUN_008dc970 (help); we answer for ids from 0x7000.</item>
///       <item>Row index +0x146A438 is drawn with system strings (a PC-only row); it is set to -1 while ours is shown.</item>
///     </list>
///     Options with more values than fit use one slot that shows the current value: the record says it has 3 values,
///     the game moves to 1 (right) or 2 (left), and our callback steps the value and resets it to 0.
/// </summary>
public static unsafe class NativeSettings {
    private const nint LIST = 0x146A44C, COUNT = 0x146A448, CURSOR = 0x146A444, SPECIAL_ROW = 0x146A438;
    private const nint MENU_REGISTRY = 0x1440888;
    public const int CONFIG_MENU_ID = 0xA;
    private const ushort TEXT_BASE = 0x7000;
    private const int OBJ_SIZE = 0x30, DYNAMIC_SLOTS = 3;

    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_option(nint obj);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate nint d_text(uint id);
    [UnmanagedFunctionPointer(CallingConvention.Cdecl)] private delegate void d_void();
    private static d_void? _h_down, _n_down, _h_up, _n_up;

    private sealed class Option {
        public required string label;
        public required string help;
        public Func<List<(int value, string shown)>> choices = () => [];
        public Func<int> get = () => 0;
        public Action<int> set = _ => { };
        public Func<string>? help_now;              // help text that changes (quest log rows), read on each refresh
        public bool filler;                         // no values and never selected (quest log: empty-list row, padding)
        public List<(int value, string shown)> current_choices = [];
        public int index;
        public bool dynamic;
        public nint obj;
        public ushort label_id;
        public ushort[] slot_ids = [];
        public byte* dynamic_text;
    }

    private static readonly List<Option> _all = new();
    private static readonly Dictionary<nint, Option> _by_obj = new();
    private static readonly Dictionary<ushort, (nint label, nint help)> _texts = new();
    private const int VISIBLE_ROWS = 8;                         // the native Config screen shows 8 rows
    private static List<Option> _rows = new();                  // the page being shown
    private static List<Option> _settings_rows = new();
    private static nint* _window;                               // the VISIBLE_ROWS options currently shown
    private static int _top;                                    // index in _rows of the first visible row
    private static ushort _next_id = TEXT_BASE;

    private static d_option? _load, _changed;
    private static nint _load_ptr, _changed_ptr;
    private static d_text? _h_label, _n_label, _h_help, _n_help;

    private static bool _active;
    private static nint _saved_list;
    private static int _saved_count, _saved_special;

    public static string ini_path => Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.MyDocuments),
                                                  "SQUARE ENIX", "FINAL FANTASY X&X-2 HD Remaster", "GameSetting.ini");

    // ---- setup ------------------------------------------------------------------------------------------------------

    public static bool install(FhModule owner) {
        _load = on_load; _changed = on_changed;
        _load_ptr = Marshal.GetFunctionPointerForDelegate(_load);
        _changed_ptr = Marshal.GetFunctionPointerForDelegate(_changed);
        build_options();
        _h_label = h_label; _h_help = h_help; _h_down = h_down; _h_up = h_up;
        return new FhCallHandle<d_text>(new FhCallLocation(0x4DC9B0, 0)).hook(owner, _h_label)
            && new FhCallHandle<d_text>(new FhCallLocation(0x4DC970, 0)).hook(owner, _h_help)
            && new FhCallHandle<d_void>(new FhCallLocation(0x4CBA20, 0)).hook(owner, _h_down)
            && new FhCallHandle<d_void>(new FhCallLocation(0x4CBA60, 0)).hook(owner, _h_up);
    }

    private static byte* encode(string text, int size = 256) {
        byte* buf = (byte*)NativeMemory.AllocZeroed((nuint)size);
        write(buf, text, size);
        return buf;
    }

    private static void write(byte* buf, string text, int size = 256) {
        new Span<byte>(buf, size).Clear();
        FhEncoding.encode(System.Text.Encoding.UTF8.GetBytes(text), new Span<byte>(buf, size - 1), FhLangId.English, FhGameId.FFX);
    }

    private static ushort add_text(string label, string help) {
        ushort id = _next_id++;
        _texts[id] = ((nint)encode(label), (nint)encode(help));
        return id;
    }

    private static Option define(Option o, bool dynamic) {
        o.dynamic = dynamic;
        o.obj = (nint)NativeMemory.AllocZeroed(OBJ_SIZE);
        o.label_id = add_text(o.label, o.help);
        _by_obj[o.obj] = o;
        _all.Add(o);
        return o;
    }

    private static Option game_option(string key, string label, string help, Func<int, List<(int, string)>> choices, bool dynamic) {
        int k = Array.IndexOf(GameSettings.KEYS, key);
        return define(new Option {
            label = label, help = help,
            get = () => GameSettings.raw(k),
            choices = () => choices(GameSettings.raw(k)),
            set = v => { backup_ini(); GameSettings.set(k, v); GameSettings.save(); },
        }, dynamic);
    }

    private static List<(int, string)> list(params (int, string)[] items) => items.ToList();
    private static List<(int, string)> off_on() => list((0, "Off"), (1, "On"));
    private static List<(int, string)> range(int from, int to, int step) =>
        Enumerable.Range(0, (to - from) / step + 1).Select(i => (from + i * step, (from + i * step).ToString())).ToList();

    private static List<(int, string)> with_current(List<(int, string)> items, int current, Func<int, string> shown) {
        if (!items.Any(c => c.Item1 == current)) items.Insert(0, (current, shown(current)));
        return items;
    }

    private static void build_options() {
        const string RESTART = " Takes effect after restarting the game.";
        Option resolution = game_option("Resolution", "Resolution", "Set the screen resolution.", cur => with_current(
            new[] { (1280, 720), (1600, 900), (1920, 1080), (2560, 1440), (3840, 2160) }.Select(r => (r.Item1 << 16 | r.Item2, $"{r.Item1}x{r.Item2}")).ToList(),
            cur, v => $"{(uint)v >> 16}x{v & 0xFFFF}"), dynamic: true);
        Option screen_mode = game_option("ScreenMode", "Screen Mode", "Set windowed, fullscreen or borderless display.",
            _ => list((0, "Windowed"), (1, "Fullscreen"), (2, "Borderless")), dynamic: false);
        Option vsync = game_option("VSync", "VSync", "Synchronise frames with the display refresh rate.", _ => off_on(), false);
        Option brightness = game_option("Brightness", "Brightness", "Adjust the screen brightness.",
            cur => with_current(range(0, 100, 5), cur, v => v.ToString()), dynamic: true);
        Option colour = game_option("ColorCorrection", "Color Correction", "Toggle color correction.", _ => off_on(), false);
        Option sharpen = game_option("UnSharpMask", "Sharpening", "Toggle the sharpening filter.", _ => off_on(), false);

        Option texture = game_option("TextureQuality", "Texture Quality", "Set the texture quality." + RESTART,
            _ => list((2, "Low"), (1, "Medium"), (0, "High")), dynamic: false);
        Option shadows = game_option("Shadow", "Shadows", "Set the shadow quality.",
            _ => list((0, "Off"), (1, "Low"), (2, "Medium"), (3, "High")), dynamic: true);
        Option aniso = game_option("Anisotropic", "Anisotropic Filter", "Set texture filtering.",
            _ => list((0, "1x"), (1, "2x"), (2, "4x"), (3, "8x"), (4, "16x")), dynamic: true);
        Option msaa = game_option("MSAA", "MSAA", "Set multisample anti-aliasing.",
            cur => with_current(list((0, "Off"), (2, "2x"), (4, "4x"), (8, "8x")), cur, v => $"{v}x"), dynamic: true);
        Option post_aa = game_option("PostAA", "Post AA", "Set post-process anti-aliasing.",
            _ => list((0, "Off"), (1, "FXAA"), (2, "SMAA 1"), (3, "SMAA 2"), (4, "SMAA 3"), (5, "SMAA 4")), dynamic: true);
        Option hdao = game_option("HDAO", "Ambient Occlusion", "Set the ambient occlusion quality.",
            _ => list((0, "Off"), (1, "Low"), (2, "Medium"), (3, "High")), dynamic: true);

        Option mute = game_option("Mute", "Mute", "Mute all sound.", _ => off_on(), false);
        Func<int, List<(int, string)>> volume = cur => with_current(range(0, 100, 10), cur, v => v.ToString());
        Option master = game_option("MasterVolume", "Master Volume", "Set the overall volume.", volume, true);
        Option music = game_option("MusicVolume", "Music Volume", "Set the music volume.", volume, true);
        Option sfx = game_option("SFXVolume", "Sound Volume", "Set the sound effects volume.", volume, true);
        Option voice_vol = game_option("VoiceVolume", "Voice Volume", "Set the voice volume.", volume, true);
        string[] voice_values = ["game", "jp", "en"];
        Option voice = define(new Option {
            label = "Voice Language", help = "Choose the voice language." + RESTART,
            choices = () => list((0, "Same as Text"), (1, "Japanese"), (2, "English")),
            get = () => Math.Max(0, Array.IndexOf(voice_values, VoiceLanguage.setting)),
            set = v => VoiceLanguage.save_setting(voice_values[v]),
        }, dynamic: false);
        Option subtitles = define(new Option {
            label = "Subtitles", help = "Show the text of voiced lines.",
            choices = off_on,
            get = () => Subtitles.shown ? 1 : 0,
            set = v => Subtitles.set(v != 0),
        }, dynamic: false);

        string[] languages = ["Japanese", "English", "French", "German", "Italian", "Spanish", "Korean", "Chinese"];
        Option text_lang = game_option("Language", "Text Language", "Choose the text language." + RESTART,
            _ => languages.Select((n, i) => (i, n)).ToList(), dynamic: true);
        Option encounters = game_option("EncounterRate", "Encounters", "Set how often random battles occur.",
            _ => list((0, "None"), (1, "Normal"), (2, "High")), dynamic: false);
        encounters.get = () => GameSettings.encounter_level;   // the live value (the booster hotkey changes it too)
        Option invincible = game_option("Invincible", "Invincible", "Party members take no damage." + RESTART, _ => off_on(), false);

        _settings_rows = [resolution, screen_mode, vsync, brightness, colour, sharpen,
                 texture, shadows, aniso, msaa, post_aa, hdao,
                 mute, master, music, sfx, voice_vol, voice, subtitles,
                 text_lang, encounters, invincible];
        _rows = _settings_rows;
        _window = (nint*)NativeMemory.AllocZeroed((nuint)(VISIBLE_ROWS * sizeof(nint)));
    }

    private static nint make_list(List<Option> page) {
        nint* arr = (nint*)NativeMemory.AllocZeroed((nuint)(page.Count * sizeof(nint)));
        for (int i = 0; i < page.Count; i++) arr[i] = page[i].obj;
        return (nint)arr;
    }

    /// <summary>Fills an option record from the current setting (also called by the game when the screen opens).</summary>
    private static void refresh(Option o) {
        if (o.help_now != null) o.help = o.help_now();
        o.current_choices = o.filler ? [] : o.choices();
        int cur = o.get();
        o.index = Math.Max(0, o.current_choices.FindIndex(c => c.value == cur));
        o.dynamic = o.current_choices.Count > 2;
        int slots = o.dynamic ? DYNAMIC_SLOTS : o.current_choices.Count;
        if (o.slot_ids.Length != slots || (o.dynamic && o.dynamic_text == null)) {
            o.slot_ids = new ushort[slots];
            for (int i = 0; i < slots; i++) o.slot_ids[i] = add_text("", o.help);
            if (o.dynamic) o.dynamic_text = (byte*)_texts[o.slot_ids[0]].label;
        }
        if (o.dynamic) write(o.dynamic_text, o.current_choices.Count > 0 ? $"<  {o.current_choices[o.index].shown}  >" : "");
        else for (int i = 0; i < slots; i++) write((byte*)_texts[o.slot_ids[i]].label, o.current_choices[i].shown);
        if (o.help_now != null) foreach (ushort id in o.slot_ids) write((byte*)_texts[id].help, o.help);

        byte* p = (byte*)o.obj;
        *(int*)(p + 0x04) = slots;
        *(int*)(p + 0x08) = o.dynamic ? 0 : o.index;
        *(int*)(p + 0x0C) = 1;
        *(nint*)(p + 0x10) = _load_ptr;
        *(nint*)(p + 0x14) = _changed_ptr;
        *(ushort*)(p + 0x18) = o.label_id;
        *(ushort*)(p + 0x1A) = 3;
        for (int i = 0; i < slots; i++) { *(ushort*)(p + 0x1C + i * 4) = o.slot_ids[i]; *(ushort*)(p + 0x1E + i * 4) = 0; }
    }

    private static void on_load(nint obj) {
        if (_by_obj.TryGetValue(obj, out var o)) refresh(o);
    }

    private static void on_changed(nint obj) {
        if (!_by_obj.TryGetValue(obj, out var o) || o.current_choices.Count == 0) return;
        int* current = (int*)(obj + 0x08);
        int next;
        if (o.dynamic) {
            int dir = *current == 1 ? 1 : *current == 2 ? -1 : 0;
            *current = 0;
            next = (o.index + dir + o.current_choices.Count) % o.current_choices.Count;
        }
        else next = Math.Clamp(*current, 0, o.current_choices.Count - 1);
        if (next == o.index) return;
        o.index = next;
        o.set(o.current_choices[next].value);
        refresh(o);
    }

    // ---- text hooks -------------------------------------------------------------------------------------------------

    private static nint h_label(uint id) {
        if (id >= TEXT_BASE && _texts.TryGetValue((ushort)id, out var t)) return t.label;
        _n_label ??= new FhCallHandle<d_text>(new FhCallLocation(0x4DC9B0, 0)).chain_from(_h_label!).fnptr;
        return _n_label!(id);
    }

    private static nint h_help(uint id) {
        if (id >= TEXT_BASE && _texts.TryGetValue((ushort)id, out var t)) return t.help;
        _n_help ??= new FhCallHandle<d_text>(new FhCallLocation(0x4DC970, 0)).chain_from(_h_help!).fnptr;
        return _n_help!(id);
    }

    // ---- opening and closing (game thread) --------------------------------------------------------------------------

    private static int visible => Math.Min(VISIBLE_ROWS, _rows.Count);
    private static int selectable => Math.Max(1, _rows.Count(o => !o.filler));   // fillers only ever follow the real rows

    private static void show_window(int top) {
        _top = Math.Clamp(top, 0, _rows.Count - visible);
        for (int i = 0; i < visible; i++) {
            Option o = _rows[_top + i];
            refresh(o);
            _window[i] = o.obj;
        }
        *FhUtil.ptr_at<nint>(LIST) = (nint)_window;
        *FhUtil.ptr_at<int>(COUNT) = visible;
    }

    /// <summary>Cursor down/up (FUN_008cba20 / FUN_008cba60): scroll our list instead of wrapping inside 8 rows.</summary>
    private static void h_down() {
        if (!_active) { _n_down ??= new FhCallHandle<d_void>(new FhCallLocation(0x4CBA20, 0)).chain_from(_h_down!).fnptr; _n_down!(); return; }
        byte* cursor = FhUtil.ptr_at<byte>(CURSOR);
        if (_top + *cursor >= selectable - 1) { show_window(0); *cursor = 0; }               // wrap to the top
        else if (*cursor < visible - 1) (*cursor)++;
        else show_window(_top + 1);
    }

    private static void h_up() {
        if (!_active) { _n_up ??= new FhCallHandle<d_void>(new FhCallLocation(0x4CBA60, 0)).chain_from(_h_up!).fnptr; _n_up!(); return; }
        byte* cursor = FhUtil.ptr_at<byte>(CURSOR);
        if (_top + *cursor <= 0) {                                                            // wrap to the bottom
            show_window(selectable - 1);
            *cursor = (byte)(selectable - 1 - _top);
        }
        else if (*cursor > 0) (*cursor)--;
        else show_window(_top - 1);
    }

    private static bool config_registered => FhUtil.ptr_at<nint>(MENU_REGISTRY)[CONFIG_MENU_ID] != 0;

    /// <summary>Points the Config screen at the Settings options. Call before opening menu 0xA (its open callback loads them).</summary>
    public static bool prepare() => prepare(_settings_rows);

    /// <summary>Points the Config screen at the quest log (see <see cref="QuestLog"/>).</summary>
    public static bool prepare_quest_log() => prepare(QuestLog.rows());

    private static bool prepare(List<Option> rows) {
        _rows = rows;
        if (!config_registered) return false;
        if (!_active) {
            _saved_list = *FhUtil.ptr_at<nint>(LIST);
            _saved_count = *FhUtil.ptr_at<int>(COUNT);
            _saved_special = *FhUtil.ptr_at<int>(SPECIAL_ROW);
            _active = true;
        }
        *FhUtil.ptr_at<int>(SPECIAL_ROW) = -1;
        *FhUtil.ptr_at<byte>(CURSOR) = 0;
        show_window(0);
        return true;
    }

    /// <summary>Call from PostUpdate: once the Config screen has closed, gives it back its own options.</summary>
    public static void update() {
        if (!_active) return;
        nint menu = FhUtil.ptr_at<nint>(MENU_REGISTRY)[CONFIG_MENU_ID];
        if (menu != 0 && *(byte*)(menu + 0x18) != 0) return;   // still open
        restore();
    }

    public static void restore() {
        if (!_active) return;
        *FhUtil.ptr_at<nint>(LIST) = _saved_list;
        *FhUtil.ptr_at<int>(COUNT) = _saved_count;
        *FhUtil.ptr_at<int>(SPECIAL_ROW) = _saved_special;
        _active = false;
    }

    // ---- quest log page ---------------------------------------------------------------------------------------------

    /// <summary>
    ///     The quest log, on the same Config screen: a "Show" row switches between active and completed quests. Each
    ///     quest row shows its title and state; the HELP bar shows the current objective (active) or the summary
    ///     (completed) while the row is selected.
    /// </summary>
    private static class QuestLog {
        private static int _view;                     // 0 active, 1 completed
        private static Option? _view_row, _none_active, _none_completed;
        private static readonly Dictionary<string, Option> _quest_rows = new();

        public static List<Option> rows() {
            _view_row ??= define(new Option {
                label = "Show", help = "Switch between active and completed quests.",
                choices = () => list((0, "Active"), (1, "Completed")),
                get = () => _view,
                set = v => { _view = v; _rows = rows(); show_window(0); },
            }, dynamic: false);
            _none_active ??= define(new Option { label = "No active quests", help = "", filler = true }, dynamic: false);
            _none_completed ??= define(new Option { label = "No completed quests", help = "", filler = true }, dynamic: false);

            var page = new List<Option> { _view_row };
            foreach (var q in Quests.all.Where(q => _view == 0 ? q.active : q.complete)) page.Add(row(q));
            if (page.Count == 1) page.Add(_view == 0 ? _none_active : _none_completed);
            // the screen spreads its rows over the page height: pad short lists so rows keep the native spacing
            while (page.Count < VISIBLE_ROWS) page.Add(padding(page.Count));
            return page;
        }

        private static readonly List<Option> _padding = new();

        private static Option padding(int i) {
            while (_padding.Count <= i) _padding.Add(define(new Option { label = "", help = "", filler = true }, dynamic: false));
            return _padding[i];
        }

        private static Option row(QuestDef q) {
            if (_quest_rows.TryGetValue(q.id, out var o) && o.label == q.title) return o;
            string id = q.id;   // quest files reload as new objects: look the quest up each time
            return _quest_rows[q.id] = define(new Option {
                label = q.title, help = "",
                help_now = () => Quests.find(id) is not { } c ? "" : c.failed ? (c.objective != "" ? c.objective : c.summary) : c.complete ? c.summary : c.objective,
                choices = () => list((0, Quests.find(id) is not { } c ? "" : c.failed ? "Failed" : c.complete ? "Complete" : "In Progress")),
            }, dynamic: false);
        }
    }

    private static bool _backed_up;

    private static void backup_ini() {
        if (_backed_up) return;
        _backed_up = true;
        try {
            string backup = ini_path + ".ffxo-backup";
            if (!File.Exists(backup) && File.Exists(ini_path)) File.Copy(ini_path, backup);
        }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException) { }
    }
}
