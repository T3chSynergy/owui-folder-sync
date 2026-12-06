using System.Net;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal;

/// <summary>
/// Prüft beim ersten Aufruf, ob portal.db da ist und die erwartete Schema-Version hat.
/// Sonst eine verständliche Fehlerseite statt einer Ausnahme in jeder Seite.
/// </summary>
public sealed class SchemaCheckMiddleware(RequestDelegate next, PortalStore store, ILogger<SchemaCheckMiddleware> log)
{
    private volatile bool _ok;

    public async Task InvokeAsync(HttpContext context)
    {
        if (!_ok)
        {
            try
            {
                store.CheckSchema();
                _ok = true;
            }
            catch (Exception ex) when (ex is PortalDbException or Microsoft.Data.Sqlite.SqliteException)
            {
                log.LogError(ex, "Portal-Datenbank nicht nutzbar");
                context.Response.StatusCode = StatusCodes.Status503ServiceUnavailable;
                context.Response.ContentType = "text/html; charset=utf-8";
                await context.Response.WriteAsync(
                    "<!doctype html><html lang=\"de\"><meta charset=\"utf-8\"><title>Portal nicht bereit</title>" +
                    "<body style=\"font-family:sans-serif;max-width:40rem;margin:3rem auto\">" +
                    "<h1>Portal nicht bereit</h1><p>" + WebUtility.HtmlEncode(ex.Message) + "</p></body></html>");
                return;
            }
        }
        await next(context);
    }
}
