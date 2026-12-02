using System.Runtime.InteropServices;

namespace FFXO.Core;

/// <summary>
///     The game's settings object (parsed from Documents\SQUARE ENIX\...\GameSetting.ini) and language manager.
///     Found in FFX.exe (see docs/re/ffx-exe.md, "Settings and language"):
///     <list type="bullet">
///       <item>FUN_0062ee50 builds the ini path, allocates 0x63C bytes and stores the parsed object at +0x1EFB504.</item>
///       <item>FUN_00401930 parses one key: value → object + key_index * 4 (Resolution packed as width &lt;&lt; 16 | height).</item>
///       <item>Key names: table at VA 0xC8A248; per-key enum names: VA 0xC89F48 + key * 8 pointers.</item>
///       <item>Language manager singleton pointer at +0x8DED58; its first int is the region (0 JP, 1 US, 2 EU, 3, 4).</item>
///     </list>
/// </summary>
public static unsafe class GameSettings {
    public const nint SETTINGS_PTR = 0x1EFB504;
    public const nint LANGUAGE_MANAGER_PTR = 0x8DED58;

    public static readonly string[] KEYS = {
        "Language", "Resolution", "ScreenMode", "Quality", "Mute", "MasterVolume", "VoiceVolume", "MusicVolume",
        "SFXVolume", "Brightness", "VSync", "Anisotropic", "Shadow", "TextureQuality", "MSAA", "ColorCorrection",
        "PostAA", "UnSharpMask", "HDAO", "Invincible", "EncounterRate",
    };

    public static readonly Dictionary<string, string[]> ENUMS = new() {
        ["Language"]        = ["jp", "en", "fr", "de", "it", "es", "kr", "ch"],
        ["ScreenMode"]      = ["SM_WINDOW", "SM_FULLSCREEN", "SM_BORDERLESS"],
        ["Quality"]         = ["VQ_LOW", "VQ_MEDIUM", "VQ_HIGH", "VQ_CUSTOM"],
        ["Mute"]            = ["Off", "On"],
        ["VSync"]           = ["Off", "On"],
        ["Anisotropic"]     = ["1", "2", "4", "8", "16"],
        ["Shadow"]          = ["0", "1", "2", "3"],
        ["TextureQuality"]  = ["TQ_HIGH", "TQ_MEDIUM", "TQ_LOW"],
        ["ColorCorrection"] = ["Off", "On"],
        ["PostAA"]          = ["PAA_OFF", "PAA_FXAA", "PAA_SMAA1", "PAA_SMAA2", "PAA_SMAA3", "PAA_SMAA4"],
        ["UnSharpMask"]     = ["Off", "On"],
        ["HDAO"]            = ["Off", "Low", "Medium", "High"],
        ["Invincible"]      = ["Off", "On"],
        ["EncounterRate"]   = ["ER_OFF", "ER_NORMAL", "ER_HIGH"],
    };

    public static int* settings => (int*)FhUtil.get_at<nint>(SETTINGS_PTR);

    public static int raw(int key_index) {
        int* s = settings;
        return s == null ? -1 : s[key_index];
    }

    public static string describe(int key_index) {
        int v = raw(key_index);
        string key = KEYS[key_index];
        if (key == "Resolution") return $"{(uint)v >> 16}x{v & 0xFFFF}";
        return ENUMS.TryGetValue(key, out var names) && v >= 0 && v < names.Length ? names[v] : v.ToString();
    }

    // ---- changing settings while the game runs -----------------------------------------------------------------
    // Mirrors the game's own (unused on PC) graphics-config dialog apply, FUN_006ff290: set each value
    // (FUN_00402a00: object + key * 4 = value), raise the framework's reload flags, then re-apply.

    public const int K_LANGUAGE = 0, K_RESOLUTION = 1, K_SCREEN_MODE = 2, K_QUALITY = 3, K_MUTE = 4, K_SFX_VOLUME = 8,
                     K_BRIGHTNESS = 9, K_VSYNC = 10, K_ANISOTROPIC = 11, K_TEXTURE_QUALITY = 13, K_HDAO = 18;

    private const nint FRAMEWORK_PTR = 0x8C9CD8;   // DAT_00cc9cd8 (FUN_00623b90 returns it)

    [System.Runtime.InteropServices.UnmanagedFunctionPointer(CallingConvention.Cdecl)]    public delegate void d_void();
    [System.Runtime.InteropServices.UnmanagedFunctionPointer(CallingConvention.ThisCall)] public delegate void d_this(nint self);

    private static void call(nint offset) => new FhCallHandle<d_void>(new FhCallLocation(offset, 0)).fnptr!();
    private static void call_this(nint offset, nint self) => new FhCallHandle<d_this>(new FhCallLocation(offset, 0)).fnptr!(self);

