namespace OwuiFolderSync.Portal;

/// <summary>Einstellungen aus appsettings.json, Abschnitt "Portal".</summary>
public sealed class PortalOptions
{
    public const string Section = "Portal";

    /// <summary>SQLite-Datei, die owui-folder-sync mit "portal init-db" anlegt.</summary>
    public string Database { get; set; } = @"C:\ProgramData\owui-folder-sync\portal.db";

    /// <summary>Windows-Gruppen der Admins, z. B. "FIRMA\OWUI-Sync-Admins".</summary>
    public List<string> AdminGroups { get; set; } = [];

    /// <summary>Domäne für Gruppen ohne Präfix ("OWUI-KB-Vertrieb" → "FIRMA\OWUI-KB-Vertrieb").</summary>
    public string? DefaultDomain { get; set; }

    /// <summary>Adresse von Open WebUI, für Links auf die Wissenssammlungen.</summary>
    public string? OpenWebUiUrl { get; set; }

    /// <summary>Mindestabstand zwischen zwei Sofort-Replikationen eines Bereichs.</summary>
    public int MinMinutesBetweenRuns { get; set; } = 10;

    /// <summary>Erlaubte Dateimuster für Bearbeiter (leer = frei wählbar).</summary>
    public List<string> AllowedFileTypes { get; set; } = [];

    /// <summary>owui-folder-sync.exe für Vorschau und Prüfung (leer = ausgeschaltet).</summary>
    public string? SyncExecutable { get; set; }

    /// <summary>config.yaml für SyncExecutable (leer = Standardort).</summary>
    public string? SyncConfig { get; set; }

    public int PreviewTimeoutSeconds { get; set; } = 300;

    /// <summary>Ordner für letzter-queued.txt (leer = "logs" neben config.yaml).</summary>
    public string? LogDirectory { get; set; }

    /// <summary>Zeitsteuerung und Ausführung im Hintergrund (in den Tests aus).</summary>
    public bool SchedulerEnabled { get; set; } = true;

    /// <summary>So oft prüft die Zeitsteuerung Zeitpläne und Warteschlange.</summary>
    public int SchedulerIntervalSeconds { get; set; } = 20;

    /// <summary>Verpasste Termine (Portal war aus) werden nachgeholt, wenn sie höchstens so alt sind.</summary>
    public int CatchUpHours { get; set; } = 12;

    /// <summary>Greift ein Abbruch nicht so lange (laufende Sammlung), wird der Prozess hart beendet.</summary>
    public int HardCancelMinutes { get; set; } = 10;

    /// <summary>So lange wartet ein gestarteter Sync auf einen anderen, noch laufenden Lauf.</summary>
    public int WaitForLockMinutes { get; set; } = 60;
}
