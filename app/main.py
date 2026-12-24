"""FastAPI application entry point for PyQxel."""

import asyncio
import importlib
import logging
import math
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.encoders import jsonable_encoder
from fastapi.exception_handlers import http_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.ai.articles import condense_with_claude, read_with_web_fetch
from app.api import docs, health, internal, site, webhooks
from app.api.auth import authenticate
from app.api.v1.api import api_router
from app.api.v1.endpoints import account, password_signin, signin, two_factor
from app.core.app_versions import MinimumAppVersion
from app.core.cache import close_cache
from app.data.articles import use_condenser, use_remote_reader
from app.core.config import get_settings
from app.core.redact import install_log_redaction, redact
from app.core.credentials import HELD_BACK_HEADER
from app.core.request_limits import BodySizeLimit, HeldBackHeader
from app.db.session import close_database, init_db
from app.version import __version__
from app.web import CompressApiResponses, SecurityHeaders, mount_web

__all__ = ["__version__", "app", "create_app"]

logger = logging.getLogger(__name__)

DEFERRED_IMPORTS: tuple[str, ...] = (
    "anthropic",
    "arch",
    "statsmodels.api",
    "scipy.optimize",
    "scipy.special",
    "scipy.stats",
)
"""Packages the app imports where they are used rather than at startup.

Together they are about 2,400 modules, and Cloud Run reads an image's files from the
network the first time they are opened: importing them with the app took over 50
seconds of every cold start, close enough to the startup probe's two minutes that
instances failed to start and visitors were answered 503.
"""


def _import_deferred() -> None:
    """Import :data:`DEFERRED_IMPORTS`, so their first request does not wait for them."""
    for name in DEFERRED_IMPORTS:
        try:
            importlib.import_module(name)
        except Exception:
            # The request that needs the package imports it again and reports the error.
            logger.exception("Could not import %s in the background.", name)


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Migrate the database before serving; close shared clients after.

    The packages in :data:`DEFERRED_IMPORTS` are imported in the background once the
    app is serving rather than holding up the start.
    """
    await init_db()
    warm_up = asyncio.create_task(asyncio.to_thread(_import_deferred))
    yield
    await warm_up
    await close_cache()
    await close_database()


def _json_safe(value: object) -> object:
    """``value`` with every NaN and infinity written as a string, which JSON can hold."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    return value


async def validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    """Return FastAPI's usual 422 for an invalid request, without echoing the input.

    FastAPI's errors repeat the value each one rejects. That sends back whatever was
    rejected, a pasted answer or a key, and a deeply nested value is encoded
    recursively until the 422 turns into a 500. Where and why is enough to fix a request.
    A NaN or infinity left in an error's context is written as a string, which JSON can
    hold.
    """
    errors = [
        {field: value for field, value in error.items() if field != "input"}
        for error in exc.errors()
    ]
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        content={"detail": _json_safe(jsonable_encoder(errors))},
    )


async def http_error(request: Request, exc: HTTPException) -> Response:
    """FastAPI's usual error response, with any key or token in the detail scrubbed.

    Details often quote a provider's error, which can quote the URL the user's key was
    sent in.
    """
    if isinstance(exc.detail, str):
        exc.detail = redact(exc.detail)
    return await http_exception_handler(request, exc)


def create_app() -> FastAPI:
    """Build and configure the FastAPI application.

    Returns:
        The configured application with CORS middleware, health checks, the v1 API,
        and the web frontend registered.
    """
    install_log_redaction()
    settings = get_settings()
    # The docs page is served by app.api.docs, which pins Swagger UI's files; ReDoc's is left out.
    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
    )
    # News articles are read through Anthropic's web fetch tool unless the admin lets the
    # server read publishers' pages itself.
    use_remote_reader(read_with_web_fetch)
    # Where it does, Claude writes up the ones too long for a report, rather than cut them.
    use_condenser(condense_with_claude)
    application.exception_handler(RequestValidationError)(validation_error)
    application.exception_handler(HTTPException)(http_error)

    application.add_middleware(CompressApiResponses, prefix=settings.api_v1_prefix)
    application.add_middleware(BodySizeLimit)
    application.add_middleware(HeldBackHeader)
    application.add_middleware(MinimumAppVersion, prefix=settings.api_v1_prefix)
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        # The native app is another origin, so it reads these only when listed.
        expose_headers=["Retry-After", HELD_BACK_HEADER],
    )
    # Outermost, so the answers of the middleware above carry its headers too.
    application.add_middleware(SecurityHeaders, prefix=settings.api_v1_prefix)

    # Every API route needs a PyQxel API key; the health checks and the docs stay open.
    application.include_router(health.router)
    application.include_router(docs.router)
    # What search engines read: which pages to index, and where they are.
    application.include_router(site.router)
    # Called by Cloud Scheduler, which proves who it is with an identity token instead.
    application.include_router(internal.router)
    # Called by Stripe, which signs each event instead.
    application.include_router(webhooks.router)
    # Signing in comes before an account has an API key. Passwords come first, so that
    # "/auth/password/..." is not read as a provider named "password".
    application.include_router(
        password_signin.router,
        prefix=f"{settings.api_v1_prefix}/auth/password",
        tags=["sign-in"],
    )
    application.include_router(
        two_factor.auth_router,
        prefix=f"{settings.api_v1_prefix}/auth/two-factor",
        tags=["sign-in"],
    )
    application.include_router(
        signin.router, prefix=f"{settings.api_v1_prefix}/auth", tags=["sign-in"]
    )
    application.include_router(
        api_router, prefix=settings.api_v1_prefix, dependencies=[Depends(authenticate)]
    )
    account.add_admin_route(application, f"{settings.api_v1_prefix}/me")
    mount_web(application, settings.web_dist_dir)

    return application


app: FastAPI = create_app()
