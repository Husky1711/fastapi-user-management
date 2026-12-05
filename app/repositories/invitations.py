from datetime import datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from app.core.pagination import PaginationParams
from app.models import Invitation
from app.repositories.base import Repository, Slice


class InvitationRepository(Repository):
    unscoped = frozenset({"add", "lock_by_token"})  # insert; the invitee holds only the token

    def add(self, invitation: Invitation) -> None:
        self.session.add(invitation)

    async def list_pending(
        self, *, organization_id: UUID, page: PaginationParams
    ) -> Slice[Invitation]:
        """Not accepted or revoked (expired ones included: the list shows their expiry)."""
        statement = (
            select(Invitation)
            .where(
                Invitation.organization_id == organization_id,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
            )
            .options(joinedload(Invitation.role))
            .order_by(Invitation.created_at, Invitation.id)
        )
        return await self._page(statement, page)

    async def get_pending(self, *, organization_id: UUID, invitation_id: UUID) -> Invitation | None:
        statement = select(Invitation).where(
            Invitation.id == invitation_id,
            Invitation.organization_id == organization_id,
            Invitation.accepted_at.is_(None),
            Invitation.revoked_at.is_(None),
        )
        return (await self.session.execute(statement)).scalar_one_or_none()

    async def lock_by_token(self, token_hash: bytes, *, now: datetime) -> Invitation | None:
        """A usable invitation, locked; with its organization."""
        statement = (
            select(Invitation)
            .where(
                Invitation.token_hash == token_hash,
                Invitation.accepted_at.is_(None),
                Invitation.revoked_at.is_(None),
                Invitation.expires_at > now,
            )
            .options(joinedload(Invitation.organization))
            .with_for_update(of=Invitation)
        )
        return (await self.session.execute(statement)).scalar_one_or_none()
