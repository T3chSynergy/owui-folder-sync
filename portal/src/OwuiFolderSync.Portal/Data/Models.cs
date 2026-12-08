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
    public List<string> WriteGroups { get; set; } = [];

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

    /// <summary>ID eines Modells in Open WebUI: Vorlage für ein eigenes Modell je Sammlung.</summary>
    public string? ModelTemplate { get; set; }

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
    public const string Cancelling = "cancelling";
    public const string Cancelled = "cancelled";
    public const string Aborted = "aborted";

    public static bool IsActive(string status) => status is Queued or Running or Cancelling;

    public static string Label(string status) => status switch
    {
        "queued" => "wartet",
        "running" => "läuft",
        "cancelling" => "wird abgebrochen",
        "cancelled" => "abgebrochen (im Portal)",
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
        "cancelled" => "abgebrochen (im Portal)",
        null => "noch nicht gelaufen",
        _ => status,
    };

    public static string Trigger(string trigger) => trigger switch
    {
        "scheduled" => "Zeitplan",
        "manual" => "Sofort-Replikation",
        "cli" => "von Hand (Server)",
        _ => trigger,
    };
}

public static class JobTriggers
{
    public const string Manual = "manual";
    public const string Scheduled = "scheduled";
}

/// <summary>Auftrag; AreaId null = Gesamtlauf.</summary>
public sealed record Job(
    long Id,
    long? AreaId,
    string? AreaName,
    string Trigger,
    long? ScheduleId,
    string RequestedBy,
    string RequestedAt,
    string Status,
    string? StartedAt,
    string? FinishedAt,
    long? RunId,
    string? Message,
    int? Pid,
    string? CancelRequestedAt,
    string? CancelRequestedBy)
{
    public bool IsFullRun => AreaId is null;
    public string Target => AreaId is null ? "Gesamtlauf" : AreaName ?? $"Bereich {AreaId}";
}

/// <summary>Zeitplan; AreaId null = Gesamtlauf.</summary>
public sealed class Schedule
{
    public long Id { get; set; }
    public long? AreaId { get; set; }
    public string? AreaName { get; set; }

    /// <summary>Ortszeit des Servers, "HH:mm".</summary>
    public string Time { get; set; } = "06:00";

    /// <summary>Bitmaske Mo = 1 … So = 64.</summary>
    public int Weekdays { get; set; } = Services.Schedules.AllDays;
    public bool Enabled { get; set; } = true;

    /// <summary>Zuletzt ausgelöster Termin (Ortszeit, "yyyy-MM-ddTHH:mm").</summary>
    public string? LastSlot { get; set; }
    public string CreatedAt { get; set; } = "";
    public string UpdatedAt { get; set; } = "";
    public string? UpdatedBy { get; set; }

    public bool IsFullRun => AreaId is null;
    public string Target => AreaId is null ? "Gesamtlauf" : AreaName ?? $"Bereich {AreaId}";
}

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
    string? ModelId,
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
