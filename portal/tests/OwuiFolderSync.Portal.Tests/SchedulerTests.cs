using System.Net;
using Microsoft.Extensions.DependencyInjection;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Tests;

public sealed class ScheduleMathTests
{
    private static Schedule At(string time, int days = Schedules.AllDays, string? last = null) =>
        new() { Time = time, Weekdays = days, LastSlot = last };

    // 2. März 2026 ist ein Montag.
    private static readonly DateTime Monday = new(2026, 3, 2);

    [Fact]
    public void Latest_and_next_slot_respect_weekdays()
    {
        var workdays = At("06:00", Schedules.Workdays);
        Assert.Equal(Monday.AddHours(6), Schedules.LatestSlot(workdays, Monday.AddHours(7)));
        // Montag 05:00 → letzter Termin war Freitag
        Assert.Equal(Monday.AddDays(-3).AddHours(6), Schedules.LatestSlot(workdays, Monday.AddHours(5)));
        // Freitag 07:00 → nächster Termin Montag
        Assert.Equal(Monday.AddDays(7).AddHours(6), Schedules.NextSlot(workdays, Monday.AddDays(4).AddHours(7)));
    }

    [Fact]
    public void Due_slot_fires_once_and_catches_up_within_limit()
    {
        var created = Monday.AddHours(1);
        var catchUp = TimeSpan.FromHours(12);
        var s = At("06:00");
        Assert.Null(Schedules.DueSlot(s, Monday.AddHours(5), created, catchUp));
        Assert.Equal(Monday.AddHours(6), Schedules.DueSlot(s, Monday.AddHours(6), created, catchUp));
        // Nachholen: Portal war bis 17:00 aus
        Assert.Equal(Monday.AddHours(6), Schedules.DueSlot(s, Monday.AddHours(17), created, catchUp));
        // Zu alt: 19:00
        Assert.Null(Schedules.DueSlot(s, Monday.AddHours(19), created, catchUp));
        // Schon ausgelöst
        s.LastSlot = "2026-03-02T06:00";
        Assert.Null(Schedules.DueSlot(s, Monday.AddHours(7), created, catchUp));
        // Termin vor dem Anlegen des Zeitplans wird nicht nachgeholt
        Assert.Null(Schedules.DueSlot(At("06:00"), Monday.AddHours(7), Monday.AddHours(6.5), catchUp));
        // Ausgeschaltet
        Assert.Null(Schedules.DueSlot(new Schedule { Time = "06:00", Enabled = false }, Monday.AddHours(6), created, catchUp));
    }

    [Theory]
    [InlineData(127, "täglich")]
    [InlineData(31, "Mo–Fr")]
    [InlineData(96, "Sa, So")]
    [InlineData(21, "Mo, Mi, Fr")]
    public void Days_are_described(int mask, string text) => Assert.Equal(text, Schedules.DescribeDays(mask));
}

public sealed class SchedulerTests : IDisposable
{
    private const string Editors = "FIRMA\\OWUI-KB-Technik-Pflege";
    private readonly PortalFactory _factory = new();

    public SchedulerTests()
    {
        // Montag, 2. März 2026, 05:00 (Ortszeit = UTC)
        _factory.Time.Now = new DateTimeOffset(2026, 3, 2, 5, 0, 0, TimeSpan.Zero);
    }

    public void Dispose() => _factory.Dispose();

    private PortalStore Store => _factory.Services.GetRequiredService<PortalStore>();
    private Scheduler Scheduler => _factory.Services.GetRequiredService<Scheduler>();
    private FakeLauncher Launcher => _factory.Launcher;

    private long CreateArea(bool enabled = true, string name = "Technik")
    {
        var share = Path.Combine(_factory.Dir, "share", name);
        Directory.CreateDirectory(share);
        return Store.CreateArea(new Area
        {
            Name = name,
            Path = share,
            Mode = AreaModes.Folder,
            ReadGroups = ["OWUI-KB-Technik"],
            EditGroups = [Editors],
            Enabled = enabled,
        }, "test");
    }

    private void Sql(string sql)
    {
        using var conn = Store.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = sql;
        cmd.ExecuteNonQuery();
    }

