"""An organization's members: list, change role, remove (or leave)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.v1.organizations import LIMITED
from app.core.deps import Client, CurrentOrg, DbSession, require_permission
from app.core.pagination import Page, PaginationParams
from app.schemas.errors import ORG_RESPONSES, conflict
from app.schemas.organizations import MemberOut, MemberRoleIn
from app.services import organizations
from app.services.organizations import OrgContext

router = APIRouter(prefix="/orgs/{org_id}/members", tags=["members"])

Reader = Annotated[OrgContext, Depends(require_permission("members:read"))]
Updater = Annotated[OrgContext, Depends(require_permission("members:update"))]


@router.get(
    "",
    response_model=Page[MemberOut],
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Members and their roles, oldest first",
)
async def list_members(
    context: Reader, session: DbSession, page: Annotated[PaginationParams, Query()]
) -> Page[MemberOut]:
    found = await organizations.list_members(session, context, page)
    items = [MemberOut.of(membership) for membership in found.items]
    return Page(items=items, total=found.total, limit=page.limit, offset=page.offset)


@router.patch(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("org.last_owner")},
    summary="Change a member's role",
)
async def change_role(
    user_id: UUID, body: MemberRoleIn, context: Updater, session: DbSession, client: Client
) -> None:
    await organizations.change_role(
        session, context, user_id=user_id, role_id=body.role_id, client=client
    )


@router.delete(
    "/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("org.last_owner")},
    summary="Remove a member (`members:remove`), or leave (your own id)",
)
async def remove(user_id: UUID, context: CurrentOrg, session: DbSession, client: Client) -> None:
    await organizations.remove_member(session, context, user_id=user_id, client=client)
