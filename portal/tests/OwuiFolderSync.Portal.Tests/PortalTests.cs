using System.Net;
using Microsoft.Extensions.DependencyInjection;
using OwuiFolderSync.Portal.Data;

namespace OwuiFolderSync.Portal.Tests;

public sealed class PortalTests : IDisposable
{
    private const string Editors = "FIRMA\\OWUI-KB-Technik-Pflege";
    private readonly PortalFactory _factory = new();
    private readonly string _share;

    public PortalTests()
    {
        _share = Path.Combine(_factory.Dir, "share", "Technik");
        foreach (var d in new[] { "Netz", "Server", "_Archiv", ".versteckt" })
        {
            Directory.CreateDirectory(Path.Combine(_share, d));
        }
    }

    public void Dispose() => _factory.Dispose();

    private PortalStore Store => _factory.Services.GetRequiredService<PortalStore>();

    private long CreateArea(bool enabled = true) => Store.CreateArea(new Area
    {
        Name = "Technik – {subfolder}",
        Path = _share,
        Mode = AreaModes.Subfolders,
        ReadGroups = ["OWUI-KB-Technik"],
        EditGroups = [Editors],
        Exclude = ["_Archiv"],
        Enabled = enabled,
    }, "test");

    private void Sql(string sql)
    {
        using var conn = Store.Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = sql;
        cmd.ExecuteNonQuery();
    }

    private HttpClient Admin() => _factory.ClientFor("FIRMA\\admin", PortalFactory.Admins);

    private HttpClient Editor() => _factory.ClientFor("FIRMA\\pflege", Editors);

    private HttpClient Stranger() => _factory.ClientFor("FIRMA\\fremd", "FIRMA\\Domänen-Benutzer");

    [Fact]
    public async Task Without_login_the_portal_asks_for_authentication()
    {
        var client = _factory.CreateClient();
        var res = await client.GetAsync("/");
        Assert.Equal(HttpStatusCode.Unauthorized, res.StatusCode);
    }

    [Fact]
    public async Task Editor_sees_only_own_areas()
    {
        var id = CreateArea();
        var html = await Editor().GetStringAsync("/");
        Assert.Contains("Technik – {subfolder}", html);
        Assert.DoesNotContain("Neuer Bereich", html);

        var other = await Stranger().GetStringAsync("/");
        Assert.DoesNotContain("Technik – {subfolder}", other);
        Assert.Equal(HttpStatusCode.Forbidden, (await Stranger().GetAsync($"/bereich/{id}")).StatusCode);
    }

    [Fact]
    public async Task Detail_lists_subfolders_with_state()
    {
        var id = CreateArea();
        var html = await Editor().GetStringAsync($"/bereich/{id}");
        Assert.Contains("Netz", html);
        Assert.Contains("Server", html);
        Assert.Contains("vom Admin ausgenommen", html);
        Assert.DoesNotContain(".versteckt", html);
    }

    [Fact]
    public async Task Editor_switches_subfolder_off_and_edits_lists()
    {
        var id = CreateArea();
        var client = Editor();
        var res = await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Settings",
        [
            new("Shown", "Netz"), new("Shown", "Server"), new("Shown", "_Archiv"),
            new("Enabled", "Netz"),
            new("IncludeText", "*.pdf\n*.docx, *.PDF"),
            new("IgnoreText", "Entwurf*\n*.tmp"),
            new("UseDefaultInclude", "false"),
            new("UseDefaultIgnore", "false"),
        ]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);

