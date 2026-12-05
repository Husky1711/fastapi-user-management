"""Invitations: an organization invites by email; the invitee accepts with the emailed token,
signed in or by creating an account."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.api.v1.organizations import LIMITED
from app.core import clock
from app.core.deps import AppSettings, Authenticated, Client, DbSession, Mail, require_permission
from app.core.pagination import Page, PaginationParams
from app.core.rate_limiting import INVITE_LIMITS, ORG_LIMITS, TOKEN_LIMITS, rate_limit
from app.schemas.auth import SignupAcceptedOut
from app.schemas.errors import (
    AUTH_RATE_LIMITED_RESPONSE,
    NOT_FOUND_RESPONSE,
    ORG_RESPONSES,
    RATE_LIMITED_RESPONSE,
    UNAUTHORIZED_RESPONSE,
    conflict,
)
from app.schemas.organizations import (
    AcceptIn,
    AcceptNewIn,
    InvitationIn,
    InvitationOut,
    MyOrgOut,
    joined,
)
from app.services import invitations
from app.services.organizations import OrgContext

router = APIRouter(tags=["invitations"])
ORG = "/orgs/{org_id}/invitations"

Inviter = Annotated[OrgContext, Depends(require_permission("members:invite"))]
Reader = Annotated[OrgContext, Depends(require_permission("invitations:read"))]
Revoker = Annotated[OrgContext, Depends(require_permission("invitations:revoke"))]


@router.post(
    ORG,
    status_code=status.HTTP_201_CREATED,
    response_model=InvitationOut,
    dependencies=[Depends(rate_limit(INVITE_LIMITS, signed_in=True))],
    responses={**ORG_RESPONSES, **conflict("member.exists", "invitation.pending")},
    summary="Invite someone by email, with a role",
)
async def invite(
    body: InvitationIn,
    context: Inviter,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    mail: Mail,
) -> InvitationOut:
    invitation, email = await invitations.invite(
        session,
        settings,
        context,
        email=body.email,
        role_id=body.role_id,
        client=client,
        now=clock.now(),
    )
    mail.send_later(email)
    return InvitationOut.of(invitation)


@router.get(
    ORG,
    response_model=Page[InvitationOut],
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Pending invitations, oldest first",
)
async def list_invitations(
    context: Reader, session: DbSession, page: Annotated[PaginationParams, Query()]
) -> Page[InvitationOut]:
    found = await invitations.list_pending(session, context, page)
    items = [InvitationOut.of(invitation) for invitation in found.items]
    return Page(items=items, total=found.total, limit=page.limit, offset=page.offset)


@router.post(
    ORG + "/{invitation_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[LIMITED],
    responses=ORG_RESPONSES,
    summary="Revoke a pending invitation (its link stops working)",
)
async def revoke(invitation_id: UUID, context: Revoker, session: DbSession, client: Client) -> None:
    await invitations.revoke(
        session, context, invitation_id=invitation_id, client=client, now=clock.now()
    )


@router.post(
    "/invitations/accept",
    response_model=MyOrgOut,
    dependencies=[Depends(rate_limit(ORG_LIMITS, signed_in=True))],
    responses={
        **UNAUTHORIZED_RESPONSE,
        **RATE_LIMITED_RESPONSE,
        **NOT_FOUND_RESPONSE,
        **conflict("member.exists", "org.limit_reached"),
    },
    summary="Join the organization (signed in with the invited email)",
)
async def accept(
    body: AcceptIn,
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
) -> MyOrgOut:
    organization, role = await invitations.accept(
        session, settings, current, token=body.token, client=client, now=clock.now()
    )
    return joined(organization, role)


@router.post(
    "/invitations/accept-new",
    status_code=status.HTTP_201_CREATED,
    response_model=SignupAcceptedOut,
    dependencies=[Depends(rate_limit(TOKEN_LIMITS))],
    responses={
        **NOT_FOUND_RESPONSE,
        **AUTH_RATE_LIMITED_RESPONSE,
        **conflict("invitation.account_exists"),
    },
    summary="Create an account for the invited email and join (then log in)",
)
async def accept_with_new_account(
    body: AcceptNewIn, session: DbSession, client: Client
) -> SignupAcceptedOut:
    await invitations.accept_with_new_account(
        session,
        token=body.token,
        password=body.password,
        full_name=body.full_name,
        client=client,
        now=clock.now(),
    )
    return SignupAcceptedOut(detail="Your account is ready and you've joined: log in to continue.")
