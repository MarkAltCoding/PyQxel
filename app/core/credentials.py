"""The provider keys of the request being served.

PyQxel stores no provider keys: browsers keep them and send each one in its own header
with every request (:data:`PROVIDER_HEADERS`), and scripts do the same. Authentication
reads them once per request, and fetchers read them here, so every licensed request is
billed to the user who made it. Each request runs in its own context, and tasks and
threads it starts inherit it, so one user's keys are never visible while serving
another, and they are gone when the request ends.
"""

import json
import re
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Literal, get_args

from pydantic import SecretStr

PROVIDER_HEADERS: dict[str, str] = {
    "anthropic": "X-Anthropic-Key",
    "fmp": "X-FMP-Key",
    "alpha_vantage": "X-Alpha-Vantage-Key",
    "finnhub": "X-Finnhub-Key",
    "tiingo": "X-Tiingo-Key",
    "eodhd": "X-EODHD-Key",
}
"""The header each provider's key is sent in."""

MIN_KEY_LENGTH: int = 8
MAX_KEY_LENGTH: int = 512


@dataclass(frozen=True)
class ProviderKeys:
    """The provider keys a request carried; ``None`` for each one it did not.

    ``user_id`` names the account the request is for, so price history fetched on its keys
    can be kept for that account alone (see :mod:`app.db.price_store`); ``None`` outside
    a signed-in request. ``store_history`` is false for bulk work, such as the nightly
    refresh, whose thousands of histories are not worth keeping.
    """

    anthropic: SecretStr | None = None
    fmp: SecretStr | None = None
    alpha_vantage: SecretStr | None = None
    finnhub: SecretStr | None = None
    tiingo: SecretStr | None = None
    eodhd: SecretStr | None = None
    restricted_sources: bool = False
    """Whether the request may use data sources not cleared for a paid product even while
    the server does not: the admin's own, with their switch on."""
    admin: bool = False
    """Whether the request is the admin's own (``ADMIN_EMAIL``)."""
    user_id: str | None = None
    store_history: bool = True
    plans: Mapping[str, str] = field(default_factory=dict, hash=False)
    """The plan the user says each key is on, by provider, which orders the keys
    (:mod:`app.data.key_order`); one not named is on its free plan."""


def _key(value: str | None) -> SecretStr | None:
    """A sent key, or ``None`` for a missing, blank, or implausible one."""
    value = (value or "").strip()
    if not MIN_KEY_LENGTH <= len(value) <= MAX_KEY_LENGTH or not value.isprintable():
        return None
    return SecretStr(value)


KEY_PLANS_HEADER: str = "X-PyQxel-Key-Plans"
"""The header carrying the plan the user says each key is on, as ``fmp=premium``."""


def key_plans_from(headers: Mapping[str, str]) -> dict[str, str]:
    """The plans a request's ``headers`` name, by provider; an unknown provider or a
    malformed name is ignored. A plan only orders the user's own keys, so a wrong one costs
    them a refused request and nothing else."""
    return _plans(part.partition("=")[::2] for part in headers.get(KEY_PLANS_HEADER, "").split(","))


def key_plans_saved(text: str | None) -> dict[str, str]:
    """The plans in what the app saves of them for the account: a JSON object of plan by
    provider. Anything else names none."""
    try:
        saved = json.loads(text or "{}")
    except ValueError:
        return {}
    return _plans(saved.items()) if isinstance(saved, dict) else {}


def _plans(named: Iterable[tuple[object, object]]) -> dict[str, str]:
    return {
        name.strip(): plan.strip()
        for name, plan in named
        if isinstance(name, str)
        and isinstance(plan, str)
        and name.strip() in PROVIDER_HEADERS
        and re.fullmatch(r"[a-z0-9_]{1,24}", plan.strip())
    }


def provider_keys_from(
    headers: Mapping[str, str],
    user_id: str | None = None,
    restricted_sources: bool = False,
    admin: bool = False,
) -> ProviderKeys:
    """The provider keys in a request's ``headers``, for ``user_id``'s request."""
    found: dict[str, SecretStr | None] = {
        name: _key(headers.get(header)) for name, header in PROVIDER_HEADERS.items()
    }
    return ProviderKeys(
        anthropic=found["anthropic"],
        fmp=found["fmp"],
        alpha_vantage=found["alpha_vantage"],
        finnhub=found["finnhub"],
        tiingo=found["tiingo"],
        eodhd=found["eodhd"],
        user_id=user_id,
        restricted_sources=restricted_sources,
        admin=admin,
        plans=key_plans_from(headers),
    )


_current: ContextVar[ProviderKeys] = ContextVar("provider_keys", default=ProviderKeys())


def current_provider_keys() -> ProviderKeys:
    """The keys of the request being served; none outside a request."""
    return _current.get()


def use_provider_keys(keys: ProviderKeys) -> None:
    """Make ``keys`` the current request's provider keys."""
    _current.set(keys)


Feature = Literal["stock", "markets", "portfolio", "backtest", "screener", "picks", "search"]
"""The parts of the app a request can be made for, as the browser names them, so a user
can keep a key away from some or cap what each part spends of it in a day."""

FEATURES: tuple[Feature, ...] = get_args(Feature)

FEATURE_HEADER: str = "X-PyQxel-Feature"
"""The header naming the part of the app a request is for."""

KEY_LIMITS_HEADER: str = "X-PyQxel-Key-Limits"
"""The header carrying, for that part, the requests a day each provider's key may make,
as ``fmp=100,finnhub=500``."""

HELD_BACK_HEADER: str = "X-PyQxel-Held-Back"
"""The response header naming the keys left out because that part had used its day's
share of them, so the browser can say why."""

_feature: ContextVar[Feature | None] = ContextVar("feature", default=None)


def feature_from(headers: Mapping[str, str]) -> Feature | None:
    """The part of the app a request's ``headers`` say it is for; ``None`` when none is
    named or the name is unknown, as for a script."""
    value = (headers.get(FEATURE_HEADER) or "").strip().lower()
    for feature in FEATURES:
        if feature == value:
            return feature
    return None


def key_limits_from(headers: Mapping[str, str]) -> dict[str, int]:
    """The daily request limits a request's ``headers`` set on its keys, by provider;
    an unknown provider or a malformed number is ignored."""
    limits: dict[str, int] = {}
    for part in (headers.get(KEY_LIMITS_HEADER) or "").split(","):
        name, _, number = part.strip().partition("=")
        # Plain digits, and few of them: "²" is a digit to Python but not a number, and one
        # thousands of digits long is refused by int().
        if name in PROVIDER_HEADERS and re.fullmatch(r"[0-9]{1,9}", number.strip()):
            limits[name] = int(number)
    return limits


def current_feature() -> Feature | None:
    """The part of the app the request being served is for; ``None`` outside one."""
    return _feature.get()


def use_feature(feature: Feature | None) -> None:
    """Make ``feature`` the current request's part of the app."""
    _feature.set(feature)
