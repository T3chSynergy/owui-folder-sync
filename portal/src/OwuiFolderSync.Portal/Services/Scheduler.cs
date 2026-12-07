using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Services;

/// <summary>
/// Zeitsteuerung und Ausführung im App-Pool. Prüft alle paar Sekunden:
/// <list type="number">
/// <item>Lebenszeichen in portal.db schreiben (für "portal check-scheduler").</item>
/// <item>Fällige Termine der Zeitpläne als Aufträge anlegen (genau einmal, auch wenn beim
/// Recycling kurz zwei Arbeitsprozesse laufen).</item>
/// <item>Laufende Aufträge überwachen: verschwundener Prozess → "abgebrochen"; Abbruch
/// angefordert und nach HardCancelMinutes noch aktiv → Prozess hart beenden.</item>
/// <item>Warten Aufträge und läuft kein Sync, den Sync als eigenen Prozess starten.</item>
/// </list>
/// Der Sync-Prozess hängt nicht am App-Pool; ein Recycling beendet ihn nicht.
/// </summary>
public sealed class Scheduler(
    PortalStore store,
    ISyncLauncher launcher,
    IOptions<PortalOptions> options,
    TimeProvider time,
    ILogger<Scheduler> log) : BackgroundService
{
    /// <summary>Wartezeit nach einem Start ohne Prozess-ID (fehlgeschlagen oder abgestürzter Arbeitsprozess).</summary>
    public static readonly TimeSpan LaunchGap = TimeSpan.FromMinutes(2);

    private readonly SemaphoreSlim wake = new(0, 1);
    private readonly SemaphoreSlim tickLock = new(1, 1);

    /// <summary>Sofort prüfen (nach "Jetzt replizieren" oder "Abbrechen"), statt auf das Intervall zu warten.</summary>
    public void Wake()
    {
        if (wake.CurrentCount == 0)
        {
            try
            {
                wake.Release();
            }
            catch (SemaphoreFullException)
            {
                // schon geweckt
            }
        }
    }

    protected override async Task ExecuteAsync(CancellationToken stoppingToken)
    {
        if (!options.Value.SchedulerEnabled)
        {
            log.LogInformation("Zeitsteuerung ist ausgeschaltet (Portal:SchedulerEnabled)");
            return;
        }
        log.LogInformation("Zeitsteuerung gestartet");
        var interval = TimeSpan.FromSeconds(Math.Max(5, options.Value.SchedulerIntervalSeconds));
        while (!stoppingToken.IsCancellationRequested)
        {
            try
            {
                await TickAsync(stoppingToken);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                log.LogError(ex, "Zeitsteuerung: Fehler bei der Prüfung");
            }
            try
            {
                await wake.WaitAsync(interval, stoppingToken);
            }
            catch (OperationCanceledException)
            {
                break;
            }
        }
    }

    /// <summary>Ein Durchgang (öffentlich für die Tests).</summary>
    public async Task TickAsync(CancellationToken ct = default)
    {
        await tickLock.WaitAsync(ct);
        try
        {
            store.Heartbeat();
            FireDueSchedules();
            var active = store.ActiveJobs();
            var busy = SuperviseRunning(active);
            if (!busy && active.Any(j => j.Status == JobStatuses.Queued))
            {
                NoteUnclaimed();
                Launch();
            }
        }
        finally
        {
            tickLock.Release();
        }
    }

    private DateTime LocalNow() => TimeZoneInfo.ConvertTime(time.GetUtcNow(), time.LocalTimeZone).DateTime;

    private DateTime ToLocal(string iso) =>
        DateTimeOffset.TryParse(iso, System.Globalization.CultureInfo.InvariantCulture,
            System.Globalization.DateTimeStyles.AssumeUniversal, out var t)
            ? TimeZoneInfo.ConvertTime(t, time.LocalTimeZone).DateTime
            : DateTime.MinValue;

    private void FireDueSchedules()
    {
        var now = LocalNow();
        var catchUp = TimeSpan.FromHours(Math.Max(0, options.Value.CatchUpHours));
        foreach (var s in store.ActiveSchedules())
        {
            if (Schedules.DueSlot(s, now, ToLocal(s.UpdatedAt), catchUp) is not { } slot)
            {
                continue;
            }
            var result = store.TryFireSlot(s, Schedules.FormatSlot(slot));
            switch (result)
            {
                case FireResult.Queued:
                    log.LogInformation("Zeitplan {Id} ({Target}, {Slot}): Auftrag angelegt", s.Id, s.Target, slot);
                    break;
                case FireResult.SkippedBusy:
                    log.LogInformation("Zeitplan {Id} ({Target}, {Slot}): übersprungen, es wartet oder läuft schon ein Auftrag",
                        s.Id, s.Target, slot);
                    break;
            }
        }
    }

    /// <summary>Gibt true zurück, solange noch ein Sync-Prozess einen Auftrag bearbeitet.</summary>
    private bool SuperviseRunning(List<Job> active)
    {
        var busy = false;
        var hardAfter = TimeSpan.FromMinutes(Math.Max(1, options.Value.HardCancelMinutes));
        foreach (var job in active.Where(j => j.Status is JobStatuses.Running or JobStatuses.Cancelling))
        {
            if (job.Pid is not { } pid)
            {
                // Von einer älteren Version übernommen: nicht prüfbar, gilt als beschäftigt.
                busy = true;
                continue;
            }
            if (!launcher.IsAlive(pid))
            {
                if (store.EndJob(job.Id, JobStatuses.Aborted,
                        WithOutput("Der Sync-Prozess wurde ohne Rückmeldung beendet.")))
                {
                    log.LogWarning("Auftrag {Id}: Prozess {Pid} läuft nicht mehr, als abgebrochen markiert", job.Id, pid);
                }
                continue;
            }
            if (job.Status == JobStatuses.Cancelling && job.CancelRequestedAt is { } requested &&
                time.GetUtcNow() - DateTimeOffset.Parse(requested, System.Globalization.CultureInfo.InvariantCulture) >= hardAfter)
            {
                log.LogWarning("Auftrag {Id}: Abbruch greift nicht, beende Prozess {Pid}", job.Id, pid);
                if (launcher.Kill(pid))
                {
                    store.EndJob(job.Id, JobStatuses.Cancelled,
                        $"Abgebrochen von {job.CancelRequestedBy}; Prozess nach {hardAfter.TotalMinutes:0} Minuten hart beendet.");
                    continue;
                }
            }
            busy = true;
        }
        return busy;
    }

    private string WithOutput(string message) =>
        launcher.LastOutput() is { } tail ? $"{message} Letzte Ausgabe ({ProcessLauncher.OutputFile}): {tail}" : message;

    /// <summary>
    /// Der zuletzt gestartete Sync ist beendet, hat aber Aufträge, die schon vor seinem Start
    /// warteten, nicht übernommen (z. B. config.yaml fehlerhaft, Sperre nicht frei). Die Ursache
    /// steht dann nur in seiner Ausgabe; sie kommt an die Aufträge, damit das Portal sie zeigt.
    /// Die Aufträge bleiben in der Warteschlange und werden erneut versucht.
    /// </summary>
    private void NoteUnclaimed()
    {
        if (PortalStore.ParseLaunch(store.GetMeta(PortalStore.LaunchKey)) is not { Pid: > 0 } last || launcher.IsAlive(last.Pid))
        {
            return;
        }
        var message = WithOutput("Der Sync hat den Auftrag beim letzten Start nicht übernommen; neuer Versuch.");
        if (store.NoteQueuedBefore(last.At, message) > 0)
        {
            log.LogWarning("Sync-Prozess {Pid} hat wartende Aufträge nicht übernommen", last.Pid);
        }
    }

    private void Launch()
    {
        if (!store.TryAcquireLaunch(LaunchGap, launcher.IsAlive))
        {
            return;
        }
        var result = launcher.Start();
        if (result.Ok)
        {
            store.SetLaunchedPid(result.Pid);
            log.LogInformation("Sync gestartet: {Message}", result.Message);
        }
        else
        {
            log.LogError("Sync ließ sich nicht starten: {Message}", result.Message);
        }
    }

    public override void Dispose()
    {
        wake.Dispose();
        tickLock.Dispose();
        base.Dispose();
    }
}
