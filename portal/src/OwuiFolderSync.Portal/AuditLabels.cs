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
        _ => action,
    };
}
