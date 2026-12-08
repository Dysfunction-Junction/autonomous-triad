"""Installable offline-first PWA static asset registry (`triad/pwa`)."""

# Tags: server, cli
# Links: triad/server.py, triad/pwa/index.html, triad/pwa/manifest.json
# Queries: "how are PWA shell assets served safely without path traversal"

from __future__ import annotations

from pathlib import Path
from typing import Dict, Optional, Tuple

_ASSET_ROOT = Path(__file__).resolve().parent

# Explicit route -> (relative_path, content_type, cache_control) allowlist.
PWA_ASSETS: Dict[str, Tuple[str, str, str]] = {
    "/app": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/app/": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/app/index.html": ("index.html", "text/html; charset=utf-8", "no-cache"),
    "/manifest.webmanifest": ("manifest.json", "application/manifest+json; charset=utf-8", "no-cache"),
    "/sw.js": ("sw.js", "application/javascript; charset=utf-8", "no-cache"),
    "/app/app.css": ("app.css", "text/css; charset=utf-8", "public, max-age=300"),
    "/app/app.js": ("app.js", "application/javascript; charset=utf-8", "public, max-age=300"),
    "/app/icons/icon.svg": ("icons/icon.svg", "image/svg+xml; charset=utf-8", "public, max-age=3600"),
    "/app/icons/icon-192.png": ("icons/icon-192.png", "image/png", "public, max-age=3600"),
    "/app/icons/icon-512.png": ("icons/icon-512.png", "image/png", "public, max-age=3600"),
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
