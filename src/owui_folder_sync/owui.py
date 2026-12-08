"""Kleiner Client für die wenigen Open-WebUI-Aufrufe, die oikb nicht abdeckt.

Gruppen auflisten und anlegen, Sammlungen auflisten, anlegen, umbenennen und
ihre Leserechte setzen. Dateien überträgt ausschließlich oikb.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Self

import httpx

READ = "read"
WRITE = "write"
GROUP = "group"


class OpenWebUIError(Exception):
    """Ein Aufruf an Open WebUI ist fehlgeschlagen."""


@dataclass(frozen=True)
class Group:
    id: str
    name: str
    member_count: int | None = None


@dataclass(frozen=True)
class Grant:
    principal_type: str
    principal_id: str
    permission: str

    def to_dict(self) -> dict[str, str]:
        return {
            "principal_type": self.principal_type,
            "principal_id": self.principal_id,
            "permission": self.permission,
        }


@dataclass(frozen=True)
class Knowledge:
    id: str
    name: str
    description: str
    grants: frozenset[Grant] = field(default_factory=frozenset)
    file_count: int | None = None

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Knowledge:
        return cls(
            id=data["id"],
            name=data.get("name") or "",
            description=data.get("description") or "",
            grants=_grants(data),
            file_count=data.get("file_count"),
        )


def _grants(data: dict[str, Any]) -> frozenset[Grant]:
    return frozenset(
        Grant(g["principal_type"], g["principal_id"], g["permission"])
        for g in data.get("access_grants") or []
    )


@dataclass(frozen=True)
class Model:
    """Eigenes Modell („Workspace-Modell“) in Open WebUI."""

    id: str
    name: str
    base_model_id: str | None
    meta: dict[str, Any]
    params: dict[str, Any]
    grants: frozenset[Grant] = field(default_factory=frozenset)

    @classmethod
    def from_api(cls, data: dict[str, Any]) -> Model:
        return cls(
            id=data["id"],
            name=data.get("name") or "",
            base_model_id=data.get("base_model_id"),
            meta=dict(data.get("meta") or {}),
            params=dict(data.get("params") or {}),
            grants=_grants(data),
        )

    @property
    def knowledge_ids(self) -> list[str]:
        return [
            str(k["id"])
            for k in self.meta.get("knowledge") or []
            if isinstance(k, dict) and "id" in k
        ]


def read_grants(group_ids: Sequence[str], write_ids: Sequence[str] = ()) -> frozenset[Grant]:
    """Leserechte für genau diese Gruppen, dazu Lese- und Schreibrecht für ``write_ids``."""
    return frozenset(
        [Grant(GROUP, gid, READ) for gid in [*group_ids, *write_ids]]
        + [Grant(GROUP, gid, WRITE) for gid in write_ids]
    )


def read_only(grants: frozenset[Grant]) -> frozenset[Grant]:
    """Nur die Leserechte (für Modelle: Schreiben hieße, das Modell ändern zu dürfen)."""
    return frozenset(g for g in grants if g.permission == READ)


def _detail(response: httpx.Response) -> str:
    try:
        payload = response.json()
    except ValueError:
        return response.text.strip()[:300]
    if isinstance(payload, dict) and payload.get("detail"):
        return str(payload["detail"])
    return response.text.strip()[:300]


class OpenWebUI:
    """Synchroner Client; ``base_url`` ohne ``/api/v1``."""

    def __init__(
        self,
        base_url: str,
        api_key: str,
        timeout: float = 120.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._http = httpx.Client(
            base_url=self.base_url,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=timeout,
            transport=transport,
        )

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def close(self) -> None:
        self._http.close()

    def _request(self, method: str, url: str, **kwargs: Any) -> Any:
        try:
            response = self._http.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise OpenWebUIError(f"{method} {url}: {exc}") from exc
        if response.is_error:
            raise OpenWebUIError(
                f"{method} {url}: HTTP {response.status_code} – {_detail(response)}"
            )
        try:
            return response.json()
        except ValueError as exc:
            raise OpenWebUIError(f"{method} {url}: Antwort ist kein JSON") from exc

    # ------------------------------------------------------------------ #

    def check_admin(self) -> None:
        """Prüft Erreichbarkeit, API-Key und Admin-Rolle des Dienstkontos.

        ``/api/v1/auths/`` ist für API-Keys gesperrt; deshalb wird ein kleiner,
        nur für Admins erlaubter Aufruf genutzt.
        """
        try:
            response = self._http.get("/api/v1/users/default/permissions")
        except httpx.HTTPError as exc:
            raise OpenWebUIError(
                f"Open WebUI nicht erreichbar ({self.base_url}): {exc}. Abhilfe: openwebui.url in "
                "config.yaml prüfen und ob der Server Open WebUI erreicht (Firewall, Proxy, "
                "Zertifikat)."
            ) from exc
        if response.status_code in {401, 403}:
            raise OpenWebUIError(
                f"API-Key ungültig oder Dienstkonto ohne Admin-Rolle (HTTP "
                f"{response.status_code} – {_detail(response)}). Abhilfe: in Open WebUI mit "
                "einem Admin-Konto einen API-Key erzeugen und mit Set-OwuiApiKey.ps1 speichern; "
                "API-Keys müssen in Open WebUI eingeschaltet sein."
            )
        if response.is_error:
            raise OpenWebUIError(
                f"Open WebUI antwortet mit HTTP {response.status_code} – {_detail(response)}"
            )

    def list_groups(self) -> list[Group]:
        data = self._request("GET", "/api/v1/groups/")
        return [Group(g["id"], g["name"], g.get("member_count")) for g in data]

    def create_group(self, name: str, description: str) -> Group:
        g = self._request(
            "POST", "/api/v1/groups/create", json={"name": name, "description": description}
        )
        return Group(g["id"], g["name"], g.get("member_count"))

    def list_knowledge(self) -> list[Knowledge]:
        """Alle Sammlungen, die das Dienstkonto sieht (die API liefert seitenweise)."""
        items: list[Knowledge] = []
        page = 1
        while True:
            data = self._request("GET", "/api/v1/knowledge/", params={"page": page})
            batch = data.get("items") or []
            items.extend(Knowledge.from_api(k) for k in batch)
            total = data.get("total")
            if not batch or (isinstance(total, int) and len(items) >= total):
                return items
            page += 1

    def create_knowledge(self, name: str, description: str, grants: frozenset[Grant]) -> Knowledge:
        data = self._request(
            "POST",
            "/api/v1/knowledge/create",
            json={
                "name": name,
                "description": description,
                "access_grants": [g.to_dict() for g in sorted(grants, key=_grant_sort)],
            },
        )
        return Knowledge.from_api(data)

    def update_knowledge(self, kb_id: str, name: str, description: str) -> None:
        self._request(
            "POST",
            f"/api/v1/knowledge/{kb_id}/update",
            json={"name": name, "description": description},
        )

    def delete_knowledge(self, kb_id: str) -> bool:
        """Sammlung samt Dateien löschen. ``False``, wenn es sie nicht (mehr) gibt."""
        try:
            response = self._http.request("DELETE", f"/api/v1/knowledge/{kb_id}/delete")
        except httpx.HTTPError as exc:
            raise OpenWebUIError(f"DELETE /api/v1/knowledge/{kb_id}/delete: {exc}") from exc
        if response.status_code == httpx.codes.NOT_FOUND:
            return False
        if response.is_error:
            raise OpenWebUIError(
                f"DELETE /api/v1/knowledge/{kb_id}/delete: HTTP {response.status_code} – "
                f"{_detail(response)}"
            )
        return True

    # -- Modelle --------------------------------------------------------- #

    def get_model(self, model_id: str) -> Model | None:
        """Eigenes Modell lesen; ``None``, wenn es das Modell nicht gibt."""
        try:
            response = self._http.get("/api/v1/models/model", params={"id": model_id})
        except httpx.HTTPError as exc:
            raise OpenWebUIError(f"GET /api/v1/models/model?id={model_id}: {exc}") from exc
        if response.status_code == httpx.codes.NOT_FOUND:
            return None
        if response.is_error:
            raise OpenWebUIError(
                f"GET /api/v1/models/model?id={model_id}: HTTP {response.status_code} – "
                f"{_detail(response)}"
            )
        return Model.from_api(response.json())

    def create_model(self, model: Model) -> Model:
        data = self._request(
            "POST",
            "/api/v1/models/create",
            json={
                "id": model.id,
                "base_model_id": model.base_model_id,
                "name": model.name,
                "meta": model.meta,
                "params": model.params,
                "access_grants": [g.to_dict() for g in sorted(model.grants, key=_grant_sort)],
                "is_active": True,
            },
        )
        return Model.from_api(data)

    def update_model_meta(self, model: Model, meta: dict[str, Any]) -> None:
        """Meta (z. B. angehängtes Wissen) ändern; Name, Parameter und Bild bleiben."""
        body_meta = {k: v for k, v in meta.items() if k != "profile_image_url"}
        self._request(
            "POST",
            "/api/v1/models/model/update",
            json={
                "id": model.id,
                "base_model_id": model.base_model_id,
                "name": model.name,
                "meta": body_meta,
                "params": model.params,
            },
        )

    def set_model_access(self, model_id: str, grants: frozenset[Grant]) -> None:
        self._request(
            "POST",
            "/api/v1/models/model/access/update",
            json={
                "id": model_id,
                "access_grants": [g.to_dict() for g in sorted(grants, key=_grant_sort)],
            },
        )

    def delete_model(self, model_id: str) -> bool:
        """Modell löschen. ``False``, wenn es das Modell nicht (mehr) gibt."""
        if self.get_model(model_id) is None:
            return False
        self._request("POST", "/api/v1/models/model/delete", json={"id": model_id})
        return True

    def set_access(self, kb_id: str, grants: frozenset[Grant]) -> None:
        self._request(
            "POST",
            f"/api/v1/knowledge/{kb_id}/access/update",
            json={"access_grants": [g.to_dict() for g in sorted(grants, key=_grant_sort)]},
        )


def _grant_sort(g: Grant) -> tuple[str, str, str]:
    return (g.principal_type, g.principal_id, g.permission)
