"""config.yaml laden und prüfen.

Die Prüfung soll Fehler finden, bevor der Lauf irgendetwas in Open WebUI anfasst:
Schema und Pflichtfelder, unbekannte Schlüssel (Tippfehler), doppelte Namen und
sich überschneidende Quellordner. Was sich nur zur Laufzeit klären lässt
(Erreichbarkeit der Shares, Existenz der Gruppen), prüft diese Datei nicht.
"""

from __future__ import annotations

import fnmatch
import re
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Self

import yaml
from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

SUBFOLDER_PLACEHOLDER = "{subfolder}"

_SIZE_UNITS = {"b": 1, "kb": 1024, "mb": 1024**2, "gb": 1024**3}
_SIZE_PATTERN = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(b|kb|mb|gb)?\s*$", re.IGNORECASE)
_PLACEHOLDER_PATTERN = re.compile(r"\{[^{}]*\}")
_DRIVE_PATTERN = re.compile(r"^[A-Za-z]:\\")

NonEmptyStr = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class ConfigError(Exception):
    """Die Konfiguration ist nicht lesbar oder ungültig. Enthält alle gefundenen Fehler."""

    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("\n".join(errors))


class Mode(StrEnum):
    FOLDER = "folder"
    SUBFOLDERS = "subfolders"


# --------------------------------------------------------------------------- #
# Hilfsfunktionen
# --------------------------------------------------------------------------- #


def source_key(path: str) -> str:
    r"""Stabiler Schlüssel eines Quellordners.

    Normalisierter Pfad: klein geschrieben, ``/`` als ``\``, doppelte Trenner
    zusammengefasst, ohne abschließenden Backslash. ``\\fs01\Vertrieb\Handbuch\``
    und ``\\FS01\vertrieb\handbuch`` ergeben denselben Schlüssel.
    """
    p = path.strip().replace("/", "\\")
    prefix = "\\\\" if p.startswith("\\\\") else ""
    body = re.sub(r"\\+", r"\\", p[len(prefix) :])
    if len(body) > 1:
        body = body.rstrip("\\")
    return (prefix + body).lower()


def is_same_or_inside(inner: str, outer: str) -> bool:
    """True, wenn ``inner`` derselbe Ordner wie ``outer`` ist oder darin liegt (Schlüssel)."""
    return inner == outer or inner.startswith(outer.rstrip("\\") + "\\")


def parse_size(value: str | int) -> int:
    """Größenangabe in Bytes umrechnen (``50mb``, ``1.5gb``, ``512kb`` oder Zahl in Bytes).

    Gleiche Einheiten wie oikb (Basis 1024), damit der Wert unverändert weitergereicht
    werden kann.
    """
    if isinstance(value, bool):
        raise ValueError("Größe muss eine Zahl oder Angabe wie '50mb' sein")
    if isinstance(value, int):
        size = value
    else:
        match = _SIZE_PATTERN.match(value)
        if not match:
            raise ValueError(
                f"Ungültige Größe {value!r}, erwartet z. B. '50mb', '1gb', '512kb' oder Bytes"
            )
        number, unit = match.groups()
        size = int(float(number) * _SIZE_UNITS[(unit or "b").lower()])
    if size <= 0:
        raise ValueError("Größe muss größer als 0 sein")
    return size


# --------------------------------------------------------------------------- #
# Schema
# --------------------------------------------------------------------------- #


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class OpenWebUISettings(_Strict):
    url: AnyHttpUrl
    api_key_file: NonEmptyStr
    create_missing_groups: bool = True
    """Fehlende Lesegruppen in Open WebUI anlegen (siehe docs/architecture.md, „Gruppen“)."""
    timeout: float = Field(default=120.0, gt=0)
    """Zeitlimit je API-Aufruf in Sekunden."""


DEFAULT_MAX_FILE_SIZE = 1024**3
"""Vorgabe für ``max_file_size``: 1 GB, also praktisch ohne Grenze."""


class RuntimeSettings(_Strict):
    """Ablageorte für Zustand, Sperrdatei und Logs. Ohne Angabe gelten die Standardorte."""

    state_dir: NonEmptyStr | None = None
    log_dir: NonEmptyStr | None = None


def _check_include(value: list[str] | None) -> list[str] | None:
    if value is not None and not value:
        raise ValueError(
            "Leere Liste würde alle Dateien ausschließen; ohne Angabe gelten alle Dateitypen"
        )
    return value


