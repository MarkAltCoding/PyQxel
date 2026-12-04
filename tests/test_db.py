"""Tests for the results database: its migrations, and storing backtest results.

Each test runs against the empty in-memory SQLite database set up in ``conftest``,
which ``init_db`` has migrated to the latest revision.
"""

from collections.abc import AsyncIterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, func, inspect, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.version import __version__
from app.db import session as db_session
from app.db.backtests import delete_backtest, get_backtest, list_backtests, save_backtest
from app.db.session import (
    MIGRATIONS_DIR,
    close_database,
    configure_database,
    get_engine,
    get_sessionmaker,
    init_db,
)
from app.db.screener import finish_run, replace_universe, start_run
from app.db.tables import (
    ApiKeyRecord,
    BacktestRecord,
    Base,
    ScreenerRunRecord,
    ScreenerStockRecord,
    as_utc,
)
from app.models.backtest import (
    BacktestResponse,
    BuyAndHold,
    CustomStrategy,
    EquityPoint,
    PerformanceMetrics,
    SmaCrossover,
)

pytestmark = pytest.mark.asyncio

START = datetime(2025, 1, 2, 5, tzinfo=timezone.utc)


OWNER: str = "00000000-0000-0000-0000-000000000001"
"""The account the stored results belong to."""


def _metrics(total_return: float, sharpe: float | None = 1.2) -> PerformanceMetrics:
    """Performance metrics with the given headline numbers."""
    return PerformanceMetrics(
        start=START,
        end=START + timedelta(days=2),
        observations=2,
        total_return=total_return,
        annualized_volatility=0.2,
        sharpe_ratio=sharpe,
        max_drawdown=-0.1,
    )


def _result(
    symbol: str = "SPY",
    strategy: BuyAndHold | SmaCrossover | None = None,
    total_return: float = 0.05,
) -> BacktestResponse:
    """A small, unsaved backtest response."""
    return BacktestResponse(
        symbol=symbol,
        period="1y",
        interval="1d",
        periods_per_year=252,
        strategy=strategy or SmaCrossover(fast=20, slow=50),
        cost_bps=5.0,
        risk_free_rate=0.0,
        metrics=_metrics(total_return),
        benchmark=_metrics(0.08, sharpe=None),
        trades=3,
        exposure=0.5,
        equity_curve=[
            EquityPoint(timestamp=START + timedelta(days=day), strategy=1 + day / 100, benchmark=1)
            for day in range(3)
        ],
        coverage="full",
    )


@pytest_asyncio.fixture
async def session() -> AsyncIterator[AsyncSession]:
    """A session on the test database."""
    async with get_sessionmaker()() as session:
        yield session


async def test_saved_backtest_reads_back_unchanged(session: AsyncSession) -> None:
    """A stored result is returned in full, with the ID and time it was saved under."""
    original = _result()

    saved = await save_backtest(session, OWNER, original)
    loaded = await get_backtest(session, OWNER, saved.id)  # type: ignore[arg-type]

    assert saved.id is not None
    assert saved.saved_at is not None and saved.saved_at.tzinfo is not None
    assert loaded == saved
    assert loaded.model_dump(exclude={"id", "saved_at", "app_version"}) == original.model_dump(
        exclude={"id", "saved_at", "app_version"}
    )
    # It says which version made it.
    assert loaded.app_version == __version__


async def test_unknown_id_reads_as_none(session: AsyncSession) -> None:
    """Looking up an ID that was never stored returns ``None``."""
    assert await get_backtest(session, OWNER, uuid4()) is None


async def test_list_is_newest_first_with_headline_metrics(session: AsyncSession) -> None:
    """Listings summarize each result without its curve, the latest first."""
    first = await save_backtest(session, OWNER, _result(total_return=0.01))
    second = await save_backtest(session, OWNER, _result(total_return=0.02))

    page = await list_backtests(session, OWNER)

    assert page.total == 2
    assert [item.id for item in page.items] == [second.id, first.id]
    summary = page.items[0]
    assert summary.symbol == "SPY"
    assert summary.strategy == "sma_crossover"
    assert summary.total_return == 0.02
    assert summary.sharpe_ratio == 1.2
    assert summary.benchmark_total_return == 0.08
    assert summary.saved_at == second.saved_at


