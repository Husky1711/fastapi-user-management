"""Sign-up, login, refresh and logout. Each route calls one service function.

Each route has a rate-limit policy (`app.core.rate_limiting`, ADR-0008). Login hands its gate
to the service, which checks it with the email before any password work.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, status

from app.core import clock
from app.core.deps import AppSettings, Authenticated, Client, DbSession, Mail
from app.core.errors import NotFound
from app.core.rate_limiting import (
    EMAIL_SEND_LIMITS,
    LOGIN_LIMITS,
    LOGOUT_LIMITS,
    REAUTH_LIMITS,
    REFRESH_LIMITS,
    SIGNUP_LIMITS,
    TOKEN_LIMITS,
    RateLimitGate,
    rate_limit,
)
from app.schemas.auth import (
    EmailIn,
    EmailSentOut,
    LoginIn,
    PasswordResetIn,
    ReauthIn,
    RefreshIn,
    SignupAcceptedOut,
    SignupIn,
    TokenIn,
    TokenOut,
    password_of,
)
from app.schemas.errors import (
    AUTH_RATE_LIMITED_RESPONSE,
    INVALID_TOKEN_RESPONSE,
    NOT_FOUND_RESPONSE,
    RATE_LIMITED_RESPONSE,
    REAUTH_BUSY_RESPONSE,
    UNAUTHORIZED_RESPONSE,
)
from app.services import account, auth
from app.services.auth import IssuedTokens

router = APIRouter(prefix="/auth", tags=["auth"])


def _signup_enabled(settings: AppSettings) -> None:
    if not settings.auth.signup_enabled:  # invite-only products: the route behaves as absent
        raise NotFound


def token_out(tokens: IssuedTokens) -> TokenOut:
    return TokenOut(
        access_token=tokens.access_token,
        refresh_token=tokens.refresh_token,
        expires_in=tokens.access_expires_in,
        refresh_expires_in=tokens.refresh_expires_in,
    )


@router.post(
    "/signup",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=SignupAcceptedOut,
    dependencies=[Depends(_signup_enabled), Depends(rate_limit(SIGNUP_LIMITS))],
    responses={**NOT_FOUND_RESPONSE, **AUTH_RATE_LIMITED_RESPONSE},
    summary="Create an account (the answer is the same whether or not the email is taken)",
)
async def signup(
    body: SignupIn, session: DbSession, client: Client, settings: AppSettings, mail: Mail
) -> SignupAcceptedOut:
    email = await auth.signup(
        session,
        email=body.email,
        password=body.password,
        full_name=body.full_name,
        client=client,
        settings=settings,
        now=clock.now(),
    )
    mail.send_later(email)
    return SignupAcceptedOut()


@router.post(
    "/verify-email",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(TOKEN_LIMITS))],
    responses={400: INVALID_TOKEN_RESPONSE, **AUTH_RATE_LIMITED_RESPONSE},
    summary="Confirm your email address with the token from the email",
)
async def verify_email(body: TokenIn, session: DbSession, client: Client) -> None:
    await account.verify_email(session, token=body.token, client=client, now=clock.now())


@router.post(
    "/verify-email/resend",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EmailSentOut,
    responses=AUTH_RATE_LIMITED_RESPONSE,
    summary="Send a new confirmation link (same answer for any email)",
)
async def resend_verification(
    body: EmailIn,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    mail: Mail,
    limits: Annotated[RateLimitGate, Depends(rate_limit(EMAIL_SEND_LIMITS))],
) -> EmailSentOut:
    email = await account.resend_verification(
        session, settings, email=body.email, client=client, now=clock.now(), limits=limits
    )
    mail.send_later(email)
    return EmailSentOut()


@router.post(
    "/password-reset/request",
    status_code=status.HTTP_202_ACCEPTED,
    response_model=EmailSentOut,
    responses=AUTH_RATE_LIMITED_RESPONSE,
    summary="Email a password reset link (same answer for any email)",
)
async def request_password_reset(
    body: EmailIn,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    mail: Mail,
    limits: Annotated[RateLimitGate, Depends(rate_limit(EMAIL_SEND_LIMITS))],
) -> EmailSentOut:
    email = await account.request_password_reset(
        session, settings, email=body.email, client=client, now=clock.now(), limits=limits
    )
    mail.send_later(email)
    return EmailSentOut()


@router.post(
    "/password-reset/confirm",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={400: INVALID_TOKEN_RESPONSE, **AUTH_RATE_LIMITED_RESPONSE},
    summary="Set a new password with the reset token (every device is signed out)",
)
async def reset_password(
    body: PasswordResetIn,
    session: DbSession,
    client: Client,
    mail: Mail,
    limits: Annotated[RateLimitGate, Depends(rate_limit(TOKEN_LIMITS))],
) -> None:
    email = await account.reset_password(
        session,
        token=body.token,
        new_password=body.new_password,
        client=client,
        now=clock.now(),
        limits=limits,
    )
    mail.send_later(email)


@router.post(
    "/login",
    response_model=TokenOut,
    responses={**UNAUTHORIZED_RESPONSE, **AUTH_RATE_LIMITED_RESPONSE},
    summary="Exchange email and password for an access token and a refresh token",
)
async def login(
    body: LoginIn,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    limits: Annotated[RateLimitGate, Depends(rate_limit(LOGIN_LIMITS))],
) -> TokenOut:
    tokens = await auth.login(
        session,
        settings,
        email=body.email,
        password=body.password,
        client=client,
        now=clock.now(),
        limits=limits,
    )
    return token_out(tokens)


@router.post(
    "/refresh",
    response_model=TokenOut,
    dependencies=[Depends(rate_limit(REFRESH_LIMITS))],
    responses={**UNAUTHORIZED_RESPONSE, **AUTH_RATE_LIMITED_RESPONSE},
    summary="Exchange a refresh token for new tokens (the old refresh token stops working)",
)
async def refresh(
    body: RefreshIn, session: DbSession, client: Client, settings: AppSettings
) -> TokenOut:
    tokens = await auth.refresh(
        session, settings, refresh_token=body.refresh_token, client=client, now=clock.now()
    )
    return token_out(tokens)


@router.post(
    "/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(LOGOUT_LIMITS))],
    responses={**UNAUTHORIZED_RESPONSE, **RATE_LIMITED_RESPONSE},
    summary="End the current session (its access and refresh tokens stop working at once)",
)
async def logout(
    current: Authenticated, session: DbSession, client: Client, settings: AppSettings
) -> None:
    await auth.logout(
        session,
        settings,
        current,
        everywhere=False,
        current_password=None,
        client=client,
        now=clock.now(),
    )


@router.post(
    "/logout-all",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(rate_limit(REAUTH_LIMITS, signed_in=True))],
    responses={**UNAUTHORIZED_RESPONSE, **REAUTH_BUSY_RESPONSE, **RATE_LIMITED_RESPONSE},
    summary="End every session of the current user, on every device (needs your password)",
)
async def logout_all(
    current: Authenticated,
    session: DbSession,
    client: Client,
    settings: AppSettings,
    body: ReauthIn | None = None,
) -> None:
    await auth.logout(
        session,
        settings,
        current,
        everywhere=True,
        current_password=password_of(body),
        client=client,
        now=clock.now(),
    )
