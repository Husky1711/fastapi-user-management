"""Rate limits on routes (ADR-0008): which policies a route uses, and the per-request gate.

A route declares its `RouteLimits`. A request is checked in two calls (ADR-0008, amendment):
the address policies first, before authentication, so a flood of bad tokens is counted; then
the session and email policies. A route whose policies need the email from the body (login)
gets the gate back after the first call; its service calls `gate.check(email=...)` before
any password work. Each call is atomic; the response headers show the tightest policy seen.
"""

import math
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from enum import Enum
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request, Response

from app.core.client import ClientInfo
from app.core.config import RateLimitSettings, Settings
from app.core.deps import client_info, get_current_user
from app.core.errors import RateLimited, RateLimitUnavailable
from app.infra.rate_limit import (
    Decision,
    LimiterHealth,
    Policy,
    RateLimiter,
    RateLimiterUnavailable,
    email_subject,
    ip_email_subject,
    ip_subject,
    policy,
    session_subject,
)
from app.services.auth import CurrentUser


class Subject(Enum):
    IP = "ip"
    SESSION = "session"  # the signed-in session, or the address if anonymous
    EMAIL = "email"  # from the request body: checked by the service
    IP_EMAIL = "ip_email"


@dataclass(frozen=True, slots=True)
class RouteLimits:
    name: str
    policies: tuple[tuple[str, Subject], ...]  # (RateLimitSettings field, subject)
    auth: bool  # fails closed when Redis can't answer
    # Policies that count failures only: a request the service reports as a success gives
    # its count back (login per address and email: guesses, not a user logging in again).
    refunded_on_success: tuple[str, ...] = ()

    @property
    def needs_email(self) -> bool:
        return any(subject in (Subject.EMAIL, Subject.IP_EMAIL) for _, subject in self.policies)


class RateLimitGate:
    """One request's rate-limit check; sets the `RateLimit-*` headers on the response."""

    def __init__(
        self,
        route: RouteLimits,
        settings: RateLimitSettings,
        limiter: RateLimiter,
        health: LimiterHealth,
        *,
        ip: str | None,
        session_id: UUID | None,
        response: Response,
    ) -> None:
        self._route, self._settings, self._limiter, self._health = route, settings, limiter, health
        self._ip, self._session_id, self._response = ip, session_id, response
        self._tightest: Decision | None = None

    async def check_address(self) -> None:
        """The address policies, checked before authentication, so a flood of bad tokens is
        counted too (step 4 review round 1, M1). A malformed body is refused by FastAPI
        before any dependency runs, so it is not counted (the global policy still applies to
        every well-formed request)."""
        await self._count(self._checks(None, address=True))

    async def check(self, *, email: str | None = None) -> None:
        """The remaining (user and email) policies. Raise `RateLimited` (429) or, for an
        auth route whose limiter is down, `RateLimitUnavailable` (503)."""
        await self._count(self._checks(email, address=False))

    def signed_in_as(self, session_id: UUID) -> None:
        self._session_id = session_id

    async def _count(self, checks: list[tuple[Policy, str]]) -> None:
        if not self._settings.enabled or not checks:
            return
        try:
            decision = await self._limiter.check(checks)
        except RateLimiterUnavailable as error:
            self._health.failed(error)
            if self._route.auth and not self._settings.auth_fail_open:
                raise RateLimitUnavailable from error
            return  # other routes fail open
        self._health.succeeded()
        if not decision.allowed:
            headers = _headers(decision)
            raise RateLimited(
                headers={**headers, "Retry-After": str(_seconds(decision.retry_after))}
            )
        if self._tightest is None or decision.remaining < self._tightest.remaining:
            self._tightest = decision  # headers never show a looser policy than one seen
        self._response.headers.update(_headers(self._tightest))

    async def succeeded(self, *, email: str | None = None) -> None:
        """The request succeeded: refund the policies that count failures only. Best effort:
        if Redis can't answer, the count simply stays (stricter, never looser)."""
        if not self._settings.enabled or not self._route.refunded_on_success:
            return
        refunded = set(self._route.refunded_on_success)
        checks = [check for name, check in self._named_checks(email) if name in refunded]
        try:
            await self._limiter.refund(checks)
        except RateLimiterUnavailable as error:
            self._health.failed(error)

    async def forget_login_failures(self, *, email: str) -> None:
        """After a password reset: the owner's per-email login limits start empty again, so
        an attacker who kept them drained can't keep the owner out (step 4 review, M7/M3).
        Best effort, like the refund."""
        if not self._settings.enabled:
            return
        names = ("login_per_email", "login_per_ip_email")
        subjects = (email_subject(email), ip_email_subject(self._ip, email))
        checks = [
            (policy(name, getattr(self._settings, name)), subject)
            for name, subject in zip(names, subjects, strict=True)
        ]
        try:
            await self._limiter.forget(checks)
        except RateLimiterUnavailable as error:
            self._health.failed(error)

    def _checks(self, email: str | None, *, address: bool) -> list[tuple[Policy, str]]:
        names = {name for name, subject in self._route.policies if subject is Subject.IP}
        return [check for name, check in self._named_checks(email) if (name in names) is address]

    def _named_checks(self, email: str | None) -> list[tuple[str, tuple[Policy, str]]]:
        checks: list[tuple[str, tuple[Policy, str]]] = []
        for name, subject in self._route.policies:
            key = self._subject(subject, email)
            if key is not None:
                checks.append((name, (policy(name, getattr(self._settings, name)), key)))
        return checks

    def _subject(self, subject: Subject, email: str | None) -> str | None:
        match subject:
            case Subject.IP:
                return ip_subject(self._ip)
            case Subject.SESSION:
                return session_subject(self._session_id, self._ip)
            case Subject.EMAIL:
                return None if email is None else email_subject(email)
            case Subject.IP_EMAIL:
                return None if email is None else ip_email_subject(self._ip, email)


