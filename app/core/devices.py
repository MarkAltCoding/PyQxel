"""A short name for the device a sign-in came from, so Settings' list of signed-in
devices tells them apart: "Chrome on Mac", "Safari on iPhone", "PyQxel app on Mac".

It is read from the browser's own ``User-Agent`` header, and from the ``Origin`` the
native app sends, so it names a kind of device, never a person or a place. A client can
write any ``User-Agent`` it likes, so the name is a hint for the account's owner, never
something to trust.
"""

APP_ORIGINS: frozenset[str] = frozenset({"tauri://localhost", "http://tauri.localhost"})
"""The origins the native app's pages load from: macOS and iOS, then Windows and Android."""

SYSTEMS: tuple[tuple[str, str], ...] = (
    ("iPhone", "iPhone"),
    ("iPad", "iPad"),
    ("Android", "Android"),
    ("Windows", "Windows"),
    ("CrOS", "ChromeOS"),
    ("Macintosh", "Mac"),
    ("Mac OS X", "Mac"),
    ("Linux", "Linux"),
)
"""Words in a ``User-Agent``, and the system each names, checked in order: a phone's
names a desktop system too."""

BROWSERS: tuple[tuple[str, str], ...] = (
    ("Edg", "Edge"),
    ("OPR/", "Opera"),
    ("Firefox/", "Firefox"),
    ("FxiOS", "Firefox"),
    ("CriOS", "Chrome"),
    ("Chrome/", "Chrome"),
    ("Safari/", "Safari"),
)
"""Words in a ``User-Agent``, and the browser each names, checked in order: Edge and Opera
also call themselves Chrome, and Chrome calls itself Safari."""


def device_label(user_agent: str | None, origin: str | None = None) -> str | None:
    """The device a request came from in a few words, or ``None`` when nothing in it says."""
    agent = (user_agent or "")[:512]
    system = next((name for word, name in SYSTEMS if word in agent), None)
    if origin in APP_ORIGINS:
        return f"PyQxel app on {system}" if system else "PyQxel app"
    browser = next((name for word, name in BROWSERS if word in agent), None)
    if browser and system:
        return f"{browser} on {system}"
    return browser or system