def _check_ignore(value: list[str] | None) -> list[str] | None:
    for pattern in value or []:
        if pattern.strip("/\\*?") == "":
            raise ValueError(f"Ausschlussmuster {pattern!r} würde alle Dateien ausschließen")
    return value


def _check_subfolder_names(value: list[str]) -> list[str]:
    seen: set[str] = set()
    for name in value:
        if any(c in name for c in "\\/*?"):
            raise ValueError(
                f"Unterordner {name!r}: nur der Name eines Unterordners der 1. Ebene, "
                "ohne Pfad und ohne Platzhalter"
            )
        if name.lower() in seen:
            raise ValueError(f"Unterordner {name!r} ist doppelt eingetragen")
        seen.add(name.lower())
    return value


def _matches_any(text: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(text, p.lower().replace("\\", "/")) for p in patterns)


class SyncDefaults(_Strict):
    """Vorgaben für alle Einträge; jeder Eintrag kann sie einzeln überschreiben.

    ``include`` ist eine Positivliste (Whitelist) von Dateimustern wie ``*.pdf``.
    Ohne Angabe werden alle Dateitypen übertragen. ``max_file_size`` ist
    standardmäßig sehr hoch (1 GB) und greift damit praktisch nicht.
    """

    include: list[NonEmptyStr] | None = None
    ignore: list[NonEmptyStr] | None = None
    """Ausschlussliste für Ordner- und Dateinamen (z. B. ``_Archiv``, ``*.tmp``)."""
    max_file_size: int = DEFAULT_MAX_FILE_SIZE
    max_delete_ratio: float = Field(default=0.3, ge=0.0, le=1.0)
    delete_guard_min_files: int = Field(default=5, ge=0)

    @field_validator("max_file_size", mode="before")
    @classmethod
    def _parse_size(cls, value: Any) -> Any:
        return None if value is None else parse_size(value)

    @field_validator("include")
    @classmethod
    def _include_not_empty(cls, value: list[str] | None) -> list[str] | None:
        return _check_include(value)

    @field_validator("ignore")
    @classmethod
    def _ignore_not_everything(cls, value: list[str] | None) -> list[str] | None:
        return _check_ignore(value)


class Hooks(_Strict):
    """Befehle vor und nach der Replikation eines Eintrags (nur vom Admin gepflegt).

    Die Befehle laufen unter dem Dienstkonto des Syncs, mit ``cmd /c`` unter
    Windows bzw. ``/bin/sh -c`` sonst. Scheitert ``before`` (Exit-Code ungleich 0
    oder Zeitlimit), wird der Eintrag übersprungen und nichts als verwaist markiert.
    """

    before: NonEmptyStr | None = None
    after: NonEmptyStr | None = None
    timeout: int = Field(default=600, gt=0)
    """Zeitlimit je Befehl in Sekunden."""


