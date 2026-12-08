"""oikb je Sammlung aufrufen: einlesen, filtern, Probelauf, Löschschutz, Sync.

Der Quellordner wird **einmal** eingelesen. Dieselbe Dateiliste dient für den
Probelauf (Löschschutz) und für den eigentlichen Sync, damit beide garantiert
vom selben Stand ausgehen.
"""

from __future__ import annotations

import logging
import os
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from oikb.client import OikbClient
from oikb.connectors import BaseConnector, ManifestEntry
from oikb.connectors.filesystem import FilesystemConnector

from owui_folder_sync.config import SyncSettings

log = logging.getLogger(__name__)

OIKB_CONFIG_ENV = "OIKB_CONFIG_DIR"


class _FilteringConnector(FilesystemConnector):  # type: ignore[misc]
    """oikb-Connector, der ausgeschlossene Ordner gar nicht erst betritt.

    Spart das Einlesen (Prüfsummen) und verhindert, dass eine nicht lesbare Datei
    in einem ausgeschlossenen Ordner die ganze Sammlung sperrt. Nutzt die interne
    Methode ``_walk`` von oikb, die sich für Unterordner selbst aufruft; beim
    Anheben des oikb-Pins mit dem Integrationstest prüfen.
    """

    def __init__(self, root: str, settings: SyncSettings) -> None:
        super().__init__(root)
        self._settings = settings
        self.skipped_dirs: list[str] = []

    def _walk(self, directory: Path, relative_prefix: str, entries: list[ManifestEntry]) -> None:
        if relative_prefix and self._settings.is_dir_ignored(relative_prefix):
            self.skipped_dirs.append(relative_prefix)
            return
        super()._walk(directory, relative_prefix, entries)


class ScanError(Exception):
    """Der Quellordner konnte nicht vollständig eingelesen werden."""


def _fmt_size(n: int) -> str:
    size = float(n)
    for unit in ("B", "KB", "MB", "GB"):
        if size < 1024 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} GB"  # pragma: no cover


@dataclass
class Scan:
    manifest: list[ManifestEntry]
    """Dateien, die übertragen werden sollen (nach Positivliste und Größenlimit)."""
    connector: BaseConnector
    found: int = 0
    skipped_ignored: int = 0
    skipped_type: int = 0
    skipped_size: list[str] = field(default_factory=list)
    skipped_dirs: list[str] = field(default_factory=list)
    """Ordner, die über Ausschlussliste oder ausgeschaltete Unterordner wegfallen."""


def scan(path: str, settings: SyncSettings) -> Scan:
    """Quellordner mit oikb einlesen und nach Ausschlussliste (``ignore``, ausgeschaltete
    Unterordner), ``include`` und ``max_file_size`` filtern.

    oikb bricht ab, wenn eine Datei nicht lesbar ist. Das ist für den Löschschutz
    gewollt: Eine übersprungene Datei sähe für oikb wie gelöscht aus.
    """
    try:
        connector = _FilteringConnector(path, settings)
        entries: list[ManifestEntry] = connector.build_manifest()
    except OSError as exc:
        where = getattr(exc, "filename", None) or path
        raise ScanError(
            f"Einlesen abgebrochen, Datei/Ordner nicht lesbar: {where}: {exc.strerror or exc}"
        ) from exc
    result = Scan(
        manifest=[],
        connector=connector,
        found=len(entries),
        skipped_dirs=sorted(connector.skipped_dirs, key=str.lower),
    )
    for entry in entries:
        if settings.is_ignored(entry.display_path):
            result.skipped_ignored += 1
        elif not settings.is_included(entry.display_path):
            result.skipped_type += 1
        elif entry.size > settings.max_file_size:
            result.skipped_size.append(
                f"{entry.display_path} ({_fmt_size(entry.size)} > "
                f"{_fmt_size(settings.max_file_size)})"
            )
        else:
            result.manifest.append(entry)
    return result


class PrescannedConnector(BaseConnector):  # type: ignore[misc]
    """Gibt oikb die bereits eingelesene und gefilterte Dateiliste."""

    def __init__(self, inner: BaseConnector, manifest: list[ManifestEntry]) -> None:
        self._inner = inner
        self._manifest = manifest

    def build_manifest(self) -> list[ManifestEntry]:
        return list(self._manifest)

    def read_file(self, path: str, filename: str) -> bytes:
        data: bytes = self._inner.read_file(path, filename)
        return data

    def close(self) -> None:
        self._inner.close()


