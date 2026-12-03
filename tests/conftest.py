"""Gemeinsame Test-Hilfen."""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent

_VALID: dict[str, Any] = {
    "openwebui": {
        "url": "https://openwebui.example.local",
        "api_key_file": r"C:\ProgramData\owui-folder-sync\api-key.dpapi",
    },
    "defaults": {
        "include": ["*.pdf", "*.docx"],
        "max_file_size": "50mb",
        "max_delete_ratio": 0.3,
    },
    "sources": [
        {
            "name": "Vertrieb – Handbuch",
            "path": r"\\fs01\Vertrieb\Handbuch",
            "mode": "folder",
            "read_groups": ["OWUI-KB-Vertrieb"],
        },
        {
            "name": "Technik – {subfolder}",
            "path": r"\\fs01\Technik\Doku",
            "mode": "subfolders",
            "exclude": ["_Archiv", "Vorlagen"],
            "read_groups": ["OWUI-KB-Technik"],
        },
    ],
}


@pytest.fixture
def valid_data() -> dict[str, Any]:
    """Gültige Konfiguration als Dict; jeder Test bekommt eine eigene Kopie."""
    return copy.deepcopy(_VALID)
