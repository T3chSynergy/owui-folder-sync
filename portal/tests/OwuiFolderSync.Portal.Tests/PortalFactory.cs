using System.Security.Claims;
using System.Text.Encodings.Web;
using System.Text.RegularExpressions;
using Microsoft.AspNetCore.Authentication;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Mvc.Testing;
using Microsoft.AspNetCore.TestHost;
using Microsoft.Data.Sqlite;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.DependencyInjection.Extensions;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Tests;

/// <summary>
/// Portal mit Test-Anmeldung (Kopfzeilen X-Test-User und X-Test-Groups) und einer
/// frischen portal.db aus src/owui_folder_sync/portal_schema.sql.
/// </summary>
public sealed class PortalFactory : WebApplicationFactory<Program>
{
    public const string Admins = "FIRMA\\OWUI-Sync-Admins";

    public string Dir { get; } = Path.Combine(Path.GetTempPath(), "owui-portal-tests", Guid.NewGuid().ToString("N"));
    public string Database => Path.Combine(Dir, "portal.db");
    public FakeLauncher Launcher { get; } = new();
    public ManualTime Time { get; } = new();
    public FakeSyncCli Cli { get; } = new();
    public List<string> AllowedFileTypes { get; } = [];

    public PortalFactory()
    {
        Directory.CreateDirectory(Dir);
        using var conn = new SqliteConnection($"Data Source={Database}");
        conn.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = File.ReadAllText(SchemaFile()) + $"\nPRAGMA user_version = {OwuiFolderSync.Portal.Data.PortalStore.SchemaVersion};";
        cmd.ExecuteNonQuery();
    }

    public static string SchemaFile()
    {
        var dir = new DirectoryInfo(AppContext.BaseDirectory);
        while (dir is not null && !File.Exists(Path.Combine(dir.FullName, "pyproject.toml")))
        {
            dir = dir.Parent;
        }
        return Path.Combine(dir?.FullName ?? throw new InvalidOperationException("Repository nicht gefunden"),
            "src", "owui_folder_sync", "portal_schema.sql");
    }

    protected override void ConfigureWebHost(IWebHostBuilder builder)
    {
        builder.UseEnvironment("Testing");
        builder.ConfigureTestServices(services =>
        {
            services.Configure<PortalOptions>(o =>
            {
                o.Database = Database;
                o.AdminGroups = [Admins];
                o.DefaultDomain = "FIRMA";
                o.OpenWebUiUrl = "https://owui.test";
                o.MinMinutesBetweenRuns = 10;
                o.AllowedFileTypes = AllowedFileTypes;
                o.SchedulerEnabled = false;
            });
            services.AddAuthentication(o =>
                {
                    o.DefaultScheme = TestAuth.SchemeName;
                    o.DefaultAuthenticateScheme = TestAuth.SchemeName;
                    o.DefaultChallengeScheme = TestAuth.SchemeName;
                })
                .AddScheme<AuthenticationSchemeOptions, TestAuth>(TestAuth.SchemeName, _ => { });
            services.RemoveAll<ISyncLauncher>();
            services.AddSingleton<ISyncLauncher>(Launcher);
            services.RemoveAll<TimeProvider>();
            services.AddSingleton<TimeProvider>(Time);
            services.RemoveAll<ISyncCli>();
            services.AddSingleton<ISyncCli>(Cli);
        });
    }

    public HttpClient ClientFor(string user, params string[] groups)
    {
        var client = CreateClient(new WebApplicationFactoryClientOptions { AllowAutoRedirect = false });
        client.DefaultRequestHeaders.Add("X-Test-User", user);
        client.DefaultRequestHeaders.Add("X-Test-Groups", string.Join(";", groups));
        return client;
    }

    protected override void Dispose(bool disposing)
    {
        base.Dispose(disposing);
        SqliteConnection.ClearAllPools();
        try { Directory.Delete(Dir, recursive: true); } catch (IOException) { }
    }
}

public sealed class TestAuth(IOptionsMonitor<AuthenticationSchemeOptions> o, ILoggerFactory l, UrlEncoder e)
    : AuthenticationHandler<AuthenticationSchemeOptions>(o, l, e)
{
    public const string SchemeName = "Test";

    protected override Task<AuthenticateResult> HandleAuthenticateAsync()
    {
        if (!Request.Headers.TryGetValue("X-Test-User", out var user))
        {
            return Task.FromResult(AuthenticateResult.NoResult());
        }
        var claims = new List<Claim> { new(ClaimTypes.Name, user.ToString()) };
        foreach (var g in Request.Headers["X-Test-Groups"].ToString().Split(';', StringSplitOptions.RemoveEmptyEntries))
        {
            claims.Add(new Claim(ClaimTypes.Role, g));
        }
        var identity = new ClaimsIdentity(claims, SchemeName);
        return Task.FromResult(AuthenticateResult.Success(new AuthenticationTicket(new ClaimsPrincipal(identity), SchemeName)));
    }
}

