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