    private List<Job> AllJobs() => Store.RecentJobs(100);

    private HttpClient Admin() => _factory.ClientFor("FIRMA\\admin", PortalFactory.Admins);

    private HttpClient Editor() => _factory.ClientFor("FIRMA\\pflege", Editors);

    [Fact]
    public async Task Due_schedule_queues_one_job_and_starts_one_process()
    {
        Store.CreateSchedule(new Schedule { Time = "06:00" }, "test");
        await Scheduler.TickAsync();
        Assert.Empty(AllJobs());
        Assert.NotNull(Store.GetMeta(PortalStore.HeartbeatKey));

        _factory.Time.Advance(TimeSpan.FromMinutes(61));
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Null(job.AreaId);
        Assert.Equal("scheduled", job.Trigger);
        Assert.Equal("queued", job.Status);
        Assert.Equal(1, Launcher.Starts);

        // Nächster Durchgang: kein zweiter Auftrag, kein zweiter Prozess (der erste läuft noch)
        _factory.Time.Advance(TimeSpan.FromMinutes(5));
        await Scheduler.TickAsync();
        Assert.Single(AllJobs());
        Assert.Equal(1, Launcher.Starts);

        // Prozess beendet, Auftrag wartet aber noch (z. B. Sperre) → neuer Start
        Launcher.Alive.Clear();
        await Scheduler.TickAsync();
        Assert.Equal(2, Launcher.Starts);
    }

    [Fact]
    public void A_slot_fires_only_once_even_with_two_worker_processes()
    {
        var id = Store.CreateSchedule(new Schedule { Time = "06:00" }, "test");
        var seenByOld = Store.GetSchedule(id)!;
        var seenByNew = Store.GetSchedule(id)!;
        Assert.Equal(FireResult.Queued, Store.TryFireSlot(seenByOld, "2026-03-02T06:00"));
        Assert.Equal(FireResult.AlreadyFired, Store.TryFireSlot(seenByNew, "2026-03-02T06:00"));
        Assert.Single(AllJobs());
    }

    [Fact]
    public async Task Missed_slot_is_caught_up_only_within_the_limit()
    {
        Store.CreateSchedule(new Schedule { Time = "06:00" }, "test");
        Store.CreateSchedule(new Schedule { Time = "05:30", AreaId = CreateArea() }, "test");
        // Portal war von 05:00 bis 18:00 aus: 06:00 (12 h) wird nachgeholt, 05:30 (12,5 h) nicht.
        _factory.Time.Advance(TimeSpan.FromHours(13));
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Null(job.AreaId);
    }

    [Fact]
    public async Task Busy_target_and_disabled_area_are_skipped()
    {
        var area = CreateArea();
        var off = CreateArea(enabled: false, name: "Aus");
        Store.CreateSchedule(new Schedule { Time = "06:00", AreaId = area }, "test");
        Store.CreateSchedule(new Schedule { Time = "06:00", AreaId = off }, "test");
        Assert.Null(Store.QueueJob(area, "jemand", TimeSpan.Zero));
        _factory.Time.Advance(TimeSpan.FromHours(1.5));
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Equal("manual", job.Trigger);
        Assert.Equal("2026-03-02T06:00", Store.SchedulesFor(area).Single().LastSlot);
        Assert.Null(Store.SchedulesFor(off).Single().LastSlot);
    }

    [Fact]
    public async Task Changing_a_schedule_does_not_fire_a_past_slot_of_today()
    {
        var id = Store.CreateSchedule(new Schedule { Time = "23:00" }, "test");
        _factory.Time.Advance(TimeSpan.FromHours(3)); // 08:00
        var s = Store.GetSchedule(id)!;
        s.Time = "07:00";
        Store.UpdateSchedule(s, "test");
        await Scheduler.TickAsync();
        Assert.Empty(AllJobs());
    }

    [Fact]
    public async Task Vanished_process_marks_job_aborted()
    {
        var area = CreateArea();
        Store.QueueJob(area, "jemand", TimeSpan.Zero);
        Sql("UPDATE jobs SET status = 'running', pid = 999");
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Equal("aborted", job.Status);
        Assert.Contains("ohne Rückmeldung", job.Message);
    }