async def test_list_filters_and_pages(session: AsyncSession) -> None:
    """Symbol and strategy filters combine, and ``total`` counts every page."""
    for _ in range(3):
        await save_backtest(session, OWNER, _result("SPY"))
    await save_backtest(session, OWNER, _result("SPY", BuyAndHold()))
    await save_backtest(session, OWNER, _result("QQQ"))

    spy = await list_backtests(session, OWNER, symbol="spy", limit=2)
    crossover = await list_backtests(session, OWNER, symbol="SPY", strategy="sma_crossover")
    last_page = await list_backtests(session, OWNER, symbol="SPY", limit=2, offset=4)

    assert spy.total == 4 and len(spy.items) == 2
    assert all(item.symbol == "SPY" for item in spy.items)
    assert crossover.total == 3
    assert last_page.total == 4 and last_page.items == []


async def test_custom_code_is_stored_in_its_own_columns(session: AsyncSession) -> None:
    """A custom strategy's source and language go in their columns, not the result JSON,
    and read back in place; built-in strategies leave the columns empty."""
    code = "def strategy(bars):\n    return bars['Close'] * 0 + 1"
    custom = _result().model_copy(update={"strategy": CustomStrategy(language="python", code=code)})

    saved = await save_backtest(session, OWNER, custom)
    built_in = await save_backtest(session, OWNER, _result())
    record = await session.get(BacktestRecord, str(saved.id))
    built_in_record = await session.get(BacktestRecord, str(built_in.id))
    loaded = await get_backtest(session, OWNER, saved.id)  # type: ignore[arg-type]

    assert record is not None and built_in_record is not None
    assert (record.strategy, record.language, record.code) == ("custom", "python", code)
    assert record.result["strategy"] == {"type": "custom"}
    assert (built_in_record.code, built_in_record.language) == (None, None)
    assert loaded == saved
    listed = await list_backtests(session, OWNER, strategy="custom")
    assert [item.id for item in listed.items] == [saved.id]


async def test_delete_removes_only_that_result(session: AsyncSession) -> None:
    """Deleting reports whether the ID existed and leaves other results alone."""
    kept = await save_backtest(session, OWNER, _result())
    dropped = await save_backtest(session, OWNER, _result())

    assert await delete_backtest(session, OWNER, dropped.id) is True  # type: ignore[arg-type]
    assert await delete_backtest(session, OWNER, dropped.id) is False  # type: ignore[arg-type]
    assert await get_backtest(session, OWNER, dropped.id) is None  # type: ignore[arg-type]
    assert await get_backtest(session, OWNER, kept.id) is not None  # type: ignore[arg-type]


async def test_file_database_persists_across_engines(tmp_path: Path) -> None:
    """A SQLite file, and its missing parent folder, outlive the engine that wrote them."""
    url = f"sqlite+aiosqlite:///{tmp_path / 'nested' / 'results.db'}"
    await close_database()
    configure_database(url)
    assert await init_db() is True
    async with get_sessionmaker()() as session:
        saved = await save_backtest(session, OWNER, _result())
    await close_database()

    configure_database(url)
    async with get_sessionmaker()() as session:
        assert await get_backtest(session, OWNER, saved.id) == saved  # type: ignore[arg-type]
    await close_database()


async def test_unreachable_database_does_not_fail_startup() -> None:
    """``init_db`` reports a database it cannot reach instead of raising."""
    await close_database()
    configure_database("sqlite+aiosqlite:////nonexistent-root-dir/x/results.db")

    assert await init_db() is False