@dataclass(frozen=True)
class Preview:
    added: int
    modified: int
    deleted: int
    unchanged: int
    moved: int = 0
    """Gelöschte Dateien, die unter gleichem Namen an anderer Stelle neu hochgeladen werden."""
    removed_names: tuple[str, ...] = ()
    """Dateinamen, die wirklich aus der Sammlung verschwinden (gelöscht, nicht verschoben)."""

    @property
    def existing(self) -> int:
        """Dateien, die heute in der Sammlung liegen (soweit fertig verarbeitet)."""
        return self.deleted + self.modified + self.unchanged

    @property
    def removed(self) -> int:
        """Dateien, deren Inhalt aus der Sammlung verschwindet."""
        return self.deleted - self.moved


# Abgleich (sync/diff): bei diesen Antworten des Proxys kurz warten und erneut fragen,
# bevor die Sammlung als gescheitert gilt. Uploads wiederholt oikb selbst.
DIFF_RETRY_STATUS = frozenset({502, 503, 504})
DIFF_RETRY_DELAYS: tuple[float, ...] = (5.0, 15.0)


class RetryingOikbClient(OikbClient):  # type: ignore[misc]  # oikb ohne Typinformationen
    """OikbClient, der den Abgleich bei 502/503/504 zweimal wiederholt."""

    def sync_diff(self, kb_id: str, manifest: list[dict[str, Any]]) -> dict[str, Any]:
        for delay in (*DIFF_RETRY_DELAYS, None):
            try:
                diff: dict[str, Any] = super().sync_diff(kb_id, manifest)
                return diff
            except httpx.HTTPStatusError as exc:
                if delay is None or exc.response.status_code not in DIFF_RETRY_STATUS:
                    raise
                log.warning(
                    "Abgleich mit Open WebUI: HTTP %d, neuer Versuch in %.0f s",
                    exc.response.status_code,
                    delay,
                )
                time.sleep(delay)
        raise AssertionError("unerreichbar")  # pragma: no cover


_HINTS = (
    (
        ("413", "request entity too large"),
        "Hinweis: Der Proxy vor Open WebUI lässt so große Dateien nicht durch. Grenze am "
        "Proxy erhöhen (IIS: maxRequestEntityAllowed, uploadReadAheadSize und "
        "maxAllowedContentLength; nginx: client_max_body_size) oder max_file_size bzw. "
        "„Größte Datei“ senken.",
    ),
    (
        ("timed out",),
        "Hinweis: Open WebUI hat nicht rechtzeitig geantwortet. openwebui.timeout in "
        "config.yaml erhöhen (Vorgabe 120 Sekunden, z. B. 600).",
    ),
    (
        ("502 ", "503 ", "504 ", "bad gateway", "gateway timeout"),
        "Hinweis: Der Proxy vor Open WebUI hat einen Fehler gemeldet, oft ein Zeitlimit am "
        "Proxy. Der nächste Lauf holt das Fehlende nach.",
    ),
)


def error_hints(messages: list[str]) -> list[str]:
    """Verständliche Hinweise zu bekannten Fehlerbildern (jeder höchstens einmal)."""
    text = " ".join(messages).lower()
    return [hint for keys, hint in _HINTS if any(k in text for k in keys)]


def preview(client: OikbClient, kb_id: str | None, manifest: list[ManifestEntry]) -> Preview:
    """Was würde oikb tun? Für eine noch nicht angelegte Sammlung: alles neu."""
    if kb_id is None:
        return Preview(added=len(manifest), modified=0, deleted=0, unchanged=0)
    diff: dict[str, Any] = client.sync_diff(kb_id, [e.to_dict() for e in manifest])
    # Open WebUI vergleicht über (Ordner, Dateiname). Liegt eine Datei in der Sammlung
    # an anderer Stelle (z. B. von Hand flach hochgeladen), ist sie „gelöscht“ und
    # „neu“ zugleich. Das zählt nicht als Verlust.
    pending = Counter(str(a.get("filename", "")).lower() for a in diff.get("added", []))
    moved = 0
    removed: list[str] = []
    for d in diff.get("deleted", []):
        name = str(d.get("filename", ""))
        if pending[name.lower()] > 0:
            pending[name.lower()] -= 1
            moved += 1
        else:
            removed.append(name)
    return Preview(
        added=len(diff.get("added", [])),
        modified=len(diff.get("modified", [])),
        deleted=len(diff.get("deleted", [])),
        unchanged=int(diff.get("unmodified_count", 0)),
        moved=moved,
        removed_names=tuple(sorted(removed, key=str.lower)),
    )


