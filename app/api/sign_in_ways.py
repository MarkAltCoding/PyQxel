"""The ways an account can be signed in to on this server, and the changes to an account
that need a person signed in, not a key made for a script.

A script key is kept in a file or a cloud service and never expires, so one that leaks
must not be enough to lock its owner out, delete the account, or spend from a saved card.
"""

from typing import Annotated

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser, presented_key
from app.core.config import get_settings
from app.core.email import email_sender, site_url
from app.core.oauth import configured_providers
from app.db.session import get_session
from app.db.tables import IdentityRecord, UserRecord
from app.db.users import is_script_key


def passwords_offered() -> bool:
    """Whether this server lets people sign in with an email and password, which takes
    being able to send email."""
    settings = get_settings()
    return email_sender(settings) is not None and site_url(settings) is not None


async def ways_to_sign_in(session: AsyncSession, user_id: str, *, without: str = "") -> set[str]:
    """How the account can be signed in to here: ``password``, and the IDs of its linked
    GitHub and Google accounts, leaving out the one with the ID ``without``."""
    ways: set[str] = set()
    has_password = await session.scalar(
        select(UserRecord.password_hash.is_not(None)).where(UserRecord.id == user_id)
    )
    if has_password and passwords_offered():
        ways.add("password")
    linked = await session.execute(
        select(IdentityRecord.id, IdentityRecord.provider).where(
            IdentityRecord.user_id == user_id, IdentityRecord.removed_at.is_(None)
        )
    )
    offered = {str(name) for name in configured_providers(get_settings())}
    ways.update(row.id for row in linked if row.provider in offered and row.id != without)
    return ways


async def require_person(
    request: Request, user: CurrentUser, session: Annotated[AsyncSession, Depends(get_session)]
) -> None:
    """Refuse a key made for a script where the account can be signed in to another way. An
    account that only has such keys, as one made from the command line on a server with no
    other sign-in, may do everything with them.

    Raises:
        HTTPException: 403 for a script key, or 503 when accounts are unavailable.
    """
    key = presented_key(request)
    try:
        refused = (
            key is not None
            and await is_script_key(session, key)
            and bool(await ways_to_sign_in(session, user.id))
        )
    except SQLAlchemyError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The account database is unavailable.",
        ) from exc
    if refused:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="To keep your account safe, a script key cannot do this. Sign out, sign in "
            "with your password, GitHub, or Google, and try again.",
        )


PersonOnly = Depends(require_person)
"""For a route that changes who can get in, what is paid, or whether the account exists."""
