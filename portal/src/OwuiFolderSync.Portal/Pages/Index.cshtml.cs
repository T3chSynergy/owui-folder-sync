using Microsoft.AspNetCore.Mvc.RazorPages;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages;

public sealed class IndexModel(PortalStore store, AccessService access) : PageModel
{
    public sealed record Row(Area Area, AreaRun? LastRun, Job? LastJob);

    public List<Row> Rows { get; private set; } = [];
    public bool IsAdmin { get; private set; }

    public void OnGet()
    {
        IsAdmin = access.IsAdmin(User);
        Rows = store.ListAreas()
            .Where(a => access.CanEdit(User, a))
            .Select(a => new Row(a, store.AreaHistory(a.Id, 1).FirstOrDefault(), store.Jobs(a.Id, 1).FirstOrDefault()))
            .ToList();
    }
}
