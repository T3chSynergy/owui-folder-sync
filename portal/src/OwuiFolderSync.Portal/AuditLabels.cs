using System.Globalization;
using System.Text.Json;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal;

public static class AuditLabels
{
    public static string Label(string action) => action switch
    {
        "area.create" => "Bereich angelegt",
        "area.update" => "Bereich geändert",
        "area.delete" => "Bereich gelöscht",
        "settings.update" => "Einstellungen geändert",
        "job.request" => "Sofort-Replikation angefordert",
        "job.cancel" => "Abbruch angefordert",
        "schedule.create" => "Zeitplan angelegt",
        "schedule.update" => "Zeitplan geändert",
        "schedule.delete" => "Zeitplan gelöscht",
        "orphan.delete" => "Verwaiste Sammlung gelöscht",
        _ => action,
    };

    private static readonly Dictionary<string, string> Fields = new()
    {
        ["name"] = "Name",
        ["path"] = "Ordner",
        ["mode"] = "Modus",
        ["description"] = "Beschreibung",
        ["read_groups"] = "Lesegruppen",
        ["write_groups"] = "Schreibgruppen",
        ["edit_groups"] = "Bearbeiter",
        ["include"] = "Dateitypen",
        ["ignore"] = "Ausschlussliste",
        ["exclude"] = "Ausgenommen",
        ["disabled_subfolders"] = "Ausgeschaltet",
        ["adopt"] = "Übernahme",
        ["max_file_size"] = "Größte Datei",
        ["max_delete_ratio"] = "Löschschutz",
        ["delete_guard_min_files"] = "Löschschutz ab",
        ["hook_before"] = "Befehl davor",
        ["hook_after"] = "Befehl danach",
        ["hook_timeout"] = "Zeitlimit Befehle",
        ["model_template"] = "Modellvorlage",
        ["enabled"] = "Eingeschaltet",
        ["target"] = "Ziel",
        ["time"] = "Uhrzeit",
        ["weekdays"] = "Wochentage",
        ["status"] = "Status",
        ["kb_id"] = "Sammlungs-ID",
        ["collection"] = "Sammlung",
    };

    /// <summary>Gespeicherte Details (JSON) als lesbare Zeilen „Feld: Wert“ bzw. „Feld: alt → neu“.</summary>
    public static List<(string Field, string Text)> Describe(string? details)
    {
        var lines = new List<(string, string)>();
        if (string.IsNullOrWhiteSpace(details))
        {
            return lines;
        }
        JsonDocument doc;
        try
        {
            doc = JsonDocument.Parse(details);
        }
        catch (JsonException)
        {
            lines.Add(("", details));
            return lines;
        }
        using (doc)
        {
            if (doc.RootElement.ValueKind != JsonValueKind.Object)
            {
                lines.Add(("", details));
                return lines;
            }
            foreach (var p in doc.RootElement.EnumerateObject())
            {
                var label = Fields.GetValueOrDefault(p.Name, p.Name);
                if (p.Value.ValueKind == JsonValueKind.Object
                    && p.Value.TryGetProperty("alt", out var alt) && p.Value.TryGetProperty("neu", out var neu))
                {
                    lines.Add((label, $"{Value(p.Name, alt)} → {Value(p.Name, neu)}"));
                }
                else if (!IsEmpty(p.Value))
                {
                    lines.Add((label, Value(p.Name, p.Value)));
                }
            }
        }
        return lines;
    }

    private static bool IsEmpty(JsonElement v) =>
        v.ValueKind == JsonValueKind.Null || (v.ValueKind == JsonValueKind.Array && v.GetArrayLength() == 0);

    private static string Value(string field, JsonElement v)
    {
        switch (v.ValueKind)
        {
            case JsonValueKind.Null:
                return field is "include" or "ignore" ? "Vorgabe" : "–";
            case JsonValueKind.True:
                return "ja";
            case JsonValueKind.False:
                return "nein";
            case JsonValueKind.Array:
                return v.GetArrayLength() == 0 ? "keine" : string.Join(", ", v.EnumerateArray().Select(e => Value(field, e)));
            case JsonValueKind.Number when field == "max_file_size" && v.TryGetInt64(out var bytes):
                return Patterns.FormatSize(bytes) ?? "";
            case JsonValueKind.Number when field == "max_delete_ratio":
                return v.GetDouble().ToString("P0", CultureInfo.GetCultureInfo("de-DE"));
            case JsonValueKind.String when field == "mode":
                return v.GetString() == "subfolders" ? "Unterordner" : "Einzelordner";
            case JsonValueKind.String:
                return v.GetString() ?? "";
            default:
                return v.GetRawText();
        }
    }
}
