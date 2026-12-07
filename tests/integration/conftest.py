"""Integrationstests gegen eine echte Open WebUI in Docker.

Start (gleiches Image wie in GitHub Actions)::

    docker run -d --name owui-test -p 3000:8080 -e WEBUI_SECRET_KEY=test \\
        -e ENABLE_API_KEYS=true -e OFFLINE_MODE=true -e HF_HUB_OFFLINE=1 \\
        -e ENABLE_OLLAMA_API=false -e ENABLE_OPENAI_API=false \\
        openwebui/open-webui:0.13.5
    OWUI_TEST_URL=http://localhost:3000 uv run pytest tests/integration

Ohne ``OWUI_TEST_URL`` werden die Tests übersprungen. Das erste Konto in einer
frischen Open WebUI wird Admin; die Tests legen es bei Bedarf an und holen sich
einen API-Key. Achtung: Die Tests löschen am Ende alle Sammlungen mit dem
Namensanfang ``IT ``, alle Gruppen mit dem Präfix ``IT-`` und alle Modelle mit
den ID-Präfixen ``owui-folder-sync-`` und ``it-``. Nie gegen
eine produktive Instanz laufen lassen.
"""

from __future__ import annotations

import io
import os
import time
from collections.abc import Callable, Iterator
from contextlib import redirect_stdout
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from owui_folder_sync import cli
from owui_folder_sync.runtime import API_KEY_ENV

URL_ENV = "OWUI_TEST_URL"
ADMIN = {
    "name": "owui-folder-sync Test",
    "email": "it-admin@example.com",
    "password": "It-Test-1234!",
}
GROUP_PREFIX = "IT-"
HAND_PREFIX = "IT Hand"
KB_PREFIX = "IT "
MODEL_PREFIXES = ("owui-folder-sync-", "it-")

pytestmark = pytest.mark.integration


@pytest.fixture(scope="session")
def owui_url() -> str:
    url = os.environ.get(URL_ENV)
    if not url:
        pytest.skip(f"{URL_ENV} nicht gesetzt (Open WebUI in Docker starten, siehe conftest.py)")
    return url.rstrip("/")


@pytest.fixture(scope="session")
def api_key(owui_url: str) -> str:
    with httpx.Client(base_url=owui_url, timeout=60) as http:
        deadline = time.monotonic() + 300
        while True:
            try:
                if http.get("/health").status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            if time.monotonic() > deadline:
                pytest.fail("Open WebUI nicht erreichbar")
            time.sleep(2)
        response = http.post(
            "/api/v1/auths/signin", json={k: ADMIN[k] for k in ("email", "password")}
        )
        if response.status_code != 200:
            response = http.post("/api/v1/auths/signup", json=ADMIN)
        response.raise_for_status()
        assert response.json()["role"] == "admin", (
            "Testkonto ist kein Admin (Instanz nicht frisch?)"
        )
        token = response.json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        key = http.post("/api/v1/auths/api_key", headers=headers)
        if key.status_code != 200:  # Schlüssel existiert schon
            key = http.get("/api/v1/auths/api_key", headers=headers)
        key.raise_for_status()
        return str(key.json()["api_key"])