    /// <summary>
    ///     Sets a setting in the game's settings object and applies it the way the game does. Call on the game thread.
    ///     Returns false when the setting only takes effect after a restart.
    /// </summary>
    public static bool set(int key, int value) {
        int* s = settings;
        if (s == null) return false;
        int old = s[key];
        s[key] = value;
        byte* fw = (byte*)FhUtil.get_at<nint>(FRAMEWORK_PTR);
        bool live = true;
        switch (key) {
            case >= K_MUTE and <= K_SFX_VOLUME:
                call(0x27A600);                               // FUN_0067a600: push volumes to the sound system
                break;
            case K_RESOLUTION:
                if (fw != null) fw[0x17] = 1;                 // resize request
                if (s[K_SCREEN_MODE] == 1) call(0x22BF00);    // fullscreen: change the display mode (FUN_0062bf00)
                break;
            case K_SCREEN_MODE:
                if (old != value) call(0x22BF00);             // FUN_0062bf00: window style / display mode
                break;
            case >= K_BRIGHTNESS and <= K_HDAO:
                if (fw != null) {
                    if (key is K_BRIGHTNESS or K_VSYNC) fw[0x18] = 1;
                    if (key == K_TEXTURE_QUALITY) fw[0x15] = 1;
                    if (key == K_ANISOTROPIC) fw[0x16] = 1;
                }
                call(0x2F9B0);                                // FUN_0042f9b0 -> FUN_0066f010: re-apply renderer settings
                call_this(0x2A20, (nint)s);                   // FUN_00402a20: recompute the Quality preset
                break;
            default:
                live = false;                                 // language, encounter rate, invincible: not known to apply live
                break;
        }
        return live;
    }

    /// <summary>Writes GameSetting.ini with the game's own writer (FUN_00401d80), as the game does on exit.</summary>
    public static void save() {
        int* s = settings;
        if (s != null) call_this(0x1D80, (nint)s);
    }

    /// <summary>Region from the language manager: 0 JP, 1 US, 2 EU, 3/4 other (JP voice for 0, 3, 4).</summary>
    public static int region {
        get {
            nint lm = FhUtil.get_at<nint>(LANGUAGE_MANAGER_PTR);
            return lm == 0 ? -1 : *(int*)lm;
        }
    }
}

/// <summary>
///     Voice language override. FUN_0070b3f0 (FmodVoice::setRegion, module +0x30B3F0) stores the region at +8 and
///     sets the voice flag at +4: JP banks ("Voice/JP/...") for regions 0, 3, 4, US banks for 1, 2. Hooking it lets
///     the voice language differ from the text language. Setting: fahrenheit/ffxo_settings.json
///     { "voice_language": "game" | "jp" | "en" }, read at startup (the sound system is initialised once).
/// </summary>
public static unsafe class VoiceLanguage {
    [UnmanagedFunctionPointer(CallingConvention.ThisCall)]
    public delegate void d_set_region(nint self, int region);

    private static d_set_region? _hook, _next;
    public static nint voice_object;
    public static int game_region = -1, applied_region = -1;
    public static string setting = "game";

    private static readonly string _settings_path =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_settings.json");

    public static void load_setting() {
        try {
            if (!File.Exists(_settings_path)) return;
            using var doc = System.Text.Json.JsonDocument.Parse(File.ReadAllText(_settings_path));
            if (doc.RootElement.TryGetProperty("voice_language", out var v)) setting = v.GetString() ?? "game";
        }
        catch (Exception) { setting = "game"; }
    }

    /// <summary>Saves the voice language setting (applied at the next start: the sound system initialises once).</summary>
    public static void save_setting(string value) {
        setting = value;
        try { File.WriteAllText(_settings_path, $"{{ \"voice_language\": \"{value}\" }}" + Environment.NewLine); }
        catch (IOException) { }
    }

    public static bool install(FhModule owner) {
        load_setting();
        _hook = h_set_region;
        var handle = new FhCallHandle<d_set_region>(new FhCallLocation(0x30B3F0, 0));
        return handle.hook(owner, _hook);   // the chained original is resolved on first call (not allowed during init)
    }

    private static void h_set_region(nint self, int region) {
        voice_object = self;
        game_region = region;
        int r = setting switch { "jp" => 0, "en" => 1, _ => region };
        applied_region = r;
        _next ??= new FhCallHandle<d_set_region>(new FhCallLocation(0x30B3F0, 0)).chain_from(_hook!).fnptr;
        _next!(self, r);
    }

    /// <summary>The voice object's flag: true = US banks, false = JP banks.</summary>
    public static bool? uses_us_voice => voice_object == 0 ? null : *(byte*)(voice_object + 4) != 0;

    public static string describe => uses_us_voice switch { true => "US", false => "JP", null => "?" };
}
