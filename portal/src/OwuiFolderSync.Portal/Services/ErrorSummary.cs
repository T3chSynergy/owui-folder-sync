namespace OwuiFolderSync.Portal.Services;

/// <summary>
/// Fehlerliste oben auf einer Formularseite: jede Meldung mit dem Namen des Felds und
/// einem Link, der zum Feld springt. So sieht man nach dem Speichern sofort, was fehlt.
/// </summary>
public sealed record ErrorSummary(
    IReadOnlyDictionary<string, List<string>> Errors,
    string IdPrefix = "Form_",
    IReadOnlyDictionary<string, string>? Ids = null)
{
    private static readonly Dictionary<string, string> Labels = new(StringComparer.OrdinalIgnoreCase)
    {
        ["Name"] = "Name",
        ["Path"] = "Ordner",
        ["Mode"] = "Modus",
        ["EditGroups"] = "Bearbeiter",
        ["ReadGroups"] = "Lesegruppen",
        ["WriteGroups"] = "Schreibgruppen",
        ["Adopt"] = "Vorhandene Sammlung",
        ["ModelTemplate"] = "Modellvorlage",
        ["Include"] = "Dateitypen",
        ["Ignore"] = "Ausschlussliste",
        ["Exclude"] = "Ausgenommene Unterordner",
        ["DisabledSubfolders"] = "Unterordner",
        ["MaxFileSize"] = "Größte Datei",
        ["MaxDeleteRatio"] = "Löschschutz",
        ["DeleteGuardMinFiles"] = "Löschschutz",
        ["HookBefore"] = "Befehl davor",
        ["HookAfter"] = "Befehl danach",
        ["HookTimeout"] = "Zeitlimit",
        ["AreaId"] = "Ziel",
        ["Time"] = "Uhrzeit",
        ["Days"] = "Wochentage",
    };

    private static readonly List<string> Order = [.. Labels.Keys];

    /// <summary>Meldungen in der Reihenfolge der Felder auf der Seite.</summary>
    public IEnumerable<(string Anchor, string Label, string Message)> Items =>
        Errors
            .OrderBy(kv => Order.FindIndex(k => string.Equals(k, kv.Key, StringComparison.OrdinalIgnoreCase)) is var i and >= 0 ? i : int.MaxValue)
            .SelectMany(kv => kv.Value.Select(m => (
                "#" + (Ids?.GetValueOrDefault(kv.Key) ?? IdPrefix + kv.Key),
                Labels.GetValueOrDefault(kv.Key, kv.Key),
                m)));
}