        var a = Store.GetArea(id)!;
        Assert.Equal(["Server"], a.DisabledSubfolders);
        Assert.Equal(["*.pdf", "*.docx"], a.Include);
        Assert.Equal(["Entwurf*", "*.tmp"], a.Ignore);
        var audit = Store.AuditLog(id, 10);
        Assert.Contains(audit, e => e.Action == "settings.update" && e.User == "FIRMA\\pflege");
    }

    [Fact]
    public async Task Default_lists_are_stored_as_null()
    {
        var id = CreateArea();
        await Forms.PostAsync(Editor(), $"/bereich/{id}", $"/bereich/{id}?handler=Settings",
        [
            new("Shown", "Netz"), new("Enabled", "Netz"),
            new("UseDefaultInclude", "true"), new("IncludeText", "*.pdf"),
            new("UseDefaultIgnore", "true"),
        ]);
        var a = Store.GetArea(id)!;
        Assert.Null(a.Include);
        Assert.Null(a.Ignore);
    }

    [Fact]
    public async Task Invalid_editor_input_is_rejected()
    {
        var id = CreateArea();
        var res = await Forms.PostAsync(Editor(), $"/bereich/{id}", $"/bereich/{id}?handler=Settings",
        [
            new("UseDefaultInclude", "false"), new("IncludeText", ""),
            new("UseDefaultIgnore", "false"), new("IgnoreText", "*"),
        ]);
        Assert.Equal(HttpStatusCode.OK, res.StatusCode);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("leere Liste", html);
        Assert.Contains("würde alle Dateien ausschließen", html);
        Assert.Null(Store.GetArea(id)!.Include);
    }

    [Fact]
    public async Task Allowed_file_types_limit_editors_but_not_admins()
    {
        _factory.AllowedFileTypes.AddRange(["*.pdf", "*.docx"]);
        var id = CreateArea();
        var fields = new KeyValuePair<string, string>[]
        {
            new("UseDefaultInclude", "false"), new("IncludeText", "*.pdf\n*.exe"), new("UseDefaultIgnore", "true"),
        };
        var res = await Forms.PostAsync(Editor(), $"/bereich/{id}", $"/bereich/{id}?handler=Settings", fields);
        Assert.Contains("„*.exe“ ist nicht erlaubt", await res.Content.ReadAsStringAsync());

        res = await Forms.PostAsync(Admin(), $"/bereich/{id}", $"/bereich/{id}?handler=Settings", fields);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
    }

    [Fact]
    public async Task Run_now_queues_job_and_respects_interval()
    {
        var id = CreateArea();
        var client = Editor();
        var res = await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        var job = Assert.Single(Store.Jobs(id, 10));
        Assert.Equal("queued", job.Status);
        Assert.Equal("manual", job.Trigger);
        Assert.Equal("FIRMA\\pflege", job.RequestedBy);

        // Zweiter Klick, während der Auftrag noch wartet
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Single(Store.Jobs(id, 10));
        Assert.Contains("bereits eine Replikation", await client.GetStringAsync($"/bereich/{id}"));

        // Auftrag fertig, aber Mindestabstand noch nicht erreicht
        Sql("UPDATE jobs SET status = 'done'");
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Single(Store.Jobs(id, 10));
        Assert.Contains("noch keine 10 Minuten", await client.GetStringAsync($"/bereich/{id}"));

        // Ein Lauf aus einem Zeitplan zählt nicht für den Mindestabstand
        _factory.Time.Advance(TimeSpan.FromMinutes(11));
        Sql("INSERT INTO jobs (area_id, trigger, requested_by, requested_at, status) " +
            $"VALUES ({id}, 'scheduled', 'Zeitplan', '{_factory.Time.Now:O}', 'done')");
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Equal(3, Store.Jobs(id, 10).Count);
    }

    [Fact]
    public async Task Pages_have_a_favicon()
    {
        var client = Editor();
        Assert.Contains("favicon.svg", await client.GetStringAsync("/"));
        var res = await client.GetAsync("/favicon.svg");
        Assert.Equal(HttpStatusCode.OK, res.StatusCode);
        Assert.Equal("image/svg+xml", res.Content.Headers.ContentType?.MediaType);
    }

    [Fact]
    public async Task Admin_can_run_again_without_waiting()
    {
        var id = CreateArea();
        var client = Admin();
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);

        // Läuft noch: auch ein Admin startet keinen zweiten Auftrag
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Single(Store.Jobs(id, 10));

        // Fertig: Admin darf sofort wieder starten
        Sql("UPDATE jobs SET status = 'done'");
        await Forms.PostAsync(client, $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Equal(2, Store.Jobs(id, 10).Count);
    }

    [Fact]
    public async Task Run_now_on_disabled_area_is_refused()
    {
        var id = CreateArea(enabled: false);
        await Forms.PostAsync(Editor(), $"/bereich/{id}", $"/bereich/{id}?handler=Run", []);
        Assert.Empty(Store.Jobs(id, 10));
    }

    [Fact]
    public async Task Preview_runs_plan_for_area()
    {
        var id = CreateArea();
        var res = await Forms.PostAsync(Editor(), $"/bereich/{id}", $"/bereich/{id}?handler=Preview", []);
        Assert.Contains("Plan für Technik – {subfolder}", await res.Content.ReadAsStringAsync());
        Assert.Equal(["plan --entry Technik – {subfolder}"], _factory.Cli.Calls);
    }

    [Fact]
    public async Task Admin_pages_are_for_admins_only()
    {
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/bereich")).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/verlauf")).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/protokoll")).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/zeitplaene")).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/zeitplan")).StatusCode);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/verwaist")).StatusCode);
        Assert.Equal(HttpStatusCode.OK, (await Admin().GetAsync("/admin/bereich")).StatusCode);
    }

    private static KeyValuePair<string, string>[] AreaForm(string path, params (string Key, string Value)[] overrides)
    {
        var fields = new Dictionary<string, string>
        {
            ["Form.Name"] = "Vertrieb",
            ["Form.Path"] = path,
            ["Form.Mode"] = "folder",
            ["Form.ReadGroups"] = "OWUI-KB-Vertrieb",
            ["Form.EditGroups"] = "FIRMA\\Vertrieb-Pflege",
            ["Form.UseDefaultInclude"] = "true",
            ["Form.UseDefaultIgnore"] = "true",
            ["Form.Enabled"] = "true",
            ["Form.MaxFileSize"] = "200mb",
            ["Form.MaxDeleteRatio"] = "40 %",
            ["Form.HookBefore"] = "echo vorher",
            ["Form.Adopt"] = "3f0c-id",
        };
        foreach (var (k, v) in overrides)
        {
            fields[k] = v;
        }
        return fields.ToArray();
    }

    [Fact]
    public async Task Admin_creates_and_updates_area()
    {
        var path = Path.Combine(_factory.Dir, "share", "Vertrieb");
        var res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich",
            AreaForm(path, ("Form.ModelTemplate", " vorlage ")));
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        var a = Assert.Single(Store.ListAreas());
        Assert.Equal("Vertrieb", a.Name);
        Assert.Equal("vorlage", a.ModelTemplate);
        Assert.Equal(200L * 1024 * 1024, a.MaxFileSize);
        Assert.Equal(0.4, a.MaxDeleteRatio);
        Assert.Equal("echo vorher", a.HookBefore);
        Assert.Equal("3f0c-id", a.AdoptId);
        Assert.Equal(["FIRMA\\Vertrieb-Pflege"], a.EditGroups);

        res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}",
            AreaForm(path, ("Form.Name", "Vertrieb – Handbuch"), ("Form.HookBefore", "")));
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        a = Store.GetArea(a.Id)!;
        Assert.Equal("Vertrieb – Handbuch", a.Name);
        Assert.Null(a.HookBefore);
        var audit = Store.AuditLog(a.Id, 10);
        Assert.Contains(audit, e => e.Action == "area.update" && e.Details!.Contains("hook_before"));
    }

    [Fact]
    public async Task Empty_name_and_path_show_errors_at_the_top()
    {
        var res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich",
            AreaForm("", ("Form.Name", ""), ("Form.MaxFileSize", "viel")));
        Assert.Equal(HttpStatusCode.OK, res.StatusCode);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("Nicht gespeichert.", html);
        Assert.Contains("<a href=\"#Form_Name\">Name</a>: Name fehlt.", html);
        Assert.Contains("<a href=\"#Form_MaxFileSize\">Größte Datei</a>", html);
        Assert.True(html.IndexOf("Nicht gespeichert.", StringComparison.Ordinal) < html.IndexOf("id=\"Form_Name\"", StringComparison.Ordinal));
        Assert.Empty(Store.ListAreas());
    }

    [Fact]
    public async Task Switching_back_to_single_folder_works()
    {
        var id = CreateArea();
        var form = new KeyValuePair<string, string>[]
        {
            new("Form.Name", "Technik"), new("Form.Path", _share), new("Form.Mode", "folder"),
            new("Form.ReadGroups", "OWUI-KB-Technik"), new("Form.EditGroups", Editors),
            new("Form.UseDefaultInclude", "true"), new("Form.UseDefaultIgnore", "true"), new("Form.Enabled", "true"),
            new("Form.Exclude", "_Archiv"), new("Form.Adopt", "Netz=kb-netz"),
        };
        var res = await Forms.PostAsync(Admin(), $"/admin/bereich/{id}", $"/admin/bereich/{id}", form);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("bitte bestätigen", html);
        Assert.Contains("werden geleert", html);
        res = await Forms.PostAsync(Admin(), $"/admin/bereich/{id}", $"/admin/bereich/{id}", [.. form, new("Form.ConfirmMove", "true")]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        var a = Store.GetArea(id)!;
        Assert.Equal("folder", a.Mode);
        Assert.Equal("Technik", a.Name);
        Assert.Empty(a.Exclude);
        Assert.Empty(a.AdoptMap);
        Assert.Null(a.AdoptId);
    }

    [Fact]
    public async Task Write_groups_are_saved_and_shown()
    {
        var path = Path.Combine(_factory.Dir, "share", "Vertrieb");
        var res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich",
            AreaForm(path, ("Form.Adopt", ""), ("Form.WriteGroups", "OWUI-KB-Vertrieb-Pflege\nowui-kb-vertrieb-pflege")));
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        var a = Assert.Single(Store.ListAreas());
        Assert.Equal(["OWUI-KB-Vertrieb-Pflege"], a.WriteGroups);
        var html = await Admin().GetStringAsync($"/bereich/{a.Id}");
        Assert.Contains("Schreibgruppen in Open WebUI", html);
        html = await Admin().GetStringAsync($"/admin/bereich/{a.Id}");
        Assert.Contains("OWUI-KB-Vertrieb-Pflege</textarea>", html);
    }

    [Fact]
    public async Task Changing_path_says_collections_move_along()
    {
        var path = Path.Combine(_factory.Dir, "share", "Vertrieb");
        await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich", AreaForm(path, ("Form.Adopt", "")));
        var a = Assert.Single(Store.ListAreas());
        var moved = Path.Combine(_factory.Dir, "share", "Neu");
        Directory.CreateDirectory(moved);

        var res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}",
            AreaForm(moved, ("Form.Adopt", "")));
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("bitte bestätigen", html);
        Assert.Contains("zieht mit um", html);
        Assert.DoesNotContain("neue Wissenssammlung", html);

        res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}",
            AreaForm(moved, ("Form.Adopt", ""), ("Form.Name", "Vertrieb neu")));
        Assert.Contains("Name ändert sich gleichzeitig", await res.Content.ReadAsStringAsync());
    }

    [Fact]
    public async Task Changing_mode_asks_for_confirmation()
    {
        var path = Path.Combine(_factory.Dir, "share", "Vertrieb");
        await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich", AreaForm(path, ("Form.Adopt", "")));
        var a = Assert.Single(Store.ListAreas());

        var form = AreaForm(path, ("Form.Adopt", ""), ("Form.Mode", "subfolders"), ("Form.Name", "Vertrieb – {subfolder}"));
        var res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}", form);
        Assert.Equal(HttpStatusCode.OK, res.StatusCode);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("bitte bestätigen", html);
        // Hinweis steht oben vor dem ersten Feld, Speichern in der festen Leiste unten
        Assert.True(html.IndexOf("bitte bestätigen", StringComparison.Ordinal) < html.IndexOf("id=\"Form_Name\"", StringComparison.Ordinal));
        Assert.Contains("class=\"actions\"", html);
        Assert.Equal("folder", Store.GetArea(a.Id)!.Mode);

        res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}",
            [.. form, new("Form.ConfirmMove", "true")]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        Assert.Equal("subfolders", Store.GetArea(a.Id)!.Mode);

        // Andere Änderungen brauchen keine Bestätigung
        res = await Forms.PostAsync(Admin(), $"/admin/bereich/{a.Id}", $"/admin/bereich/{a.Id}",
            [.. form.Where(kv => kv.Key != "Form.Description"), new("Form.Description", "neu")]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
    }

    [Fact]
    public async Task Admin_deletes_orphan_only_with_confirmation()
    {
        _factory.Cli.Orphans.Add(("kb-alt", "Vertrieb – Alt", "\\\\fs01\\Vertrieb\\Alt"));
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/verwaist")).StatusCode);
        var page = await Admin().GetStringAsync("/admin/verwaist");
        Assert.Contains("Vertrieb – Alt", page);

        await Forms.PostAsync(Admin(), "/admin/verwaist", "/admin/verwaist?handler=Delete",
            [new("kbId", "kb-alt"), new("name", "Vertrieb – Alt")]);
        Assert.DoesNotContain("orphans --delete kb-alt", _factory.Cli.Calls);

        var res = await Forms.PostAsync(Admin(), "/admin/verwaist", "/admin/verwaist?handler=Delete",
            [new("kbId", "kb-alt"), new("name", "Vertrieb – Alt"), new("confirm", "true")]);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        Assert.Contains("orphans --delete kb-alt", _factory.Cli.Calls);
        Assert.Contains(Store.AuditLog(null, 10), e => e.Action == "orphan.delete" && e.Details!.Contains("kb-alt"));
        Assert.Contains("Keine verwaisten Sammlungen", await Admin().GetStringAsync("/admin/verwaist"));
    }

    [Fact]
    public async Task Admin_form_validates_like_the_sync()
    {
        CreateArea();
        var res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich", AreaForm(
            Path.Combine(_share, "Netz"),
            ("Form.Mode", "subfolders"),
            ("Form.ReadGroups", ""),
            ("Form.MaxFileSize", "viel")));
        Assert.Equal(HttpStatusCode.OK, res.StatusCode);
        var html = await res.Content.ReadAsStringAsync();
        Assert.Contains("Ungültige Größe", html);
        Assert.Single(Store.ListAreas());

        res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich", AreaForm(
            Path.Combine(_share, "Netz"), ("Form.Adopt", "")));
        html = await res.Content.ReadAsStringAsync();
        Assert.Contains("überschneidet sich", html);
    }

    [Theory]
    [InlineData("subfolders", "Name", "muss der Name {subfolder} enthalten")]
    [InlineData("folder", "relativ\\pfad", "UNC-Pfad")]
    public async Task Admin_form_rejects(string mode, string value, string message)
    {
        var path = Path.Combine(_factory.Dir, "share", "X");
        var overrides = value == "Name"
            ? new[] { ("Form.Mode", mode), ("Form.Adopt", "") }
            : new[] { ("Form.Mode", mode), ("Form.Path", value) };
        var res = await Forms.PostAsync(Admin(), "/admin/bereich", "/admin/bereich", AreaForm(path, overrides));
        Assert.Contains(System.Net.WebUtility.HtmlEncode(message), await res.Content.ReadAsStringAsync());
    }

    [Fact]
    public async Task Admin_deletes_area()
    {
        var id = CreateArea();
        var res = await Forms.PostAsync(Admin(), $"/admin/bereich/{id}", $"/admin/bereich/{id}?handler=Delete", []);
        Assert.Equal(HttpStatusCode.Redirect, res.StatusCode);
        Assert.Empty(Store.ListAreas());
        Assert.Contains(Store.AuditLog(null, 10), e => e.Action == "area.delete");
    }

    [Fact]
    public async Task History_and_collections_from_the_sync_are_shown()
    {
        var id = CreateArea();
        using (var conn = Store.Open())
        using (var cmd = conn.CreateCommand())
        {
            cmd.CommandText = """
                INSERT INTO runs (id, started_at, finished_at, trigger, exit_code, summary)
                    VALUES (7, '2026-12-06T02:00:00+00:00', '2026-12-06T02:05:00+00:00', 'scheduled', 0, 'Zusammenfassung XYZ');
                INSERT INTO run_areas (run_id, area_id, status, added) VALUES (7, $id, 'ok', 3);
                INSERT INTO collections (path_key, area_id, subfolder, name, kb_id, model_id, status, unchanged, last_run_id, updated_at)
                    VALUES ('x\netz', $id, 'Netz', 'Technik – Netz', 'kb-123', 'owui-folder-sync-abc', 'ok', 5, 7, '2026-12-06T02:05:00+00:00');
                """;
            cmd.Parameters.AddWithValue("$id", id);
            cmd.ExecuteNonQuery();
        }
        var html = await Editor().GetStringAsync($"/bereich/{id}");
        Assert.Contains("https://owui.test/workspace/knowledge/kb-123", html);
        Assert.Contains("https://owui.test/?models=owui-folder-sync-abc", html);
        Assert.Contains("Zeitplan", html);
        Assert.Contains("+3", html);

        var run = await Admin().GetStringAsync("/admin/verlauf/7");
        Assert.Contains("Zusammenfassung XYZ", run);
        Assert.Equal(HttpStatusCode.Forbidden, (await Editor().GetAsync("/admin/verlauf/7")).StatusCode);
    }

    [Fact]
    public async Task Wrong_schema_version_shows_clear_error()
    {
        using (var conn = new Microsoft.Data.Sqlite.SqliteConnection($"Data Source={_factory.Database}"))
        {
            conn.Open();
            using var cmd = conn.CreateCommand();
            cmd.CommandText = "PRAGMA user_version = 1";
            cmd.ExecuteNonQuery();
        }
        var res = await Admin().GetAsync("/");
        Assert.Equal(HttpStatusCode.ServiceUnavailable, res.StatusCode);
        Assert.Contains("Schema-Version 1", await res.Content.ReadAsStringAsync());
    }
}
