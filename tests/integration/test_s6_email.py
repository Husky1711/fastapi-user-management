"""Step 6: email verification, password reset, password-change notice and invitations
(fast track: success, 401, 403/404, 409, 422 and the attack cases)."""

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from redis.asyncio import Redis
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core import clock
from app.core.config import AuthSettings, OrgSettings, RateLimitSettings
from app.infra.email import ConsoleEmailSender, Email
from app.infra.rate_limit import email_subject, policy
from app.models import AuditLog, User
from tests.api import SignedIn, api_client, signed_in
from tests.db import SERVICES
from tests.factories import new_user
from tests.helpers import app_of

pytestmark = SERVICES

API = "/api/v1"
PASSWORD = "Correct-Horse-Battery-9"
NEW_PASSWORD = "Another-Long-Passw0rd-7"
VERIFIED = AuthSettings(require_verified_email=True)


def _email() -> str:
    return f"s6-{uuid.uuid4().hex[:12]}@example.com"


def _outbox(http: AsyncClient) -> list[Email]:
    sender = app_of(http).state.email_sender
    assert isinstance(sender, ConsoleEmailSender)
    return list(sender.outbox)


def _token(email: Email) -> str:
    found = re.search(r"#token=([\w-]+)", email.body)
    assert found, email.body
    return found.group(1)


def _last_to(http: AsyncClient, address: str) -> Email:
    sent = [email for email in _outbox(http) if email.to == address]
    assert sent, f"no email to {address}"
    return sent[-1]


async def _login(http: AsyncClient, email: str, password: str = PASSWORD) -> Any:
    return await http.post(f"{API}/auth/login", json={"email": email, "password": password})


async def _signup(http: AsyncClient, email: str) -> None:
    body = {"email": email, "password": PASSWORD}
    assert (await http.post(f"{API}/auth/signup", json=body)).status_code == 202


# --- Email verification ---


async def test_s6_1_01_login_waits_for_the_emailed_link_which_works_once(
    db_connection: AsyncConnection,
) -> None:
    email = _email()
    async with api_client(db_connection, auth=VERIFIED) as http:
        await _signup(http, email)
        before = await _login(http, email)
        wrong = await _login(http, email, "Wrong-Password-123")
        link = _last_to(http, email)
        verify = await http.post(f"{API}/auth/verify-email", json={"token": _token(link)})
        again = await http.post(f"{API}/auth/verify-email", json={"token": _token(link)})
        after = await _login(http, email)
    assert link.subject == "Confirm your email address"
    assert "#token=" in link.body
    # Unverified looks exactly like a wrong password.
    assert (before.status_code, before.json()["code"]) == (401, wrong.json()["code"])
    assert before.json()["detail"] == wrong.json()["detail"]
    assert verify.status_code == 204
    assert (again.status_code, again.json()["code"]) == (400, "auth.invalid_token")
    assert after.status_code == 200


