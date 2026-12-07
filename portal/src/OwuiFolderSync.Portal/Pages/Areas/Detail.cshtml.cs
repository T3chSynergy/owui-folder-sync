using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages.Areas;

public sealed class DetailModel(
    PortalStore store,
    AccessService access,
    AreaValidator validator,
    ISubfolderScanner scanner,
    Scheduler scheduler,
    ISyncCli cli,
    IOptions<PortalOptions> options,
    ILogger<DetailModel> log) : PageModel
{
    public Area Area { get; private set; } = new();
    public SubfolderList Subfolders { get; private set; } = new([], null);
    public List<CollectionInfo> Collections { get; private set; } = [];
    public List<AreaRun> History { get; private set; } = [];
    public List<Job> Jobs { get; private set; } = [];
    public List<Schedule> Schedules { get; private set; } = [];
    public List<AuditEntry> Audit { get; private set; } = [];
    public bool IsAdmin { get; private set; }
    public bool PreviewAvailable => cli.Available;
    public string? OpenWebUiUrl => options.Value.OpenWebUiUrl?.TrimEnd('/');
    public List<string> AllowedFileTypes => options.Value.AllowedFileTypes;
    public AreaValidator.Errors Errors { get; private set; } = new();
    public string? PreviewOutput { get; private set; }

    /// <summary>Eingeschaltete Unterordner (Checkboxen).</summary>
    [BindProperty]
    public List<string> Enabled { get; set; } = [];

    /// <summary>Alle angezeigten Unterordner (damit nur diese umgeschaltet werden).</summary>
    [BindProperty]
    public List<string> Shown { get; set; } = [];

    [BindProperty]
    public string? IncludeText { get; set; }

    [BindProperty]
    public string? IgnoreText { get; set; }

    [BindProperty]
    public bool UseDefaultInclude { get; set; }

    [BindProperty]
    public bool UseDefaultIgnore { get; set; }

    private string UserName => AccessService.UserName(User);

    private IActionResult? Load(long id)
    {
        var area = store.GetArea(id);
        if (area is null)
        {
            return NotFound();
        }
        if (!access.CanEdit(User, area))
        {
            return Forbid();
        }
        Area = area;
        IsAdmin = access.IsAdmin(User);
        Subfolders = scanner.List(area);
        Collections = store.Collections(id);
        History = store.AreaHistory(id, 20);
        Jobs = store.Jobs(id, 10);
        Schedules = store.SchedulesFor(id);
        Audit = store.AuditLog(id, 20);
        return null;
    }

    public IActionResult OnGet(long id)
    {
        if (Load(id) is { } result)
        {
            return result;
        }
        IncludeText = Patterns.FormatList(Area.Include);
        IgnoreText = Patterns.FormatList(Area.Ignore);
        UseDefaultInclude = Area.Include is null;
        UseDefaultIgnore = Area.Ignore is null;
        return Page();
    }

    public IActionResult OnPostSettings(long id)
    {
        if (Load(id) is { } result)
        {
            return result;
        }
        // Nur die angezeigten, umschaltbaren Ordner ändern; andere Einträge bleiben stehen.
        var disabled = Area.DisabledSubfolders
            .Where(d => !Shown.Contains(d, StringComparer.OrdinalIgnoreCase))
            .ToList();
        foreach (var name in Shown)
        {
            if (SubfolderScanner.StateOf(Area, name) is SubfolderState.Excluded or SubfolderState.Ignored)
            {
                continue;
            }
            if (!Enabled.Contains(name, StringComparer.OrdinalIgnoreCase) &&
                !disabled.Contains(name, StringComparer.OrdinalIgnoreCase))
            {
                disabled.Add(name);
            }
        }
        var candidate = new Area
        {
            Mode = Area.Mode,
            Include = UseDefaultInclude ? null : Patterns.ParseList(IncludeText),
            Ignore = UseDefaultIgnore ? null : Patterns.ParseList(IgnoreText),
            DisabledSubfolders = disabled,
        };
        Errors = validator.ValidateEditorSettings(candidate, admin: IsAdmin);
        if (Errors.Count > 0)
        {
            return Page();
        }
        store.UpdateEditorSettings(id, disabled, candidate.Include, candidate.Ignore, UserName);
        TempData["Message"] = "Gespeichert. Die Änderungen gelten ab der nächsten Replikation.";
        return RedirectToPage(new { id });
    }

    public IActionResult OnPostRun(long id)
    {
        if (Load(id) is { } result)
        {
            return result;
        }
        if (!Area.Enabled)
        {
            TempData["Error"] = "Der Bereich ist ausgeschaltet.";
            return RedirectToPage(new { id });
        }
        // Der Mindestabstand bremst Bearbeiter, Admins dürfen jederzeit neu starten.
        var minInterval = IsAdmin ? TimeSpan.Zero : TimeSpan.FromMinutes(options.Value.MinMinutesBetweenRuns);
        var refused = store.QueueJob(id, UserName, minInterval);
        if (refused is not null)
        {
            TempData["Error"] = refused;
            return RedirectToPage(new { id });
        }
        scheduler.Wake();
        TempData["Message"] = "Replikation angestoßen. Der Status aktualisiert sich beim Neuladen der Seite.";
        return RedirectToPage(new { id });
    }

    /// <summary>Laufenden oder wartenden Auftrag dieses Bereichs abbrechen.</summary>
    public IActionResult OnPostCancel(long id, long jobId)
    {
        if (Load(id) is { } result)
        {
            return result;
        }
        var job = store.GetJob(jobId);
        if (job is null || job.AreaId != id)
        {
            return NotFound();
        }
        var refused = store.RequestCancel(jobId, UserName);
        if (refused is null)
        {
            log.LogInformation("Abbruch von Auftrag {Job} angefordert von {User}", jobId, UserName);
            scheduler.Wake();
            TempData["Message"] = job.Status == JobStatuses.Queued
                ? "Der wartende Auftrag wurde abgebrochen."
                : "Abbruch angefordert. Der Lauf endet nach der Datei, die gerade hochgeladen wird.";
        }
        else
        {
            TempData["Error"] = refused;
        }
        return RedirectToPage(new { id });
    }

    public async Task<IActionResult> OnPostPreviewAsync(long id, CancellationToken ct)
    {
        if (Load(id) is { } result)
        {
            return result;
        }
        IncludeText = Patterns.FormatList(Area.Include);
        IgnoreText = Patterns.FormatList(Area.Ignore);
        UseDefaultInclude = Area.Include is null;
        UseDefaultIgnore = Area.Ignore is null;
        var res = await cli.PlanAsync(Area.Name, ct);
        PreviewOutput = res.Output;
        return Page();
    }

    public string? CollectionLink(CollectionInfo c) =>
        OpenWebUiUrl is null || c.KbId is null ? null : $"{OpenWebUiUrl}/workspace/knowledge/{c.KbId}";

    /// <summary>Chat mit dem Modell der Sammlung (aus der Modellvorlage).</summary>
    public string? ModelLink(CollectionInfo c) =>
        OpenWebUiUrl is null || c.ModelId is null ? null : $"{OpenWebUiUrl}/?models={Uri.EscapeDataString(c.ModelId)}";

    public CollectionInfo? CollectionFor(string subfolder) =>
        Collections.FirstOrDefault(c => string.Equals(c.Subfolder, subfolder, StringComparison.OrdinalIgnoreCase));
}
