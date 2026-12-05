"""Housekeeping: delete sessions, one-time tokens and invitations long past their expiry.
Run from cron or a Kubernetes CronJob (`python -m app.cli cleanup`), e.g. daily."""

from datetime import datetime, timedelta

from sqlalchemy.ext.asyncio import AsyncSession

from app.infra.database import transaction
from app.repositories.maintenance import EXPIRING, MaintenanceRepository

BATCH = 1000  # short transactions: never one long lock on a busy table


async def cleanup(session: AsyncSession, *, now: datetime, keep: timedelta) -> dict[str, int]:
    """Rows that expired more than `keep` ago, per table. Audit entries are never touched."""
    before = now - keep
    deleted: dict[str, int] = {}
    for model in EXPIRING:
        total = 0
        while True:
            async with transaction(session):
                count = await MaintenanceRepository(session).delete_expired(
                    model, before=before, batch=BATCH
                )
            total += count
            if count < BATCH:
                break
        deleted[model.__tablename__] = total
    return deleted
