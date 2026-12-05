"""The signed-in user's own account. Each route calls one service function and has a
rate-limit policy (`app.core.rate_limiting`, ADR-0008)."""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status

from app.core import clock
from app.core.deps import AppSettings, Authenticated, Client, DbSession, Mail
from app.core.pagination import Page, PaginationParams
from app.core.rate_limiting import ME_LIMITS, REAUTH_LIMITS, rate_limit
from app.schemas.auth import ReauthIn, password_of
from app.schemas.errors import (
    NOT_FOUND_RESPONSE,
    RATE_LIMITED_RESPONSE,
    REAUTH_BUSY_RESPONSE,
    UNAUTHORIZED_RESPONSE,
)
from app.schemas.me import MeOut, PasswordChangeIn, SessionOut
from app.schemas.organizations import MyOrgOut
from app.services import me, organizations

router = APIRouter(prefix="/me", tags=["me"], responses=UNAUTHORIZED_RESPONSE)


_READ_LIMITED = Depends(rate_limit(ME_LIMITS, signed_in=True))
_REAUTH_LIMITED = Depends(rate_limit(REAUTH_LIMITS, signed_in=True))


@router.get(
    "",
    response_model=MeOut,
    dependencies=[_READ_LIMITED],
    responses=RATE_LIMITED_RESPONSE,
    summary="Your profile",
)
async def profile(current: Authenticated) -> MeOut:
    return MeOut.model_validate(current.user)


@router.get(
    "/sessions",
    response_model=Page[SessionOut],
    dependencies=[_READ_LIMITED],
    responses=RATE_LIMITED_RESPONSE,
    summary="Devices signed in to your account",
)
async def sessions(
    current: Authenticated, session: DbSession, page: Annotated[PaginationParams, Query()]
) -> Page[SessionOut]:
    found = await me.list_sessions(session, current, page=page, now=clock.now())
    items = [SessionOut.of(row, current_family=current.session_id) for row in found.items]
    return Page(items=items, total=found.total, limit=page.limit, offset=page.offset)


@router.get(
    "/organizations",
    response_model=Page[MyOrgOut],
    dependencies=[_READ_LIMITED],
    responses=RATE_LIMITED_RESPONSE,
    summary="Organizations you belong to, with your role in each",
)
async def my_organizations(
    current: Authenticated, session: DbSession, page: Annotated[PaginationParams, Query()]
) -> Page[MyOrgOut]:
    found = await organizations.list_mine(session, current, page)
    items = [MyOrgOut.of(membership) for membership in found.items]
    return Page(items=items, total=found.total, limit=page.limit, offset=page.offset)


@router.post(
    "/sessions/{session_id}/revoke",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**NOT_FOUND_RESPONSE, **REAUTH_BUSY_RESPONSE, **RATE_LIMITED_RESPONSE},
    summary="Sign out one device (another device needs your current password)",
    dependencies=[_REAUTH_LIMITED],
)
async def end_session(
    session_id: UUID,
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    body: ReauthIn | None = None,
) -> None:
    await me.end_session(
        session,
        settings,
        current,
        session_id,
        current_password=password_of(body),
        client=client,
        now=clock.now(),
    )


@router.post(
    "/sessions/revoke-others",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**REAUTH_BUSY_RESPONSE, **RATE_LIMITED_RESPONSE},
    summary="Sign out every other device (needs your current password; this one stays)",
    dependencies=[_REAUTH_LIMITED],
)
async def end_other_sessions(
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    body: ReauthIn | None = None,
) -> None:
    await me.end_other_sessions(
        session,
        settings,
        current,
        current_password=password_of(body),
        client=client,
        now=clock.now(),
    )


@router.post(
    "/password",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**REAUTH_BUSY_RESPONSE, **RATE_LIMITED_RESPONSE},
    summary="Change your password (other devices are signed out)",
    dependencies=[_REAUTH_LIMITED],
)
async def change_password(
    body: PasswordChangeIn,
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    mail: Mail,
) -> None:
    notice = await me.change_password(
        session,
        settings,
        current,
        current_password=body.current_password,
        new_password=body.new_password,
        client=client,
        now=clock.now(),
    )
    mail.send_later(notice)
