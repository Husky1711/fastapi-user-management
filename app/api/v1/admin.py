"""Platform administration (`users.is_platform_admin`): users, organizations, the audit log.
Every change is audited; to anyone else these routes answer 404."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from app.core import clock
from app.core.deps import Client, DbSession, PlatformAdmin
from app.core.pagination import Page
from app.core.rate_limiting import ADMIN_LIMITS, rate_limit
from app.models import OrganizationStatus, UserStatus
from app.schemas.admin import AdminAuditQuery, AdminUserOut, AuditOut, OrgQuery, UserQuery
from app.schemas.errors import (
    NOT_FOUND_RESPONSE,
    RATE_LIMITED_RESPONSE,
    UNAUTHORIZED_RESPONSE,
    conflict,
)
from app.schemas.organizations import OrgOut
from app.services import admin

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(rate_limit(ADMIN_LIMITS, signed_in=True))],
    responses={**UNAUTHORIZED_RESPONSE, **RATE_LIMITED_RESPONSE, **NOT_FOUND_RESPONSE},
)


@router.get("/users", response_model=Page[AdminUserOut], summary="Every account")
async def users(
    _: PlatformAdmin,
    session: DbSession,
    query: Annotated[UserQuery, Query()],
) -> Page[AdminUserOut]:
    found = await admin.list_users(session, email_prefix=query.q, status=query.status, page=query)
    items = [AdminUserOut.model_validate(user) for user in found.items]
    return Page(items=items, total=found.total, limit=query.limit, offset=query.offset)


async def _set_user(
    current: PlatformAdmin, session: DbSession, client: Client, user_id: UUID, to: UserStatus
) -> AdminUserOut:
    user = await admin.set_user_status(
        session, current, user_id=user_id, status=to, client=client, now=clock.now()
    )
    return AdminUserOut.model_validate(user)


_OWN = conflict("admin.own_account")


@router.post(
    "/users/{user_id}/disable",
    response_model=AdminUserOut,
    responses=_OWN,
    summary="Disable an account (its sessions end)",
)
async def disable_user(
    user_id: UUID, current: PlatformAdmin, session: DbSession, client: Client
) -> AdminUserOut:
    return await _set_user(current, session, client, user_id, UserStatus.DISABLED)


@router.post(
    "/users/{user_id}/enable", response_model=AdminUserOut, responses=_OWN, summary="Enable"
)
async def enable_user(
    user_id: UUID, current: PlatformAdmin, session: DbSession, client: Client
) -> AdminUserOut:
    return await _set_user(current, session, client, user_id, UserStatus.ACTIVE)


@router.delete(
    "/users/{user_id}",
    response_model=AdminUserOut,
    responses=_OWN,
    summary="Delete an account (soft: kept for the audit trail, never logs in again)",
)
async def delete_user(
    user_id: UUID, current: PlatformAdmin, session: DbSession, client: Client
) -> AdminUserOut:
    return await _set_user(current, session, client, user_id, UserStatus.DELETED)


@router.get("/organizations", response_model=Page[OrgOut], summary="Every organization")
async def organizations(
    _: PlatformAdmin,
    session: DbSession,
    query: Annotated[OrgQuery, Query()],
) -> Page[OrgOut]:
    found = await admin.list_organizations(
        session, slug_prefix=query.q, status=query.status, page=query
    )
    items = [OrgOut.model_validate(org) for org in found.items]
    return Page(items=items, total=found.total, limit=query.limit, offset=query.offset)


@router.post(
    "/organizations/{org_id}/suspend",
    response_model=OrgOut,
    summary="Suspend (members are refused on every org route)",
)
async def suspend(
    org_id: UUID, current: PlatformAdmin, session: DbSession, client: Client
) -> OrgOut:
    org = await admin.set_organization_status(
        session, current, organization_id=org_id, status=OrganizationStatus.SUSPENDED, client=client
    )
    return OrgOut.model_validate(org)


@router.post("/organizations/{org_id}/activate", response_model=OrgOut, summary="Reactivate")
async def activate(
    org_id: UUID, current: PlatformAdmin, session: DbSession, client: Client
) -> OrgOut:
    org = await admin.set_organization_status(
        session, current, organization_id=org_id, status=OrganizationStatus.ACTIVE, client=client
    )
    return OrgOut.model_validate(org)


@router.get("/audit", response_model=Page[AuditOut], summary="The whole audit log, newest first")
async def audit_log(
    _: PlatformAdmin,
    session: DbSession,
    query: Annotated[AdminAuditQuery, Query()],
) -> Page[AuditOut]:
    found = await admin.list_audit(
        session, filters=query.filters(), organization_id=query.organization_id, page=query
    )
    items = [AuditOut.model_validate(entry) for entry in found.items]
    return Page(items=items, total=found.total, limit=query.limit, offset=query.offset)
