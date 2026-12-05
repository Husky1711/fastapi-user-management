"""Operator commands.

    echo "$ADMIN_PASSWORD" | python -m app.cli create-admin --email ops@example.com

The password is read from standard input (or prompted for, without echo, on a terminal) and
never accepted as an argument: arguments end up in shell history and process lists.
"""

import argparse
import asyncio
import getpass
import sys
from datetime import timedelta
from typing import TextIO

from sqlalchemy.exc import DBAPIError

from app.core import clock
from app.core.config import Settings, get_settings
from app.core.emails import InvalidEmail
from app.core.errors import Conflict
from app.core.redaction import mask_email
from app.core.security import WeakPassword, start_password_hashing, stop_password_hashing
from app.infra.database import create_engine, create_session_factory
from app.services.admin import create_platform_admin
from app.services.maintenance import cleanup

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_INVALID_INPUT = 2  # same code argparse uses for usage errors
UNDEFINED_TABLE = "42P01"  # PostgreSQL SQLSTATE: the schema hasn't been migrated


def database_problem(error: OSError | DBAPIError) -> str:
    """What to tell the operator; only a missing table means "run migrations"."""
    if isinstance(error, DBAPIError) and _sqlstate(error) == UNDEFINED_TABLE:
        return (
            "error: the database schema is missing or out of date; run migrations first "
            "(alembic upgrade head)."
        )
    return f"error: cannot use the database ({type(error).__name__})."


def _sqlstate(error: DBAPIError) -> str | None:
    """SQLSTATE of the driver error (asyncpg keeps it on the original exception)."""
    for candidate in (error.orig, getattr(error.orig, "__cause__", None)):
        code = getattr(candidate, "sqlstate", None)
        if isinstance(code, str):
            return code
    return None


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser(
        "create-admin", help="Create a platform admin (password read from standard input)."
    )
    create.add_argument("--email", required=True)
    clean = commands.add_parser(
        "cleanup",
        help="Delete sessions, one-time tokens and invitations that expired long ago "
        "(run daily from cron).",
    )
    clean.add_argument(
        "--keep-days",
        type=int,
        default=30,
        choices=range(1, 3651),
        metavar="DAYS",
        help="Keep expired rows this many days (default 30).",
    )
    return parser


def _read_password(stdin: TextIO) -> str:
    """Only the line ending is removed: spaces are valid password characters."""
    if stdin.isatty():
        return getpass.getpass("Password: ")
    return stdin.readline().rstrip("\r\n")


async def _create_admin(
    email: str, password: str, settings: Settings, out: TextIO, err: TextIO
) -> int:
    engine = create_engine(settings.database)
    await asyncio.to_thread(start_password_hashing, settings.auth.password_hash_workers)
    try:
        async with create_session_factory(engine)() as session:
            user = await create_platform_admin(session, email=email, password=password)
    except (InvalidEmail, WeakPassword) as error:
        print(f"error: {error}", file=err)
        return EXIT_INVALID_INPUT
    except Conflict:
        print("error: a user with this email already exists; nothing was changed.", file=err)
        return EXIT_FAILED
    except (OSError, DBAPIError) as error:
        print(database_problem(error), file=err)
        return EXIT_FAILED
    finally:
        await engine.dispose()
        await asyncio.to_thread(stop_password_hashing)
    print(f"Created platform admin {mask_email(user.email)} (id {user.id}).", file=out)
    return EXIT_OK


async def run(
    argv: list[str],
    *,
    stdin: TextIO,
    out: TextIO,
    err: TextIO,
    settings: Settings | None = None,
) -> int:
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exit_:
        return int(exit_.code or 0)
    settings = settings or get_settings()
    if args.command == "cleanup":
        return await _cleanup(timedelta(days=args.keep_days), settings, out, err)
    password = _read_password(stdin)
    return await _create_admin(args.email, password, settings, out, err)


async def _cleanup(keep: timedelta, settings: Settings, out: TextIO, err: TextIO) -> int:
    engine = create_engine(settings.database)
    try:
        async with create_session_factory(engine)() as session:
            deleted = await cleanup(session, now=clock.now(), keep=keep)
    except (OSError, DBAPIError) as error:
        print(database_problem(error), file=err)
        return EXIT_FAILED
    finally:
        await engine.dispose()
    summary = ", ".join(f"{count} {table}" for table, count in deleted.items())
    print(f"Deleted {summary}.", file=out)
    return EXIT_OK


def main() -> None:
    sys.exit(asyncio.run(run(sys.argv[1:], stdin=sys.stdin, out=sys.stdout, err=sys.stderr)))


if __name__ == "__main__":
    main()
