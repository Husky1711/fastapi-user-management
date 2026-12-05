"""PostgreSQL engine, session factory and the one way to run a transaction."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.core.config import DatabaseSettings
from app.core.logging import get_logger

log = get_logger(__name__)


def create_engine(settings: DatabaseSettings) -> AsyncEngine:
    return create_async_engine(
        settings.url.get_secret_value(),
        pool_size=settings.pool_size,
        max_overflow=settings.max_overflow,
        pool_timeout=settings.pool_timeout_seconds,
        pool_pre_ping=True,
        # Errors would otherwise carry each statement's bound values (password hashes, token
        # hashes, emails) into tracebacks and the error log (step 3 review round 10, M1).
        hide_parameters=True,
        echo=settings.echo,
        connect_args={"timeout": settings.connect_timeout_seconds},
    )


def create_session_factory(engine: AsyncEngine) -> async_sessionmaker[AsyncSession]:
    # expire_on_commit=False: objects stay readable after commit (no lazy reload in async code).
    # autoflush=False: queries never write half-built objects behind the service's back.
    return async_sessionmaker(engine, expire_on_commit=False, autoflush=False)


_IN_UNIT_OF_WORK = "app.unit_of_work"  # marker in `session.info`


@dataclass(slots=True)
class UnitOfWork:
    """What `transaction()` tells its caller about how far it got."""

    # True once the block and its savepoint have succeeded and the outer COMMIT was sent. A
    # failure after that is ambiguous (the commit may have been applied); before it, nothing
    # of the block was applied.
    committing: bool = False


class NestedUnitOfWork(RuntimeError):
    """`transaction()` was entered while one is already running on the same session."""


@asynccontextmanager
async def transaction(session: AsyncSession) -> AsyncIterator[UnitOfWork]:
    """The service's unit of work: commit if the block succeeds, undo it if it raises.

    The block always runs in a SAVEPOINT (inside the transaction the request's dependencies
    may already have begun). On failure only the savepoint is rolled back, which expires only
    the objects changed in the block, and the now-empty outer transaction is committed, so
    what was loaded before (the current user) stays readable (step 2 reviews R2-02, R3-06).
    On success everything is committed before the response is built.

    All writes belong inside the block. Not reentrant: one unit of work per service call; a
    nested call raises instead of committing the outer call's half-done work. Sessions don't
    autoflush: the block's pending changes are written when the savepoint closes, so a write
    can still fail after the block's last line; `UnitOfWork.committing` tells the two apart.
    """
    if session.info.get(_IN_UNIT_OF_WORK):
        raise NestedUnitOfWork("transaction() is already running on this session")
    session.info[_IN_UNIT_OF_WORK] = True
    unit = UnitOfWork()
    try:
        if not session.in_transaction():
            await session.begin()
        try:
            async with session.begin_nested():
                yield unit
        except BaseException:
            await _end_after_failure(session)
            raise
        unit.committing = True
        await session.commit()
    finally:
        session.info.pop(_IN_UNIT_OF_WORK, None)


async def _end_after_failure(session: AsyncSession) -> None:
    """The savepoint is already rolled back; end the outer transaction without expiring
    loaded objects. If the connection itself failed, fall back to a rollback."""
    try:
        await session.commit()
    except Exception as error:  # the block's own error is re-raised by the caller
        log.warning("ending a failed unit of work failed; rolled back", error=type(error).__name__)
        await session.rollback()


UNIQUE_VIOLATION = "23505"
FOREIGN_KEY_VIOLATION = "23503"


def is_unique_violation(error: IntegrityError, constraint: str) -> bool:
    """True only for a violation of this unique constraint; every other integrity error is a
    bug and must not be mistaken for "already exists". Decided by the driver's SQLSTATE
    (23505) and exact constraint name, not by searching the message text."""
    cause = error.orig.__cause__ if error.orig is not None else None  # the asyncpg error
    sqlstate = getattr(cause, "sqlstate", None)
    return sqlstate == UNIQUE_VIOLATION and getattr(cause, "constraint_name", None) == constraint


def is_foreign_key_violation(error: IntegrityError) -> bool:
    """True when a row is still referenced (or refers to a missing row): SQLSTATE 23503."""
    cause = error.orig.__cause__ if error.orig is not None else None
    return getattr(cause, "sqlstate", None) == FOREIGN_KEY_VIOLATION


async def end_read(session: AsyncSession) -> None:
    """Finish the current (read-only) transaction now, returning its connection to the pool,
    before slow work such as password hashing (step 2 review R2-03). Loaded objects stay
    readable (`expire_on_commit=False`)."""
    if session.in_transaction():
        await session.commit()


async def ping_database(engine: AsyncEngine, head: str | None = None) -> None:
    """The database answers and, if `head` is given, is migrated to it: an instance must
    not take traffic against a schema older than its code (step 2 review, R1-09)."""
    async with engine.connect() as connection:
        if head is None:
            await connection.execute(text("SELECT 1"))
            return
        found = await connection.execute(text("SELECT version_num FROM alembic_version"))
        versions = set(found.scalars())
    if versions != {head}:
        raise SchemaBehind(f"database at {sorted(versions)}, code needs {head}")


class SchemaBehind(RuntimeError):
    """The database isn't migrated to the code's head (run `alembic upgrade head`)."""


def migration_head() -> str:
    """The newest migration shipped with the code (read once, at startup)."""
    root = Path(__file__).resolve().parents[2]
    config = Config(str(root / "alembic.ini"))
    config.set_main_option("script_location", str(root / "migrations"))
    head = ScriptDirectory.from_config(config).get_current_head()
    if head is None:
        raise RuntimeError("no migrations found")
    return head
