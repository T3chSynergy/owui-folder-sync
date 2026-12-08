using System.Globalization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages.Admin;

/// <summary>Bereich anlegen oder ändern (nur Admins, siehe Program.cs).</summary>
public sealed class EditModel(PortalStore store, AreaValidator validator, ISyncCli cli) : PageModel
{
    public sealed class Input
    {
        public string Name { get; set; } = "";
        public string Path { get; set; } = "";
        public string Mode { get; set; } = AreaModes.Folder;
        public string? Description { get; set; }
        public string? ReadGroups { get; set; }
        public string? WriteGroups { get; set; }
        public string? EditGroups { get; set; }
        public bool UseDefaultInclude { get; set; } = true;
        public string? Include { get; set; }
        public bool UseDefaultIgnore { get; set; } = true;
        public string? Ignore { get; set; }
        public string? Exclude { get; set; }
        public string? Adopt { get; set; }
        public string? MaxFileSize { get; set; }
        public string? MaxDeleteRatio { get; set; }
        public int? DeleteGuardMinFiles { get; set; }
        public string? HookBefore { get; set; }
        public string? HookAfter { get; set; }
        public int? HookTimeout { get; set; }
        public string? ModelTemplate { get; set; }
        public bool Enabled { get; set; } = true;
        public bool ConfirmMove { get; set; }
    }

    [BindProperty]
    public Input Form { get; set; } = new();

    public long? Id { get; private set; }
    public AreaValidator.Errors Errors { get; private set; } = new();
    public string? CheckOutput { get; private set; }
    public bool CheckAvailable => cli.Available;
    public List<string> DisabledSubfolders { get; private set; } = [];
    public string? MoveWarning { get; private set; }

    public IActionResult OnGet(long? id)
    {
        Id = id;
        if (id is null)
        {
            return Page();
        }
        var a = store.GetArea(id.Value);
        if (a is null)
        {
            return NotFound();
        }
        DisabledSubfolders = a.DisabledSubfolders;
        Form = new Input
        {
            Name = a.Name,
            Path = a.Path,
            Mode = a.Mode,
            Description = a.Description,
            ReadGroups = Patterns.FormatList(a.ReadGroups),
            WriteGroups = Patterns.FormatList(a.WriteGroups),
            EditGroups = Patterns.FormatList(a.EditGroups),
            UseDefaultInclude = a.Include is null,
            Include = Patterns.FormatList(a.Include),
            UseDefaultIgnore = a.Ignore is null,
            Ignore = Patterns.FormatList(a.Ignore),
            Exclude = Patterns.FormatList(a.Exclude),
            Adopt = a.IsSubfolders
                ? string.Join("\n", a.AdoptMap.Select(kv => $"{kv.Key}={kv.Value}"))
                : a.AdoptId,
            MaxFileSize = Patterns.FormatSize(a.MaxFileSize),
            MaxDeleteRatio = a.MaxDeleteRatio?.ToString(CultureInfo.InvariantCulture),
            DeleteGuardMinFiles = a.DeleteGuardMinFiles,
            HookBefore = a.HookBefore,
            HookAfter = a.HookAfter,
            HookTimeout = a.HookTimeout,
            ModelTemplate = a.ModelTemplate,
            Enabled = a.Enabled,
        };
        return Page();
    }

    public IActionResult OnPost(long? id)
    {
        Id = id;
        Area? existing = null;
        if (id is not null)
        {
            existing = store.GetArea(id.Value);
            if (existing is null)
            {
                return NotFound();
            }
            DisabledSubfolders = existing.DisabledSubfolders;
        }
        var area = ToArea(existing);
        // alle Fehler auf einmal zeigen, nicht erst nach dem nächsten Speichern
        foreach (var (field, list) in validator.ValidateArea(area, store.ListAreas()))
        {
            foreach (var msg in list)
            {
                Errors.Add(field, msg);
            }
        }
        if (Errors.Count > 0)
        {
            return Page();
        }
        if (existing is not null && !Form.ConfirmMove && MovesCollections(existing, area) is { } warning)
        {
            MoveWarning = warning;
            return Page();
        }
        var user = AccessService.UserName(User);
        if (existing is null)
        {
            id = store.CreateArea(area, user);
            TempData["Message"] = $"Bereich „{area.Name}“ angelegt. Er wird ab der nächsten Replikation berücksichtigt.";
        }
        else
        {
            store.UpdateArea(area, user);
            TempData["Message"] = $"Bereich „{area.Name}“ gespeichert.";
        }
        return RedirectToPage("/Areas/Detail", new { id });
    }

