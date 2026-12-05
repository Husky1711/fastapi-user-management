"""Bodies of the organization, member and role endpoints."""

import uuid
from datetime import datetime
from typing import Annotated, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.core.permissions import PERMISSIONS
from app.models import Invitation, Membership, Organization, OrganizationStatus, Role
from app.models.organization import SLUG_MAX_LENGTH, SLUG_PATTERN
from app.schemas.auth import MAX_EMAIL_INPUT, MAX_PASSWORD_INPUT, MAX_TOKEN_INPUT


def _lower(value: object) -> object:
    return value.strip().lower() if isinstance(value, str) else value


def _known_permissions(keys: list[str]) -> list[str]:
    unknown = sorted(set(keys) - set(PERMISSIONS))
    if unknown:
        raise ValueError(f"unknown permissions: {', '.join(unknown)}")
    return sorted(set(keys))


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]
Slug = Annotated[
    str,
    BeforeValidator(_lower),
    StringConstraints(pattern=SLUG_PATTERN, max_length=SLUG_MAX_LENGTH),
]
RoleKey = Annotated[str, StringConstraints(pattern="^[a-z][a-z0-9_]{1,49}$")]
RoleName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Description = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
Permissions = Annotated[
    list[Annotated[str, StringConstraints(max_length=64)]],
    Field(max_length=len(PERMISSIONS)),
    AfterValidator(_known_permissions),
]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Patch(_In):
    @model_validator(mode="after")
    def _not_empty(self) -> Self:
        if not self.model_fields_set:
            raise ValueError("send at least one field to change")
        return self


class OrgCreateIn(_In):
    name: Name
    slug: Slug = Field(description="Lowercase letters, digits and single hyphens; unique.")


class OrgUpdateIn(_Patch):
    name: Name | None = None
    slug: Slug | None = None


class OrgOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    status: OrganizationStatus
    created_at: datetime


class MyOrgOut(BaseModel):
    """An organization you belong to, with your role there."""

    id: uuid.UUID
    name: str
    slug: str
    role: str
    role_name: str

    @classmethod
    def of(cls, membership: Membership) -> "MyOrgOut":
        org, role = membership.organization, membership.role
        return cls(id=org.id, name=org.name, slug=org.slug, role=role.key, role_name=role.name)


class MemberOut(BaseModel):
    user_id: uuid.UUID
    email: str
    full_name: str | None
    role_id: uuid.UUID
    role: str
    joined_at: datetime

    @classmethod
    def of(cls, membership: Membership) -> "MemberOut":
        user, role = membership.user, membership.role
        return cls(
            user_id=user.id,
            email=user.email,
            full_name=user.full_name,
            role_id=role.id,
            role=role.key,
            joined_at=membership.created_at,
        )


class MemberRoleIn(_In):
    role_id: uuid.UUID


class TransferIn(_In):
    user_id: uuid.UUID = Field(description="The member who becomes the owner.")


class RoleOut(BaseModel):
    id: uuid.UUID
    key: str
    name: str
    description: str | None
    system: bool = Field(description="System roles are shared by every organization; read-only.")
    permissions: list[str]

    @classmethod
    def of(cls, role: Role) -> "RoleOut":
        return cls(
            id=role.id,
            key=role.key,
            name=role.name,
            description=role.description,
            system=role.is_system,
            permissions=[permission.key for permission in role.permissions],
        )


class RoleCreateIn(_In):
    key: RoleKey
    name: RoleName
    description: Description | None = None
    permissions: Permissions


class RoleUpdateIn(_Patch):
    name: RoleName | None = None
    description: Description | None = None
    permissions: Permissions | None = None


class InvitationIn(_In):
    email: str = Field(max_length=MAX_EMAIL_INPUT)
    role_id: uuid.UUID


class InvitationOut(BaseModel):
    """Pending invitations show the full address: the inviter typed it."""

    id: uuid.UUID
    email: str
    role: str
    created_at: datetime
    expires_at: datetime

    @classmethod
    def of(cls, invitation: Invitation) -> "InvitationOut":
        return cls(
            id=invitation.id,
            email=invitation.email,
            role=invitation.role.key,
            created_at=invitation.created_at,
            expires_at=invitation.expires_at,
        )


class AcceptIn(_In):
    token: str = Field(min_length=1, max_length=MAX_TOKEN_INPUT)


class AcceptNewIn(AcceptIn):
    password: str = Field(max_length=MAX_PASSWORD_INPUT)
    full_name: str | None = Field(default=None, max_length=200)


def joined(organization: Organization, role: Role) -> MyOrgOut:
    return MyOrgOut(
        id=organization.id,
        name=organization.name,
        slug=organization.slug,
        role=role.key,
        role_name=role.name,
    )
