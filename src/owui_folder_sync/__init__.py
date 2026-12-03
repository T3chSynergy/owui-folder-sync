"""owui-folder-sync: Fileserver-Ordner täglich in Open-WebUI-Wissenssammlungen replizieren."""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("owui-folder-sync")
except PackageNotFoundError:  # pragma: no cover - nur ohne Installation
    __version__ = "0.0.0"
