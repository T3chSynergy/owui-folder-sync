using System.Globalization;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Services;

/// <summary>
/// Termine eines Zeitplans berechnen. Alle Zeiten sind Ortszeit des Servers ohne Zone;
/// ein Termin wird als "yyyy-MM-ddTHH:mm" gespeichert und verglichen.
/// </summary>
public static class Schedules
{
    public const int AllDays = 127;
    public const int Workdays = 31;
    public const string SlotFormat = "yyyy-MM-dd'T'HH:mm";

    private static readonly string[] DayNames = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"];

    /// <summary>Bit eines Wochentags (Mo = 1 … So = 64).</summary>
    public static int Bit(DayOfWeek day) => 1 << (((int)day + 6) % 7);

    public static bool TryParseTime(string? text, out TimeOnly time) =>
        TimeOnly.TryParseExact(text?.Trim(), ["H:mm", "HH:mm"], CultureInfo.InvariantCulture, DateTimeStyles.None, out time);

    public static string FormatSlot(DateTime slot) => slot.ToString(SlotFormat, CultureInfo.InvariantCulture);

    public static DateTime? ParseSlot(string? slot) =>
        DateTime.TryParseExact(slot, SlotFormat, CultureInfo.InvariantCulture, DateTimeStyles.None, out var t) ? t : null;

    /// <summary>Letzter Termin am oder vor <paramref name="now"/> (höchstens 8 Tage zurück).</summary>
    public static DateTime? LatestSlot(Schedule s, DateTime now)
    {
        if (!TryParseTime(s.Time, out var time) || (s.Weekdays & AllDays) == 0)
        {
            return null;
        }
        for (var d = 0; d <= 8; d++)
        {
            var day = now.Date.AddDays(-d);
            var slot = day + time.ToTimeSpan();
            if (slot <= now && (s.Weekdays & Bit(day.DayOfWeek)) != 0)
            {
                return slot;
            }
        }
        return null;
    }

    /// <summary>Nächster Termin nach <paramref name="now"/>.</summary>
    public static DateTime? NextSlot(Schedule s, DateTime now)
    {
        if (!s.Enabled || !TryParseTime(s.Time, out var time) || (s.Weekdays & AllDays) == 0)
        {
            return null;
        }
        for (var d = 0; d <= 8; d++)
        {
            var day = now.Date.AddDays(d);
            var slot = day + time.ToTimeSpan();
            if (slot > now && (s.Weekdays & Bit(day.DayOfWeek)) != 0)
            {
                return slot;
            }
        }
        return null;
    }

    /// <summary>
    /// Fälliger Termin oder null. Fällig ist der letzte Termin, wenn er nach dem zuletzt
    /// ausgelösten (bzw. nach dem Anlegen/Ändern des Zeitplans) liegt und nicht älter als
    /// <paramref name="catchUp"/> ist. Ältere verpasste Termine verfallen.
    /// </summary>
    public static DateTime? DueSlot(Schedule s, DateTime now, DateTime since, TimeSpan catchUp)
    {
        if (!s.Enabled || LatestSlot(s, now) is not { } latest)
        {
            return null;
        }
        var last = ParseSlot(s.LastSlot) ?? since;
        if (latest <= last || now - latest > catchUp)
        {
            return null;
        }
        return latest;
    }

    /// <summary>"täglich", "Mo–Fr", "Sa, So" oder "Mo, Mi, Fr".</summary>
    public static string DescribeDays(int mask)
    {
        mask &= AllDays;
        if (mask == AllDays)
        {
            return "täglich";
        }
        if (mask == Workdays)
        {
            return "Mo–Fr";
        }
        if (mask == 0)
        {
            return "nie";
        }
        return string.Join(", ", Enumerable.Range(0, 7).Where(i => (mask & (1 << i)) != 0).Select(i => DayNames[i]));
    }

    public static IReadOnlyList<string> Days => DayNames;
}
