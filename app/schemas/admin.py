"""Bodies of the audit-log and platform-admin endpoints."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.core.pagination import PaginationParams
from app.models import OrganizationStatus, UserStatus
from app.repositories import AuditFilters


class AuditQuery(PaginationParams):
    """Filters and page of an audit list (query parameters)."""

    action: str | None = Field(default=None, max_length=100, examples=["member.removed"])
    actor_user_id: uuid.UUID | None = None
    since: datetime | None = Field(default=None, description="Inclusive.")
    until: datetime | None = Field(default=None, description="Exclusive.")

    @model_validator(mode="after")
    def _aware(self) -> "AuditQuery":
        for moment in (self.since, self.until):
            if moment is not None and moment.tzinfo is None:
                raise ValueError("since/until need a time zone (e.g. 2026-12-05T10:00:00Z)")
        return self

    def filters(self) -> AuditFilters:
        return AuditFilters(
            action=self.action, actor_user_id=self.actor_user_id, since=self.since, until=self.until
        )


class AdminAuditQuery(AuditQuery):
    organization_id: uuid.UUID | None = None


class AuditOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    created_at: datetime
    action: str
    actor_user_id: uuid.UUID | None
    organization_id: uuid.UUID | None
    target_type: str | None
    target_id: str | None
    ip: str | None
    request_id: str | None
    # Any: free-form, already redacted when written.
    details: dict[str, Any]


class UserQuery(PaginationParams):
    q: str | None = Field(default=None, max_length=320, description="Email starts with this.")
    status: UserStatus | None = None


class OrgQuery(PaginationParams):
    q: str | None = Field(default=None, max_length=63, description="Slug starts with this.")
    status: OrganizationStatus | None = None


class AdminUserOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str | None
    status: UserStatus
    email_verified: bool
    is_platform_admin: bool
    created_at: datetime
    last_login_at: datetime | None