    [Fact]
    public async Task Vanished_process_shows_its_last_output()
    {
        var area = CreateArea();
        Store.QueueJob(area, "jemand", TimeSpan.Zero);
        Sql("UPDATE jobs SET status = 'running', pid = 999");
        Launcher.Output = "Traceback | MemoryError";
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Contains("Letzte Ausgabe (letzter-queued.txt): Traceback | MemoryError", job.Message);
    }

    [Fact]
    public async Task Unclaimed_job_gets_output_of_failed_start_and_is_retried()
    {
        var area = CreateArea();
        Store.QueueJob(area, "jemand", TimeSpan.Zero);
        _factory.Time.Advance(TimeSpan.FromSeconds(5));
        await Scheduler.TickAsync();
        Assert.Equal(1, Launcher.Starts);
        Assert.Null(Assert.Single(AllJobs()).Message);

        // Prozess endet sofort, ohne den Auftrag zu nehmen (z. B. config.yaml fehlerhaft)
        Launcher.Alive.Clear();
        Launcher.Output = "Konfiguration ungültig: openwebui.url fehlt";
        _factory.Time.Advance(TimeSpan.FromSeconds(30));
        await Scheduler.TickAsync();
        var job = Assert.Single(AllJobs());
        Assert.Equal("queued", job.Status);
        Assert.Contains("nicht übernommen", job.Message);
        Assert.Contains("openwebui.url fehlt", job.Message);
        Assert.Equal(2, Launcher.Starts);

        // Ein Auftrag, der erst nach dem Start dazukam, bekommt keine Meldung
        var other = CreateArea(name: "Vertrieb");
        _factory.Time.Advance(TimeSpan.FromSeconds(5));
        Store.QueueJob(other, "jemand", TimeSpan.Zero);
        Launcher.Alive.Clear();
        _factory.Time.Advance(TimeSpan.FromSeconds(5));
        await Scheduler.TickAsync();
        Assert.Null(AllJobs().Single(j => j.AreaId == other).Message);
    }

    [Fact]
    public void Tail_keeps_last_non_empty_lines()
    {
        var lines = Enumerable.Range(1, 20).Select(i => i % 2 == 0 ? $"Zeile {i}" : "  ").ToList();
        Assert.Equal("Zeile 6 | Zeile 8 | Zeile 10 | Zeile 12 | Zeile 14 | Zeile 16 | Zeile 18 | Zeile 20",
            ProcessLauncher.Tail(lines));
        Assert.Null(ProcessLauncher.Tail(["", " "]));
        Assert.StartsWith("…", ProcessLauncher.Tail([new string('x', 5000)]));
    }

    [Fact]
    public async Task Cancel_queued_job_immediately_and_running_job_cooperatively_then_hard()
    {
        var area = CreateArea();
        Store.QueueJob(area, "jemand", TimeSpan.Zero);
        var queued = Assert.Single(AllJobs());
        Assert.Null(Store.RequestCancel(queued.Id, "FIRMA\\admin"));
        queued = Store.GetJob(queued.Id)!;
        Assert.Equal("cancelled", queued.Status);
        Assert.Equal("FIRMA\\admin", queued.CancelRequestedBy);

        Assert.Null(Store.QueueFullRun("FIRMA\\admin"));
        var full = Store.ActiveJobs().Single();
        Launcher.Alive.Add(4242);
        Sql($"UPDATE jobs SET status = 'running', pid = 4242 WHERE id = {full.Id}");
        Assert.Null(Store.RequestCancel(full.Id, "FIRMA\\admin"));
        Assert.Equal("cancelling", Store.GetJob(full.Id)!.Status);
        Assert.NotNull(Store.RequestCancel(full.Id, "FIRMA\\admin"));

        // Prozess reagiert noch nicht: vor Ablauf der Frist bleibt er
        _factory.Time.Advance(TimeSpan.FromMinutes(5));
        await Scheduler.TickAsync();
        Assert.Empty(Launcher.Killed);

        _factory.Time.Advance(TimeSpan.FromMinutes(6));
        await Scheduler.TickAsync();
        Assert.Equal([4242], Launcher.Killed);
        var job = Store.GetJob(full.Id)!;
        Assert.Equal("cancelled", job.Status);
        Assert.Contains("hart beendet", job.Message);
        Assert.Contains(Store.AuditLog(null, 10), e => e.Action == "job.cancel");
    }

