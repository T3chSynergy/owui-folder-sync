using System.Diagnostics;
using System.Management;
using System.Runtime.Versioning;
using Microsoft.Extensions.Options;

namespace OwuiFolderSync.Portal.Services;

/// <summary>Startet, prüft und beendet den Sync-Prozess ("owui-folder-sync run --queued").</summary>
public interface ISyncLauncher
{
    /// <summary>Startet einen Prozess, der alle offenen Aufträge abarbeitet.</summary>
    LaunchResult Start();

    /// <summary>Läuft der Sync-Prozess (oder die Shell, die ihn gestartet hat) mit dieser Prozess-ID noch?</summary>
    bool IsAlive(int pid);

    /// <summary>Beendet den Prozess samt Kindprozessen (harter Abbruch).</summary>
    bool Kill(int pid);

    /// <summary>Letzte Zeilen der Ausgabe des zuletzt gestarteten Syncs, oder null.</summary>
    string? LastOutput();
}

/// <summary>Ergebnis eines Starts; Pid ist der gestartete Prozess (unter Windows cmd.exe).</summary>
public sealed record LaunchResult(bool Ok, int Pid, string Message);

/// <summary>
/// Startet den Sync als eigenständigen Prozess unter dem Konto des App-Pools.
/// Unter Windows über WMI (Win32_Process.Create): Der Prozess hängt dann nicht am
/// Job-Objekt des IIS-Arbeitsprozesses und läuft weiter, wenn der App-Pool recycelt
/// oder beendet wird. Die Ausgabe landet in logs\letzter-queued.txt.
/// </summary>
public sealed class ProcessLauncher(IOptions<PortalOptions> options, ILogger<ProcessLauncher> log) : ISyncLauncher
{
    public const string OutputFile = "letzter-queued.txt";
    private const int TailLines = 8;
    private const int TailChars = 1200;

    // Schutz gegen wiederverwendete Prozess-IDs: nur Sync (Python) und die startende Shell zählen.
    private static readonly string[] SyncProcessNames = ["python", "owui-folder-sync", "cmd", "sh"];

    public LaunchResult Start()
    {
        var o = options.Value;
        if (string.IsNullOrWhiteSpace(o.SyncExecutable))
        {
            return new LaunchResult(false, 0, "Portal:SyncExecutable ist nicht eingerichtet.");
        }
        var logDir = LogDirectory(o);
        Directory.CreateDirectory(logDir);
        var output = Path.Combine(logDir, OutputFile);
        var config = string.IsNullOrWhiteSpace(o.SyncConfig) ? "" : $" --config \"{o.SyncConfig}\"";
        var wait = Math.Max(1, o.WaitForLockMinutes);
        if (!OperatingSystem.IsWindows())
        {
            return StartPlain(o.SyncExecutable!, output, o.SyncConfig, wait);
        }
        // cmd.exe leitet die Ausgabe in die Datei um und setzt Python auf UTF-8.
        var command = $"cmd.exe /d /c \"set PYTHONUTF8=1&& \"{o.SyncExecutable}\"{config} run --queued --wait {wait} " +
                      $"> \"{output}\" 2>&1\"";
        return StartViaWmi(command, logDir);
    }

    [SupportedOSPlatform("windows")]
    private LaunchResult StartViaWmi(string command, string workDir)
    {
        try
        {
            using var cls = new ManagementClass(@"root\cimv2", "Win32_Process", null);
            using var startup = new ManagementClass(@"root\cimv2", "Win32_ProcessStartup", null).CreateInstance();
            startup["ShowWindow"] = 0;
            using var inParams = cls.GetMethodParameters("Create");
            inParams["CommandLine"] = command;
            inParams["CurrentDirectory"] = workDir;
            inParams["ProcessStartupInformation"] = startup;
            using var result = cls.InvokeMethod("Create", inParams, null);
            var code = Convert.ToInt32(result["ReturnValue"], System.Globalization.CultureInfo.InvariantCulture);
            if (code != 0)
            {
                return new LaunchResult(false, 0, $"Win32_Process.Create meldet {code}.");
            }
            var pid = Convert.ToInt32(result["ProcessId"], System.Globalization.CultureInfo.InvariantCulture);
            log.LogInformation("Sync gestartet (Prozess {Pid})", pid);
            return new LaunchResult(true, pid, $"Prozess {pid}");
        }
        catch (Exception ex) when (ex is ManagementException or UnauthorizedAccessException or System.Runtime.InteropServices.COMException)
        {
            log.LogWarning(ex, "Start über WMI fehlgeschlagen");
            return new LaunchResult(false, 0, ex.Message);
        }
    }

    private LaunchResult StartPlain(string exe, string output, string? config, int wait)
    {
        var args = string.IsNullOrWhiteSpace(config) ? "" : $"--config '{config}' ";
        var psi = new ProcessStartInfo("/bin/sh", ["-c", $"PYTHONUTF8=1 '{exe}' {args}run --queued --wait {wait} > '{output}' 2>&1"])
        {
            UseShellExecute = false,
        };
        using var p = Process.Start(psi);
        log.LogInformation("Sync gestartet (Prozess {Pid})", p?.Id);
        return new LaunchResult(p is not null, p?.Id ?? 0, $"Prozess {p?.Id}");
    }

    private static string LogDirectory(PortalOptions o) =>
        o.LogDirectory ?? Path.Combine(Path.GetDirectoryName(o.SyncConfig ?? o.Database) ?? ".", "logs");

    public string? LastOutput()
    {
        var file = Path.Combine(LogDirectory(options.Value), OutputFile);
        try
        {
            return Tail(File.ReadAllLines(file));
        }
        catch (Exception ex) when (ex is IOException or UnauthorizedAccessException)
        {
            return null;
        }
    }

    /// <summary>Die letzten Zeilen mit Inhalt, zu einer Zeile zusammengefasst und gekürzt.</summary>
    public static string? Tail(IEnumerable<string> lines)
    {
        var last = lines.Select(l => l.Trim()).Where(l => l.Length > 0).TakeLast(TailLines).ToList();
        if (last.Count == 0)
        {
            return null;
        }
        var text = string.Join(" | ", last);
        return text.Length <= TailChars ? text : "…" + text[^TailChars..];
    }

    public bool IsAlive(int pid)
    {
        try
        {
            using var p = Process.GetProcessById(pid);
            return !p.HasExited && SyncProcessNames.Any(n => p.ProcessName.StartsWith(n, StringComparison.OrdinalIgnoreCase));
        }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException)
        {
            return false;
        }
    }

    public bool Kill(int pid)
    {
        if (!IsAlive(pid))
        {
            return false;
        }
        try
        {
            using var p = Process.GetProcessById(pid);
            p.Kill(entireProcessTree: true);
            log.LogWarning("Sync-Prozess {Pid} hart beendet", pid);
            return true;
        }
        catch (Exception ex) when (ex is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception)
        {
            log.LogWarning(ex, "Sync-Prozess {Pid} ließ sich nicht beenden", pid);
            return false;
        }
    }
}
