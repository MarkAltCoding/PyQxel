"""Tests for the version saved work records, and marking one account's older work."""

import asyncio
from datetime import datetime, timezone

from fastapi.testclient import TestClient

from app.db.session import get_sessionmaker
from app.db.tables import SavedStateRecord
from app.db.users import User
from app.jobs.versions import FIRST_RELEASE, backfill
from app.main import app
from app.version import __version__
from tests.conftest import make_user

client = TestClient(app)


def test_the_version_comes_from_package_json_and_the_account_reports_it() -> None:
    import json
    from pathlib import Path

    package = json.loads((Path(__file__).parents[1] / "web" / "package.json").read_text())
    assert __version__ == package["version"] != "0.0.0"
    assert client.get("/api/v1/me").json()["server_version"] == __version__
    assert client.get("/health").json()["version"] == __version__


def test_backfill_marks_one_accounts_blank_versions_by_date(user: User) -> None:
    async def run() -> tuple[dict[str, dict[str, int]], list[tuple[str, str, str | None]]]:
        other = await make_user("other@example.com")
        before = datetime(2026, 11, 1, tzinfo=timezone.utc)
        after = datetime(2026, 11, 30, tzinfo=timezone.utc)
        async with get_sessionmaker()() as session:
            session.add_all(
                [
                    SavedStateRecord(user_id=user.id, key="a", value="1", updated_at=before),
                    SavedStateRecord(user_id=user.id, key="b", value="1", updated_at=after),
                    SavedStateRecord(
                        user_id=user.id, key="c", value="1", updated_at=after, app_version="0.2.0"
                    ),
                    SavedStateRecord(user_id=other.id, key="a", value="1", updated_at=before),
                ]
            )
            await session.commit()
            counted = await backfill(session, user.id, apply=False)
            assert counted == await backfill(session, user.id, apply=True)
            rows = await session.execute(
                SavedStateRecord.__table__.select().order_by("user_id", "key")
            )
            kept = [
                (row.user_id == user.id and "me" or "other", row.key, row.app_version)
                for row in rows
            ]
        return counted, kept

    counted, kept = asyncio.run(run())

    assert counted["saved_state"] == {"pre-release": 1, "0.1.0": 1}
    assert counted["analyses"] == {"pre-release": 0, "0.1.0": 0}
    assert sorted(kept) == [
        ("me", "a", "pre-release"),
        ("me", "b", "0.1.0"),
        ("me", "c", "0.2.0"),
        ("other", "a", None),
    ]
    assert FIRST_RELEASE.year == 2026
