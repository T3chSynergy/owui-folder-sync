using System.Globalization;

namespace OwuiFolderSync.Portal;

public static class Fmt
{
    private static readonly CultureInfo De = CultureInfo.GetCultureInfo("de-DE");

    /// <summary>ISO-Zeit (UTC) aus der Datenbank → Ortszeit des Servers, deutsch formatiert.</summary>
    public static string Time(string? iso) =>
        DateTimeOffset.TryParse(iso, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var t)
            ? t.ToLocalTime().ToString("dd.MM.yyyy HH:mm", De)
            : iso ?? "";
}
