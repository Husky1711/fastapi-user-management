"""An organization's roles: the system roles (read-only) and its own custom roles."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.v1.organizations import LIMITED
from app.core.deps import AppSettings, Client, DbSession, require_permission
from app.core.pagination import Page, PaginationParams
from app.schemas.errors import ORG_RESPONSES, conflict
from app.schemas.organizations import RoleCreateIn, RoleOut, RoleUpdateIn
from app.services import organizations
from app.services.organizations import OrgContext

router = APIRouter(prefix="/orgs/{org_id}/roles", tags=["roles"])

Reader = Annotated[OrgContext, Depends(require_permission("roles:read"))]
Manager = Annotated[OrgContext, Depends(require_permission("roles:manage"))]


@router.get(
    "",
    response_model=Page[RoleOut],
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Roles you can give in this organization, with their permissions",
)
async def list_roles(
    context: Reader, session: DbSession, page: Annotated[PaginationParams, Query()]
) -> Page[RoleOut]:
    roles = await organizations.list_roles(session, context)  # bounded: ORG__MAX_CUSTOM_ROLES
    items = [RoleOut.of(role) for role in roles[page.offset : page.offset + page.limit]]
    return Page(items=items, total=len(roles), limit=page.limit, offset=page.offset)


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=RoleOut,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("role.key_taken", "role.limit_reached")},
    summary="Create a custom role",
)
async def create_role(
    body: RoleCreateIn, context: Manager, session: DbSession, client: Client, settings: AppSettings
) -> RoleOut:
    role = await organizations.create_role(
        session,
        settings.org,
        context,
        key=body.key,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
        client=client,
    )
    return RoleOut.of(role)


@router.patch(
    "/{role_id}",
    response_model=RoleOut,
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Change a custom role's name, description or permissions",
)
async def update_role(
    role_id: UUID, body: RoleUpdateIn, context: Manager, session: DbSession, client: Client
) -> RoleOut:
    role = await organizations.update_role(
        session,
        context,
        role_id=role_id,
        name=body.name,
        description=body.description,
        permissions=body.permissions,
        sent=frozenset(body.model_fields_set),
        client=client,
    )
    return RoleOut.of(role)


@router.delete(
    "/{role_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("role.in_use")},
    summary="Delete a custom role nobody has",
)
async def delete_role(role_id: UUID, context: Manager, session: DbSession, client: Client) -> None:
    await organizations.delete_role(session, context, role_id=role_id, client=client)
