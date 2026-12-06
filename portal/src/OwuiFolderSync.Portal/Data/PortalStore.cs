using System.Globalization;
using System.Text.Json;
using Microsoft.Data.Sqlite;
using Microsoft.Extensions.Options;

namespace OwuiFolderSync.Portal.Data;

/// <summary>Zugriff auf portal.db. Das Schema legt owui-folder-sync an ("portal init-db").</summary>
public sealed class PortalStore(IOptions<PortalOptions> options, TimeProvider time)
{
    /// <summary>Schema-Version, die dieses Portal erwartet (siehe portal_schema.sql).</summary>
    public const int SchemaVersion = 1;

    // Umlaute und Gedankenstriche lesbar speichern (nur für die Datenbank, nie in HTML ausgegeben)
    private static readonly JsonSerializerOptions Json = new()
    {
        WriteIndented = false,
        Encoder = System.Text.Encodings.Web.JavaScriptEncoder.UnsafeRelaxedJsonEscaping,
    };

    private string Now() =>
        time.GetUtcNow().ToString("yyyy-MM-dd'T'HH:mm:ss'+00:00'", CultureInfo.InvariantCulture);

    public SqliteConnection Open()
    {
        var path = options.Value.Database;
        if (!File.Exists(path))
        {
            throw new PortalDbException(
                $"Portal-Datenbank nicht gefunden: {path}. Anlegen mit 'owui-folder-sync portal init-db'.");
        }
        var conn = new SqliteConnection(new SqliteConnectionStringBuilder
        {
            DataSource = path,
            Mode = SqliteOpenMode.ReadWrite,
            DefaultTimeout = 30,
            Pooling = false,
        }.ToString());
        conn.Open();
        Execute(conn, "PRAGMA foreign_keys = ON; PRAGMA busy_timeout = 10000;");
        return conn;
    }

    /// <summary>Prüft Datei und Schema-Version; wirft PortalDbException mit verständlicher Meldung.</summary>
    public void CheckSchema()
    {
        using var conn = Open();
        var version = Convert.ToInt32(Scalar(conn, "PRAGMA user_version"), CultureInfo.InvariantCulture);
        if (version != SchemaVersion)
        {
            throw new PortalDbException(
                $"Portal-Datenbank hat Schema-Version {version}, das Portal erwartet {SchemaVersion}. " +
                "Portal und owui-folder-sync auf denselben Stand bringen ('portal init-db').");
        }
    }

    // ------------------------------------------------------------------ Bereiche