class Source(_Strict):
    name: NonEmptyStr
    path: NonEmptyStr
    mode: Mode
    read_groups: Annotated[list[NonEmptyStr], Field(min_length=1)]
    write_groups: list[NonEmptyStr] = Field(default_factory=list)
    """Gruppen mit Lese- und Schreibrecht an den Sammlungen (z. B. zum Ansehen der
    eingelesenen Dateien in Open WebUI). Änderungen dort überschreibt der nächste Lauf."""
    exclude: list[NonEmptyStr] = Field(default_factory=list)
    disabled_subfolders: list[NonEmptyStr] = Field(default_factory=list)
    """Ausgeschaltete Unterordner der 1. Ebene (im Portal gepflegt).

    Modus ``subfolders``: wie ``exclude``, der Unterordner wird keine Sammlung.
    Modus ``folder``: der Unterordner wird aus der einen Sammlung herausgefiltert.
    """
    description: NonEmptyStr | None = None
    model_template: NonEmptyStr | None = None
    """ID eines Modells in Open WebUI, nach dessen Vorbild je Sammlung ein eigenes Modell
    mit der Sammlung als Wissen angelegt wird (danach pflegt der Sync nur Wissen und Rechte)."""
    hooks: Hooks | None = None
    adopt: NonEmptyStr | dict[NonEmptyStr, NonEmptyStr] | None = None
    """Vorhandene, von Hand angelegte Sammlung übernehmen (ID aus Open WebUI).

    Modus ``folder``: eine ID. Modus ``subfolders``: Zuordnung Unterordnername → ID.
    """

    # optionale Überschreibungen der Vorgaben
    include: list[NonEmptyStr] | None = None
    ignore: list[NonEmptyStr] | None = None
    max_file_size: int | None = None
    max_delete_ratio: float | None = Field(default=None, ge=0.0, le=1.0)
    delete_guard_min_files: int | None = Field(default=None, ge=0)

    @field_validator("max_file_size", mode="before")
    @classmethod
    def _parse_size(cls, value: Any) -> Any:
        return None if value is None else parse_size(value)

    @field_validator("include")
    @classmethod
    def _include_not_empty(cls, value: list[str] | None) -> list[str] | None:
        return _check_include(value)

    @field_validator("ignore")
    @classmethod
    def _ignore_not_everything(cls, value: list[str] | None) -> list[str] | None:
        return _check_ignore(value)

    @field_validator("disabled_subfolders")
    @classmethod
    def _check_disabled(cls, value: list[str]) -> list[str]:
        return _check_subfolder_names(value)

    @field_validator("path")
    @classmethod
    def _check_path(cls, value: str) -> str:
        unc = value.startswith(("\\\\", "//"))
        if not (unc or _DRIVE_PATTERN.match(value) or value.startswith("/")):
            raise ValueError(
                "Pfad muss absolut sein (UNC-Pfad wie \\\\server\\share\\ordner oder Laufwerkspfad)"
            )
        parts = [p for p in re.split(r"[\\/]+", value) if p]
        if unc and len(parts) < 2:
            raise ValueError("UNC-Pfad braucht mindestens Server und Freigabe (\\\\server\\share)")
        if any(p in (".", "..") for p in parts):
            raise ValueError("Pfad darf keine '.'- oder '..'-Bestandteile enthalten")
        return value

    @field_validator("read_groups", "write_groups")
    @classmethod
    def _unique_groups(cls, value: list[str]) -> list[str]:
        seen: set[str] = set()
        for group in value:
            if group.lower() in seen:
                raise ValueError(f"Gruppe {group!r} ist doppelt eingetragen")
            seen.add(group.lower())
        return value

    @model_validator(mode="after")
    def _check_mode_rules(self) -> Self:
        placeholders = set(_PLACEHOLDER_PATTERN.findall(self.name))
        unknown = placeholders - {SUBFOLDER_PLACEHOLDER}
        if unknown:
            raise ValueError(
                f"Unbekannter Platzhalter im Namen: {', '.join(sorted(unknown))} "
                f"(erlaubt ist nur {SUBFOLDER_PLACEHOLDER} im Modus 'subfolders')"
            )
        if self.mode is Mode.SUBFOLDERS and SUBFOLDER_PLACEHOLDER not in placeholders:
            raise ValueError(
                f"Im Modus 'subfolders' muss der Name {SUBFOLDER_PLACEHOLDER} enthalten, "
                "sonst bekämen alle Unterordner denselben Sammlungsnamen"
            )
        if self.mode is Mode.FOLDER:
            if placeholders:
                raise ValueError(f"{SUBFOLDER_PLACEHOLDER} ist nur im Modus 'subfolders' erlaubt")
            if self.exclude:
                raise ValueError(
                    "'exclude' gilt nur im Modus 'subfolders'. Einzelne Dateien im "
                    "Ordner lassen sich über eine .oikbignore-Datei ausschließen"
                )
            if isinstance(self.adopt, dict):
                raise ValueError(
                    "'adopt' ist im Modus 'folder' die ID einer Sammlung, keine Zuordnung"
                )
        if self.mode is Mode.SUBFOLDERS and isinstance(self.adopt, str):
            raise ValueError(
                "'adopt' ist im Modus 'subfolders' eine Zuordnung Unterordner → Sammlungs-ID, "
                'z. B. adopt: {"Anlage-A": "<ID>"}'
            )
        if isinstance(self.adopt, dict):
            lowered = [k.lower() for k in self.adopt]
            if len(set(lowered)) != len(lowered):
                raise ValueError("'adopt' nennt einen Unterordner mehrfach")
        return self

    @property
    def all_groups(self) -> list[str]:
        """Lese- und Schreibgruppen, jede einmal (ohne Groß-/Kleinschreibung)."""
        seen = {g.lower() for g in self.read_groups}
        return [*self.read_groups, *(g for g in self.write_groups if g.lower() not in seen)]

    def adopt_ids(self) -> list[str]:
        if self.adopt is None:
            return []
        return [self.adopt] if isinstance(self.adopt, str) else list(self.adopt.values())

    def adopt_for(self, subfolder: str | None = None) -> str | None:
        """Zu übernehmende Sammlungs-ID für diesen Ordner (Unterordner ohne Groß-/Klein)."""
        if self.adopt is None or isinstance(self.adopt, str):
            return self.adopt
        if subfolder is None:
            return None
        return next((v for k, v in self.adopt.items() if k.lower() == subfolder.lower()), None)

    @property
    def key(self) -> str:
        return source_key(self.path)

    def collection_name(self, subfolder: str | None = None) -> str:
        """Anzeigename der Sammlung; im Modus ``subfolders`` mit dem Ordnernamen."""
        if self.mode is Mode.SUBFOLDERS:
            if subfolder is None:
                raise ValueError("Im Modus 'subfolders' wird der Unterordnername benötigt")
            return self.name.replace(SUBFOLDER_PLACEHOLDER, subfolder)
        return self.name

    def is_excluded(self, subfolder: str) -> bool:
        """True, wenn der Unterordner über ``exclude`` ausgeschlossen ist.

        Vergleich ohne Groß-/Kleinschreibung wie unter Windows; Platzhalter
        (``*``, ``?``) sind erlaubt.
        """
        name = subfolder.lower()
        if any(d.lower() == name for d in self.disabled_subfolders):
            return True
        return any(fnmatch.fnmatchcase(name, pattern.lower()) for pattern in self.exclude)


