namespace OwuiFolderSync.Portal.Data;

public static class AreaModes
{
    public const string Folder = "folder";
    public const string Subfolders = "subfolders";
}

/// <summary>Ein Bereich: entspricht einem Eintrag unter "sources" in config.yaml.</summary>
public sealed class Area
{
    public long Id { get; set; }
    public string Name { get; set; } = "";
    public string Path { get; set; } = "";
    public string Mode { get; set; } = AreaModes.Folder;
    public string? Description { get; set; }

    /// <summary>Lesegruppen in Open WebUI (Namen wie im ADFS-Gruppen-Claim).</summary>
    public List<string> ReadGroups { get; set; } = [];

    /// <summary>Windows-Gruppen, die den Bereich im Portal bearbeiten dürfen.</summary>
    public List<string> EditGroups { get; set; } = [];

    /// <summary>Positivliste der Dateitypen; null = alle bzw. Vorgabe aus config.yaml.</summary>
    public List<string>? Include { get; set; }

    /// <summary>Ausschlussliste für Ordner- und Dateinamen; null = Vorgabe aus config.yaml.</summary>
    public List<string>? Ignore { get; set; }

    /// <summary>Vom Admin ausgenommene Unterordner (Modus subfolders, Platzhalter erlaubt).</summary>
    public List<string> Exclude { get; set; } = [];

    /// <summary>Von Bearbeitern ausgeschaltete Unterordner der 1. Ebene.</summary>
    public List<string> DisabledSubfolders { get; set; } = [];

    /// <summary>Modus folder: ID einer vorhandenen Sammlung, die übernommen wird.</summary>
    public string? AdoptId { get; set; }

    /// <summary>Modus subfolders: Unterordner → ID einer vorhandenen Sammlung.</summary>
    public Dictionary<string, string> AdoptMap { get; set; } = new(StringComparer.OrdinalIgnoreCase);

    public long? MaxFileSize { get; set; }
    public double? MaxDeleteRatio { get; set; }
    public int? DeleteGuardMinFiles { get; set; }
    public string? HookBefore { get; set; }
    public string? HookAfter { get; set; }
    public int? HookTimeout { get; set; }
    public bool Enabled { get; set; } = true;
    public string CreatedAt { get; set; } = "";
    public string UpdatedAt { get; set; } = "";
    public string? UpdatedBy { get; set; }

    public bool IsSubfolders => Mode == AreaModes.Subfolders;
}

public static class JobStatuses
{
    public const string Queued = "queued";
    public const string Running = "running";

    public static bool IsActive(string status) => status is Queued or Running;

    public static string Label(string status) => status switch
    {
        "queued" => "wartet",
        "running" => "läuft",
        "done" => "fertig",
        "warnings" => "fertig mit Warnungen",
        "failed" => "fehlgeschlagen",
        "blocked" => "gesperrt (Löschschutz)",
        "aborted" => "abgebrochen",
        _ => status,
    };
}

public static class RunStatuses
{
    public static string Label(string? status) => status switch
    {
        "ok" => "ok",
        "warnings" => "Warnungen",
        "failed" => "fehlgeschlagen",
        "blocked" => "gesperrt (Löschschutz)",
        "orphaned" => "verwaist",
        null => "noch nicht gelaufen",
        _ => status,
    };

    public static string Trigger(string trigger) => trigger switch
    {
        "scheduled" => "nächtlich",
        "manual" => "Sofort-Replikation",
        "cli" => "von Hand (Server)",
        _ => trigger,
    };
}

public sealed record Job(
    long Id,
    long AreaId,
    string RequestedBy,
    string RequestedAt,
    string Status,
    string? StartedAt,
    string? FinishedAt,
    long? RunId,
    string? Message);

public sealed record Run(
    long Id,
    string StartedAt,
    string? FinishedAt,
    string Trigger,
    string? Selection,
    int? ExitCode,
    string? Aborted,
    string? Summary);

public sealed record AreaRun(
    long RunId,
    string StartedAt,
    string? FinishedAt,
    string Trigger,
    string Status,
    string? Message,
    int Added,
    int Modified,
    int Deleted);

public sealed record CollectionInfo(
    string PathKey,
    string? Subfolder,
    string Name,
    string? KbId,
    string? Status,
    string? Message,
    int Added,
    int Modified,
    int Deleted,
    int Unchanged,
    string UpdatedAt);

public sealed record AuditEntry(
    long Id,
    string At,
    string User,
    long? AreaId,
    string? AreaName,
    string Action,
    string? Details);
