"""Organizations: create, read, rename, delete, transfer ownership. Each route calls one
service function and has a rate-limit policy (ADR-0008)."""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core.deps import AppSettings, Authenticated, Client, DbSession, require_permission
from app.core.rate_limiting import ORG_CREATE_LIMITS, ORG_LIMITS, rate_limit
from app.schemas.errors import ORG_RESPONSES, RATE_LIMITED_RESPONSE, UNAUTHORIZED_RESPONSE, conflict
from app.schemas.organizations import OrgCreateIn, OrgOut, OrgUpdateIn, TransferIn
from app.services import organizations
from app.services.organizations import OrgContext

router = APIRouter(prefix="/orgs", tags=["organizations"])

LIMITED = Depends(rate_limit(ORG_LIMITS, signed_in=True))
Reader = Annotated[OrgContext, Depends(require_permission("org:read"))]
Editor = Annotated[OrgContext, Depends(require_permission("org:update"))]
Deleter = Annotated[OrgContext, Depends(require_permission("org:delete"))]
Transferor = Annotated[OrgContext, Depends(require_permission("org:transfer"))]


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=OrgOut,
    dependencies=[Depends(rate_limit(ORG_CREATE_LIMITS, signed_in=True))],
    responses={
        **UNAUTHORIZED_RESPONSE,
        **RATE_LIMITED_RESPONSE,
        **conflict("org.slug_taken", "org.limit_reached"),
    },
    summary="Create an organization (you become its owner)",
)
async def create(
    body: OrgCreateIn,
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
) -> OrgOut:
    org = await organizations.create(
        session, settings.org, current, name=body.name, slug=body.slug, client=client
    )
    return OrgOut.model_validate(org)


@router.get(
    "/{org_id}",
    response_model=OrgOut,
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="An organization you belong to",
)
async def read(context: Reader) -> OrgOut:
    return OrgOut.model_validate(context.organization)


@router.patch(
    "/{org_id}",
    response_model=OrgOut,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("org.slug_taken")},
    summary="Rename an organization or change its slug",
)
async def update(body: OrgUpdateIn, context: Editor, session: DbSession, client: Client) -> OrgOut:
    changes = body.model_dump(exclude_unset=True, exclude_none=True)
    org = await organizations.update(session, context, changes=changes, client=client)
    return OrgOut.model_validate(org)


@router.delete(
    "/{org_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Delete an organization with its members, roles and invitations",
)
async def delete(context: Deleter, session: DbSession, client: Client) -> None:
    await organizations.delete(session, context, client=client)


@router.post(
    "/{org_id}/transfer",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses={**ORG_RESPONSES, **conflict("org.transfer_to_self")},
    summary="Make another member the owner (you become an admin)",
)
async def transfer(
    body: TransferIn, context: Transferor, session: DbSession, client: Client
) -> None:
    await organizations.transfer_ownership(session, context, user_id=body.user_id, client=client)
