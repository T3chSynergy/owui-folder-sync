"""Attrappe von Open WebUI für die Probe-Installation auf dem Windows-Runner.

Auf den Windows-Runnern von GitHub gibt es keine Linux-Container, eine echte
Open WebUI lässt sich dort also nicht wie im Integrationstest in Docker starten.
Diese Attrappe bildet genau die Aufrufe nach, die owui-folder-sync und oikb
benutzen (Gruppen, Sammlungen, Rechte, Sync-Diff, Upload, Aufräumen), und hält
den Zustand im Speicher. Sie prüft den API-Key bei jedem Aufruf und zählt
abgewiesene Anfragen, damit der CI-Job sieht, dass der mit DPAPI gespeicherte
Key unter dem Dienstkonto richtig ankommt.

Ob owui-folder-sync die echte API richtig bedient, prüft weiterhin der
Integrationstest gegen Open WebUI in Docker (Linux). Die Attrappe beantwortet
nur, ob die Installation auf Windows funktioniert: Aufgabenplanung, Konto,
DPAPI, UNC-Pfade, Rechte, Ereignisprotokoll.

Nur Standardbibliothek, damit sie mit dem Python der Installation läuft::

    python mock_openwebui.py --port 8080 --api-key sk-test

Steuerung ohne API-Key (nur für den Test):

- ``GET /_mock/state``: Gruppen, Sammlungen mit Dateien, abgewiesene Anfragen
- ``POST /_mock/api-key`` mit ``{"api_key": "..."}``: erwarteten Key ändern
"""

from __future__ import annotations

import argparse
import hashlib
import itertools
import json
import re
import threading
from dataclasses import dataclass, field
from email.parser import BytesParser
from email.policy import HTTP
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

PAGE_SIZE = 30


class ApiError(Exception):
    def __init__(self, status: int, detail: str) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail


@dataclass
class StoredFile:
    id: str
    filename: str
    path: str
    checksum: str
    size: int
    sha256: str


@dataclass
class Knowledge:
    id: str
    name: str
    description: str
    access_grants: list[dict[str, str]]
    files: dict[tuple[str, str], StoredFile] = field(default_factory=dict)
    dirs: dict[str, str] = field(default_factory=dict)
    """Verzeichnispfad ("a/b") -> Verzeichnis-ID"""

    def to_api(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "name": self.name,
            "description": self.description,
            "access_grants": self.access_grants,
            "file_count": len(self.files),
        }


@dataclass
class MockState:
    api_key: str
    groups: list[dict[str, Any]] = field(default_factory=list)
    knowledge: dict[str, Knowledge] = field(default_factory=dict)
    models: dict[str, dict[str, Any]] = field(default_factory=dict)
    rejected: int = 0
    requests: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock)
    _ids: itertools.count[int] = field(default_factory=lambda: itertools.count(1))

    def new_id(self, prefix: str) -> str:
        return f"{prefix}-{next(self._ids)}"

    def summary(self) -> dict[str, Any]:
        return {
            "requests": self.requests,
            "rejected": self.rejected,
            "groups": [g["name"] for g in self.groups],
            "models": list(self.models.values()),
            "knowledge": [
                {
                    **kb.to_api(),
                    "files": sorted(
                        (
                            {
                                "path": f.path,
                                "filename": f.filename,
                                "size": f.size,
                                "sha256": f.sha256,
                            }
                            for f in kb.files.values()
                        ),
                        key=lambda f: (f["path"], f["filename"]),
                    ),
                }
                for kb in self.knowledge.values()
            ],
        }


def _prefixes(path: str) -> list[str]:
    parts = [p for p in path.split("/") if p]
    return ["/".join(parts[: i + 1]) for i in range(len(parts))]


