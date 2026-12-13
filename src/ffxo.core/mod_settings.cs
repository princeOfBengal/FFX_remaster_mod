using System.Text.Json;

namespace FFXO.Core;

/// <summary>
///     The mod's own settings (the game's are in GameSetting.ini, see <see cref="GameSettings"/>):
///     <c>fahrenheit/ffxo_settings.json</c>, a flat object of strings, e.g.
///     <c>{ "voice_language": "jp", "subtitles": "off" }</c>. Read once at startup; every change rewrites the file.
/// </summary>
public static class ModSettings {
    private static readonly string _path =
        Path.Combine(Path.GetDirectoryName(Environment.ProcessPath) ?? ".", "fahrenheit", "ffxo_settings.json");

    private static Dictionary<string, string>? _values;

    private static Dictionary<string, string> values {
        get {
            if (_values != null) return _values;
            _values = new();
            try {
                if (File.Exists(_path)) {
                    using var doc = JsonDocument.Parse(File.ReadAllText(_path));
                    foreach (var p in doc.RootElement.EnumerateObject())
                        if (p.Value.ValueKind == JsonValueKind.String) _values[p.Name] = p.Value.GetString()!;
                }
            }
            catch (Exception) { }   // unreadable: defaults
            return _values;
        }
    }

    public static string get(string key, string fallback) => values.TryGetValue(key, out string? v) ? v : fallback;

    public static void set(string key, string value) {
        values[key] = value;
        try { File.WriteAllText(_path, JsonSerializer.Serialize(values, new JsonSerializerOptions { WriteIndented = true }) + Environment.NewLine); }
        catch (IOException) { }
    }
}
