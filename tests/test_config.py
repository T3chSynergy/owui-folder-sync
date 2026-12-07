from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from owui_folder_sync.config import (
    ConfigError,
    Mode,
    SyncSettings,
    is_same_or_inside,
    load_config,
    parse_config,
    parse_size,
    source_key,
)
from tests.conftest import REPO_ROOT


def errors_of(data: Any) -> list[str]:
    with pytest.raises(ConfigError) as exc_info:
        parse_config(data)
    return exc_info.value.errors


def assert_error(data: Any, *fragments: str) -> None:
    errors = errors_of(data)
    joined = "\n".join(errors)
    for fragment in fragments:
        assert fragment in joined, f"{fragment!r} nicht in:\n{joined}"


# --------------------------------------------------------------------------- #
# Gültige Konfiguration
# --------------------------------------------------------------------------- #


def test_valid_config_is_parsed(valid_data: dict[str, Any]) -> None:
    config = parse_config(valid_data)

    assert str(config.openwebui.url) == "https://openwebui.example.local/"
    assert len(config.sources) == 2
    folder, subfolders = config.sources
    assert folder.mode is Mode.FOLDER
    assert subfolders.mode is Mode.SUBFOLDERS
    assert subfolders.exclude == ["_Archiv", "Vorlagen"]
    assert config.defaults.max_file_size == 50 * 1024**2


def test_example_config_in_repo_is_valid() -> None:
    config = load_config(REPO_ROOT / "config.example.yaml")
    assert [s.name for s in config.sources] == ["Vertrieb – Handbuch", "Technik – {subfolder}"]
    assert config.sources[0].path == r"\\fs01\Vertrieb\Handbuch"


def test_portal_example_config_in_repo_is_valid() -> None:
    config = load_config(REPO_ROOT / "config.portal.example.yaml")
    assert config.sources == []
    assert config.portal is not None


def test_defaults_section_is_optional(valid_data: dict[str, Any]) -> None:
    del valid_data["defaults"]
    config = parse_config(valid_data)

    settings = config.settings_for(config.sources[0])
    assert settings.include is None  # ohne Positivliste: alle Dateitypen
    assert settings.max_file_size == 1024**3  # Vorgabe sehr hoch: 1 GB
    assert settings.max_delete_ratio == 0.3
    assert settings.delete_guard_min_files == 5
    assert config.openwebui.create_missing_groups is True


def test_source_overrides_defaults(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0].update(
        {
            "include": ["*.pdf"],
            "max_file_size": "1gb",
            "max_delete_ratio": 0.5,
            "delete_guard_min_files": 0,
        }
    )
    config = parse_config(valid_data)

    overridden = config.settings_for(config.sources[0])
    assert overridden.include == ["*.pdf"]
    assert overridden.max_file_size == 1024**3
    assert overridden.max_delete_ratio == 0.5
    assert overridden.delete_guard_min_files == 0

    inherited = config.settings_for(config.sources[1])
    assert inherited.include == ["*.pdf", "*.docx"]
    assert inherited.max_file_size == 50 * 1024**2
    assert inherited.max_delete_ratio == 0.3


