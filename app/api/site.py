"""What search engines read about the website: ``/robots.txt`` and ``/sitemap.xml``.

Only the pages anyone can open are offered to them: the sign-in page, where every
signed-out visitor lands, and the privacy, terms, and refund policies. Every other
page needs an account, so a search engine would find only the sign-in page there, and the
API, its docs, and the routes Stripe and Cloud Scheduler call are of no use in a search.

Both name the website by ``public_url``, as emailed links do, rather than by the request's
Host header, which the sender writes; without it, as in development, the request's own
address is used.
"""

from xml.sax.saxutils import escape

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response

from app.core.config import get_settings

PUBLIC_PATHS: tuple[str, ...] = ("/signin", "/privacy", "/terms", "/refunds")
"""The pages that need no account, in the order the sitemap lists them."""

PRIVATE_PATHS: tuple[str, ...] = (
    "/api/",
    "/docs",
    "/internal/",
    "/webhooks/",
    "/stocks/",
    "/markets",
    "/portfolio",
    "/backtest",
    "/screener",
    "/picks",
    "/settings",
    "/signin/",
)
"""Paths search engines are asked to leave alone: the API and the pages behind sign-in,
which would show them only the sign-in page."""

CACHE_CONTROL = "public, max-age=86400"
"""Both change only with a new version, so a day's caching is safe."""

router = APIRouter(include_in_schema=False)


def site_address(request: Request) -> str:
    """The website's address, without a trailing slash."""
    configured = get_settings().public_url
    return (configured or str(request.base_url)).rstrip("/")


@router.get("/robots.txt")
async def robots(request: Request) -> PlainTextResponse:
    """Ask search engines to read only the public pages, and say where the sitemap is."""
    lines = ["User-agent: *", *(f"Disallow: {path}" for path in PRIVATE_PATHS)]
    lines += ["", f"Sitemap: {site_address(request)}/sitemap.xml", ""]
    return PlainTextResponse("\n".join(lines), headers={"Cache-Control": CACHE_CONTROL})


@router.get("/sitemap.xml")
async def sitemap(request: Request) -> Response:
    """List the public pages for search engines."""
    base = site_address(request)
    urls = "".join(f"<url><loc>{escape(base + path)}</loc></url>" for path in PUBLIC_PATHS)
    body = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{urls}</urlset>'
    )
    return Response(body, media_type="application/xml", headers={"Cache-Control": CACHE_CONTROL})