    [Fact]
    public async Task Admin_manages_schedules_and_queue_in_the_portal()
    {
        var area = CreateArea();
        var admin = Admin();
        var res = await Forms.PostAsync(admin, "/admin/zeitplan", "/admin/zeitplan", [
            new("Form.AreaId", ""),
            new("Form.Time", "6:30"),
            new("Form.Days", "0"), new("Form.Days", "2"), new("Form.Days", "4"),
            new("Form.Enabled", "true"),
        ]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        var s = Assert.Single(Store.ListSchedules());
        Assert.Null(s.AreaId);
        Assert.Equal("06:30", s.Time);
        Assert.Equal(21, s.Weekdays);

        res = await Forms.PostAsync(admin, "/admin/zeitplan", "/admin/zeitplan", [
            new("Form.AreaId", area.ToString(System.Globalization.CultureInfo.InvariantCulture)),
            new("Form.Time", "25:00"),
        ]);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("HH:MM", html);
        Assert.Contains("Mindestens einen Wochentag", html);

        var page = await admin.GetStringAsync("/admin/zeitplaene");
        Assert.Contains("Gesamtlauf", page);
        Assert.Contains("Mo, Mi, Fr um 06:30 Uhr", page);

        await Forms.PostAsync(admin, "/admin/zeitplaene", "/admin/zeitplaene?handler=RunAll", []);
        var job = Assert.Single(Store.ActiveJobs());
        Assert.Null(job.AreaId);
        await Forms.PostAsync(admin, "/admin/zeitplaene", "/admin/zeitplaene?handler=RunAll", []);
        Assert.Single(Store.ActiveJobs());

        await Forms.PostAsync(admin, "/admin/zeitplaene", $"/admin/zeitplaene?handler=Cancel&jobId={job.Id}", []);
        Assert.Equal("cancelled", Store.GetJob(job.Id)!.Status);

        await Forms.PostAsync(admin, $"/admin/zeitplan/{s.Id}", $"/admin/zeitplan/{s.Id}?handler=Delete", []);
        Assert.Empty(Store.ListSchedules());
        var audit = Store.AuditLog(null, 20).Select(e => e.Action).ToList();
        Assert.Contains("schedule.create", audit);
        Assert.Contains("schedule.delete", audit);
    }

    [Fact]
    public async Task Editor_sees_schedules_and_cancels_own_area_job()
    {
        var area = CreateArea();
        Store.CreateSchedule(new Schedule { Time = "06:00", AreaId = area, Weekdays = Schedules.Workdays }, "test");
        var editor = Editor();
        await Forms.PostAsync(editor, $"/bereich/{area}", $"/bereich/{area}?handler=Run", []);
        var page = await editor.GetStringAsync($"/bereich/{area}");
        Assert.Contains("Mo–Fr um 06:00 Uhr", page);
        Assert.Contains("Abbrechen", page);
        var job = Assert.Single(AllJobs());

        await Forms.PostAsync(editor, $"/bereich/{area}", $"/bereich/{area}?handler=Cancel&jobId={job.Id}", []);
        Assert.Equal("cancelled", Store.GetJob(job.Id)!.Status);

        // Gesamtlauf darf ein Bearbeiter nicht über seine Bereichsseite abbrechen
        Store.QueueFullRun("FIRMA\\admin");
        var full = Store.ActiveJobs().Single();
        var res = await Forms.PostAsync(editor, $"/bereich/{area}", $"/bereich/{area}?handler=Cancel&jobId={full.Id}", []);
        Assert.Equal(HttpStatusCode.NotFound, res.StatusCode);
        Assert.Equal("queued", Store.GetJob(full.Id)!.Status);
    }
}
