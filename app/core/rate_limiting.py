"""Rate limits on routes (ADR-0008): which policies a route uses, and the per-request gate.

A route declares its `RouteLimits`. The `rate_limit(...)` dependency checks the address- and
user-based policies before the handler runs. A route whose policies need the email from the
body (login) gets the gate back unchecked; its service calls `gate.check(email=...)` before
any password work, so all policies are still checked in one round trip.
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

    async def check_address(self) -> None:
        """The address policies, checked before authentication or any work on the body, so
        a flood of bad tokens or bodies is counted too (step 4 review round 1, M1)."""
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
        headers = _headers(decision)
        if not decision.allowed:
            raise RateLimited(
                headers={**headers, "Retry-After": str(_seconds(decision.retry_after))}
            )
        self._response.headers.update(headers)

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
# a budget slot. Fail closed, like login.
REAUTH_LIMITS = RouteLimits(
    "reauth",
    (_GLOBAL, ("reauth_per_session", Subject.SESSION), ("reauth_per_ip", Subject.IP)),
    auth=True,
)
ME_LIMITS = RouteLimits("me", (_GLOBAL, ("me_per_session", Subject.SESSION)), auth=False)
