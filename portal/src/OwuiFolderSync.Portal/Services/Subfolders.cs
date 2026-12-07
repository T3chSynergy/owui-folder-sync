using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Services;

public enum SubfolderState
{
    /// <summary>Wird repliziert.</summary>
    On,
    /// <summary>Vom Bearbeiter ausgeschaltet.</summary>
    Off,
    /// <summary>Vom Admin ausgenommen (exclude), nicht umschaltbar.</summary>
    Excluded,
    /// <summary>Steht auf der Ausschlussliste des Bereichs, nicht umschaltbar.</summary>
    Ignored,
}

public sealed record Subfolder(string Name, SubfolderState State, bool Exists);

public sealed record SubfolderList(IReadOnlyList<Subfolder> Items, string? Error);

/// <summary>Liest die Unterordner der 1. Ebene eines Bereichs (unter dem Konto des App-Pools).</summary>
public interface ISubfolderScanner
{
    SubfolderList List(Area area);
}

public sealed class SubfolderScanner : ISubfolderScanner
{
    public SubfolderList List(Area area)
    {
        string? error = null;
        var names = new List<string>();
        try
        {
            if (!Directory.Exists(area.Path))
            {
                error = $"Ordner nicht gefunden oder nicht erreichbar: {area.Path}";
            }
            else
            {
                names = Directory.EnumerateDirectories(area.Path)
                    .Select(System.IO.Path.GetFileName)
                    .OfType<string>()
                    .Where(n => !n.StartsWith('.') && !n.StartsWith("~$", StringComparison.Ordinal))
                    .Order(StringComparer.OrdinalIgnoreCase)
                    .ToList();
            }
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            error = $"Ordner nicht lesbar: {area.Path}: {ex.Message}";
        }

        var items = names.Select(n => new Subfolder(n, StateOf(area, n), true)).ToList();
        // Ausgeschaltete Ordner, die es nicht mehr gibt, trotzdem zeigen (zum Wiedereinschalten).
        foreach (var d in area.DisabledSubfolders)
        {
            if (error is null && !names.Contains(d, StringComparer.OrdinalIgnoreCase))
            {
                items.Add(new Subfolder(d, SubfolderState.Off, false));
            }
        }
        return new SubfolderList(items, error);
    }

    public static SubfolderState StateOf(Area area, string name)
    {
        if (area.IsSubfolders && area.Exclude.Any(p => Patterns.Matches(name, p)))
        {
            return SubfolderState.Excluded;
        }
        if (Patterns.IsTopFolderIgnored(name, area.Ignore))
        {
            return SubfolderState.Ignored;
        }
        return area.DisabledSubfolders.Contains(name, StringComparer.OrdinalIgnoreCase)
            ? SubfolderState.Off
            : SubfolderState.On;
    }
}