public sealed class FakeLauncher : ISyncLauncher
{
    private int _nextPid = 4000;

    public int Starts { get; private set; }
    public bool Fail { get; set; }

    /// <summary>Prozesse, die "laufen".</summary>
    public HashSet<int> Alive { get; } = [];
    public List<int> Killed { get; } = [];

    /// <summary>Lässt sich ein Prozess beenden?</summary>
    public bool KillWorks { get; set; } = true;

    public LaunchResult Start()
    {
        Starts++;
        if (Fail)
        {
            return new LaunchResult(false, 0, "Zugriff verweigert");
        }
        var pid = _nextPid++;
        Alive.Add(pid);
        return new LaunchResult(true, pid, $"Prozess {pid}");
    }

    public bool IsAlive(int pid) => Alive.Contains(pid);

    /// <summary>Was der zuletzt gestartete Prozess ausgegeben hat.</summary>
    public string? Output { get; set; }

    public string? LastOutput() => Output;

    public bool Kill(int pid)
    {
        if (!KillWorks || !Alive.Remove(pid))
        {
            return false;
        }
        Killed.Add(pid);
        return true;
    }
}

/// <summary>Uhr zum Vorstellen; Ortszeit = UTC.</summary>
public sealed class ManualTime : TimeProvider
{
    public DateTimeOffset Now { get; set; } = DateTimeOffset.UtcNow;

    public override DateTimeOffset GetUtcNow() => Now;

    public override TimeZoneInfo LocalTimeZone => TimeZoneInfo.Utc;

    public void Advance(TimeSpan by) => Now += by;
}

public sealed class FakeSyncCli : ISyncCli
{
    public List<string> Calls { get; } = [];
    public bool Available => true;

    public Task<CommandResult> PlanAsync(string entry, CancellationToken ct)
    {
        Calls.Add($"plan --entry {entry}");
        return Task.FromResult(new CommandResult(true, 0, $"Plan für {entry}"));
    }

    public Task<CommandResult> ValidateAsync(CancellationToken ct)
    {
        Calls.Add("validate");
        return Task.FromResult(new CommandResult(true, 0, "Konfiguration gültig"));
    }

    /// <summary>Verwaiste Sammlungen, wie <c>orphans --json</c> sie liefert.</summary>
    public List<(string KbId, string Name, string Path)> Orphans { get; } = [];

    public Task<CommandResult> OrphansAsync(CancellationToken ct)
    {
        Calls.Add("orphans");
        var items = Orphans.Select(o => new
        {
            kb_id = o.KbId,
            name = o.Name,
            path = o.Path,
            source = "Bereich",
            since = "2026-12-07",
            files = 3,
            exists = true,
        });
        // Wie in echt: davor können Protokollzeilen stehen
        var json = System.Text.Json.JsonSerializer.Serialize(items);
        return Task.FromResult(new CommandResult(true, 0, "Hinweis\n" + json));
    }

    public Task<CommandResult> DeleteOrphanAsync(string kbId, CancellationToken ct)
    {
        Calls.Add($"orphans --delete {kbId}");
        var removed = Orphans.RemoveAll(o => o.KbId == kbId) > 0;
        return Task.FromResult(removed
            ? new CommandResult(true, 0, $"Verwaiste Sammlung {kbId} in Open WebUI gelöscht.")
            : new CommandResult(false, 2, $"Sammlung {kbId} ist nicht als verwaist bekannt"));
    }
}

public static partial class Forms
{
    public static async Task<string> TokenAsync(HttpClient client, string url)
    {
        var html = await client.GetStringAsync(url);
        var m = TokenPattern().Match(html);
        Assert.True(m.Success, $"Kein Antiforgery-Token auf {url}");
        return m.Groups[1].Value;
    }

    public static async Task<HttpResponseMessage> PostAsync(
        HttpClient client, string pageUrl, string postUrl, IEnumerable<KeyValuePair<string, string>> fields)
    {
        var token = await TokenAsync(client, pageUrl);
        var all = fields.Append(new("__RequestVerificationToken", token));
        return await client.PostAsync(postUrl, new FormUrlEncodedContent(all));
    }

    [GeneratedRegex("name=\"__RequestVerificationToken\" type=\"hidden\" value=\"([^\"]+)\"")]
    private static partial Regex TokenPattern();
}
