using System.Text.Json;
using System.Text.Json.Serialization;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.Mvc.RazorPages;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Pages.Admin;

/// <summary>Verwaiste Sammlungen ansehen und ausdrücklich löschen (nur Admins).</summary>
public sealed class OrphansModel(ISyncCli cli, PortalStore store, IOptions<PortalOptions> options) : PageModel
{
    public sealed record Orphan(
        [property: JsonPropertyName("kb_id")] string KbId,
        [property: JsonPropertyName("name")] string Name,
        [property: JsonPropertyName("path")] string Path,
        [property: JsonPropertyName("source")] string Source,
        [property: JsonPropertyName("since")] string Since,
        [property: JsonPropertyName("files")] int? Files,
        [property: JsonPropertyName("exists")] bool Exists,
        [property: JsonPropertyName("model_id")] string? ModelId = null);

    public List<Orphan> Orphans { get; private set; } = [];
    public string? Error { get; private set; }
    public bool Available => cli.Available;
    public string? OpenWebUiUrl => options.Value.OpenWebUiUrl?.TrimEnd('/');

    public async Task OnGetAsync(CancellationToken ct)
    {
        if (!cli.Available)
        {
            Error = "Portal:SyncExecutable ist nicht eingerichtet.";
            return;
        }
        var res = await cli.OrphansAsync(ct);
        var line = res.Output.Split('\n').Select(l => l.Trim()).LastOrDefault(l => l.StartsWith('['));
        if (!res.Ok || line is null)
        {
            Error = res.Output;
            return;
        }
        try
        {
            Orphans = JsonSerializer.Deserialize<List<Orphan>>(line) ?? [];
        }
        catch (JsonException)
        {
            Error = res.Output;
        }
    }

    public async Task<IActionResult> OnPostDeleteAsync(string kbId, string? name, bool confirm, CancellationToken ct)
    {
        if (!confirm)
        {
            TempData["Error"] = "Zum Löschen bitte „Endgültig löschen“ ankreuzen.";
            return RedirectToPage();
        }
        var res = await cli.DeleteOrphanAsync(kbId, ct);
        if (res.ExitCode == 0)
        {
            store.Audit(AccessService.UserName(User), null, "orphan.delete", new { kb_id = kbId, collection = name });
            TempData["Message"] = res.Output;
        }
        else
        {
            TempData["Error"] = res.Output;
        }
        return RedirectToPage();
    }

    public string? KnowledgeUrl(Orphan o) =>
        OpenWebUiUrl is null || !o.Exists ? null : $"{OpenWebUiUrl}/workspace/knowledge/{o.KbId}";
}
