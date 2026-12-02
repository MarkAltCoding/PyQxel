"""Naming the device a sign-in came from, for Settings' list of signed-in devices."""

import pytest

from app.core.devices import device_label

MAC_CHROME = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36"
)
IPHONE_SAFARI = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Version/18.1 Mobile/15E148 Safari/604.1"
)
WINDOWS_EDGE = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
)
MAC_APP = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko)"


@pytest.mark.parametrize(
    ("agent", "origin", "label"),
    [
        (MAC_CHROME, None, "Chrome on Mac"),
        (IPHONE_SAFARI, None, "Safari on iPhone"),
        (WINDOWS_EDGE, None, "Edge on Windows"),
        (MAC_APP, "tauri://localhost", "PyQxel app on Mac"),
        (IPHONE_SAFARI, "tauri://localhost", "PyQxel app on iPhone"),
        ("curl/8.7.1", None, None),
        (None, None, None),
    ],
)
def test_a_sign_in_names_the_kind_of_device_it_came_from(
    agent: str | None, origin: str | None, label: str | None
) -> None:
    assert device_label(agent, origin) == label
