"""The oldest app version the server still serves.

From v0.3.0 the native apps send their version with every request as ``X-PyQxel-Version``.
An app older than the minimum gets 426 with a message asking to update, which every
released app shows as it shows any error. The v0.1.0 and v0.2.0 apps send no version, so
a request from the apps' origin without one is taken to be theirs. The website, scripts,
and anything else without the app's origin are served as before.

The header and the origin are the client's to write, so nothing here is a security check:
it only keeps an app too old to work with today's server from failing in confusing ways.
"""

import json
import re

from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.config import get_settings
from app.version import __version__

VERSION_HEADER: str = "X-PyQxel-Version"
"""The header the native apps send their version in."""

APP_ORIGINS: frozenset[str] = frozenset(
    {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}
)
"""The origins the native apps' pages run at, on macOS and iOS and on Windows."""

_VERSION = re.compile(r"([0-9]{1,5})\.([0-9]{1,5})\.([0-9]{1,5})")

Version = tuple[int, int, int]


def parse_version(text: str | None) -> Version | None:
    """``text`` as a version such as ``0.3.0``, or ``None`` when it is not one."""
    if text is None or len(text) > 20:
        return None
    found = _VERSION.fullmatch(text.strip())
    if found is None:
        return None
    major, minor, patch = (int(part) for part in found.groups())
    return major, minor, patch


def minimum_app_version() -> Version:
    """The oldest app version served: ``MIN_APP_VERSION``, but never newer than the
    server's own, so an app built from the same code as the server always works, even
    before its release."""
    wanted = parse_version(get_settings().min_app_version) or (0, 0, 0)
    own = parse_version(__version__)
    return min(wanted, own) if own is not None else wanted


def _shown(version: Version) -> str:
    return ".".join(str(part) for part in version)


def too_old_message(minimum: Version) -> str:
    """What an app too old to be served is told."""
    return (
        f"This version of PyQxel no longer works. Please update to version "
        f"{_shown(minimum)} or later: on a Mac, choose Update and restart, or download it "
        "again from PyQxel's website; on an iPhone, install the latest version."
    )


class MinimumAppVersion:
    """ASGI middleware answering API requests from apps older than the minimum with 426,
    and requests with an unreadable version with 400. WebSockets pass."""

    def __init__(self, app: ASGIApp, prefix: str) -> None:
        self.app = app
        self.prefix = prefix

    async def _refuse(self, send: Send, status: int, detail: str) -> None:
        body = json.dumps({"detail": detail}).encode()
        await send(
            {
                "type": "http.response.start",
                "status": status,
                "headers": [
                    (b"content-type", b"application/json"),
                    (b"content-length", str(len(body)).encode()),
                ],
            }
        )
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        # A browser cannot add headers to a WebSocket, so the live quotes' socket is left
        # alone: an old app is refused on its other requests.
        if scope["type"] != "http" or not scope["path"].startswith(self.prefix):
            await self.app(scope, receive, send)
            return
        headers = dict(scope["headers"])
        sent = headers.get(VERSION_HEADER.lower().encode())
        origin = headers.get(b"origin", b"").decode("latin-1")
        version: Version | None = None
        if sent is not None:
            version = parse_version(sent.decode("latin-1"))
            if version is None:
                await self._refuse(send, 400, f"{VERSION_HEADER} must be a version such as 0.3.0.")
                return
        elif origin not in APP_ORIGINS:
            await self.app(scope, receive, send)
            return
        minimum = minimum_app_version()
        # Without a version, a request from the apps' origin is from v0.1.0 or v0.2.0.
        if version is None or version < minimum:
            await self._refuse(send, 426, too_old_message(minimum))
            return
        await self.app(scope, receive, send)