    public IActionResult OnPostDelete(long id)
    {
        var a = store.GetArea(id);
        if (a is null)
        {
            return NotFound();
        }
        store.DeleteArea(id, AccessService.UserName(User));
        TempData["Message"] = $"Bereich „{a.Name}“ gelöscht. Seine Wissenssammlungen bleiben in Open WebUI erhalten und werden beim nächsten Lauf als „verwaist“ markiert.";
        return RedirectToPage("/Index");
    }

    public async Task<IActionResult> OnPostCheckAsync(long? id, CancellationToken ct)
    {
        Id = id;
        if (id is not null)
        {
            DisabledSubfolders = store.GetArea(id.Value)?.DisabledSubfolders ?? [];
        }
        var res = await cli.ValidateAsync(ct);
        CheckOutput = res.Output;
        return Page();
    }

    /// <summary>
    /// Ordner oder Modus geändert: Bei neuem Ordner ziehen die Sammlungen mit um, bei neuem
    /// Modus entstehen neue und die bisherigen werden verwaist. Vor dem Speichern darauf hinweisen.
    /// </summary>
    private static string? MovesCollections(Area old, Area changed)
    {
        static string Key(string path) => path.Trim().TrimEnd('\\', '/').ToLowerInvariant();
        var modeChanged = old.Mode != changed.Mode;
        var pathChanged = Key(old.Path) != Key(changed.Path);
        if (!modeChanged && !pathChanged)
        {
            return null;
        }
        if (!modeChanged)
        {
            var nameNote = old.Name.Equals(changed.Name, StringComparison.OrdinalIgnoreCase)
                ? ""
                : " Achtung: Der Name ändert sich gleichzeitig. Dann entstehen neue Sammlungen; besser erst den Ordner speichern und replizieren, danach den Namen ändern.";
            var moved = changed.IsSubfolders
                ? "Die Sammlungen ziehen mit um: Jeder Unterordner behält die Sammlung des gleichnamigen bisherigen Unterordners. Neue Unterordner bekommen eine neue Sammlung, fehlende gelten als verwaist."
                : "Die Sammlung zieht mit um und bleibt erhalten.";
            return $"Der Ordner ändert sich. {moved} Hochgeladen wird nur, was sich unterscheidet; Dateien, die am neuen Ort fehlen, "
                + "werden aus der Sammlung gelöscht (bei vielen greift der Löschschutz). Vorher am besten die Vorschau ansehen." + nameNote;
        }
        var what = pathChanged
            ? "Ordner und Modus ändern sich"
            : old.IsSubfolders
                ? "Der Modus wechselt von „Unterordner“ zu „Einzelordner“"
                : "Der Modus wechselt von „Einzelordner“ zu „Unterordner“";
        var result = changed.IsSubfolders
            ? "Beim nächsten Lauf entsteht je Unterordner eine neue Wissenssammlung"
            : "Beim nächsten Lauf entsteht eine neue Wissenssammlung mit allen Dateien (auch aus den Unterordnern)";
        var dropped = modeChanged
            ? " „Vorhandene Sammlung übernehmen“" + (changed.IsSubfolders ? "" : " und die ausgenommenen Unterordner")
                + " gehören zum bisherigen Modus und werden geleert."
            : "";
        return $"{what}. {result}; alles wird neu hochgeladen und indexiert.{dropped} Die bisherigen Sammlungen "
            + "werden nicht gelöscht, sondern beim nächsten Gesamtlauf „verwaist“ und bleiben in Open WebUI sichtbar, "
            + "bis ein Admin sie unter „Verwaist“ löscht.";
    }