def _headers(decision: Decision) -> dict[str, str]:
    return {
        "RateLimit-Limit": str(decision.limit),
        "RateLimit-Remaining": str(decision.remaining),
        "RateLimit-Reset": str(_seconds(decision.reset)),
    }


def _seconds(duration: timedelta) -> int:
    """Whole seconds, rounded up: a client that waits this long is never early."""
    return math.ceil(duration.total_seconds())


GateFactory = Callable[..., Awaitable[RateLimitGate]]


def rate_limit(route: RouteLimits, *, signed_in: bool = False) -> GateFactory:
    """The dependency for `route`. With `signed_in`, the caller is authenticated first and
    per-user policies count that user; otherwise per-user policies count the address."""

    def gate_for(
        request: Request, response: Response, ip: str | None, session: UUID | None
    ) -> RateLimitGate:
        state = request.app.state
        settings: Settings = state.settings
        return RateLimitGate(
            route,
            settings.rate_limit,
            state.rate_limiter,
            state.rate_limit_health,
            ip=ip,
            session_id=session,
            response=response,
        )

    async def address_first(
        request: Request,
        response: Response,
        client: Annotated[ClientInfo, Depends(client_info)],
    ) -> RateLimitGate:
        gate = gate_for(request, response, client.ip, None)
        await gate.check_address()
        return gate

    if signed_in:

        async def for_user(  # `gate` first: FastAPI resolves it before authenticating
            gate: Annotated[RateLimitGate, Depends(address_first)],
            current: Annotated[CurrentUser, Depends(get_current_user)],
        ) -> RateLimitGate:
            gate.signed_in_as(current.session_id)
            await gate.check()
            return gate

        return for_user

    async def for_anyone(
        gate: Annotated[RateLimitGate, Depends(address_first)],
    ) -> RateLimitGate:
        if not route.needs_email:  # otherwise the service checks, once it has the email
            await gate.check()
        return gate

    return for_anyone


