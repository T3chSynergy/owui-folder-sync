using System.Security.Claims;
using System.Security.Principal;
using Microsoft.AspNetCore.Authorization;
using Microsoft.Extensions.Options;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Services;

/// <summary>Prüft, ob ein angemeldeter Benutzer Mitglied einer Windows-Gruppe ist.</summary>
public interface IGroupMembership
{
    bool IsMember(ClaimsPrincipal user, string group);
}

/// <summary>
/// Über das Windows-Token (IsInRole). Verschachtelte Gruppen sind darin bereits enthalten.
/// Gruppen ohne Domäne werden mit Portal:DefaultDomain ergänzt.
/// </summary>
public sealed class WindowsGroupMembership(IOptions<PortalOptions> options) : IGroupMembership
{
    public bool IsMember(ClaimsPrincipal user, string group)
    {
        var name = Groups.Qualify(group, options.Value.DefaultDomain);
        try
        {
            return user.IsInRole(name) || (name != group && user.IsInRole(group));
        }
        catch (SystemException)
        {
            // Gruppe unbekannt (IdentityNotMappedException u. a.): kein Mitglied.
            return false;
        }
    }
}

/// <summary>Prüft beim Speichern, ob es eine Windows-Gruppe gibt.</summary>
public interface IGroupDirectory
{
    bool Exists(string group);
}

public sealed class WindowsGroupDirectory(IOptions<PortalOptions> options) : IGroupDirectory
{
    public bool Exists(string group)
    {
        if (!OperatingSystem.IsWindows())
        {
            return true; // Entwicklung unter Linux: keine Prüfung möglich
        }
        try
        {
            var name = Groups.Qualify(group, options.Value.DefaultDomain);
            _ = new NTAccount(name).Translate(typeof(SecurityIdentifier));
            return true;
        }
        catch (IdentityNotMappedException)
        {
            return false;
        }
        catch (SystemException)
        {
            return false;
        }
    }
}

public static class Groups
{
    public static string Qualify(string group, string? domain) =>
        string.IsNullOrWhiteSpace(domain) || group.Contains('\\') || group.Contains('@')
            ? group
            : $"{domain}\\{group}";
}

/// <summary>Rollen im Portal: Admin (Portal:AdminGroups) und Bearbeiter je Bereich (edit_groups).</summary>
public sealed class AccessService(IGroupMembership membership, IOptions<PortalOptions> options)
{
    public bool IsAdmin(ClaimsPrincipal user) =>
        options.Value.AdminGroups.Any(g => membership.IsMember(user, g));

    public bool CanEdit(ClaimsPrincipal user, Area area) =>
        IsAdmin(user) || area.EditGroups.Any(g => membership.IsMember(user, g));

    public static string UserName(ClaimsPrincipal user) => user.Identity?.Name ?? "unbekannt";
}

public sealed class AdminRequirement : IAuthorizationRequirement;

public sealed class AdminHandler(AccessService access) : AuthorizationHandler<AdminRequirement>
{
    protected override Task HandleRequirementAsync(AuthorizationHandlerContext context, AdminRequirement requirement)
    {
        if (access.IsAdmin(context.User))
        {
            context.Succeed(requirement);
        }
        return Task.CompletedTask;
    }
}
