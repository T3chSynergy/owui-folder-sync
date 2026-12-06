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

    /// <summary>Geplante Aufgabe für Sofort-Replikationen (Pfad und Name in der Aufgabenplanung).</summary>
    public string ImmediateTask { get; set; } = @"\owui-folder-sync\Sofort";

    /// <summary>Mindestabstand zwischen zwei Sofort-Replikationen eines Bereichs.</summary>
    public int MinMinutesBetweenRuns { get; set; } = 10;

    /// <summary>Erlaubte Dateimuster für Bearbeiter (leer = frei wählbar).</summary>
    public List<string> AllowedFileTypes { get; set; } = [];

    /// <summary>owui-folder-sync.exe für Vorschau und Prüfung (leer = ausgeschaltet).</summary>
    public string? SyncExecutable { get; set; }

    /// <summary>config.yaml für SyncExecutable (leer = Standardort).</summary>
    public string? SyncConfig { get; set; }

    public int PreviewTimeoutSeconds { get; set; } = 300;
}
