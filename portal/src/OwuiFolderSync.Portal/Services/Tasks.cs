using System.Diagnostics;
using Microsoft.Extensions.Options;

namespace OwuiFolderSync.Portal.Services;

public sealed record CommandResult(bool Ok, int ExitCode, string Output);

/// <summary>Ruft owui-folder-sync für Vorschau ("plan") und Prüfung ("validate") auf.</summary>
public interface ISyncCli
{
    bool Available { get; }
    Task<CommandResult> PlanAsync(string entry, CancellationToken ct);
    Task<CommandResult> ValidateAsync(CancellationToken ct);
    Task<CommandResult> OrphansAsync(CancellationToken ct);
    Task<CommandResult> DeleteOrphanAsync(string kbId, CancellationToken ct);
}

public sealed class SyncCli(IOptions<PortalOptions> options) : ISyncCli
{
    public bool Available => !string.IsNullOrWhiteSpace(options.Value.SyncExecutable);

    public Task<CommandResult> PlanAsync(string entry, CancellationToken ct) => RunAsync(["plan", "--entry", entry], ct);

    public Task<CommandResult> ValidateAsync(CancellationToken ct) => RunAsync(["validate"], ct);

    public Task<CommandResult> OrphansAsync(CancellationToken ct) => RunAsync(["orphans", "--json"], ct);

    public Task<CommandResult> DeleteOrphanAsync(string kbId, CancellationToken ct) =>
        RunAsync(["orphans", "--delete", kbId], ct);

    private Task<CommandResult> RunAsync(List<string> args, CancellationToken ct)
    {
        var o = options.Value;
        if (!Available)
        {
            return Task.FromResult(new CommandResult(false, -1, "Portal:SyncExecutable ist nicht eingerichtet."));
        }
        var all = new List<string>();
        if (!string.IsNullOrWhiteSpace(o.SyncConfig))
        {
            all.AddRange(["--config", o.SyncConfig]);
        }
        all.AddRange(args);
        return Processes.RunAsync(o.SyncExecutable!, all, TimeSpan.FromSeconds(o.PreviewTimeoutSeconds), ct);
    }
}

public static class Processes
{
    public static async Task<CommandResult> RunAsync(string file, IEnumerable<string> args, TimeSpan timeout, CancellationToken ct)
    {
        var psi = new ProcessStartInfo(file)
        {
            RedirectStandardOutput = true,
            RedirectStandardError = true,
            UseShellExecute = false,
            CreateNoWindow = true,
            StandardOutputEncoding = System.Text.Encoding.UTF8,
            StandardErrorEncoding = System.Text.Encoding.UTF8,
        };
        foreach (var a in args)
        {
            psi.ArgumentList.Add(a);
        }
        psi.Environment["PYTHONIOENCODING"] = "utf-8";
        try
        {
            using var proc = Process.Start(psi) ?? throw new InvalidOperationException($"{file} startet nicht");
            using var cts = CancellationTokenSource.CreateLinkedTokenSource(ct);
            cts.CancelAfter(timeout);
            var stdout = proc.StandardOutput.ReadToEndAsync(cts.Token);
            var stderr = proc.StandardError.ReadToEndAsync(cts.Token);
            try
            {
                await proc.WaitForExitAsync(cts.Token);
            }
            catch (OperationCanceledException)
            {
                proc.Kill(entireProcessTree: true);
                return new CommandResult(false, -1, $"Abgebrochen nach {timeout.TotalSeconds:0} Sekunden.");
            }
            var output = (await stdout) + (await stderr);
            return new CommandResult(proc.ExitCode is 0 or 1, proc.ExitCode, output.Trim());
        }
        catch (Exception ex) when (ex is System.ComponentModel.Win32Exception or InvalidOperationException)
        {
            return new CommandResult(false, -1, $"{file} nicht ausführbar: {ex.Message}");
        }
    }
}
