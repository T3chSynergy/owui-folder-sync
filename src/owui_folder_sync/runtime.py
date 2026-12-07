r"""Betriebsumgebung: Ablageorte, API-Key, Sperre gegen parallele Läufe."""

from __future__ import annotations

import os
from pathlib import Path
from types import TracebackType
from typing import IO, Self

from owui_folder_sync.config import Config

API_KEY_ENV = "OWUI_FOLDER_SYNC_API_KEY"
WINDOWS_BASE = Path(r"C:\ProgramData\owui-folder-sync")


def state_dir(config: Config) -> Path:
    if config.runtime.state_dir:
        return Path(config.runtime.state_dir)
    return WINDOWS_BASE if os.name == "nt" else Path("state")


def log_dir(config: Config) -> Path:
    if config.runtime.log_dir:
        return Path(config.runtime.log_dir)
    return WINDOWS_BASE / "logs" if os.name == "nt" else Path("logs")


class ApiKeyError(Exception):
    pass


FIX_API_KEY = "Abhilfe: API-Key mit Set-OwuiApiKey.ps1 (Windows) bzw. store-api-key neu speichern."


def _dpapi_unprotect(blob: bytes) -> bytes:  # pragma: no cover - nur unter Windows
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class DataBlob(ctypes.Structure):
        _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char)))

    buffer = ctypes.create_string_buffer(blob, len(blob))
    blob_in = DataBlob(len(blob), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    ok = crypt32.CryptUnprotectData(
        ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        code = ctypes.get_last_error()  # type: ignore[attr-defined,unused-ignore]
        raise ApiKeyError(
            f"API-Key lässt sich unter diesem Konto nicht entschlüsseln (DPAPI-Fehler {code}). "
            "Meist wurde er unter einem anderen Konto gespeichert oder das Kennwort des Kontos "
            f"wurde zurückgesetzt. {FIX_API_KEY}"
        )
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def _dpapi_protect(data: bytes) -> bytes:  # pragma: no cover - nur unter Windows
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    class DataBlob(ctypes.Structure):
        _fields_ = (("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_char)))

    buffer = ctypes.create_string_buffer(data, len(data))
    blob_in = DataBlob(len(data), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_char)))
    blob_out = DataBlob()
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)  # type: ignore[attr-defined,unused-ignore]
    ok = crypt32.CryptProtectData(
        ctypes.byref(blob_in), "owui-folder-sync", None, None, None, 0, ctypes.byref(blob_out)
    )
    if not ok:
        raise ApiKeyError(f"DPAPI-Verschlüsselung fehlgeschlagen ({ctypes.get_last_error()})")  # type: ignore[attr-defined,unused-ignore]
    try:
        return ctypes.string_at(blob_out.pbData, blob_out.cbData)
    finally:
        kernel32.LocalFree(blob_out.pbData)


def load_api_key(config: Config) -> str:
    """API-Key lesen: Umgebungsvariable, sonst Datei.

    Unter Windows ist die Datei mit DPAPI für das ausführende Konto verschlüsselt
    (siehe ``store-api-key``). Auf anderen Systemen (Entwicklung, Tests) enthält
    sie den Schlüssel im Klartext.
    """
    if key := os.environ.get(API_KEY_ENV, "").strip():
        return key
    file = Path(config.openwebui.api_key_file)
    try:
        raw = file.read_bytes()
    except FileNotFoundError as exc:
        raise ApiKeyError(f"API-Key fehlt: {file} gibt es nicht. {FIX_API_KEY}") from exc
    except PermissionError as exc:
        raise ApiKeyError(
            f"API-Key-Datei nicht lesbar: {file}: kein Leserecht für dieses Konto. "
            "Abhilfe: Rechte auf den Datenordner prüfen (Initialize-OwuiDataDir.ps1)."
        ) from exc
    except OSError as exc:
        raise ApiKeyError(f"API-Key-Datei nicht lesbar: {file}: {exc}") from exc
    if os.name == "nt":  # pragma: no cover - nur unter Windows
        raw = _dpapi_unprotect(raw)
    key = raw.decode("utf-8", errors="strict").strip()
    if not key:
        raise ApiKeyError(f"API-Key-Datei ist leer: {file}. {FIX_API_KEY}")
    return key


def store_api_key(config: Config, key: str) -> Path:
    """API-Key in die konfigurierte Datei schreiben (unter Windows DPAPI-verschlüsselt)."""
    file = Path(config.openwebui.api_key_file)
    data = key.strip().encode("utf-8")
    if os.name == "nt":  # pragma: no cover - nur unter Windows
        data = _dpapi_protect(data)
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(data)
    return file


class LockError(Exception):
    pass


class RunLock:
    """Sperre gegen parallele Läufe.

    Nutzt eine Betriebssystem-Sperre auf der Datei. Stirbt der Prozess, gibt das
    Betriebssystem die Sperre frei; eine liegengebliebene Datei blockiert also
    keinen späteren Lauf.
    """

    def __init__(self, file: Path) -> None:
        self.file = file
        self._fh: IO[bytes] | None = None

    def __enter__(self) -> Self:
        self.file.parent.mkdir(parents=True, exist_ok=True)
        fh = self.file.open("a+b")
        try:
            if os.name == "nt":  # pragma: no cover - nur unter Windows
                import msvcrt  # noqa: PLC0415

                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)  # type: ignore[attr-defined,unused-ignore]
            else:
                import fcntl  # noqa: PLC0415

                fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined,unused-ignore]
        except OSError as exc:
            fh.close()
            raise LockError(
                f"Ein anderer Lauf ist noch aktiv (Sperrdatei {self.file} ist belegt)"
            ) from exc
        self._fh = fh
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        if self._fh is not None:
            self._fh.close()  # schließt auch die Sperre
            self._fh = None