async def test_s6_1_02_an_expired_or_unknown_link_is_refused(
    db_connection: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    email = _email()
    async with api_client(db_connection, auth=VERIFIED) as http:
        await _signup(http, email)
        token = _token(_last_to(http, email))
        later = datetime.now(UTC) + timedelta(hours=25)
        monkeypatch.setattr(clock, "now", lambda: later)
        expired = await http.post(f"{API}/auth/verify-email", json={"token": token})
        unknown = await http.post(f"{API}/auth/verify-email", json={"token": "x" * 43})
        empty = await http.post(f"{API}/auth/verify-email", json={"token": ""})
    assert (expired.status_code, unknown.status_code, empty.status_code) == (400, 400, 422)


async def test_s6_1_03_resend_answers_the_same_for_any_email_and_replaces_the_link(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    email = _email()
    verified = await signed_in(db, new_user(email=_email(), email_verified=True))
    async with api_client(db_connection, auth=VERIFIED) as http:
        await _signup(http, email)
        first = _token(_last_to(http, email))
        answers = [
            await http.post(f"{API}/auth/verify-email/resend", json={"email": address})
            for address in (email, _email(), verified.user.email)
        ]
        second = _token(_last_to(http, email))
        old = await http.post(f"{API}/auth/verify-email", json={"token": first})
        new = await http.post(f"{API}/auth/verify-email", json={"token": second})
        sent_to = {mail.to for mail in _outbox(http)}
    assert {(a.status_code, a.text) for a in answers} == {(202, answers[0].text)}
    assert verified.user.email not in sent_to
    assert (old.status_code, new.status_code) == (400, 204)


async def test_s6_1_04_signup_then_login_reveals_nothing_with_the_default_settings(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    """The step 3 probe (3.4-24) with the production default `require_verified_email`."""
    assert AuthSettings().require_verified_email is True
    taken = await signed_in(db, new_user(email=_email(), email_verified=True))
    async with api_client(db_connection, auth=VERIFIED) as http:  # the default, as asserted
        free = _email()
        for address in (free, taken.user.email):
            await http.post(f"{API}/auth/signup", json={"email": address, "password": PASSWORD})
        answers = [await _login(http, address) for address in (free, taken.user.email)]
    assert [(a.status_code, a.json()["code"]) for a in answers] == [
        (401, "auth.invalid_credentials")
    ] * 2


# --- Password reset ---


async def test_s6_2_01_reset_sets_the_password_ends_sessions_unlocks_and_notifies(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    email = _email()
    async with api_client(db_connection) as http:
        await _signup(http, email)
        session = (await _login(http, email)).json()
        user = (await db.execute(select(User).where(User.email == email))).scalar_one()
        user.locked_until = datetime.now(UTC) + timedelta(minutes=10)
        await db.flush()
        asked = await http.post(f"{API}/auth/password-reset/request", json={"email": email})
        token = _token(_last_to(http, email))
        weak = await http.post(
            f"{API}/auth/password-reset/confirm", json={"token": token, "new_password": "short"}
        )
        done = await http.post(
            f"{API}/auth/password-reset/confirm",
            json={"token": token, "new_password": NEW_PASSWORD},
        )
        reused = await http.post(
            f"{API}/auth/password-reset/confirm",
            json={"token": token, "new_password": NEW_PASSWORD},
        )
        old = await _login(http, email)
        new = await _login(http, email, NEW_PASSWORD)
        refresh = await http.post(
            f"{API}/auth/refresh", json={"refresh_token": session["refresh_token"]}
        )
        notice = _last_to(http, email)
    assert asked.status_code == 202
    assert weak.status_code == 422  # and the link still works afterwards
    assert done.status_code == 204
    assert (reused.status_code, reused.json()["code"]) == (400, "auth.invalid_token")
    assert (old.status_code, new.status_code) == (401, 200)  # the lock was cleared
    assert refresh.status_code == 401  # every session ended
    assert notice.subject == "Your password was changed"


async def test_s6_2_02_reset_request_answers_the_same_for_unknown_emails(
    db_connection: AsyncConnection,
) -> None:
    email = _email()
    async with api_client(db_connection) as http:
        await _signup(http, email)
        known = await http.post(f"{API}/auth/password-reset/request", json={"email": email})
        unknown = await http.post(f"{API}/auth/password-reset/request", json={"email": _email()})
        invalid = await http.post(f"{API}/auth/password-reset/request", json={"email": "nope"})
        resets = [mail for mail in _outbox(http) if mail.subject == "Reset your password"]
    assert known.text == unknown.text == invalid.text
    assert {known.status_code, unknown.status_code, invalid.status_code} == {202}
    assert [mail.to for mail in resets] == [email]


async def test_s6_2_03_only_the_newest_reset_link_works(db_connection: AsyncConnection) -> None:
    email = _email()
    async with api_client(db_connection) as http:
        await _signup(http, email)
        for _ in range(2):
            await http.post(f"{API}/auth/password-reset/request", json={"email": email})
        resets = [mail for mail in _outbox(http) if mail.subject == "Reset your password"]
        body = {"token": _token(resets[0]), "new_password": NEW_PASSWORD}
        first = await http.post(f"{API}/auth/password-reset/confirm", json=body)
        second = await http.post(
            f"{API}/auth/password-reset/confirm", json={**body, "token": _token(resets[1])}
        )
    assert (first.status_code, second.status_code) == (400, 204)


async def test_s6_2_04_a_reset_empties_the_login_limits_an_attacker_drained(
    db_connection: AsyncConnection, redis_client: Redis
) -> None:
    """Step 4 carry-forward (M7/M3): someone kept the owner's per-email login limit empty;
    the owner resets the password and can log in at once."""
    email = _email()
    async with api_client(db_connection, rate_limit=RateLimitSettings()) as http:
        await _signup(http, email)
        await _login(http, email, "Wrong-Password-123")
        limiter = app_of(http).state.rate_limiter
        settings = app_of(http).state.settings.rate_limit
        key = limiter.key(policy("login_per_email", settings.login_per_email), email_subject(email))
        before = await redis_client.exists(key)
        await http.post(f"{API}/auth/password-reset/request", json={"email": email})
        body = {"token": _token(_last_to(http, email)), "new_password": NEW_PASSWORD}
        assert (await http.post(f"{API}/auth/password-reset/confirm", json=body)).status_code == 204
        after = await redis_client.exists(key)
    assert (before, after) == (1, 0)


async def test_s6_2_05_changing_the_password_sends_a_notice(
    db_connection: AsyncConnection,
) -> None:
    email = _email()
    async with api_client(db_connection) as http:
        await _signup(http, email)
        tokens = (await _login(http, email)).json()
        changed = await http.post(
            f"{API}/me/password",
            json={"current_password": PASSWORD, "new_password": NEW_PASSWORD},
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        )
        notice = _last_to(http, email)
    assert changed.status_code == 204
    assert (notice.subject, "#token=" in notice.body) == ("Your password was changed", False)


# --- Invitations ---


async def _org(http: AsyncClient, owner: SignedIn) -> str:
    body = {"name": "Acme", "slug": f"inv-{uuid.uuid4().hex[:8]}"}
    org_id: str = (await http.post(f"{API}/orgs", json=body, headers=owner.headers)).json()["id"]
    return org_id


async def _role(http: AsyncClient, org_id: str, owner: SignedIn, key: str) -> str:
    roles = (await http.get(f"{API}/orgs/{org_id}/roles", headers=owner.headers)).json()
    return str(next(role["id"] for role in roles["items"] if role["key"] == key))


async def _invite(http: AsyncClient, org_id: str, actor: SignedIn, email: str, role_id: str) -> Any:
    body = {"email": email, "role_id": role_id}
    return await http.post(f"{API}/orgs/{org_id}/invitations", json=body, headers=actor.headers)


async def test_s6_3_01_invite_list_and_refuse_duplicates(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    async with api_client(db_connection) as http:
        org = await _org(http, owner)
        member = await _role(http, org, owner, "member")
        email = _email()
        created = await _invite(http, org, owner, email, member)
        again = await _invite(http, org, owner, email.upper(), member)
        existing = await _invite(http, org, owner, owner.user.email, member)
        listed = (await http.get(f"{API}/orgs/{org}/invitations", headers=owner.headers)).json()
        sent = _last_to(http, email)
    assert created.status_code == 201, created.text
    assert (created.json()["email"], created.json()["role"]) == (email, "member")
    assert (again.status_code, again.json()["code"]) == (409, "invitation.pending")
    assert (existing.status_code, existing.json()["code"]) == (409, "member.exists")
    assert [item["id"] for item in listed["items"]] == [created.json()["id"]]
    assert sent.subject == "You're invited to join Acme"


async def test_s6_3_02_inviting_needs_the_permission_and_a_role_within_yours(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    async with api_client(db_connection) as http:
        org = await _org(http, owner)
        admin_role = await _role(http, org, owner, "admin")
        owner_role = await _role(http, org, owner, "owner")
        admin = await _member(http, db, org, owner, admin_role)
        plain = await _member(http, db, org, owner, await _role(http, org, owner, "member"))
        by_member = await _invite(http, org, plain, _email(), admin_role)
        as_owner = await _invite(http, org, admin, _email(), owner_role)
        as_admin = await _invite(http, org, admin, _email(), admin_role)
        bad_email = await _invite(http, org, owner, "not-an-email", admin_role)
    assert (by_member.status_code, by_member.json()["code"]) == (403, "org.forbidden")
    assert (as_owner.status_code, as_owner.json()["code"]) == (403, "role.exceeds_your_permissions")
    assert as_admin.status_code == 201
    assert bad_email.status_code == 422


async def _member(
    http: AsyncClient, db: AsyncSession, org: str, owner: SignedIn, role_id: str
) -> SignedIn:
    """A user who joined `org` through an invitation, with `role_id`."""
    user = await signed_in(db, new_user(email=_email(), email_verified=True))
    await _invite(http, org, owner, user.user.email, role_id)
    token = _token(_last_to(http, user.user.email))
    joined = await http.post(
        f"{API}/invitations/accept", json={"token": token}, headers=user.headers
    )
    assert joined.status_code == 200, joined.text
    return user


async def test_s6_3_03_accept_signed_in_only_with_the_invited_email(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    invitee = await signed_in(db, new_user(email=_email(), email_verified=True))
    stranger = await signed_in(db, new_user(email=_email(), email_verified=True))
    async with api_client(db_connection) as http:
        org = await _org(http, owner)
        await _invite(http, org, owner, invitee.user.email, await _role(http, org, owner, "admin"))
        body = {"token": _token(_last_to(http, invitee.user.email))}
        wrong_user = await http.post(
            f"{API}/invitations/accept", json=body, headers=stranger.headers
        )
        signed_out = await http.post(f"{API}/invitations/accept", json=body)
        joined = await http.post(f"{API}/invitations/accept", json=body, headers=invitee.headers)
        reused = await http.post(f"{API}/invitations/accept", json=body, headers=invitee.headers)
        visible = await http.get(f"{API}/orgs/{org}", headers=invitee.headers)
    assert (wrong_user.status_code, wrong_user.json()["code"]) == (404, "invitation.not_found")
    assert signed_out.status_code == 401
    assert (joined.status_code, joined.json()["role"], joined.json()["id"]) == (200, "admin", org)
    assert reused.status_code == 404
    assert visible.status_code == 200


async def test_s6_3_04_a_revoked_or_expired_invitation_no_longer_works(
    db_connection: AsyncConnection, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = await signed_in(db)
    invitee = await signed_in(db, new_user(email=_email(), email_verified=True))
    short = OrgSettings(invitation_ttl=timedelta(minutes=5))
    async with api_client(db_connection, org=short) as http:
        org = await _org(http, owner)
        member = await _role(http, org, owner, "member")
        invitation = (await _invite(http, org, owner, invitee.user.email, member)).json()
        revoke = f"{API}/orgs/{org}/invitations/{invitation['id']}/revoke"
        assert (await http.post(revoke, headers=owner.headers)).status_code == 204
        assert (await http.post(revoke, headers=owner.headers)).status_code == 404
        revoked = await http.post(
            f"{API}/invitations/accept",
            json={"token": _token(_last_to(http, invitee.user.email))},
            headers=invitee.headers,
        )
        await _invite(http, org, owner, invitee.user.email, member)  # a new one is allowed now
        token = _token(_last_to(http, invitee.user.email))
        later = datetime.now(UTC) + timedelta(minutes=6)  # the access token still works
        monkeypatch.setattr(clock, "now", lambda: later)
        expired = await http.post(
            f"{API}/invitations/accept", json={"token": token}, headers=invitee.headers
        )
    assert (revoked.status_code, expired.status_code) == (404, 404)


async def test_s6_3_05_accepting_respects_the_organization_limit(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    invitee = await signed_in(db, new_user(email=_email(), email_verified=True))
    async with api_client(db_connection, org=OrgSettings(max_orgs_per_user=1)) as http:
        org = await _org(http, owner)
        await _org(http, invitee)  # the invitee is already in one organization
        await _invite(http, org, owner, invitee.user.email, await _role(http, org, owner, "member"))
        body = {"token": _token(_last_to(http, invitee.user.email))}
        refused = await http.post(f"{API}/invitations/accept", json=body, headers=invitee.headers)
    assert (refused.status_code, refused.json()["code"]) == (409, "org.limit_reached")


async def test_s6_3_06_accept_with_a_new_account_creates_a_verified_member(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    email = _email()
    async with api_client(db_connection, auth=VERIFIED) as http:
        org = await _org(http, owner)
        await _invite(http, org, owner, email, await _role(http, org, owner, "member"))
        token = _token(_last_to(http, email))
        weak = await http.post(
            f"{API}/invitations/accept-new", json={"token": token, "password": "short"}
        )
        created = await http.post(
            f"{API}/invitations/accept-new", json={"token": token, "password": PASSWORD}
        )
        reused = await http.post(
            f"{API}/invitations/accept-new", json={"token": token, "password": PASSWORD}
        )
        tokens = (await _login(http, email)).json()
        mine = await http.get(
            f"{API}/me/organizations", headers={"Authorization": f"Bearer {tokens['access_token']}"}
        )
    assert (weak.status_code, created.status_code, reused.status_code) == (422, 201, 404)
    assert [item["id"] for item in mine.json()["items"]] == [org]


async def test_s6_3_07_accept_new_refuses_an_email_that_already_has_an_account(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    existing = await signed_in(db, new_user(email=_email(), email_verified=True))
    async with api_client(db_connection) as http:
        org = await _org(http, owner)
        await _invite(
            http, org, owner, existing.user.email, await _role(http, org, owner, "member")
        )
        body = {"token": _token(_last_to(http, existing.user.email)), "password": PASSWORD}
        answer = await http.post(f"{API}/invitations/accept-new", json=body)
    assert (answer.status_code, answer.json()["code"]) == (409, "invitation.account_exists")


async def test_s6_3_08_every_invitation_change_is_audited(
    db_connection: AsyncConnection, db: AsyncSession
) -> None:
    owner = await signed_in(db)
    async with api_client(db_connection) as http:
        org = await _org(http, owner)
        await _member(http, db, org, owner, await _role(http, org, owner, "member"))
        rows = await db.execute(
            select(AuditLog.action).where(AuditLog.organization_id == uuid.UUID(org))
        )
    assert {"invitation.created", "invitation.accepted"} <= set(rows.scalars())