    private Area ToArea(Area? existing)
    {
        var f = Form;
        var a = new Area
        {
            Id = existing?.Id ?? 0,
            Name = (f.Name ?? "").Trim(), // leeres Feld kommt als null an
            Path = (f.Path ?? "").Trim(),
            Mode = f.Mode ?? AreaModes.Folder,
            Description = f.Description,
            ReadGroups = Patterns.ParseList(f.ReadGroups),
            WriteGroups = Patterns.ParseList(f.WriteGroups),
            EditGroups = Patterns.ParseList(f.EditGroups),
            Include = f.UseDefaultInclude ? null : Patterns.ParseList(f.Include),
            Ignore = f.UseDefaultIgnore ? null : Patterns.ParseList(f.Ignore),
            Exclude = Patterns.ParseList(f.Exclude),
            DisabledSubfolders = existing?.DisabledSubfolders ?? [],
            DeleteGuardMinFiles = f.DeleteGuardMinFiles,
            HookBefore = f.HookBefore,
            HookAfter = f.HookAfter,
            HookTimeout = f.HookTimeout,
            ModelTemplate = string.IsNullOrWhiteSpace(f.ModelTemplate) ? null : f.ModelTemplate.Trim(),
            Enabled = f.Enabled,
        };
        if (!string.IsNullOrWhiteSpace(f.MaxFileSize))
        {
            a.MaxFileSize = Patterns.ParseSize(f.MaxFileSize);
            if (a.MaxFileSize is null)
            {
                Errors.Add(nameof(Input.MaxFileSize), "Ungültige Größe, z. B. 200mb, 1gb oder 512kb.");
            }
        }
        if (!string.IsNullOrWhiteSpace(f.MaxDeleteRatio))
        {
            var text = f.MaxDeleteRatio.Trim().TrimEnd('%').Replace(',', '.');
            if (double.TryParse(text, NumberStyles.Float, CultureInfo.InvariantCulture, out var ratio))
            {
                a.MaxDeleteRatio = f.MaxDeleteRatio.Contains('%') || ratio > 1 ? ratio / 100 : ratio;
            }
            else
            {
                Errors.Add(nameof(Input.MaxDeleteRatio), "Zahl zwischen 0 und 1 oder Prozent (z. B. 30 %).");
            }
        }
        if (a.IsSubfolders)
        {
            foreach (var line in Patterns.ParseList(f.Adopt))
            {
                var parts = line.Split('=', 2, StringSplitOptions.TrimEntries);
                if (parts.Length != 2 || parts[0].Length == 0 || parts[1].Length == 0)
                {
                    Errors.Add("Adopt", $"„{line}“: erwartet „Unterordner=ID“.");
                }
                else if (!a.AdoptMap.TryAdd(parts[0], parts[1]))
                {
                    Errors.Add("Adopt", $"Unterordner „{parts[0]}“ ist doppelt.");
                }
            }
        }
        else
        {
            a.AdoptId = string.IsNullOrWhiteSpace(f.Adopt) ? null : f.Adopt.Trim();
        }
        if (existing is not null && existing.Mode != a.Mode)
        {
            // Übernahme und ausgenommene Unterordner gehören zum bisherigen Modus; beim
            // Wechsel entstehen ohnehin neue Sammlungen. Sonst ließe sich nicht umschalten.
            Errors.Remove("Adopt");
            a.AdoptId = null;
            a.AdoptMap.Clear();
            f.Adopt = null;
            if (!a.IsSubfolders)
            {
                a.Exclude = [];
                f.Exclude = null;
            }
        }
        return a;
    }

    public IEnumerable<string> ErrorsFor(string field) => Errors.GetValueOrDefault(field) ?? [];
}