class SyncSettings(_Strict):
    """Für einen Eintrag wirksame Einstellungen (Vorgaben plus Überschreibungen)."""

    include: list[str] | None
    max_file_size: int
    max_delete_ratio: float
    delete_guard_min_files: int
    ignore: list[str] = Field(default_factory=list)
    disabled_subfolders: list[str] = Field(default_factory=list)
    """Nur im Modus ``folder``: Unterordner der 1. Ebene, die herausgefiltert werden."""

    def is_ignored(self, relative_path: str) -> bool:
        """True, wenn die Datei über die Ausschlussliste oder einen ausgeschalteten
        Unterordner wegfällt.

        Muster ohne ``/`` gelten für **jeden** Bestandteil des Pfads, also für
        Ordner- und Dateinamen (``_Archiv`` schließt den ganzen Ordner aus,
        ``*.tmp`` die Dateien). Ein ``/`` am Ende beschränkt ein Muster auf Ordner
        (``*_flat/``). Muster mit ``/`` gelten für den Pfad relativ zum
        Quellordner, auch für einen Ordner darin (``Handbuch/alt`` schließt alles
        darunter aus). Vergleich ohne Groß-/Kleinschreibung.
        """
        return self._ignored(relative_path, is_dir=False)

    def is_dir_ignored(self, relative_dir: str) -> bool:
        """Wie ``is_ignored``, für einen Ordner (relativ zum Quellordner).

        Ein ausgeschlossener Ordner wird gar nicht erst eingelesen.
        """
        return self._ignored(relative_dir, is_dir=True)

    def _ignored(self, relative_path: str, *, is_dir: bool) -> bool:
        path = relative_path.lower().replace("\\", "/").strip("/")
        parts = path.split("/")
        in_subfolder = is_dir or len(parts) > 1
        if in_subfolder and any(parts[0] == d.lower() for d in self.disabled_subfolders):
            return True
        patterns = [p.replace("\\", "/") for p in self.ignore]
        names = [p for p in patterns if "/" not in p]
        # „Name/“ (Schrägstrich am Ende) gilt nur für Ordner, nicht für Dateien
        dir_names = [
            p.rstrip("/") for p in patterns if p.endswith("/") and "/" not in p.rstrip("/")
        ]
        paths = [p.rstrip("/") for p in patterns if "/" in p.rstrip("/")]
        prefixes = ["/".join(parts[: i + 1]) for i in range(len(parts))]
        dirs = parts if is_dir else parts[:-1]
        return (
            any(_matches_any(part, names) for part in parts)
            or any(_matches_any(d, dir_names) for d in dirs)
            or any(_matches_any(prefix, paths) for prefix in prefixes)
        )

    def is_included(self, relative_path: str) -> bool:
        """True, wenn die Datei laut Positivliste ``include`` übertragen wird.

        Vergleich ohne Groß-/Kleinschreibung (``*.pdf`` trifft auch ``Bericht.PDF``).
        Muster ohne ``/`` gelten für den Dateinamen, Muster mit ``/`` für den Pfad
        relativ zum Quellordner (mit ``/`` als Trenner).
        """
        if self.include is None:
            return True
        path = relative_path.lower()
        name = path.rsplit("/", 1)[-1]
        for pattern in self.include:
            pat = pattern.lower().replace("\\", "/")
            if fnmatch.fnmatchcase(path if "/" in pat else name, pat):
                return True
        return False


