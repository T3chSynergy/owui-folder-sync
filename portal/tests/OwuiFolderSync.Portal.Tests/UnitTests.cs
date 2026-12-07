using OwuiFolderSync.Portal.Data;
using OwuiFolderSync.Portal.Services;

namespace OwuiFolderSync.Portal.Tests;

public sealed class UnitTests
{
    [Theory]
    [InlineData("_Archiv", "_archiv", true)]
    [InlineData("Anlage-?", "Anlage-B", true)]
    [InlineData("*.tmp", "x.TMP", true)]
    [InlineData("a.b", "aXb", false)]
    [InlineData("Vorlagen", "Vorlagen-alt", false)]
    public void Matches_like_fnmatch(string pattern, string text, bool expected) =>
        Assert.Equal(expected, Patterns.Matches(text, pattern));

    [Theory]
    [InlineData(@"\\FS01\Vertrieb\Handbuch\", @"\\fs01\vertrieb\handbuch")]
    [InlineData(@"//fs01/a//b", @"\\fs01\a\b")]
    [InlineData(@"C:\Daten\", @"c:\daten")]
    public void PathKey_matches_source_key(string path, string key) => Assert.Equal(key, Patterns.PathKey(path));

    [Theory]
    [InlineData("200mb", 200L * 1024 * 1024)]
    [InlineData("1.5gb", 1610612736L)]
    [InlineData("512", 512L)]
    [InlineData("viel", null)]
    [InlineData("0", null)]
    public void ParseSize(string text, long? bytes) => Assert.Equal(bytes, Patterns.ParseSize(text));

    [Fact]
    public void FormatSize_round_trips() => Assert.Equal("200mb", Patterns.FormatSize(200L * 1024 * 1024));

    [Fact]
    public void ParseList_splits_lines_and_commas_and_drops_duplicates() =>
        Assert.Equal(["*.pdf", "*.docx"], Patterns.ParseList("*.pdf\r\n *.docx ,*.PDF;\n"));

    [Fact]
    public void Groups_without_domain_get_default_domain()
    {
        Assert.Equal(@"FIRMA\Gruppe", Groups.Qualify("Gruppe", "FIRMA"));
        Assert.Equal(@"ANDERE\Gruppe", Groups.Qualify(@"ANDERE\Gruppe", "FIRMA"));
        Assert.Equal("Gruppe", Groups.Qualify("Gruppe", null));
    }

    [Fact]
    public void Subfolder_state()
    {
        var a = new Area { Mode = AreaModes.Subfolders, Exclude = ["_*"], DisabledSubfolders = ["Alt"] };
        Assert.Equal(SubfolderState.Excluded, SubfolderScanner.StateOf(a, "_Archiv"));
        Assert.Equal(SubfolderState.Off, SubfolderScanner.StateOf(a, "alt"));
        Assert.Equal(SubfolderState.On, SubfolderScanner.StateOf(a, "Neu"));
    }

    [Fact]
    public void Subfolder_on_ignore_list_is_marked()
    {
        foreach (var mode in new[] { AreaModes.Folder, AreaModes.Subfolders })
        {
            var a = new Area { Mode = mode, Ignore = ["*_flat/", "Alt", "*.tmp", "Handbuch/alt"] };
            Assert.Equal(SubfolderState.Ignored, SubfolderScanner.StateOf(a, "Vertrieb_flat"));
            Assert.Equal(SubfolderState.Ignored, SubfolderScanner.StateOf(a, "alt"));
            Assert.Equal(SubfolderState.On, SubfolderScanner.StateOf(a, "Handbuch"));
            Assert.Equal(SubfolderState.On, SubfolderScanner.StateOf(a, "Vertrieb"));
        }
        Assert.Equal(SubfolderState.On, SubfolderScanner.StateOf(new Area { Ignore = null }, "x_flat"));
    }

    [Fact]
    public void Missing_folder_is_reported()
    {
        var list = new SubfolderScanner().List(new Area { Path = "/gibt/es/nicht" });
        Assert.NotNull(list.Error);
        Assert.Empty(list.Items);
    }

    [Fact]
    public void Audit_details_are_readable()
    {
        var diff = AuditLabels.Describe(
            """{"disabled_subfolders":{"alt":[],"neu":["Altger\u00E4te"]},"include":{"alt":null,"neu":["*.pdf","*.md"]}}""");
        Assert.Equal([("Ausgeschaltet", "keine → Altgeräte"), ("Dateitypen", "Vorgabe → *.pdf, *.md")], diff);

        var created = AuditLabels.Describe(
            """{"name":"Technik","mode":"subfolders","include":null,"exclude":[],"max_delete_ratio":0.3,"enabled":true}""");
        Assert.Equal([("Name", "Technik"), ("Modus", "Unterordner"), ("Löschschutz", "30 %"), ("Eingeschaltet", "ja")], created);

        Assert.Empty(AuditLabels.Describe(null));
        Assert.Equal([("", "kein JSON")], AuditLabels.Describe("kein JSON"));
    }
}