class Api:
    """Die nachgebildeten Endpunkte; ``handle`` liefert (Status, JSON)."""

    def __init__(self, state: MockState) -> None:
        self.s = state

    def handle(  # noqa: PLR0911, PLR0912
        self, method: str, path: str, query: dict[str, list[str]], body: Any
    ) -> tuple[int, Any]:
        s = self.s
        if (method, path) == ("GET", "/health"):
            return 200, {"status": True}
        if (method, path) == ("GET", "/api/v1/users/default/permissions"):
            return 200, {}
        if (method, path) == ("GET", "/api/v1/groups/"):
            return 200, s.groups
        if (method, path) == ("POST", "/api/v1/groups/create"):
            group = {"id": s.new_id("group"), "name": body["name"], "member_count": 0}
            s.groups.append(group)
            return 200, group
        if (method, path) == ("GET", "/api/v1/knowledge/"):
            page = int(query.get("page", ["1"])[0])
            items = list(s.knowledge.values())
            chunk = items[(page - 1) * PAGE_SIZE : page * PAGE_SIZE]
            return 200, {"items": [kb.to_api() for kb in chunk], "total": len(items)}
        if path.startswith("/api/v1/models/"):
            return 200, self._models(method, path, query, body)
        if (method, path) == ("POST", "/api/v1/knowledge/create"):
            kb = Knowledge(
                id=s.new_id("kb"),
                name=body["name"],
                description=body.get("description") or "",
                access_grants=list(body.get("access_grants") or []),
            )
            s.knowledge[kb.id] = kb
            return 200, kb.to_api()
        if method == "GET" and (m := re.fullmatch(r"/api/v1/files/([^/]+)/process/status", path)):
            known = {f.id for k in s.knowledge.values() for f in k.files.values()}
            if m.group(1) not in known:
                raise ApiError(404, "Datei nicht gefunden")
            return 200, {"status": "completed"}
        if method == "GET" and re.fullmatch(r"/api/v1/files/[^/]+", path):
            return 200, {"data": {}}
        if (method, path) == ("POST", "/api/v1/files/"):
            return 200, self._upload(body)
        m = re.fullmatch(r"/api/v1/knowledge/([^/]+)(/.*)?", path)
        if m:
            target = s.knowledge.get(m.group(1))
            if target is None:
                raise ApiError(404, "Sammlung nicht gefunden")
            return 200, self._knowledge(method, m.group(2) or "", target, body)
        raise ApiError(404, f"Nicht nachgebildet: {method} {path}")

    def _models(self, method: str, path: str, query: dict[str, list[str]], body: Any) -> Any:
        models = self.s.models
        if (method, path) == ("GET", "/api/v1/models/model"):
            model_id = query.get("id", [""])[0]
            if model_id not in models:
                raise ApiError(404, "Not found")
            return models[model_id]
        if (method, path) == ("POST", "/api/v1/models/create"):
            if body["id"] in models:
                raise ApiError(401, "Model ID taken")
            models[body["id"]] = {
                "id": body["id"],
                "base_model_id": body.get("base_model_id"),
                "name": body["name"],
                "meta": body.get("meta") or {},
                "params": body.get("params") or {},
                "access_grants": list(body.get("access_grants") or []),
                "is_active": True,
            }
            return models[body["id"]]
        model = models.get((body or {}).get("id", ""))
        if model is None:
            raise ApiError(401, "Not found")
        if path == "/api/v1/models/model/update":
            meta = dict(body.get("meta") or {})
            if "profile_image_url" not in meta and "profile_image_url" in model["meta"]:
                meta["profile_image_url"] = model["meta"]["profile_image_url"]
            model.update(name=body["name"], meta=meta, params=body.get("params") or {})
            return model
        if path == "/api/v1/models/model/access/update":
            model["access_grants"] = list(body.get("access_grants") or [])
            return model
        if path == "/api/v1/models/model/delete":
            del models[model["id"]]
            return True
        raise ApiError(404, f"Nicht nachgebildet: {method} {path}")

    def _knowledge(self, method: str, sub: str, kb: Knowledge, body: Any) -> Any:  # noqa: PLR0911
        if (method, sub) == ("GET", ""):
            return kb.to_api()
        if (method, sub) == ("DELETE", "/delete"):
            del self.s.knowledge[kb.id]
            return True
        if (method, sub) == ("POST", "/update"):
            kb.name = body["name"]
            kb.description = body.get("description") or ""
            return kb.to_api()
        if (method, sub) == ("POST", "/access/update"):
            kb.access_grants = list(body.get("access_grants") or [])
            return kb.to_api()
        if (method, sub) == ("POST", "/sync/diff"):
            return self._diff(kb, body["manifest"])
        if (method, sub) == ("POST", "/sync/cleanup"):
            stale = set(body.get("file_ids") or [])
            kb.files = {k: f for k, f in kb.files.items() if f.id not in stale}
            gone = set(body.get("dir_ids") or [])
            kb.dirs = {p: d for p, d in kb.dirs.items() if d not in gone}
            return {"status": True}
        if (method, sub) == ("POST", "/dirs/create"):
            parent = next((p for p, d in kb.dirs.items() if d == body.get("parent_id")), "")
            dir_path = f"{parent}/{body['name']}" if parent else body["name"]
            kb.dirs[dir_path] = self.s.new_id("dir")
            return {"id": kb.dirs[dir_path]}
        raise ApiError(404, f"Nicht nachgebildet: {method} /knowledge/{{id}}{sub}")

    @staticmethod
    def _diff(kb: Knowledge, manifest: list[dict[str, Any]]) -> dict[str, Any]:
        added: list[dict[str, Any]] = []
        modified: list[dict[str, Any]] = []
        unmodified = 0
        seen: set[tuple[str, str]] = set()
        wanted_dirs: set[str] = set()
        for entry in manifest:
            key = (entry.get("path") or "", entry["filename"])
            seen.add(key)
            wanted_dirs.update(_prefixes(key[0]))
            stored = kb.files.get(key)
            if stored is None:
                added.append(entry)
            elif stored.checksum != entry["checksum"]:
                modified.append({**entry, "stale_file_id": stored.id})
            else:
                unmodified += 1
        deleted = [
            {"path": f.path, "filename": f.filename, "file_id": f.id}
            for k, f in kb.files.items()
            if k not in seen
        ]
        return {
            "added": added,
            "modified": modified,
            "deleted": deleted,
            "unmodified_count": unmodified,
            "mkdir": sorted(wanted_dirs - kb.dirs.keys(), key=lambda p: (p.count("/"), p)),
            "rmdir": [d for p, d in kb.dirs.items() if p not in wanted_dirs],
            "directory_map": dict(kb.dirs),
        }

    def _upload(self, form: dict[str, Any]) -> dict[str, Any]:
        filename, content = form["file"]
        meta = json.loads(form["metadata"])
        kb = self.s.knowledge.get(meta["knowledge_id"])
        if kb is None:
            raise ApiError(400, "knowledge_id unbekannt")
        dir_id = meta.get("directory_id")
        dir_path = next((p for p, d in kb.dirs.items() if d == dir_id), "") if dir_id else ""
        stored = StoredFile(
            id=self.s.new_id("file"),
            filename=filename,
            path=dir_path,
            checksum=meta["file_hash"],
            size=len(content),
            sha256=hashlib.sha256(content).hexdigest(),
        )
        # Echte Open WebUI verarbeitet die Datei und hängt sie dann an die Sammlung.
        kb.files[(dir_path, filename)] = stored
        return {"id": stored.id, "filename": filename}


