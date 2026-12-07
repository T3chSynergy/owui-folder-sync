using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace OwuiFolderSync.Portal.Services;

/// <summary>Hilfen für Listen, Muster und Größenangaben – gleiche Regeln wie owui-folder-sync.</summary>
public static partial class Patterns
{
    /// <summary>Zeilen oder Kommas → Liste ohne Leerzeilen, Doppelte (ohne Groß/Klein) entfernt.</summary>
    public static List<string> ParseList(string? text)
    {
        var result = new List<string>();
        if (string.IsNullOrWhiteSpace(text))
        {
            return result;
        }
        foreach (var raw in text.Split(['\n', '\r', ',', ';'], StringSplitOptions.RemoveEmptyEntries))
        {
            var item = raw.Trim();
            if (item.Length > 0 && !result.Contains(item, StringComparer.OrdinalIgnoreCase))
            {
                result.Add(item);
            }
        }
        return result;
    }

    public static string FormatList(IEnumerable<string>? items) => items is null ? "" : string.Join("\n", items);

    /// <summary>fnmatch ohne Groß-/Kleinschreibung (* und ?), wie in Python.</summary>
    public static bool Matches(string text, string pattern)
    {
        var sb = new StringBuilder("^");
        foreach (var c in pattern)
        {
            sb.Append(c switch
            {
                '*' => ".*",
                '?' => ".",
                _ => Regex.Escape(c.ToString()),
            });
        }
        sb.Append('$');
        return Regex.IsMatch(text, sb.ToString(), RegexOptions.IgnoreCase | RegexOptions.CultureInvariant | RegexOptions.Singleline);
    }

    /// <summary>
    /// Fällt ein Ordner der 1. Ebene unter die Ausschlussliste? Wie is_dir_ignored() in
    /// config.py: Namensmuster, auch mit „/“ am Ende (nur Ordner), und einteilige Pfadmuster.
    /// </summary>
    public static bool IsTopFolderIgnored(string name, IEnumerable<string>? ignore) =>
        (ignore ?? []).Select(p => p.Replace('\\', '/').TrimEnd('/'))
            .Any(p => p.Length > 0 && !p.Contains('/') && Matches(name, p));

    /// <summary>Stabiler Schlüssel eines Ordners wie source_key() in config.py.</summary>
    public static string PathKey(string path)
    {
        var p = path.Trim().Replace('/', '\\');
        var prefix = p.StartsWith(@"\\", StringComparison.Ordinal) ? @"\\" : "";
        var body = MultiBackslash().Replace(p[prefix.Length..], @"\");
        if (body.Length > 1)
        {
            body = body.TrimEnd('\\');
        }
        return (prefix + body).ToLowerInvariant();
    }

    public static bool IsSameOrInside(string inner, string outer) =>
        inner == outer || inner.StartsWith(outer.TrimEnd('\\') + @"\", StringComparison.Ordinal);

    private static readonly Dictionary<string, long> Units = new()
    {
        ["b"] = 1,
        ["kb"] = 1024,
        ["mb"] = 1024 * 1024,
        ["gb"] = 1024L * 1024 * 1024,
    };

    /// <summary>"200mb", "1.5gb", "512kb" oder Bytes → Bytes; null bei ungültiger Angabe.</summary>
    public static long? ParseSize(string? text)
    {
        if (string.IsNullOrWhiteSpace(text))
        {
            return null;
        }
        var m = SizePattern().Match(text);
        if (!m.Success)
        {
            return null;
        }
        var number = double.Parse(m.Groups[1].Value, CultureInfo.InvariantCulture);
        var unit = m.Groups[2].Success ? m.Groups[2].Value.ToLowerInvariant() : "b";
        var size = (long)(number * Units[unit]);
        return size > 0 ? size : null;
    }

    public static string FormatSize(long? bytes)
    {
        if (bytes is null)
        {
            return "";
        }
        foreach (var (unit, factor) in new[] { ("gb", 1024L * 1024 * 1024), ("mb", 1024L * 1024), ("kb", 1024L) })
        {
            if (bytes >= factor && bytes % factor == 0)
            {
                return $"{bytes / factor}{unit}";
            }
        }
        return bytes.Value.ToString(CultureInfo.InvariantCulture);
    }

    [GeneratedRegex(@"\\+")]
    private static partial Regex MultiBackslash();

    [GeneratedRegex(@"^\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb)?\s*$", RegexOptions.IgnoreCase)]
    private static partial Regex SizePattern();
}