def check_delete_guard(p: Preview, files_in_source: int, settings: SyncSettings) -> str | None:
    """Grund für eine Sperre durch den Löschschutz, sonst ``None``."""
    if files_in_source == 0 and p.existing > 0:
        return (
            f"Quellordner ist leer (nach Filter), die Sammlung enthält aber {p.existing} "
            "Datei(en). Sammlung bleibt unverändert"
        )
    if p.removed == 0 or p.existing == 0:
        return None
    ratio = p.removed / p.existing
    if p.removed >= settings.delete_guard_min_files and ratio > settings.max_delete_ratio:
        return (
            f"{p.removed} von {p.existing} Dateien ({ratio:.0%}) würden gelöscht, erlaubt sind "
            f"höchstens {settings.max_delete_ratio:.0%}. Sammlung bleibt unverändert; Freigabe "
            "mit 'run --source <Name> --allow-mass-delete'"
        )
    return None


@dataclass
class SyncOutcome:
    added: int = 0
    modified: int = 0
    deleted: int = 0
    unchanged: int = 0
    skipped_failed: int = 0
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def sync_cancelled_error() -> type[Exception]:
    """Ausnahme, mit der oikb einen abgebrochenen Sync beendet."""
    from oikb.sync import SyncCancelled  # noqa: PLC0415 - erst nach OIKB_CONFIG_DIR laden

    return SyncCancelled  # type: ignore[no-any-return]


def _oikb_run_sync() -> Callable[..., Any]:
    from oikb.sync import run_sync  # noqa: PLC0415 - erst nach OIKB_CONFIG_DIR laden

    return run_sync  # type: ignore[no-any-return]


def prepare_oikb(state_dir: Path) -> None:
    """oikb merkt sich fehlgeschlagene Verarbeitungen in einer SQLite-Datei.

    Damit sie neben unserem Zustand liegt (und nicht im Profil des gMSA), wird
    ``OIKB_CONFIG_DIR`` gesetzt, bevor ``oikb.sync`` geladen wird.
    """
    if OIKB_CONFIG_ENV not in os.environ:
        oikb_dir = state_dir / "oikb"
        oikb_dir.mkdir(parents=True, exist_ok=True)
        os.environ[OIKB_CONFIG_ENV] = str(oikb_dir.resolve())


def execute(
    client: OikbClient,
    s: Scan,
    kb_id: str,
    *,
    cancel: Callable[[], bool] | None = None,
    on_upload: Callable[[], None] | None = None,
) -> SyncOutcome:
    """Den eigentlichen Sync mit oikb ausführen.

    ``cancel`` fragt oikb vor jeder Datei; liefert es ``True``, endet der Sync mit
    ``oikb.sync.SyncCancelled``. ``on_upload`` wird nach jeder hochgeladenen Datei
    aufgerufen (Fortschritt), da oikb im Modus ``quiet`` selbst nichts meldet.
    """
    run_sync = _oikb_run_sync()
    if on_upload is not None:
        upload = client.upload_file

        def counted_upload(*args: Any, **kwargs: Any) -> Any:
            resp = upload(*args, **kwargs)
            on_upload()
            return resp

        client.upload_file = counted_upload
    try:
        result = run_sync(
            client=client,
            connector=PrescannedConnector(s.connector, s.manifest),
            kb_id=kb_id,
            quiet=True,
            cancel_requested=cancel,
        )
    finally:
        if on_upload is not None:
            del client.upload_file
    return SyncOutcome(
        added=result.added,
        modified=result.modified,
        deleted=result.deleted,
        unchanged=result.unmodified,
        skipped_failed=result.skipped_failed,
        errors=list(result.errors or []),
        warnings=list(result.warnings or []),
    )