def _parse_multipart(content_type: str, body: bytes) -> dict[str, Any]:
    message = BytesParser(policy=HTTP).parsebytes(
        b"Content-Type: " + content_type.encode("latin-1") + b"\r\n\r\n" + body
    )
    form: dict[str, Any] = {}
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        payload = part.get_payload(decode=True)
        if not isinstance(name, str) or not isinstance(payload, bytes):
            continue
        filename = part.get_filename()
        form[name] = (filename, payload) if filename else payload.decode("utf-8")
    return form


def make_handler(state: MockState) -> type[BaseHTTPRequestHandler]:
    api = Api(state)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.address_string()} {format % args}", flush=True)

        def _send(self, status: int, payload: Any) -> None:
            data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _dispatch(self, method: str) -> None:
            url = urlsplit(self.path)
            length = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(length) if length else b""
            with state.lock:
                if url.path == "/_mock/state":
                    self._send(200, state.summary())
                    return
                if url.path == "/_mock/api-key" and method == "POST":
                    state.api_key = json.loads(raw)["api_key"]
                    self._send(200, {"ok": True})
                    return
                state.requests += 1
                if url.path != "/health" and (
                    self.headers.get("Authorization") != f"Bearer {state.api_key}"
                ):
                    state.rejected += 1
                    self._send(401, {"detail": "Your session has expired or the token is invalid."})
                    return
                content_type = self.headers.get("Content-Type") or ""
                body: Any = None
                if content_type.startswith("multipart/form-data"):
                    body = _parse_multipart(content_type, raw)
                elif raw:
                    body = json.loads(raw)
                try:
                    status, payload = api.handle(method, url.path, parse_qs(url.query), body)
                except ApiError as exc:
                    status, payload = exc.status, {"detail": exc.detail}
                except (KeyError, TypeError, ValueError) as exc:
                    status, payload = 400, {"detail": f"Ungültige Anfrage: {exc!r}"}
                self._send(status, payload)

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST")

        def do_DELETE(self) -> None:
            self._dispatch("DELETE")

    return Handler


def serve(port: int, api_key: str) -> ThreadingHTTPServer:
    """Server anlegen (noch nicht gestartet); ``port=0`` wählt einen freien Port."""
    return ThreadingHTTPServer(("127.0.0.1", port), make_handler(MockState(api_key=api_key)))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--api-key", required=True)
    args = parser.parse_args()
    server = serve(args.port, args.api_key)
    print(f"Open-WebUI-Attrappe auf http://127.0.0.1:{server.server_port}", flush=True)
    server.serve_forever()


if __name__ == "__main__":
    main()
