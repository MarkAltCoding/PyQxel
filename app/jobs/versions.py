"""Mark one account's saved work, made before versions were recorded, with its version.

Reports, reviews, picks, backtests, simulations, and saved entries record the PyQxel
version that made them (``app_version``). Those saved before that are blank; this marks
one account's: ``pre-release`` before v0.1.0 was released, ``0.1.0`` after. Other accounts'
are left blank. Back up the database first; it only fills blank versions, and prints what
it would change unless ``--yes`` is given::

    python -m app.jobs.versions backfill                  # ADMIN_EMAIL's account
    python -m app.jobs.versions backfill someone@example.com --yes
"""

import argparse
import asyncio
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.db.session import close_database, get_sessionmaker, init_db
from app.db.tables import (
    AnalysisRecord,
    BacktestRecord,
    PicksRecord,
    PortfolioAnalysisRecord,
    SavedStateRecord,
    SimulationRecord,
)
from app.db.users import find_user_by_email

FIRST_RELEASE: datetime = datetime(2026, 11, 24, 23, 25, 39, tzinfo=timezone.utc)
"""When v0.1.0 was tagged: work saved before it was made by a pre-release version."""

FIRST_VERSION: str = "0.1.0"
PRE_RELEASE: str = "pre-release"

TABLES: tuple[tuple[Any, Any], ...] = (
    (AnalysisRecord, AnalysisRecord.created_at),
    (PortfolioAnalysisRecord, PortfolioAnalysisRecord.created_at),
    (PicksRecord, PicksRecord.created_at),
    (BacktestRecord, BacktestRecord.created_at),
    (SimulationRecord, SimulationRecord.created_at),
    (SavedStateRecord, SavedStateRecord.updated_at),
)
"""Each table of saved work, and the moment that says which version made a row."""


async def backfill(session: AsyncSession, user_id: str, apply: bool) -> dict[str, dict[str, int]]:
    """Count, and with ``apply`` fill, ``user_id``'s blank versions in every table: how
    many rows each table has before and after v0.1.0."""
    counts: dict[str, dict[str, int]] = {}
    for table, moment in TABLES:
        blank = and_(table.user_id == user_id, table.app_version.is_(None))
        found: dict[str, int] = {}
        for version, when in (
            (PRE_RELEASE, moment < FIRST_RELEASE),
            (FIRST_VERSION, moment >= FIRST_RELEASE),
        ):
            found[version] = (
                await session.scalar(select(func.count()).select_from(table).where(blank, when))
            ) or 0
            if apply and found[version]:
                await session.execute(update(table).where(blank, when).values(app_version=version))
        counts[table.__tablename__] = found
    if apply:
        await session.commit()
    return counts


async def _run(email: str | None, apply: bool) -> None:
    """Find the account and fill or count its versions, printing what changed."""
    email = email or get_settings().admin_email
    if not email:
        raise SystemExit("Name the account's email, or set ADMIN_EMAIL.")
    await init_db()
    try:
        async with get_sessionmaker()() as session:
            user = await find_user_by_email(session, email)
            if user is None:
                raise SystemExit("No account has that email.")
            counts = await backfill(session, user.id, apply)
    finally:
        await close_database()
    for table, found in counts.items():
        print(
            f"{table}: {found[PRE_RELEASE]} {PRE_RELEASE}, {found[FIRST_VERSION]} {FIRST_VERSION}"
        )
    print("Marked." if apply else "Nothing changed; add --yes to mark them.")


def main() -> None:
    """Parse the command line and run it."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = parser.add_subparsers(dest="command", required=True)
    fill = commands.add_parser("backfill", help="Mark one account's unversioned saved work.")
    fill.add_argument("email", nargs="?", help="The account; ADMIN_EMAIL's when left out.")
    fill.add_argument("--yes", action="store_true", help="Make the change, not only count it.")
    args = parser.parse_args()
    asyncio.run(_run(args.email, args.yes))


if __name__ == "__main__":
    main()
