using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages.Admin;

/// <summary>Zeitplan anlegen, ändern oder löschen (nur Admins).</summary>
public sealed class ScheduleModel(PortalStore store) : PageModel
{
    public sealed class Input
    {
        /// <summary>Leer = Gesamtlauf, sonst ID des Bereichs.</summary>
        public long? AreaId { get; set; }
        public string Time { get; set; } = "06:00";
        public List<int> Days { get; set; } = [];
        public bool Enabled { get; set; } = true;
    }

    [BindProperty]
    public Input Form { get; set; } = new();

    public long? Id { get; private set; }
    public List<Area> Areas { get; private set; } = [];
    public Dictionary<string, List<string>> Errors { get; } = [];

    private string UserName => AccessService.UserName(User);

    public IActionResult OnGet(long? id, long? area)
    {
        Id = id;
        Areas = store.ListAreas();
        if (id is null)
        {
            Form.AreaId = area;
            Form.Days = [.. Enumerable.Range(0, 7)];
            return Page();
        }
        var s = store.GetSchedule(id.Value);
        if (s is null)
        {
            return NotFound();
        }
        Form = new Input
        {
            AreaId = s.AreaId,
            Time = s.Time,
            Days = [.. Enumerable.Range(0, 7).Where(i => (s.Weekdays & (1 << i)) != 0)],
            Enabled = s.Enabled,
        };
        return Page();
    }

    public IActionResult OnPost(long? id)
    {
        Id = id;
        Areas = store.ListAreas();
        Schedule? existing = null;
        if (id is not null && (existing = store.GetSchedule(id.Value)) is null)
        {
            return NotFound();
        }
        if (!Schedules.TryParseTime(Form.Time, out var t))
        {
            AddError("Time", "Uhrzeit im Format HH:MM angeben, z. B. 06:30.");
        }
        var mask = Form.Days.Where(d => d is >= 0 and < 7).Aggregate(0, (m, d) => m | (1 << d));
        if (mask == 0)
        {
            AddError("Days", "Mindestens einen Wochentag auswählen.");
        }
        if (Form.AreaId is { } areaId && Areas.All(a => a.Id != areaId))
        {
            AddError("AreaId", "Bereich nicht gefunden.");
        }
        if (Errors.Count > 0)
        {
            return Page();
        }
        var schedule = new Schedule
        {
            Id = id ?? 0,
            AreaId = Form.AreaId,
            Time = t.ToString("HH:mm", System.Globalization.CultureInfo.InvariantCulture),
            Weekdays = mask,
            Enabled = Form.Enabled,
        };
        if (existing is null)
        {
            store.CreateSchedule(schedule, UserName);
            TempData["Message"] = "Zeitplan angelegt.";
        }
        else
        {
            store.UpdateSchedule(schedule, UserName);
            TempData["Message"] = "Zeitplan gespeichert.";
        }
        return RedirectToPage("/Admin/Schedules");
    }

    public IActionResult OnPostDelete(long id)
    {
        store.DeleteSchedule(id, UserName);
        TempData["Message"] = "Zeitplan gelöscht.";
        return RedirectToPage("/Admin/Schedules");
    }

    public IEnumerable<string> ErrorsFor(string field) => Errors.GetValueOrDefault(field) ?? [];

    private void AddError(string field, string message)
    {
        if (!Errors.TryGetValue(field, out var list))
        {
            Errors[field] = list = [];
        }
        list.Add(message);
    }
}
