"""Installable offline-first PWA static asset registry (`triad/pwa`)."""

# Tags: server, cli
# Links: triad/server.py, triad/pwa/index.html, triad/pwa/manifest.json
# Queries: "how are PWA shell assets served safely without path traversal"

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Tuple

_ASSET_ROOT = Path(__file__).resolve().parent

_INDEX_HTML = "index.html"
_MIME_HTML = "text/html; charset=utf-8"
_MIME_JS = "application/javascript; charset=utf-8"
_MIME_PNG = "image/png"
_CACHE_NO_CACHE = "no-cache"
_CACHE_SHELL = "public, max-age=300"
_CACHE_ICONS = "public, max-age=3600"

# Explicit route -> (relative_path, content_type, cache_control) allowlist.
PWA_ASSETS: Dict[str, Tuple[str, str, str]] = {
    "/app": (_INDEX_HTML, _MIME_HTML, _CACHE_NO_CACHE),
    "/app/": (_INDEX_HTML, _MIME_HTML, _CACHE_NO_CACHE),
    "/app/index.html": (_INDEX_HTML, _MIME_HTML, _CACHE_NO_CACHE),
    "/manifest.webmanifest": ("manifest.json", "application/manifest+json; charset=utf-8", _CACHE_NO_CACHE),
    "/sw.js": ("sw.js", _MIME_JS, _CACHE_NO_CACHE),
    "/app/app.css": ("app.css", "text/css; charset=utf-8", _CACHE_SHELL),
    "/app/app.js": ("app.js", _MIME_JS, _CACHE_SHELL),
    "/app/icons/icon.svg": ("icons/icon.svg", "image/svg+xml; charset=utf-8", _CACHE_ICONS),
    "/app/icons/icon-192.png": ("icons/icon-192.png", _MIME_PNG, _CACHE_ICONS),
    "/app/icons/icon-512.png": ("icons/icon-512.png", _MIME_PNG, _CACHE_ICONS),
}


def read_pwa_asset(route: str) -> Optional[Tuple[bytes, str, str]]:
    """Return ``(bytes, content_type, cache_control)`` for allowlisted PWA routes."""
    spec = PWA_ASSETS.get(route)
    if spec is None:
        return None
    rel_path, content_type, cache_control = spec
    target = (_ASSET_ROOT / rel_path).resolve()
    if not target.is_relative_to(_ASSET_ROOT) or not target.is_file():
        return None
    return target.read_bytes(), content_type, cache_control


__all__ = ["PWA_ASSETS", "read_pwa_asset"]
