using Microsoft.AspNetCore.Mvc.RazorPages;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Pages.Admin;

public sealed class RunsModel(PortalStore store) : PageModel
{
    public List<Run> Runs { get; private set; } = [];

    public void OnGet() => Runs = store.Runs(100);
}