async def test_engine_is_created_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Without explicit configuration, ``DATABASE_URL`` picks the database."""
    await close_database()
    monkeypatch.setattr(
        db_session, "get_settings", lambda: type("S", (), {"database_url": "sqlite+aiosqlite://"})
    )

    assert db_session.get_engine().url.render_as_string() == "sqlite+aiosqlite://"


def _alembic_config(connection: Connection) -> Config:
    """An Alembic config that migrates ``connection``, as ``init_db`` does."""
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    config.attributes["connection"] = connection
    return config


def _schema_drift(connection: Connection) -> list[object]:
    """Differences between the migrated schema and the ORM models."""
    context = MigrationContext.configure(connection, opts={"compare_type": True})
    drift: list[object] = compare_metadata(context, Base.metadata)
    return drift


def _current_revision(connection: Connection) -> str | None:
    """The revision the database is at."""
    return MigrationContext.configure(connection).get_current_revision()


async def test_migrations_match_the_models() -> None:
    """The latest migration builds exactly the tables the models declare.

    Fails when a model changes without a migration; generate one with
    ``alembic revision --autogenerate -m "..."``.
    """
    async with get_engine().connect() as connection:
        assert await connection.run_sync(_schema_drift) == []


async def test_database_is_at_the_latest_revision() -> None:
    """``init_db`` records the head revision, and running it again changes nothing."""
    head = ScriptDirectory(str(MIGRATIONS_DIR)).get_current_head()

    assert await init_db() is True
    async with get_engine().connect() as connection:
        assert await connection.run_sync(_current_revision) == head


async def test_migrations_downgrade_and_upgrade_cleanly() -> None:
    """Every migration can be reverted to an empty database and reapplied."""
    async with get_engine().begin() as connection:
        await connection.run_sync(lambda sync: command.downgrade(_alembic_config(sync), "base"))
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
    assert tables == ["alembic_version"]

    assert await init_db() is True
    async with get_engine().connect() as connection:
        assert await connection.run_sync(_schema_drift) == []


async def test_sign_in_keys_get_an_expiry_when_migrated() -> None:
    """Revision 0012 gives working sign-in keys a month from the upgrade, deletes revoked
    sign-in keys, and leaves keys for scripts without an expiry."""
    now = datetime.now(timezone.utc)
    async with get_engine().begin() as connection:
        await connection.run_sync(lambda sync: command.downgrade(_alembic_config(sync), "0011"))
        await connection.execute(
            text("INSERT INTO users (id, email, created_at) VALUES ('u1', 'a@example.com', :now)"),
            {"now": now},
        )
        for key_id, signed_in_with, revoked_at in (
            ("active", "github", None),
            ("signed-out", "google", now),
            ("script", None, None),
        ):
            await connection.execute(
                text(
                    "INSERT INTO api_keys (id, user_id, name, prefix, key_hash, created_at, "
                    "revoked_at, signed_in_with) VALUES (:id, 'u1', :id, 'pq_', :id, :now, "
                    ":revoked_at, :signed_in_with)"
                ),
                {
                    "id": key_id,
                    "now": now,
                    "revoked_at": revoked_at,
                    "signed_in_with": signed_in_with,
                },
            )

    assert await init_db() is True
    async with get_sessionmaker()() as session:
        keys = {record.id: record for record in await session.scalars(select(ApiKeyRecord))}
    assert set(keys) == {"active", "script"}
    assert keys["script"].expires_at is None
    expires_at = keys["active"].expires_at
    assert expires_at is not None
    assert timedelta(days=30) <= as_utc(expires_at) - now < timedelta(days=30, minutes=1)


@pytest.mark.parametrize("licensed", [False, True])
async def test_a_universe_built_on_yfinance_is_dropped_when_migrated(licensed: bool) -> None:
    """Revision 0035 drops the shared universe's stocks when the refresh that built them
    used yfinance and Nasdaq's feed, keeps a licensed one, and keeps every run either way."""
    from tests.test_screener_api import STOCKS

    # Written with today's columns first, then taken back to before the revision, which
    # drops the columns added since and keeps the rows.
    async with get_sessionmaker()() as session:
        await replace_universe(session, STOCKS)
        run_id = await start_run(session)
        await finish_run(session, run_id, stocks=len(STOCKS), licensed=licensed)
    async with get_engine().begin() as connection:
        await connection.run_sync(lambda sync: command.downgrade(_alembic_config(sync), "0034"))

    assert await init_db() is True
    async with get_sessionmaker()() as session:
        stocks = await session.scalar(select(func.count()).select_from(ScreenerStockRecord))
        runs = await session.scalar(select(func.count()).select_from(ScreenerRunRecord))
    assert stocks == (len(STOCKS) if licensed else 0)
    assert runs == 1
