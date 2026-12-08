using System.Text.RegularExpressions;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Services;

/// <summary>
/// Prüft Eingaben mit denselben Regeln wie owui-folder-sync (config.py). Was hier
/// durchrutscht, fängt der Sync ab: Er überspringt den Bereich und meldet den Fehler.
/// </summary>
public sealed partial class AreaValidator(IOptions<PortalOptions> options, IGroupDirectory directory)
{
    public const string Placeholder = "{subfolder}";

    public sealed class Errors : Dictionary<string, List<string>>
    {
        public void Add(string field, string message)
        {
            if (!TryGetValue(field, out var list))
            {
                this[field] = list = [];
            }
            list.Add(message);
        }
    }

    /// <summary>Alle Angaben eines Bereichs (Admin).</summary>
    public Errors ValidateArea(Area a, IEnumerable<Area> others)
    {
        var e = new Errors();
        if (string.IsNullOrWhiteSpace(a.Name))
        {
            e.Add(nameof(a.Name), "Name fehlt.");
        }
        else
        {
            var placeholders = PlaceholderPattern().Matches(a.Name).Select(m => m.Value).Distinct().ToList();
            if (placeholders.Any(p => p != Placeholder))
            {
                e.Add(nameof(a.Name), $"Nur der Platzhalter {Placeholder} ist erlaubt.");
            }
            if (a.IsSubfolders && !placeholders.Contains(Placeholder))
            {
                e.Add(nameof(a.Name), $"Im Modus „Unterordner“ muss der Name {Placeholder} enthalten. Modus und Name lassen sich zusammen in einem Schritt ändern.");
            }
            if (!a.IsSubfolders && placeholders.Count > 0)
            {
                e.Add(nameof(a.Name), $"{Placeholder} ist nur im Modus „Unterordner“ erlaubt. Beim Wechsel auf „Einzelordner“ Modus und Name zusammen ändern und dann speichern.");
            }
        }

        if (a.Mode is not (AreaModes.Folder or AreaModes.Subfolders))
        {
            e.Add(nameof(a.Mode), "Modus muss „Einzelordner“ oder „Unterordner“ sein.");
        }

        CheckPath(a.Path, e);

        if (a.ReadGroups.Count == 0)
        {
            e.Add(nameof(a.ReadGroups), "Mindestens eine Lesegruppe angeben.");
        }
        CheckUnique(a.ReadGroups, nameof(a.ReadGroups), e);
        CheckUnique(a.WriteGroups, nameof(a.WriteGroups), e);
        CheckUnique(a.EditGroups, nameof(a.EditGroups), e);
        foreach (var g in a.EditGroups.Where(g => !directory.Exists(g)))
        {
            e.Add(nameof(a.EditGroups), $"Windows-Gruppe „{g}“ nicht gefunden.");
        }

        if (!a.IsSubfolders && a.Exclude.Count > 0)
        {
            e.Add(nameof(a.Exclude), "Ausgenommene Unterordner gibt es nur im Modus „Unterordner“.");
        }
        if (!a.IsSubfolders && a.AdoptMap.Count > 0)
        {
            e.Add("Adopt", "Im Modus „Einzelordner“ wird genau eine Sammlungs-ID übernommen.");
        }
        if (a.IsSubfolders && !string.IsNullOrWhiteSpace(a.AdoptId))
        {
            e.Add("Adopt", "Im Modus „Unterordner“ je Zeile „Unterordner=ID“ angeben.");
        }

        if (a.MaxDeleteRatio is < 0 or > 1)
        {
            e.Add(nameof(a.MaxDeleteRatio), "Wert zwischen 0 und 1 (1 = 100 %).");
        }
        if (a.DeleteGuardMinFiles is < 0)
        {
            e.Add(nameof(a.DeleteGuardMinFiles), "Muss mindestens 0 sein.");
        }
        if (a.HookTimeout is <= 0)
        {
            e.Add(nameof(a.HookTimeout), "Muss größer als 0 sein.");
        }

        foreach (var (field, list) in ValidateEditorSettings(a, admin: true))
        {
            foreach (var msg in list)
            {
                e.Add(field, msg);
            }
        }

        var key = Patterns.PathKey(a.Path);
        foreach (var o in others.Where(o => o.Id != a.Id))
        {
            if (string.Equals(o.Name, a.Name, StringComparison.OrdinalIgnoreCase))
            {
                e.Add(nameof(a.Name), $"Den Namen hat schon der Bereich „{o.Name}“.");
            }
            var okey = Patterns.PathKey(o.Path);
            if (okey == key)
            {
                e.Add(nameof(a.Path), $"Den Ordner hat schon der Bereich „{o.Name}“.");
            }
            else if (Patterns.IsSameOrInside(key, okey) || Patterns.IsSameOrInside(okey, key))
            {
                e.Add(nameof(a.Path), $"Der Ordner überschneidet sich mit dem Bereich „{o.Name}“ ({o.Path}).");
            }
            var ids = AdoptIds(a).Intersect(AdoptIds(o), StringComparer.Ordinal).ToList();
            if (ids.Count > 0)
            {
                e.Add("Adopt", $"Sammlung {ids[0]} wird schon vom Bereich „{o.Name}“ übernommen.");
            }
        }
        return e;
    }