    public List<Area> ListAreas()
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM areas ORDER BY name COLLATE NOCASE";
        using var r = cmd.ExecuteReader();
        var list = new List<Area>();
        while (r.Read())
        {
            list.Add(ReadArea(r));
        }
        return list;
    }

    public Area? GetArea(long id)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM areas WHERE id = $id";
        cmd.Parameters.AddWithValue("$id", id);
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadArea(r) : null;
    }

    public long CreateArea(Area a, string user)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            INSERT INTO areas (name, path, mode, description, read_groups, edit_groups, include, ignore,
                exclude, disabled_subfolders, adopt, max_file_size, max_delete_ratio, delete_guard_min_files,
                hook_before, hook_after, hook_timeout, enabled, created_at, updated_at, updated_by)
            VALUES ($name, $path, $mode, $description, $read_groups, $edit_groups, $include, $ignore,
                $exclude, $disabled_subfolders, $adopt, $max_file_size, $max_delete_ratio, $delete_guard_min_files,
                $hook_before, $hook_after, $hook_timeout, $enabled, $now, $now, $user);
            SELECT last_insert_rowid();
            """;
        BindArea(cmd, a);
        cmd.Parameters.AddWithValue("$now", Now());
        cmd.Parameters.AddWithValue("$user", user);
        var id = (long)cmd.ExecuteScalar()!;
        WriteAudit(conn, user, id, "area.create", Snapshot(a));
        tx.Commit();
        return id;
    }

    public void UpdateArea(Area a, string user)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        var before = GetArea(conn, a.Id) ?? throw new KeyNotFoundException($"Bereich {a.Id} nicht gefunden");
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            UPDATE areas SET name = $name, path = $path, mode = $mode, description = $description,
                read_groups = $read_groups, edit_groups = $edit_groups, include = $include, ignore = $ignore,
                exclude = $exclude, disabled_subfolders = $disabled_subfolders, adopt = $adopt,
                max_file_size = $max_file_size, max_delete_ratio = $max_delete_ratio,
                delete_guard_min_files = $delete_guard_min_files, hook_before = $hook_before,
                hook_after = $hook_after, hook_timeout = $hook_timeout, enabled = $enabled,
                updated_at = $now, updated_by = $user
            WHERE id = $id
            """;
        BindArea(cmd, a);
        cmd.Parameters.AddWithValue("$id", a.Id);
        cmd.Parameters.AddWithValue("$now", Now());
        cmd.Parameters.AddWithValue("$user", user);
        cmd.ExecuteNonQuery();
        WriteAudit(conn, user, a.Id, "area.update", Diff(Snapshot(before), Snapshot(a)));
        tx.Commit();
    }

    /// <summary>Was Bearbeiter ändern dürfen: Unterordner, Dateitypen, Ausschlussliste.</summary>
    public void UpdateEditorSettings(
        long id, List<string> disabledSubfolders, List<string>? include, List<string>? ignore, string user)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        var before = GetArea(conn, id) ?? throw new KeyNotFoundException($"Bereich {id} nicht gefunden");
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            UPDATE areas SET disabled_subfolders = $disabled, include = $include, ignore = $ignore,
                updated_at = $now, updated_by = $user
            WHERE id = $id
            """;
        cmd.Parameters.AddWithValue("$disabled", ToJson(disabledSubfolders));
        cmd.Parameters.AddWithValue("$include", (object?)ToJsonOrNull(include) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$ignore", (object?)ToJsonOrNull(ignore) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$now", Now());
        cmd.Parameters.AddWithValue("$user", user);
        cmd.Parameters.AddWithValue("$id", id);
        cmd.ExecuteNonQuery();
        var after = new Dictionary<string, object?>
        {
            ["disabled_subfolders"] = disabledSubfolders,
            ["include"] = include,
            ["ignore"] = ignore,
        };
        var old = new Dictionary<string, object?>
        {
            ["disabled_subfolders"] = before.DisabledSubfolders,
            ["include"] = before.Include,
            ["ignore"] = before.Ignore,
        };
        var diff = Diff(old, after);
        if (diff.Count > 0)
        {
            WriteAudit(conn, user, id, "settings.update", diff);
        }
        tx.Commit();
    }

    public void DeleteArea(long id, string user)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction();
        var before = GetArea(conn, id);
        if (before is null)
        {
            return;
        }
        WriteAudit(conn, user, id, "area.delete", Snapshot(before));
        Execute(conn, "DELETE FROM areas WHERE id = $id", ("$id", id));
        tx.Commit();
    }

    // ------------------------------------------------------------------ Aufträge

    public List<Job> Jobs(long areaId, int limit)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM jobs WHERE area_id = $id ORDER BY id DESC LIMIT $limit";
        cmd.Parameters.AddWithValue("$id", areaId);
        cmd.Parameters.AddWithValue("$limit", limit);
        using var r = cmd.ExecuteReader();
        var list = new List<Job>();
        while (r.Read())
        {
            list.Add(new Job(
                r.GetInt64(r.GetOrdinal("id")),
                r.GetInt64(r.GetOrdinal("area_id")),
                r.GetString(r.GetOrdinal("requested_by")),
                r.GetString(r.GetOrdinal("requested_at")),
                r.GetString(r.GetOrdinal("status")),
                Str(r, "started_at"),
                Str(r, "finished_at"),
                Long(r, "run_id"),
                Str(r, "message")));
        }
        return list;
    }

    /// <summary>
    /// Legt einen Auftrag an, wenn keiner offen ist und der letzte lange genug her ist.
    /// Gibt null zurück, sonst den Grund der Ablehnung.
    /// </summary>
    public string? QueueJob(long areaId, string user, TimeSpan minInterval)
    {
        using var conn = Open();
        using var tx = conn.BeginTransaction(deferred: false);
        using (var cmd = conn.CreateCommand())
        {
            cmd.CommandText = "SELECT status, requested_at FROM jobs WHERE area_id = $id ORDER BY id DESC LIMIT 1";
            cmd.Parameters.AddWithValue("$id", areaId);
            using var r = cmd.ExecuteReader();
            if (r.Read())
            {
                var status = r.GetString(0);
                if (JobStatuses.IsActive(status))
                {
                    return "Für diesen Bereich wartet oder läuft bereits eine Replikation.";
                }
                var last = DateTimeOffset.Parse(r.GetString(1), CultureInfo.InvariantCulture);
                var next = last + minInterval;
                if (time.GetUtcNow() < next)
                {
                    var minutes = Math.Max(1, (int)Math.Ceiling((next - time.GetUtcNow()).TotalMinutes));
                    return $"Die letzte Sofort-Replikation ist noch keine {minInterval.TotalMinutes:0} Minuten her. " +
                           $"Bitte in {minutes} Minute(n) erneut versuchen.";
                }
            }
        }
        Execute(conn,
            "INSERT INTO jobs (area_id, requested_by, requested_at) VALUES ($id, $user, $now)",
            ("$id", areaId), ("$user", user), ("$now", Now()));
        WriteAudit(conn, user, areaId, "job.request", null);
        tx.Commit();
        return null;
    }

    // ------------------------------------------------------------------ Verlauf

    public List<AreaRun> AreaHistory(long areaId, int limit)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            SELECT r.id, r.started_at, r.finished_at, r.trigger, a.status, a.message, a.added, a.modified, a.deleted
            FROM run_areas a JOIN runs r ON r.id = a.run_id
            WHERE a.area_id = $id ORDER BY r.id DESC LIMIT $limit
            """;
        cmd.Parameters.AddWithValue("$id", areaId);
        cmd.Parameters.AddWithValue("$limit", limit);
        using var r = cmd.ExecuteReader();
        var list = new List<AreaRun>();
        while (r.Read())
        {
            list.Add(new AreaRun(
                r.GetInt64(0), r.GetString(1), r.IsDBNull(2) ? null : r.GetString(2), r.GetString(3),
                r.GetString(4), r.IsDBNull(5) ? null : r.GetString(5), r.GetInt32(6), r.GetInt32(7), r.GetInt32(8)));
        }
        return list;
    }

    public List<Run> Runs(int limit)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM runs ORDER BY id DESC LIMIT $limit";
        cmd.Parameters.AddWithValue("$limit", limit);
        using var r = cmd.ExecuteReader();
        var list = new List<Run>();
        while (r.Read())
        {
            list.Add(ReadRun(r));
        }
        return list;
    }

    public Run? GetRun(long id)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM runs WHERE id = $id";
        cmd.Parameters.AddWithValue("$id", id);
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadRun(r) : null;
    }

    public List<CollectionInfo> Collections(long areaId)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM collections WHERE area_id = $id ORDER BY name COLLATE NOCASE";
        cmd.Parameters.AddWithValue("$id", areaId);
        using var r = cmd.ExecuteReader();
        var list = new List<CollectionInfo>();
        while (r.Read())
        {
            list.Add(new CollectionInfo(
                r.GetString(r.GetOrdinal("path_key")),
                Str(r, "subfolder"),
                r.GetString(r.GetOrdinal("name")),
                Str(r, "kb_id"),
                Str(r, "status"),
                Str(r, "message"),
                r.GetInt32(r.GetOrdinal("added")),
                r.GetInt32(r.GetOrdinal("modified")),
                r.GetInt32(r.GetOrdinal("deleted")),
                r.GetInt32(r.GetOrdinal("unchanged")),
                r.GetString(r.GetOrdinal("updated_at"))));
        }
        return list;
    }

    public List<AuditEntry> AuditLog(long? areaId, int limit)
    {
        using var conn = Open();
        using var cmd = conn.CreateCommand();
        cmd.CommandText = """
            SELECT l.id, l.at, l.user, l.area_id, a.name, l.action, l.details
            FROM audit l LEFT JOIN areas a ON a.id = l.area_id
            WHERE $id IS NULL OR l.area_id = $id
            ORDER BY l.id DESC LIMIT $limit
            """;
        cmd.Parameters.AddWithValue("$id", (object?)areaId ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$limit", limit);
        using var r = cmd.ExecuteReader();
        var list = new List<AuditEntry>();
        while (r.Read())
        {
            list.Add(new AuditEntry(
                r.GetInt64(0), r.GetString(1), r.GetString(2), r.IsDBNull(3) ? null : r.GetInt64(3),
                r.IsDBNull(4) ? null : r.GetString(4), r.GetString(5), r.IsDBNull(6) ? null : r.GetString(6)));
        }
        return list;
    }

    public void Audit(string user, long? areaId, string action, object? details)
    {
        using var conn = Open();
        WriteAudit(conn, user, areaId, action, details);
    }

    // ------------------------------------------------------------------ Hilfen

    private void WriteAudit(SqliteConnection conn, string user, long? areaId, string action, object? details) =>
        Execute(conn,
            "INSERT INTO audit (at, user, area_id, action, details) VALUES ($at, $user, $area, $action, $details)",
            ("$at", Now()), ("$user", user), ("$area", areaId), ("$action", action),
            ("$details", details is null ? null : JsonSerializer.Serialize(details, Json)));

    private static Area? GetArea(SqliteConnection conn, long id)
    {
        using var cmd = conn.CreateCommand();
        cmd.CommandText = "SELECT * FROM areas WHERE id = $id";
        cmd.Parameters.AddWithValue("$id", id);
        using var r = cmd.ExecuteReader();
        return r.Read() ? ReadArea(r) : null;
    }

    private static Dictionary<string, object?> Snapshot(Area a) => new()
    {
        ["name"] = a.Name,
        ["path"] = a.Path,
        ["mode"] = a.Mode,
        ["description"] = a.Description,
        ["read_groups"] = a.ReadGroups,
        ["edit_groups"] = a.EditGroups,
        ["include"] = a.Include,
        ["ignore"] = a.Ignore,
        ["exclude"] = a.Exclude,
        ["disabled_subfolders"] = a.DisabledSubfolders,
        ["adopt"] = AdoptJson(a),
        ["max_file_size"] = a.MaxFileSize,
        ["max_delete_ratio"] = a.MaxDeleteRatio,
        ["delete_guard_min_files"] = a.DeleteGuardMinFiles,
        ["hook_before"] = a.HookBefore,
        ["hook_after"] = a.HookAfter,
        ["hook_timeout"] = a.HookTimeout,
        ["enabled"] = a.Enabled,
    };

    /// <summary>Nur geänderte Felder, jeweils {"alt": …, "neu": …}.</summary>
    private static Dictionary<string, object?> Diff(Dictionary<string, object?> before, Dictionary<string, object?> after)
    {
        var diff = new Dictionary<string, object?>();
        foreach (var (key, value) in after)
        {
            before.TryGetValue(key, out var old);
            var o = JsonSerializer.Serialize(old, Json);
            var n = JsonSerializer.Serialize(value, Json);
            if (o != n)
            {
                diff[key] = new Dictionary<string, object?> { ["alt"] = old, ["neu"] = value };
            }
        }
        return diff;
    }

    private static string? AdoptJson(Area a)
    {
        if (a.IsSubfolders)
        {
            return a.AdoptMap.Count == 0 ? null : JsonSerializer.Serialize(a.AdoptMap, Json);
        }
        return string.IsNullOrWhiteSpace(a.AdoptId) ? null : JsonSerializer.Serialize(a.AdoptId.Trim(), Json);
    }

    private static void BindArea(SqliteCommand cmd, Area a)
    {
        cmd.Parameters.AddWithValue("$name", a.Name);
        cmd.Parameters.AddWithValue("$path", a.Path);
        cmd.Parameters.AddWithValue("$mode", a.Mode);
        cmd.Parameters.AddWithValue("$description", (object?)Blank(a.Description) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$read_groups", ToJson(a.ReadGroups));
        cmd.Parameters.AddWithValue("$edit_groups", ToJson(a.EditGroups));
        cmd.Parameters.AddWithValue("$include", (object?)ToJsonOrNull(a.Include) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$ignore", (object?)ToJsonOrNull(a.Ignore) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$exclude", ToJson(a.IsSubfolders ? a.Exclude : []));
        cmd.Parameters.AddWithValue("$disabled_subfolders", ToJson(a.DisabledSubfolders));
        cmd.Parameters.AddWithValue("$adopt", (object?)AdoptJson(a) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$max_file_size", (object?)a.MaxFileSize ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$max_delete_ratio", (object?)a.MaxDeleteRatio ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$delete_guard_min_files", (object?)a.DeleteGuardMinFiles ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$hook_before", (object?)Blank(a.HookBefore) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$hook_after", (object?)Blank(a.HookAfter) ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$hook_timeout", (object?)a.HookTimeout ?? DBNull.Value);
        cmd.Parameters.AddWithValue("$enabled", a.Enabled ? 1 : 0);
    }

    private static Area ReadArea(SqliteDataReader r)
    {
        var a = new Area
        {
            Id = r.GetInt64(r.GetOrdinal("id")),
            Name = r.GetString(r.GetOrdinal("name")),
            Path = r.GetString(r.GetOrdinal("path")),
            Mode = r.GetString(r.GetOrdinal("mode")),
            Description = Str(r, "description"),
            ReadGroups = ListOf(Str(r, "read_groups")) ?? [],
            EditGroups = ListOf(Str(r, "edit_groups")) ?? [],
            Include = ListOf(Str(r, "include")),
            Ignore = ListOf(Str(r, "ignore")),
            Exclude = ListOf(Str(r, "exclude")) ?? [],
            DisabledSubfolders = ListOf(Str(r, "disabled_subfolders")) ?? [],
            MaxFileSize = Long(r, "max_file_size"),
            MaxDeleteRatio = r.IsDBNull(r.GetOrdinal("max_delete_ratio")) ? null : r.GetDouble(r.GetOrdinal("max_delete_ratio")),
            DeleteGuardMinFiles = (int?)Long(r, "delete_guard_min_files"),
            HookBefore = Str(r, "hook_before"),
            HookAfter = Str(r, "hook_after"),
            HookTimeout = (int?)Long(r, "hook_timeout"),
            Enabled = r.GetInt64(r.GetOrdinal("enabled")) != 0,
            CreatedAt = r.GetString(r.GetOrdinal("created_at")),
            UpdatedAt = r.GetString(r.GetOrdinal("updated_at")),
            UpdatedBy = Str(r, "updated_by"),
        };
        var adopt = Str(r, "adopt");
        if (!string.IsNullOrEmpty(adopt))
        {
            using var doc = JsonDocument.Parse(adopt);
            if (doc.RootElement.ValueKind == JsonValueKind.String)
            {
                a.AdoptId = doc.RootElement.GetString();
            }
            else if (doc.RootElement.ValueKind == JsonValueKind.Object)
            {
                foreach (var p in doc.RootElement.EnumerateObject())
                {
                    a.AdoptMap[p.Name] = p.Value.GetString() ?? "";
                }
            }
        }
        return a;
    }

    private static Run ReadRun(SqliteDataReader r) => new(
        r.GetInt64(r.GetOrdinal("id")),
        r.GetString(r.GetOrdinal("started_at")),
        Str(r, "finished_at"),
        r.GetString(r.GetOrdinal("trigger")),
        Str(r, "selection"),
        (int?)Long(r, "exit_code"),
        Str(r, "aborted"),
        Str(r, "summary"));

    private static string? Str(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) ? null : r.GetString(i);
    }

    private static long? Long(SqliteDataReader r, string col)
    {
        var i = r.GetOrdinal(col);
        return r.IsDBNull(i) ? null : r.GetInt64(i);
    }

    private static List<string>? ListOf(string? json) =>
        string.IsNullOrEmpty(json) ? null : JsonSerializer.Deserialize<List<string>>(json);

    private static string ToJson(List<string> list) => JsonSerializer.Serialize(list, Json);

    private static string? ToJsonOrNull(List<string>? list) => list is null ? null : ToJson(list);

    private static string? Blank(string? s) => string.IsNullOrWhiteSpace(s) ? null : s.Trim();

    private static object? Scalar(SqliteConnection conn, string sql)
    {
        using var cmd = conn.CreateCommand();
        cmd.CommandText = sql;
        return cmd.ExecuteScalar();
    }

    private static void Execute(SqliteConnection conn, string sql, params (string Name, object? Value)[] args)
    {
        using var cmd = conn.CreateCommand();
        cmd.CommandText = sql;
        foreach (var (name, value) in args)
        {
            cmd.Parameters.AddWithValue(name, value ?? DBNull.Value);
        }
        cmd.ExecuteNonQuery();
    }
}

public sealed class PortalDbException(string message) : Exception(message);