@dataclass
class Api:
    """Direkter Zugriff auf Open WebUI, um Ergebnisse zu prüfen."""

    http: httpx.Client

    def get(self, url: str, **kw: Any) -> Any:
        r = self.http.get(url, **kw)
        r.raise_for_status()
        return r.json()

    def post(self, url: str, json: Any) -> Any:
        r = self.http.post(url, json=json)
        r.raise_for_status()
        return r.json()

    def knowledge(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        page = 1
        while True:
            data = self.get("/api/v1/knowledge/", params={"page": page})
            items += data["items"]
            if not data["items"] or len(items) >= data["total"]:
                return items
            page += 1

    def managed(self) -> dict[str, dict[str, Any]]:
        """Sammlungen der Tests (Präfix "IT "), ohne die von Hand angelegten, nach Name."""
        return {
            k["name"]: k
            for k in self.knowledge()
            if k["name"].startswith(KB_PREFIX) and not k["name"].startswith(HAND_PREFIX)
        }

    def models(self) -> dict[str, dict[str, Any]]:
        """Eigene Modelle der Tests (ID-Präfix), nach Name."""
        return {
            m["name"]: m
            for m in self.get("/api/v1/models/all")
            if m["id"].startswith(MODEL_PREFIXES)
        }

    def groups(self) -> dict[str, dict[str, Any]]:
        return {g["name"]: g for g in self.get("/api/v1/groups/")}

    def files(self, kb_id: str) -> list[str]:
        data = self.get(f"/api/v1/knowledge/{kb_id}/files", params={"limit": 500})
        return sorted(f["filename"] for f in data["items"])

    def file_ids(self, kb_id: str) -> dict[str, str]:
        data = self.get(f"/api/v1/knowledge/{kb_id}/files", params={"limit": 500})
        return {f["filename"]: f["id"] for f in data["items"]}

    def hand_made(
        self, name: str, files: dict[str, bytes], grants: list[dict[str, str]] | None = None
    ) -> str:
        """Sammlung wie von Hand in der Oberfläche anlegen: flach, ohne Markierung."""
        assert name.startswith(HAND_PREFIX)
        kb_id = str(
            self.post(
                "/api/v1/knowledge/create",
                {"name": name, "description": "von Hand gepflegt", "access_grants": grants or []},
            )["id"]
        )
        for filename, content in files.items():
            r = self.http.post("/api/v1/files/", files={"file": (filename, content, "text/plain")})
            r.raise_for_status()
            file_id = r.json()["id"]
            deadline = time.monotonic() + 120
            while True:  # Verarbeitung läuft im Hintergrund
                added = self.http.post(
                    f"/api/v1/knowledge/{kb_id}/file/add", json={"file_id": file_id}
                )
                if added.status_code == 200:
                    break
                if time.monotonic() > deadline:
                    added.raise_for_status()
                time.sleep(1)
        return kb_id

    def wait_processed(self, timeout: float = 180) -> None:
        """Warten, bis Open WebUI alle hochgeladenen Dateien verarbeitet hat."""
        deadline = time.monotonic() + timeout
        for kb in self.managed().values():
            while self.get(f"/api/v1/knowledge/{kb['id']}/files/pending"):
                if time.monotonic() > deadline:
                    pytest.fail(f"Dateien in {kb['name']} nach {timeout}s nicht verarbeitet")
                time.sleep(1)

    def cleanup(self) -> None:
        for m in self.models().values():
            self.post("/api/v1/models/model/delete", {"id": m["id"]})
        for kb in self.knowledge():
            if kb["name"].startswith(KB_PREFIX):
                self.http.delete(f"/api/v1/knowledge/{kb['id']}/delete").raise_for_status()
        for name, g in self.groups().items():
            if name.startswith(GROUP_PREFIX) or name.lower().startswith(GROUP_PREFIX.lower()):
                self.http.delete(f"/api/v1/groups/id/{g['id']}/delete").raise_for_status()


@pytest.fixture
def api(owui_url: str, api_key: str) -> Iterator[Api]:
    with httpx.Client(
        base_url=owui_url, headers={"Authorization": f"Bearer {api_key}"}, timeout=120
    ) as http:
        client = Api(http)
        client.cleanup()
        yield client
        client.cleanup()


@dataclass
class Result:
    code: int
    out: str


@dataclass
class Env:
    root: Path
    config_file: Path
    write_config: Callable[..., None]
    run: Callable[..., Result]

    def share(self, *parts: str) -> Path:
        return self.root.joinpath("share", *parts)

    def put(self, relative: str, content: str | bytes = "Inhalt") -> Path:
        file = self.share(*relative.split("/"))
        file.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            content = f"{relative}\n{content}\n".encode()
        file.write_bytes(content)
        return file


@pytest.fixture
def env(
    tmp_path: Path, owui_url: str, api_key: str, api: Api, monkeypatch: pytest.MonkeyPatch
) -> Env:
    monkeypatch.setenv(API_KEY_ENV, api_key)
    config_file = tmp_path / "config.yaml"
    (tmp_path / "share").mkdir()

    def write_config(
        sources: list[dict[str, Any]], defaults: dict[str, Any] | None = None, **openwebui: Any
    ) -> None:
        data = {
            "openwebui": {"url": owui_url, "api_key_file": str(tmp_path / "unused"), **openwebui},
            "runtime": {"state_dir": str(tmp_path / "state"), "log_dir": str(tmp_path / "logs")},
            "defaults": defaults or {},
            "sources": [{**s, "path": str(tmp_path / "share" / s["path"])} for s in sources],
        }
        config_file.write_text(yaml.safe_dump(data, allow_unicode=True), encoding="utf-8")

    def run(*args: str) -> Result:
        buffer = io.StringIO()
        with redirect_stdout(buffer):
            code = cli.main(["--config", str(config_file), *args])
        return Result(int(code), buffer.getvalue())

    return Env(tmp_path, config_file, write_config, run)