class PortalSettings(_Strict):
    """Bereiche aus dem Self-Service-Portal (siehe docs/portal.md)."""

    database: NonEmptyStr
    """Pfad der SQLite-Datei des Portals, z. B. ``C:\\ProgramData\\owui-folder-sync\\portal.db``."""


class Config(_Strict):
    openwebui: OpenWebUISettings
    runtime: RuntimeSettings = Field(default_factory=RuntimeSettings)
    defaults: SyncDefaults = Field(default_factory=SyncDefaults)
    portal: PortalSettings | None = None
    sources: list[Source] = Field(default_factory=list)

    @field_validator("sources")
    @classmethod
    def _sources_or_portal(cls, value: list[Source], info: ValidationInfo) -> list[Source]:
        if not value and info.data.get("portal") is None:
            raise ValueError("Darf nicht leer sein (außer die Bereiche kommen aus 'portal')")
        return value

    @model_validator(mode="after")
    def _check_sources(self) -> Self:
        errors: list[str] = []

        names: dict[str, int] = {}
        for i, src in enumerate(self.sources):
            other = names.setdefault(src.name.lower(), i)
            if other != i:
                errors.append(
                    f"sources[{i}]: Name {src.name!r} ist bereits in sources[{other}] vergeben"
                )

        for i, a in enumerate(self.sources):
            for j in range(i + 1, len(self.sources)):
                b = self.sources[j]
                if a.key == b.key:
                    errors.append(
                        f"sources[{j}]: Ordner {b.path!r} ist bereits in sources[{i}] eingetragen"
                    )
                elif is_same_or_inside(b.key, a.key) or is_same_or_inside(a.key, b.key):
                    inner, outer = (j, i) if is_same_or_inside(b.key, a.key) else (i, j)
                    errors.append(
                        f"sources[{inner}]: Ordner {self.sources[inner].path!r} liegt innerhalb "
                        f"von sources[{outer}] ({self.sources[outer].path!r}); ein Ordner darf "
                        "nur von einem Eintrag erfasst werden"
                    )

        adopt_seen: dict[str, int] = {}
        for i, src in enumerate(self.sources):
            for kb_id in src.adopt_ids():
                other = adopt_seen.setdefault(kb_id, i)
                if other != i or src.adopt_ids().count(kb_id) > 1:
                    errors.append(
                        f"sources[{i}]: Sammlung {kb_id!r} soll mehrfach übernommen werden"
                    )

        if errors:
            raise ValueError("\n".join(dict.fromkeys(errors)))
        return self

    def settings_for(self, source: Source) -> SyncSettings:
        d = self.defaults
        return SyncSettings(
            include=source.include if source.include is not None else d.include,
            max_file_size=(
                source.max_file_size if source.max_file_size is not None else d.max_file_size
            ),
            max_delete_ratio=(
                source.max_delete_ratio
                if source.max_delete_ratio is not None
                else d.max_delete_ratio
            ),
            delete_guard_min_files=(
                source.delete_guard_min_files
                if source.delete_guard_min_files is not None
                else d.delete_guard_min_files
            ),
            ignore=(source.ignore if source.ignore is not None else d.ignore) or [],
            disabled_subfolders=(source.disabled_subfolders if source.mode is Mode.FOLDER else []),
        )

    def find_source(self, name: str) -> Source | None:
        """Eintrag mit diesem Namen (ohne Groß-/Kleinschreibung)."""
        return next((s for s in self.sources if s.name.lower() == name.lower()), None)


