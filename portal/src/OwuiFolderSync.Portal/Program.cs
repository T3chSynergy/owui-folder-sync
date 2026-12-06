using System.Text.Encodings.Web;
using System.Text.Unicode;
using Microsoft.AspNetCore.Authentication.Negotiate;
using Microsoft.AspNetCore.Authorization;
using Microsoft.Extensions.WebEncoders;
using OwuiFolderSync.Portal;
using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

var builder = WebApplication.CreateBuilder(args);

builder.Services.Configure<PortalOptions>(builder.Configuration.GetSection(PortalOptions.Section));
builder.Services.AddSingleton(TimeProvider.System);
// Umlaute und Gedankenstriche im HTML nicht als &#x…; kodieren.
builder.Services.Configure<WebEncoderOptions>(o => o.TextEncoderSettings = new TextEncoderSettings(UnicodeRanges.All));
builder.Services.AddSingleton<PortalStore>();
builder.Services.AddSingleton<IGroupMembership, WindowsGroupMembership>();
builder.Services.AddSingleton<IGroupDirectory, WindowsGroupDirectory>();
builder.Services.AddSingleton<AccessService>();
builder.Services.AddSingleton<AreaValidator>();
builder.Services.AddSingleton<ISubfolderScanner, SubfolderScanner>();
builder.Services.AddSingleton<ISyncLauncher, ProcessLauncher>();
// Zeitsteuerung und Ausführung im App-Pool (siehe docs/portal.md, "Dauerbetrieb im IIS").
builder.Services.AddSingleton<Scheduler>();
builder.Services.AddHostedService(sp => sp.GetRequiredService<Scheduler>());
builder.Services.AddSingleton<ISyncCli, SyncCli>();
builder.Services.AddSingleton<IAuthorizationHandler, AdminHandler>();

// Windows-Authentifizierung: im IIS übernimmt der IIS die Anmeldung (Kerberos/NTLM),
// der Negotiate-Handler erkennt das und nutzt sie. Ohne IIS (Kestrel) meldet er selbst an.
// In den automatischen Tests (Umgebung "Testing") meldet ein Test-Handler an.
if (!builder.Environment.IsEnvironment("Testing"))
{
    builder.Services.AddAuthentication(NegotiateDefaults.AuthenticationScheme).AddNegotiate();
}
builder.Services.AddAuthorization(options =>
{
    options.FallbackPolicy = options.DefaultPolicy;
    options.AddPolicy("Admin", p => p.AddRequirements(new AdminRequirement()));
});

builder.Services.AddRazorPages(options =>
{
    options.Conventions.AuthorizeFolder("/Admin", "Admin");
});

var app = builder.Build();

if (!app.Environment.IsDevelopment())
{
    app.UseExceptionHandler("/Fehler");
    app.UseHsts();
}

app.UseStaticFiles();
app.UseRouting();
app.UseAuthentication();
app.UseAuthorization();
app.UseMiddleware<SchemaCheckMiddleware>();
app.MapRazorPages();

app.Run();

/// <summary>Für WebApplicationFactory in den Tests.</summary>
public partial class Program;
