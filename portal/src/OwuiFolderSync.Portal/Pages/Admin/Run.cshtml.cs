using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Pages.Admin;

public sealed class RunModel(PortalStore store) : PageModel
{
    public Run? Run { get; private set; }

    public IActionResult OnGet(long id)
    {
        Run = store.GetRun(id);
        return Run is null ? NotFound() : Page();
    }
}