def merge_sources(config: Config, extra: list[tuple[str, Source]]) -> tuple[Config, list[str]]:
    """Weitere Einträge (z. B. Bereiche aus dem Portal) zu ``config`` hinzufügen.

    Jeder Eintrag wird einzeln gegen die bereits angenommenen geprüft (Name,
    überlappende Ordner, ``adopt``). Ein fehlerhafter Eintrag wird verworfen und
    gemeldet; die übrigen bleiben gültig. ``extra`` enthält Paare (Bezeichnung, Eintrag).
    """
    accepted = list(config.sources)
    errors: list[str] = []
    for label, src in extra:
        problem = None
        for other in accepted:
            if other.name.lower() == src.name.lower():
                problem = f"Name {src.name!r} ist bereits vergeben"
            elif other.key == src.key:
                problem = f"Ordner {src.path!r} ist bereits in {other.name!r} eingetragen"
            elif is_same_or_inside(src.key, other.key) or is_same_or_inside(other.key, src.key):
                problem = (
                    f"Ordner {src.path!r} überschneidet sich mit {other.name!r} "
                    f"({other.path!r}); ein Ordner darf nur von einem Eintrag erfasst werden"
                )
            elif set(src.adopt_ids()) & set(other.adopt_ids()):
                problem = f"Eine Sammlung aus 'adopt' wird bereits von {other.name!r} übernommen"
            if problem:
                break
        if problem:
            errors.append(f"{label}: {problem}")
        else:
            accepted.append(src)
    return config.model_copy(update={"sources": accepted}), errors


# --------------------------------------------------------------------------- #
# Laden
# --------------------------------------------------------------------------- #


class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader, der doppelte Schlüssel ablehnt statt sie still zu überschreiben."""


def _construct_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"Schlüssel {key!r} ist doppelt vorhanden", key_node.start_mark
            )
        seen.add(key)
    return loader.construct_mapping(node)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG,
    _construct_mapping,
)

_MESSAGES = {
    "missing": "Pflichtfeld fehlt",
    "extra_forbidden": "Unbekannter Schlüssel (Tippfehler?)",
    "string_type": "Text erwartet",
    "list_type": "Liste erwartet",
    "float_parsing": "Zahl erwartet",
    "float_type": "Zahl erwartet",
    "enum": "Erlaubt sind 'folder' oder 'subfolders'",
    "too_short": "Darf nicht leer sein",
    "string_too_short": "Darf nicht leer sein",
    "greater_than_equal": "Muss mindestens 0 sein",
    "less_than_equal": "Darf höchstens 1 sein (1 = 100 %)",
    "url_parsing": "Ungültige URL",
    "url_scheme": "URL muss mit http:// oder https:// beginnen",
    "model_type": "Abschnitt mit Schlüsseln erwartet",
    "bool_parsing": "true oder false erwartet",
    "bool_type": "true oder false erwartet",
    "int_parsing": "Ganze Zahl erwartet",
    "int_type": "Ganze Zahl erwartet",
    "greater_than": "Muss größer als 0 sein",
}


def _format_location(loc: tuple[int | str, ...]) -> str:
    out = ""
    for part in loc:
        out += f"[{part}]" if isinstance(part, int) else (f".{part}" if out else str(part))
    return out


def _format_errors(exc: ValidationError) -> list[str]:
    messages: list[str] = []
    for err in exc.errors(include_url=False):
        if err["type"] == "value_error":
            # Eigene Prüfungen: Text steht in der Exception, ohne Pydantic-Präfix.
            text = str(err["ctx"]["error"]) if "ctx" in err else err["msg"]
        else:
            text = _MESSAGES.get(err["type"], err["msg"])
        location = _format_location(err["loc"])
        for line in text.splitlines():
            # Fehler aus Config._check_sources tragen ihre Position bereits selbst.
            messages.append(
                line if line.startswith("sources[") or not location else f"{location}: {line}"
            )
    return messages


def parse_config(data: Any) -> Config:
    """Bereits eingelesene YAML-Daten prüfen und in ein ``Config``-Objekt umwandeln."""
    if not isinstance(data, dict):
        raise ConfigError(["Die Konfiguration muss ein YAML-Dokument mit Schlüsseln sein"])
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        raise ConfigError(_format_errors(exc)) from exc


def load_config(path: str | Path) -> Config:
    """``config.yaml`` lesen und prüfen. Wirft ``ConfigError`` mit allen gefundenen Fehlern."""
    file = Path(path)
    try:
        text = file.read_text(encoding="utf-8-sig")  # -sig: BOM aus Windows-Editoren
    except FileNotFoundError:
        raise ConfigError([f"Konfigurationsdatei nicht gefunden: {file}"]) from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError([f"Konfigurationsdatei nicht lesbar: {file}: {exc}"]) from exc
    try:
        data = yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader-Unterklasse
    except yaml.YAMLError as exc:
        raise ConfigError([f"YAML-Fehler in {file}: {exc}"]) from exc
    return parse_config(data)
