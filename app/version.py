"""PyQxel's version, reported by the health checks, the account, the API docs, and on
everything saved.

The one place it is set is ``web/package.json``'s ``version``, which ``scripts/release.sh``
writes, the web app and the native app's Tauri config read, and the server reads here.
"""

import json
from pathlib import Path

PACKAGE_JSON: Path = Path(__file__).resolve().parents[1] / "web" / "package.json"
"""Where the version is set; the image copies it in beside the app."""


def _read_version() -> str:
    """The version in :data:`PACKAGE_JSON`, or ``0.0.0`` when it cannot be read."""
    try:
        version = json.loads(PACKAGE_JSON.read_text())["version"]
    except OSError, ValueError, KeyError, TypeError:
        return "0.0.0"
    return version if isinstance(version, str) and version else "0.0.0"


__version__: str = _read_version()