# The routes' limits. Every route also counts toward the per-address global policy, checked
# before authentication.
_GLOBAL = ("global_per_ip", Subject.IP)
SIGNUP_LIMITS = RouteLimits("signup", (_GLOBAL, ("signup_per_ip", Subject.IP)), auth=True)
LOGIN_LIMITS = RouteLimits(
    "login",
    (
        _GLOBAL,
        ("login_per_ip", Subject.IP),
        ("login_per_ip_hour", Subject.IP),
        ("login_per_email", Subject.EMAIL),
        ("login_per_ip_email", Subject.IP_EMAIL),
    ),
    auth=True,
    # Successful logins aren't guesses: they don't use up the per-account limits, so an
    # owner logging in again isn't limited (step 4 review round 1, M3).
    refunded_on_success=("login_per_email", "login_per_ip_email"),
)
REFRESH_LIMITS = RouteLimits("refresh", (_GLOBAL, ("refresh_per_ip", Subject.IP)), auth=True)
# Signing out must keep working when Redis is down: fails open.
LOGOUT_LIMITS = RouteLimits("logout", (_GLOBAL,), auth=False)
# Password re-entries (ADR-0012): checked before the budget reservation, so a 429 never takes
# a budget slot. Fail open: without Redis, guessing is still bounded by the per-session
# budget (three failures end the session), and these are the owner's remedies (logout-all,
# revoke, password change), which must keep working during an outage (review round 2, M4).
REAUTH_LIMITS = RouteLimits(
    "reauth",
    (_GLOBAL, ("reauth_per_session", Subject.SESSION), ("reauth_per_ip", Subject.IP)),
    auth=False,
)
ME_LIMITS = RouteLimits("me", (_GLOBAL, ("me_per_session", Subject.SESSION)), auth=False)
ORG_LIMITS = RouteLimits("org", (_GLOBAL, ("org_per_session", Subject.SESSION)), auth=False)
ORG_CREATE_LIMITS = RouteLimits(
    "org_create",
    (_GLOBAL, ("org_per_session", Subject.SESSION), ("org_create_per_session", Subject.SESSION)),
    auth=False,
)
# One-time token routes (verify email, reset password, accept an invitation): anonymous,
# per address; fail closed like login.
TOKEN_LIMITS = RouteLimits("token", (_GLOBAL, ("token_per_ip", Subject.IP)), auth=True)
# Routes that email an address the caller names: per address and per email (the service
# checks the email ones once it has the body). Fail closed: each request can send an email.
EMAIL_SEND_LIMITS = RouteLimits(
    "email_send",
    (
        _GLOBAL,
        ("email_send_per_ip", Subject.IP),
        ("email_send_per_email", Subject.EMAIL),
    ),
    auth=True,
)
INVITE_LIMITS = RouteLimits(
    "invite",
    (_GLOBAL, ("org_per_session", Subject.SESSION), ("invite_per_session", Subject.SESSION)),
    auth=False,
)
ADMIN_LIMITS = RouteLimits("admin", (_GLOBAL, ("admin_per_session", Subject.SESSION)), auth=False)
ROUTE_LIMITS = (
    SIGNUP_LIMITS,
    LOGIN_LIMITS,
    REFRESH_LIMITS,
    LOGOUT_LIMITS,
    REAUTH_LIMITS,
    ME_LIMITS,
    ORG_LIMITS,
    ORG_CREATE_LIMITS,
    TOKEN_LIMITS,
    EMAIL_SEND_LIMITS,
    INVITE_LIMITS,
    ADMIN_LIMITS,
)


def unknown_policies(routes: tuple[RouteLimits, ...]) -> set[str]:
    """Policy names that aren't settings: caught at import, not as a 500 on one route."""
    names = {name for route in routes for name, _ in route.policies}
    names |= {name for route in routes for name in route.refunded_on_success}
    return names - set(RateLimitSettings.model_fields)


if unknown := unknown_policies(ROUTE_LIMITS):
    raise RuntimeError(f"rate-limit policies without settings: {sorted(unknown)}")
