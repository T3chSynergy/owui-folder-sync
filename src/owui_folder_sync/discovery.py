r"""Aus den Einträgen der Konfiguration die konkreten Quellordner bilden.

Modus ``folder``: der Ordner selbst. Modus ``subfolders``: jeder Unterordner der
ersten Ebene, außer versteckten Ordnern (``.``), Office-Sperrordnern (``~$``)
und den in ``exclude`` oder in der Ausschlussliste (``ignore``) genannten.

Ist der konfigurierte Ordner (bzw. der Share dahinter) nicht erreichbar, wird der
ganze Eintrag übersprungen. Das ist bewusst vorsichtig: Ein fehlender Ordner kann
ebenso gut ein kurz nicht erreichbarer Fileserver sein, und dann darf keine
Sammlung als „verwaist“ gelten.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from pathlib import Path

from owui_folder_sync.config import Config, Mode, Source, SyncSettings, source_key


def short_hash(key: str) -> str:
    """Kurzer, stabiler Hash eines Quellordner-Schlüssels (für die Markierung)."""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Target:
    """Ein Quellordner, der genau eine Sammlung wird."""

    source: Source
    path: str
    name: str
    settings: SyncSettings
    adopt_id: str | None = None
    """ID einer vorhandenen Sammlung, die übernommen werden soll (``adopt``)."""

    @property
    def key(self) -> str:
        return source_key(self.path)

    @property
    def hash(self) -> str:
        return short_hash(self.key)


@dataclass(frozen=True)
class Unreachable:
    source: Source
    reason: str


@dataclass
class Discovery:
    targets: list[Target] = field(default_factory=list)
    unreachable: list[Unreachable] = field(default_factory=list)
    unknown_adopt: list[tuple[Source, str]] = field(default_factory=list)
    """``adopt``-Einträge für Unterordner, die es nicht gibt."""


def _join(base: str, child: str) -> str:
    sep = "\\" if "\\" in base else "/"
    return base.rstrip("\\/") + sep + child


def discover(config: Config, skip: dict[str, str] | None = None) -> Discovery:
    """Quellordner ermitteln. ``skip`` nennt Einträge (Name klein → Grund), die wie
    „nicht erreichbar“ behandelt werden, z. B. weil ihr Befehl vor der Replikation scheiterte.
    """
    result = Discovery()
    skip = skip or {}
    for src in config.sources:
        if (reason := skip.get(src.name.lower())) is not None:
            result.unreachable.append(Unreachable(src, reason))
            continue
        settings = config.settings_for(src)
        root = Path(src.path)
        try:
            if not root.is_dir():
                result.unreachable.append(
                    Unreachable(
                        src,
                        f"Ordner nicht gefunden oder nicht erreichbar: {src.path}. Pfad prüfen "
                        "und dem Dienstkonto Leserechte auf Freigabe und Ordner geben.",
                    )
                )
                continue
            if src.mode is Mode.FOLDER:
                result.targets.append(
                    Target(src, src.path, src.collection_name(), settings, src.adopt_for())
                )
                continue
            children = sorted(
                (c for c in root.iterdir() if c.is_dir()), key=lambda c: c.name.lower()
            )
        except OSError as exc:
            result.unreachable.append(
                Unreachable(
                    src,
                    f"Ordner nicht lesbar: {src.path}: {exc}. Dem Dienstkonto Leserechte auf "
                    "Freigabe und Ordner geben.",
                )
            )
            continue
        for child in children:
            if (
                child.name.startswith((".", "~$"))
                or src.is_excluded(child.name)
                or settings.is_dir_ignored(child.name)  # Ausschlussliste gilt auch hier
            ):
                continue
            result.targets.append(
                Target(
                    src,
                    _join(src.path, child.name),
                    src.collection_name(child.name),
                    settings,
                    src.adopt_for(child.name),
                )
            )
        if isinstance(src.adopt, dict):
            found = {c.name.lower() for c in children}
            result.unknown_adopt += [(src, k) for k in src.adopt if k.lower() not in found]
    return result
