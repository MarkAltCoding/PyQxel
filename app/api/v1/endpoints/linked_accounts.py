"""The GitHub and Google accounts that sign in to an account: listing them, removing one,
and allowing a removed one again."""

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Body, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.api.mail import notify
from app.api.sign_in_ways import PersonOnly, passwords_offered, ways_to_sign_in
from app.api.v1.endpoints.two_factor import require_code
from app.core.oauth import PROVIDER_LABELS
from app.core.security import CredentialsUnavailableError
from app.db.session import get_session
from app.db.tables import IdentityRecord
from app.db.users import allow_identity, find_identity, linked_identities, remove_identity

logger = logging.getLogger(__name__)

router = APIRouter()

Session = Annotated[AsyncSession, Depends(get_session)]


class LinkedAccount(BaseModel):
    """A GitHub or Google account that signs in to yours, or did until it was removed."""

    id: UUID
    provider: str = Field(description="Its provider, such as github.")
    label: str = Field(description="The provider's name, such as GitHub.")
    email: str = Field(description="The email it had when it last signed in.")
    linked_at: datetime
    removed: bool = Field(description="Whether it was removed, and so cannot sign in.")
    removable: bool = Field(
        description="Whether you could still sign in without it, which removing it needs."
    )


class LinkedAccounts(BaseModel):
    """The GitHub and Google accounts linked to yours."""

    accounts: list[LinkedAccount]
    password_offered: bool = Field(
        description="Whether this server offers signing in with a password, which can take "
        "the place of a linked account."
    )


class LinkedAccountChange(BaseModel):
    """What a change to a linked account needs."""

    code: str | None = Field(
        default=None,
        max_length=32,
        description="With two-factor sign-in on, a code from the authenticator app or a "
        "recovery code.",
    )


def _unavailable(exc: Exception) -> HTTPException:
    logger.error("Linked accounts are unavailable: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="The account database is unavailable.",
    )


async def _listed(session: AsyncSession, user_id: str) -> LinkedAccounts:
    accounts = [
        LinkedAccount(
            id=UUID(record.id),
            provider=record.provider,
            label=PROVIDER_LABELS.get(record.provider, record.provider),
            email=record.email,
            linked_at=record.created_at,
            removed=record.removed_at is not None,
            removable=bool(await ways_to_sign_in(session, user_id, without=record.id)),
        )
        for record in await linked_identities(session, user_id)
    ]
    return LinkedAccounts(accounts=accounts, password_offered=passwords_offered())


async def _own(session: AsyncSession, user_id: str, identity_id: UUID) -> IdentityRecord:
    record = await find_identity(session, user_id, str(identity_id))
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="No such account.")
    return record


@router.get("", response_model=LinkedAccounts, summary="List your linked accounts")
async def read_linked_accounts(user: CurrentUser, session: Session) -> LinkedAccounts:
    """Return the GitHub and Google accounts that sign in to yours, oldest first, and those
    you removed."""
    try:
        return await _listed(session, user.id)
    except SQLAlchemyError as exc:
        raise _unavailable(exc) from exc


@router.post(
    "/{identity_id}/remove",
    response_model=LinkedAccounts,
    summary="Remove a linked account",
    dependencies=[PersonOnly],
)
async def remove_linked_account(
    identity_id: UUID,
    user: CurrentUser,
    session: Session,
    change: Annotated[LinkedAccountChange, Body()],
    request: Request,
    tasks: BackgroundTasks,
) -> LinkedAccounts:
    """Stop a GitHub or Google account from signing in to yours, and sign out every device
    that signed in with that provider, this one too if it did. It stays listed, so that you
    can allow it again; until then, signing in with it is refused.

    Returns 400 for a missing or wrong two-factor code, 404 for an account that is not
    linked to yours, 409 when you could not sign in without it, and 429 beyond the codes
    allowed.
    """
    try:
        record = await _own(session, user.id, identity_id)
        label = PROVIDER_LABELS.get(record.provider, record.provider)
        if record.removed_at is None:
            await require_code(session, user.id, change.code, request)

            async def spare() -> bool:
                return bool(await ways_to_sign_in(session, user.id, without=str(identity_id)))

            if not await remove_identity(session, user.id, str(identity_id), spare):
                raise HTTPException(
                    status_code=status.HTTP_409_CONFLICT,
                    detail=f"Your {label} account is the only way to sign in to this account. "
                    "Choose a password first, with Forgot password on the sign-in page.",
                )
            notify(
                tasks,
                user.email,
                f"{label} was removed from your PyQxel account",
                f"A {label} account can no longer sign in to your PyQxel account: it was "
                "removed in Settings.",
                "sign_in_notice",
            )
        return await _listed(session, user.id)
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc


@router.post(
    "/{identity_id}/allow",
    response_model=LinkedAccounts,
    summary="Allow a removed account again",
    dependencies=[PersonOnly],
)
async def allow_linked_account(
    identity_id: UUID,
    user: CurrentUser,
    session: Session,
    change: Annotated[LinkedAccountChange, Body()],
    request: Request,
    tasks: BackgroundTasks,
) -> LinkedAccounts:
    """Let a GitHub or Google account you removed sign in to yours again.

    Returns 400 for a missing or wrong two-factor code, 404 for an account that was never
    linked to yours, and 429 beyond the codes allowed.
    """
    try:
        record = await _own(session, user.id, identity_id)
        label = PROVIDER_LABELS.get(record.provider, record.provider)
        if record.removed_at is not None:
            await require_code(session, user.id, change.code, request)
            await allow_identity(session, user.id, str(identity_id))
            notify(
                tasks,
                user.email,
                f"{label} was added to your PyQxel account",
                f"A {label} account can sign in to your PyQxel account again: it was allowed "
                "in Settings.",
                "sign_in_notice",
            )
        return await _listed(session, user.id)
    except (SQLAlchemyError, CredentialsUnavailableError) as exc:
        await session.rollback()
        raise _unavailable(exc) from exc
