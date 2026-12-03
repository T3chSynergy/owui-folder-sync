"""Logging: JSON-Zeilen in eine täglich rotierte Datei, lesbarer Text auf der Konsole."""

from __future__ import annotations

import json
import logging
import sys
from datetime import UTC, datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path
from typing import ClassVar

LOGGER = "owui_folder_sync"
LOG_FILE = "owui-folder-sync.log"
KEEP_DAYS = 30
_EXTRA_FIELDS = ("event_id", "collection")


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        entry: dict[str, object] = {
            "time": datetime.fromtimestamp(record.created, UTC).isoformat(timespec="seconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        for name in _EXTRA_FIELDS:
            value = getattr(record, name, None)
            if value is not None:
                entry[name] = value
        if record.exc_info:
            entry["exception"] = self.formatException(record.exc_info)
        return json.dumps(entry, ensure_ascii=False)


class ConsoleFormatter(logging.Formatter):
    _PREFIX: ClassVar[dict[int, str]] = {
        logging.WARNING: "WARNUNG: ",
        logging.ERROR: "FEHLER: ",
        logging.CRITICAL: "FEHLER: ",
    }

    def format(self, record: logging.LogRecord) -> str:
        collection = getattr(record, "collection", None)
        where = f"[{collection}] " if collection else ""
        return f"{self._PREFIX.get(record.levelno, '')}{where}{record.getMessage()}"


def setup_logging(log_dir: Path | None, verbose: bool = False) -> None:
    """Handler am Paket-Logger einrichten. Ohne ``log_dir`` nur Konsole."""
    logger = logging.getLogger(LOGGER)
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    console = logging.StreamHandler(sys.stderr)
    console.setLevel(logging.DEBUG if verbose else logging.INFO)
    console.setFormatter(ConsoleFormatter())
    logger.addHandler(console)

    if log_dir is not None:
        log_dir.mkdir(parents=True, exist_ok=True)
        file_handler = TimedRotatingFileHandler(
            log_dir / LOG_FILE, when="midnight", backupCount=KEEP_DAYS, encoding="utf-8"
        )
        file_handler.setLevel(logging.DEBUG)
        file_handler.setFormatter(JsonFormatter())
        logger.addHandler(file_handler)
