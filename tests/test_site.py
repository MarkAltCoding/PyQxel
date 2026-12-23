"""What search engines read: robots.txt and the sitemap."""

import pytest
from fastapi.testclient import TestClient

from app.api import site
from app.core.config import get_settings
from app.main import app

client = TestClient(app)


def test_robots_keeps_search_engines_to_the_public_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://pyqxel.example/")
    response = client.get("/robots.txt", headers={"Host": "evil.example"})

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/plain")
    lines = response.text.splitlines()
    assert "Disallow: /api/" in lines and "Disallow: /portfolio" in lines
    assert not any(line == "Disallow: /" or line.startswith("Disallow: /privacy") for line in lines)
    # The website's own address, never one a request's Host header names.
    assert "Sitemap: https://pyqxel.example/sitemap.xml" in lines


def test_the_sitemap_lists_the_pages_that_need_no_account(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", "https://pyqxel.example")
    response = client.get("/sitemap.xml")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("application/xml")
    for path in site.PUBLIC_PATHS:
        assert f"<loc>https://pyqxel.example{path}</loc>" in response.text
    assert "/portfolio" not in response.text


def test_without_a_public_address_the_requests_own_is_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(get_settings(), "public_url", None)
    assert "<loc>http://testserver/signin</loc>" in client.get("/sitemap.xml").text
