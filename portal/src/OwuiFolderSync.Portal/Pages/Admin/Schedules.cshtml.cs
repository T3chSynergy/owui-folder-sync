using System.Globalization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages.Admin;

/// <summary>Zeitpläne, Warteschlange und Zustand der Zeitsteuerung (nur Admins).</summary>
public sealed class SchedulesModel(
    PortalStore store,
    Scheduler scheduler,
    IOptions<PortalOptions> options,
    TimeProvider time,
    ILogger<SchedulesModel> log) : PageModel
{
    public List<Schedule> Items { get; private set; } = [];
    public List<Job> Active { get; private set; } = [];
    public List<Job> Recent { get; private set; } = [];
    public string? Heartbeat { get; private set; }
    public bool HeartbeatStale { get; private set; }
    public bool SchedulerEnabled => options.Value.SchedulerEnabled;
    public int CatchUpHours => options.Value.CatchUpHours;

    private string UserName => AccessService.UserName(User);

    public DateTime LocalNow => TimeZoneInfo.ConvertTime(time.GetUtcNow(), time.LocalTimeZone).DateTime;

    public string NextRun(Schedule s) =>
        Services.Schedules.NextSlot(s, LocalNow) is { } next
            ? next.ToString("ddd dd.MM. HH:mm", CultureInfo.GetCultureInfo("de-DE"))
            : "–";

    public string LastRun(Schedule s) =>
        Services.Schedules.ParseSlot(s.LastSlot) is { } last
            ? last.ToString("ddd dd.MM. HH:mm", CultureInfo.GetCultureInfo("de-DE"))
            : "–";

    public void OnGet()
    {
        Items = store.ListSchedules();
        Active = store.ActiveJobs();
        Recent = store.RecentJobs(30);
        Heartbeat = store.GetMeta(PortalStore.HeartbeatKey);
        HeartbeatStale = !DateTimeOffset.TryParse(Heartbeat, CultureInfo.InvariantCulture, DateTimeStyles.AssumeUniversal, out var beat)
                         || time.GetUtcNow() - beat > TimeSpan.FromSeconds(Math.Max(60, options.Value.SchedulerIntervalSeconds * 3));
    }

    public IActionResult OnPostRunAll()
    {
        var refused = store.QueueFullRun(UserName);
        if (refused is null)
        {
            scheduler.Wake();
            TempData["Message"] = "Gesamtlauf angestoßen.";
        }
        else
        {
            TempData["Error"] = refused;
        }
        return RedirectToPage();
    }

    public IActionResult OnPostCancel(long jobId)
    {
        var refused = store.RequestCancel(jobId, UserName);
        if (refused is null)
        {
            log.LogInformation("Abbruch von Auftrag {Job} angefordert von {User}", jobId, UserName);
            scheduler.Wake();
            TempData["Message"] = "Abbruch angefordert.";
        }
        else
        {
            TempData["Error"] = refused;
        }
        return RedirectToPage();
    }
}