    /// <summary>Was Bearbeiter ändern dürfen: Unterordner, Dateitypen, Ausschlussliste.</summary>
    public Errors ValidateEditorSettings(Area a, bool admin = false)
    {
        var e = new Errors();
        if (a.Include is { Count: 0 })
        {
            e.Add(nameof(a.Include), "Eine leere Liste würde alle Dateien ausschließen. Für alle Dateitypen das Feld leer lassen.");
        }
        var allowed = options.Value.AllowedFileTypes;
        if (!admin && allowed.Count > 0 && a.Include is not null)
        {
            foreach (var p in a.Include.Where(p => !allowed.Contains(p, StringComparer.OrdinalIgnoreCase)))
            {
                e.Add(nameof(a.Include), $"„{p}“ ist nicht erlaubt. Erlaubt: {string.Join(", ", allowed)}.");
            }
        }
        foreach (var p in a.Ignore ?? [])
        {
            if (p.Trim('/', '\\', '*', '?').Length == 0)
            {
                e.Add(nameof(a.Ignore), $"„{p}“ würde alle Dateien ausschließen.");
            }
        }
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var d in a.DisabledSubfolders)
        {
            if (d.IndexOfAny(['\\', '/', '*', '?']) >= 0)
            {
                e.Add(nameof(a.DisabledSubfolders), $"„{d}“: nur der Name eines Unterordners.");
            }
            if (!seen.Add(d))
            {
                e.Add(nameof(a.DisabledSubfolders), $"„{d}“ ist doppelt.");
            }
        }
        return e;
    }

    private static IEnumerable<string> AdoptIds(Area a) =>
        a.IsSubfolders ? a.AdoptMap.Values : string.IsNullOrWhiteSpace(a.AdoptId) ? [] : [a.AdoptId.Trim()];

    private static void CheckPath(string path, Errors e)
    {
        if (string.IsNullOrWhiteSpace(path))
        {
            e.Add("Path", "Ordner fehlt.");
            return;
        }
        var unc = path.StartsWith(@"\\", StringComparison.Ordinal) || path.StartsWith("//", StringComparison.Ordinal);
        // "/…" wie in config.py zugelassen (Tests und Entwicklung unter Linux).
        if (!unc && !DrivePattern().IsMatch(path) && !path.StartsWith('/'))
        {
            e.Add("Path", @"Ordner muss ein UNC-Pfad (\\server\freigabe\ordner) oder ein Laufwerkspfad sein.");
            return;
        }
        var parts = path.Split(['\\', '/'], StringSplitOptions.RemoveEmptyEntries);
        if (unc && parts.Length < 2)
        {
            e.Add("Path", @"UNC-Pfad braucht Server und Freigabe (\\server\freigabe).");
        }
        if (parts.Any(p => p is "." or ".."))
        {
            e.Add("Path", "Pfad darf keine „.“- oder „..“-Bestandteile enthalten.");
        }
    }

    private static void CheckUnique(List<string> groups, string field, Errors e)
    {
        var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (var g in groups.Where(g => !seen.Add(g)))
        {
            e.Add(field, $"Gruppe „{g}“ ist doppelt eingetragen.");
        }
    }

    [GeneratedRegex(@"\{[^{}]*\}")]
    private static partial Regex PlaceholderPattern();

    [GeneratedRegex(@"^[A-Za-z]:\\")]
    private static partial Regex DrivePattern();
}