def test_max_delete_ratio_zero_is_kept_as_override(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["max_delete_ratio"] = 0
    config = parse_config(valid_data)
    assert config.settings_for(config.sources[0]).max_delete_ratio == 0.0


def test_strings_are_trimmed(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["name"] = "  Vertrieb – Handbuch  "
    config = parse_config(valid_data)
    assert config.sources[0].name == "Vertrieb – Handbuch"


# --------------------------------------------------------------------------- #
# Schema-Fehler
# --------------------------------------------------------------------------- #


def test_not_a_mapping() -> None:
    assert_error(["a", "b"], "YAML-Dokument mit Schlüsseln")
    assert_error(None, "YAML-Dokument mit Schlüsseln")


def test_missing_required_fields(valid_data: dict[str, Any]) -> None:
    del valid_data["openwebui"]["url"]
    del valid_data["sources"][1]["read_groups"]
    assert_error(
        valid_data,
        "openwebui.url: Pflichtfeld fehlt",
        "sources[1].read_groups: Pflichtfeld fehlt",
    )


def test_unknown_key_is_rejected(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["read_group"] = ["Tippfehler"]
    assert_error(valid_data, "sources[0].read_group: Unbekannter Schlüssel")


def test_empty_sources(valid_data: dict[str, Any]) -> None:
    valid_data["sources"] = []
    assert_error(valid_data, "sources: Darf nicht leer sein")


def test_empty_read_groups(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["read_groups"] = []
    assert_error(valid_data, "sources[0].read_groups: Darf nicht leer sein")


def test_duplicate_read_group(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["read_groups"] = ["OWUI-KB-Vertrieb", "owui-kb-vertrieb"]
    assert_error(valid_data, "ist doppelt eingetragen")


def test_unknown_mode(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["mode"] = "recursive"
    assert_error(valid_data, "sources[0].mode: Erlaubt sind 'folder' oder 'subfolders'")


@pytest.mark.parametrize("url", ["openwebui.local", "ftp://openwebui.local"])
def test_invalid_url(valid_data: dict[str, Any], url: str) -> None:
    valid_data["openwebui"]["url"] = url
    assert_error(valid_data, "openwebui.url:")


@pytest.mark.parametrize("ratio", [-0.1, 1.5])
def test_delete_ratio_out_of_range(valid_data: dict[str, Any], ratio: float) -> None:
    valid_data["defaults"]["max_delete_ratio"] = ratio
    assert_error(valid_data, "defaults.max_delete_ratio:")


def test_invalid_size(valid_data: dict[str, Any]) -> None:
    valid_data["defaults"]["max_file_size"] = "50 Megabyte"
    assert_error(valid_data, "defaults.max_file_size: Ungültige Größe")


def test_all_errors_are_reported_at_once(valid_data: dict[str, Any]) -> None:
    del valid_data["openwebui"]["api_key_file"]
    valid_data["sources"][0]["mode"] = "x"
    valid_data["sources"][1]["path"] = "relativ"
    assert len(errors_of(valid_data)) == 3


# --------------------------------------------------------------------------- #
# Pfade
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    "path",
    [r"\\fs01\Share", r"\\fs01\Share\Ordner", "//fs01/Share/Ordner", r"D:\Daten\KB", "/srv/kb"],
)
def test_accepted_paths(valid_data: dict[str, Any], path: str) -> None:
    valid_data["sources"] = [valid_data["sources"][0]]
    valid_data["sources"][0]["path"] = path
    parse_config(valid_data)


@pytest.mark.parametrize(
    ("path", "message"),
    [
        (r"Vertrieb\Handbuch", "Pfad muss absolut sein"),
        (r"\\fs01", "UNC-Pfad braucht mindestens Server und Freigabe"),
        (r"\\fs01\Share\..\Anderes", "Pfad darf keine '.'- oder '..'-Bestandteile"),
    ],
)
def test_rejected_paths(valid_data: dict[str, Any], path: str, message: str) -> None:
    valid_data["sources"][0]["path"] = path
    assert_error(valid_data, f"sources[0].path: {message}")


# --------------------------------------------------------------------------- #
# Namensschema und Modi
# --------------------------------------------------------------------------- #


def test_subfolders_name_needs_placeholder(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][1]["name"] = "Technik"
    assert_error(
        valid_data, "sources[1]: Im Modus 'subfolders' muss der Name {subfolder} enthalten"
    )


def test_folder_name_must_not_use_placeholder(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["name"] = "Vertrieb – {subfolder}"
    assert_error(valid_data, "sources[0]: {subfolder} ist nur im Modus 'subfolders' erlaubt")


def test_unknown_placeholder(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][1]["name"] = "{bereich} – {subfolder}"
    assert_error(valid_data, "Unbekannter Platzhalter im Namen: {bereich}")


def test_exclude_only_in_subfolders_mode(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["exclude"] = ["Alt"]
    assert_error(valid_data, "'exclude' gilt nur im Modus 'subfolders'")


def test_collection_name(valid_data: dict[str, Any]) -> None:
    folder, subfolders = parse_config(valid_data).sources
    assert folder.collection_name() == "Vertrieb – Handbuch"
    assert subfolders.collection_name("Anlage-A") == "Technik – Anlage-A"
    # Klammern im Ordnernamen werden nicht als Platzhalter ausgewertet
    assert subfolders.collection_name("{x}") == "Technik – {x}"
    with pytest.raises(ValueError, match="Unterordnername"):
        subfolders.collection_name()


@pytest.mark.parametrize(
    ("subfolder", "excluded"),
    [("_Archiv", True), ("_archiv", True), ("VORLAGEN", True), ("Anlage-A", False)],
)
def test_is_excluded(valid_data: dict[str, Any], subfolder: str, excluded: bool) -> None:
    source = parse_config(valid_data).sources[1]
    assert source.is_excluded(subfolder) is excluded


def test_is_excluded_with_wildcard(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][1]["exclude"] = ["_*", "Alt?"]
    source = parse_config(valid_data).sources[1]
    assert source.is_excluded("_Entwurf")
    assert source.is_excluded("Alt1")
    assert not source.is_excluded("Alt10")


# --------------------------------------------------------------------------- #
# Eindeutigkeit und Überschneidungen
# --------------------------------------------------------------------------- #


def test_duplicate_names_case_insensitive(valid_data: dict[str, Any]) -> None:
    valid_data["sources"].append(
        {
            "name": "VERTRIEB – HANDBUCH",
            "path": r"\\fs01\Vertrieb\Anderes",
            "mode": "folder",
            "read_groups": ["G"],
        }
    )
    assert_error(valid_data, "sources[2]: Name 'VERTRIEB – HANDBUCH' ist bereits in sources[0]")


def test_same_folder_twice(valid_data: dict[str, Any]) -> None:
    valid_data["sources"].append(
        {
            "name": "Zweiter Eintrag",
            "path": "//FS01/vertrieb/handbuch/",
            "mode": "folder",
            "read_groups": ["G"],
        }
    )
    assert_error(
        valid_data, "sources[2]: Ordner '//FS01/vertrieb/handbuch/' ist bereits in sources[0]"
    )


def test_folder_inside_subfolders_entry(valid_data: dict[str, Any]) -> None:
    valid_data["sources"].insert(
        0,
        {
            "name": "Anlage A extra",
            "path": r"\\fs01\Technik\Doku\Anlage-A",
            "mode": "folder",
            "read_groups": ["G"],
        },
    )
    assert_error(valid_data, "sources[0]: Ordner", "liegt innerhalb von sources[2]")


def test_sibling_with_common_prefix_is_no_overlap(valid_data: dict[str, Any]) -> None:
    valid_data["sources"].append(
        {
            "name": "Handbuch alt",
            "path": r"\\fs01\Vertrieb\Handbuch-Alt",
            "mode": "folder",
            "read_groups": ["G"],
        }
    )
    parse_config(valid_data)


# --------------------------------------------------------------------------- #
# Hilfsfunktionen
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize(
    ("path", "key"),
    [
        (r"\\fs01\Vertrieb\Handbuch", r"\\fs01\vertrieb\handbuch"),
        ("\\\\FS01\\Vertrieb\\Handbuch\\", r"\\fs01\vertrieb\handbuch"),
        ("//fs01/Vertrieb//Handbuch/", r"\\fs01\vertrieb\handbuch"),
        (r"  D:\Daten\\KB\  ", r"d:\daten\kb"),
        ("/", "\\"),
    ],
)
def test_source_key(path: str, key: str) -> None:
    assert source_key(path) == key


def test_is_same_or_inside() -> None:
    assert is_same_or_inside(r"\\fs\a\b", r"\\fs\a")
    assert is_same_or_inside(r"\\fs\a", r"\\fs\a")
    assert not is_same_or_inside(r"\\fs\ab", r"\\fs\a")
    assert not is_same_or_inside(r"\\fs\a", r"\\fs\a\b")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("50mb", 50 * 1024**2),
        ("50 MB", 50 * 1024**2),
        ("1.5gb", int(1.5 * 1024**3)),
        ("512kb", 512 * 1024),
        ("100", 100),
        ("100b", 100),
        (2048, 2048),
    ],
)
def test_parse_size(value: str | int, expected: int) -> None:
    assert parse_size(value) == expected


@pytest.mark.parametrize("value", ["", "mb", "-1mb", "0", "1tb", True])
def test_parse_size_invalid(value: str | int) -> None:
    with pytest.raises(ValueError, match="Größe"):
        parse_size(value)


# --------------------------------------------------------------------------- #
# Datei laden
# --------------------------------------------------------------------------- #


def test_load_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="nicht gefunden"):
        load_config(tmp_path / "fehlt.yaml")


def test_load_invalid_yaml(tmp_path: Path) -> None:
    file = tmp_path / "config.yaml"
    file.write_text("sources: [\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML-Fehler"):
        load_config(file)


def test_load_rejects_duplicate_keys(tmp_path: Path) -> None:
    file = tmp_path / "config.yaml"
    file.write_text("openwebui: {}\nopenwebui: {}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="'openwebui' ist doppelt vorhanden"):
        load_config(file)


def test_load_utf8_with_bom(tmp_path: Path) -> None:
    file = tmp_path / "config.yaml"
    text = (REPO_ROOT / "config.example.yaml").read_text(encoding="utf-8")
    file.write_bytes("\ufeff".encode() + text.encode("utf-8"))
    assert load_config(file).sources[0].name == "Vertrieb – Handbuch"


def test_load_does_not_execute_yaml_tags(tmp_path: Path) -> None:
    file = tmp_path / "config.yaml"
    file.write_text("x: !!python/object/apply:os.system ['echo boom']\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="YAML-Fehler"):
        load_config(file)


def test_empty_include_list_is_rejected(valid_data: dict[str, Any]) -> None:
    valid_data["sources"][0]["include"] = []
    assert_error(valid_data, "sources[0].include: Leere Liste würde alle Dateien ausschließen")


@pytest.mark.parametrize(
    ("include", "path", "expected"),
    [
        (None, "irgendwas.exe", True),
        (["*.pdf"], "Bericht.PDF", True),
        (["*.pdf"], "Ordner/Unterordner/bericht.pdf", True),
        (["*.pdf"], "bericht.pdf.exe", False),
        (["*.PDF", "*.docx"], "a/b.Docx", True),
        (["Handbuch/*.md"], "handbuch/kapitel.md", True),
        (["Handbuch/*.md"], "andere/kapitel.md", False),
        (["Handbuch\\*.md"], "Handbuch/kapitel.md", True),
    ],
)
def test_include_whitelist(include: list[str] | None, path: str, expected: bool) -> None:
    settings = SyncSettings(
        include=include, max_file_size=1, max_delete_ratio=0.3, delete_guard_min_files=5
    )
    assert settings.is_included(path) is expected


def test_find_source_ignores_case(valid_data: dict[str, Any]) -> None:
    config = parse_config(valid_data)
    assert config.find_source("vertrieb – handbuch") is config.sources[0]
    assert config.find_source("gibt es nicht") is None


def test_unknown_bool_value(valid_data: dict[str, Any]) -> None:
    valid_data["openwebui"]["create_missing_groups"] = "vielleicht"
    assert_error(valid_data, "openwebui.create_missing_groups: true oder false erwartet")
