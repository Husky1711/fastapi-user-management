"""Section 3.6: the signed-in user's profile, sessions and password."""

import logging
import re
import uuid
from typing import Any, NoReturn

import pytest
from httpx import AsyncClient, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncSession

from app.core.config import AuthSettings
from app.core.logging import JsonFormatter
from app.infra.database import UnitOfWork, transaction
from app.models import AuditLog, RevokeReason, User, UserSession
from app.repositories import SessionRepository
from app.services import audit
from app.services import me as me_service
from tests.api import api_client, signed_in
from tests.db import LIMITS_ON, SERVICES, reauth_counters

pytestmark = SERVICES
SIGNUP, LOGIN, REFRESH = "/api/v1/auth/signup", "/api/v1/auth/login", "/api/v1/auth/refresh"
PASSWORD = "Correct-Horse-Battery-9"
NEW_PASSWORD = "Brand-New-Passphrase-42"


def _bearer(tokens: dict[str, Any]) -> dict[str, str]:
    return {"Authorization": f"Bearer {tokens['access_token']}"}


async def _account(http: AsyncClient, devices: int = 1) -> tuple[str, list[dict[str, Any]]]:
    email = f"me-{uuid.uuid4().hex[:12]}@example.com"
    assert (await http.post(SIGNUP, json={"email": email, "password": PASSWORD})).status_code == 202
    logins = []
    for device in range(devices):
        response = await http.post(
            LOGIN,
            json={"email": email, "password": PASSWORD},
            headers={"User-Agent": f"device-{device}"},
        )
        assert response.status_code == 200
        logins.append(response.json())
    return email, logins


REAUTH = {"current_password": PASSWORD}


async def _end(http: AsyncClient, tokens: dict[str, Any], session_id: object) -> Response:
    """End one session; the current password goes along (needed for another device)."""
    path = f"/api/v1/me/sessions/{session_id}/revoke"
    return await http.post(path, json=REAUTH, headers=_bearer(tokens))


async def _revoke_others(http: AsyncClient, tokens: dict[str, Any]) -> Response:
    return await http.post(
        "/api/v1/me/sessions/revoke-others", json=REAUTH, headers=_bearer(tokens)
    )


async def _session_id(http: AsyncClient, tokens: dict[str, Any]) -> str:
    """The id of the session these tokens belong to."""
    page = (await http.get("/api/v1/me/sessions", headers=_bearer(tokens))).json()
    return str(next(item["id"] for item in page["items"] if item["current"]))


async def _reasons(db: AsyncSession, email: str) -> list[RevokeReason | None]:
    db.expunge_all()
    rows = await db.execute(
        select(UserSession.revoked_reason)
        .join(User, User.id == UserSession.user_id)
        .where(User.email == email)
        .order_by(UserSession.created_at)
    )
    return list(rows.scalars())


async def test_s3_6_01_profile_shows_only_safe_fields(db_connection: AsyncConnection) -> None:
    async with api_client(db_connection) as http:
        email, (tokens,) = await _account(http)
        response = await http.get("/api/v1/me", headers=_bearer(tokens))
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id",
        "email",
        "full_name",
        "email_verified",
        "created_at",
        "last_login_at",
    }
    assert body["email"] == email
    assert body["last_login_at"] is not None
    assert "hash" not in response.text
    assert "argon2" not in response.text


async def test_s3_6_02_sessions_list_marks_the_current_one(db_connection: AsyncConnection) -> None:
    async with api_client(db_connection) as http:
        _, (phone, laptop) = await _account(http, devices=2)
        response = await http.get("/api/v1/me/sessions", headers=_bearer(laptop))
    assert response.status_code == 200
    page = response.json()
    assert (page["total"], page["limit"], page["offset"]) == (2, 20, 0)
    assert [s["current"] for s in page["items"]] == [True, False]  # newest first
    assert [s["user_agent"] for s in page["items"]] == ["device-1", "device-0"]
    assert set(page["items"][0]) == {
        "id",
        "started_at",
        "last_used_at",
        "expires_at",
        "ip",
        "user_agent",
        "current",
    }
    assert phone["refresh_token"] not in response.text


async def test_s3_6_03_ending_one_session_signs_that_device_out(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    async with api_client(db_connection) as http:
        email, (phone, laptop) = await _account(http, devices=2)
        listing = (await http.get("/api/v1/me/sessions", headers=_bearer(laptop))).json()
        phone_id = next(s["id"] for s in listing["items"] if not s["current"])
        response = await _end(http, laptop, phone_id)
        phone_after = await http.get("/api/v1/me", headers=_bearer(phone))
        laptop_after = await http.get("/api/v1/me", headers=_bearer(laptop))
    assert response.status_code == 204
    assert (phone_after.status_code, laptop_after.status_code) == (401, 200)
    assert sorted(map(str, await _reasons(db, email))) == ["None", "revoked"]


@pytest.mark.parametrize("target", ["someone_elses", "unknown", "malformed"])
async def test_s3_6_04_other_peoples_and_unknown_sessions_are_not_found(
    db: AsyncSession, db_connection: AsyncConnection, target: str
) -> None:
    async with api_client(db_connection) as http:
        _, (mine,) = await _account(http)
        other_email, (theirs,) = await _account(http)
        their_id = (await http.get("/api/v1/me/sessions", headers=_bearer(theirs))).json()["items"][
            0
        ]["id"]
        session_id = {"someone_elses": their_id, "unknown": str(uuid.uuid4()), "malformed": "abc"}[
            target
        ]
        response = await _end(http, mine, session_id)
    expected = (
        (422, "request.validation_failed") if target == "malformed" else (404, "session.not_found")
    )
    assert (response.status_code, response.json()["code"]) == expected
    assert await _reasons(db, other_email) == [None]


async def test_s3_6_05_revoke_others_keeps_this_device(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    async with api_client(db_connection) as http:
        email, devices = await _account(http, devices=3)
        response = await _revoke_others(http, devices[1])
        results = [(await http.get("/api/v1/me", headers=_bearer(d))).status_code for d in devices]
    assert response.status_code == 204
    assert results == [401, 200, 401]
    assert sorted(map(str, await _reasons(db, email))) == ["None", "revoked", "revoked"]


async def test_s3_6_06_password_change_signs_out_other_devices(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    async with api_client(db_connection) as http:
        email, (phone, laptop) = await _account(http, devices=2)
        change = {"current_password": PASSWORD, "new_password": NEW_PASSWORD}
        response = await http.post("/api/v1/me/password", json=change, headers=_bearer(laptop))
        phone_after = await http.post(REFRESH, json={"refresh_token": phone["refresh_token"]})
        laptop_after = await http.get("/api/v1/me", headers=_bearer(laptop))
        old = await http.post(LOGIN, json={"email": email, "password": PASSWORD})
        new = await http.post(LOGIN, json={"email": email, "password": NEW_PASSWORD})
    assert response.status_code == 204
    assert (phone_after.status_code, laptop_after.status_code) == (401, 200)
    assert (old.status_code, new.status_code) == (401, 200)
    reasons = await _reasons(db, email)
    assert reasons.count(RevokeReason.PASSWORD_CHANGED) == 1
    actions = await db.execute(
        select(AuditLog.action).where(AuditLog.action == "auth.password_changed")
    )
    assert len(actions.scalars().all()) == 1


async def test_s3_6_07_wrong_current_password_uses_the_sessions_budget(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    """ADR-0012: counted against this session's re-entry budget, not the account lockout."""
    async with api_client(db_connection) as http:
        email, (tokens,) = await _account(http)
        wrong = {"current_password": "Not-My-Password-1", "new_password": NEW_PASSWORD}
        response = await http.post("/api/v1/me/password", json=wrong, headers=_bearer(tokens))
    assert (response.status_code, response.json()["code"]) == (401, "auth.invalid_credentials")
    db.expunge_all()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert user.failed_login_count == 0
    assert await reauth_counters(db, email) == [(1, 0)]  # one failure, no check running


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"current_password": PASSWORD, "new_password": "short"}, "user.password_weak"),
        ({"current_password": PASSWORD, "new_password": "a" + " " * 11}, "user.password_weak"),
        ({"current_password": PASSWORD, "new_password": PASSWORD}, "user.password_unchanged"),
        ({"current_password": PASSWORD}, "request.validation_failed"),
    ],
)
async def test_s3_6_08_invalid_new_passwords_are_422(
    db_connection: AsyncConnection, body: dict[str, str], code: str
) -> None:
    async with api_client(db_connection) as http:
        _, (tokens,) = await _account(http)
        response = await http.post("/api/v1/me/password", json=body, headers=_bearer(tokens))
    assert (response.status_code, response.json()["code"]) == (422, code)


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/v1/me"),
        ("GET", "/api/v1/me/sessions"),
        ("POST", f"/api/v1/me/sessions/{uuid.uuid4()}/revoke"),
        ("POST", "/api/v1/me/sessions/revoke-others"),
        ("POST", "/api/v1/me/password"),
    ],
)
async def test_s3_6_09_every_me_route_needs_a_token(
    db_connection: AsyncConnection, method: str, path: str
) -> None:
    async with api_client(db_connection) as http:
        response = await http.request(method, path, json={} if method == "POST" else None)
    assert (response.status_code, response.json()["code"]) == (401, "auth.not_authenticated")


async def test_s3_6_10_revoke_others_twice_is_harmless(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    async with api_client(db_connection) as http:
        email, devices = await _account(http, devices=2)
        first = await _revoke_others(http, devices[0])
        before = await _reasons(db, email)
        second = await _revoke_others(http, devices[0])
    assert (first.status_code, second.status_code) == (204, 204)
    assert await _reasons(db, email) == before


async def test_s3_6_11_sessions_list_pages(db_connection: AsyncConnection) -> None:
    async with api_client(db_connection) as http:
        _, devices = await _account(http, devices=3)
        headers = _bearer(devices[0])
        first = (await http.get("/api/v1/me/sessions?limit=2", headers=headers)).json()
        rest = (await http.get("/api/v1/me/sessions?limit=2&offset=2", headers=headers)).json()
        past = (await http.get("/api/v1/me/sessions?offset=10", headers=headers)).json()
        bad = await http.get("/api/v1/me/sessions?limit=0", headers=headers)
        unknown = await http.get("/api/v1/me/sessions?page=2", headers=headers)
    assert (len(first["items"]), first["total"]) == (2, 3)
    assert (len(rest["items"]), rest["total"]) == (1, 3)
    assert {s["id"] for s in first["items"]}.isdisjoint({s["id"] for s in rest["items"]})
    assert (past["items"], past["total"]) == ([], 3)
    assert (bad.status_code, unknown.status_code) == (422, 422)


async def test_s3_6_14_ending_your_own_current_session_signs_you_out(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection) as http:
        _, (phone, laptop) = await _account(http, devices=2)
        listing = (await http.get("/api/v1/me/sessions", headers=_bearer(laptop))).json()
        this_one = next(s["id"] for s in listing["items"] if s["current"])
        response = await _end(http, laptop, this_one)
        laptop_after = await http.get("/api/v1/me", headers=_bearer(laptop))
        refreshed = await http.post(
            "/api/v1/auth/refresh", json={"refresh_token": laptop["refresh_token"]}
        )
        phone_after = await http.get("/api/v1/me", headers=_bearer(phone))
    assert response.status_code == 204
    assert (laptop_after.status_code, refreshed.status_code, phone_after.status_code) == (
        401,
        401,
        200,
    )


def _lost_connection(*_: object, **__: object) -> NoReturn:
    raise OperationalError("UPDATE sessions", {}, ConnectionResetError("connection lost"))


async def test_s3_6_15_database_failing_inside_a_password_change_changes_nothing(
    db: AsyncSession, db_connection: AsyncConnection, monkeypatch: pytest.MonkeyPatch
) -> None:
    new_password = "Brand-New-Passw0rd-1"
    async with api_client(db_connection) as http:
        email, (phone, laptop) = await _account(http, devices=2)
        monkeypatch.setattr(SessionRepository, "revoke_all", _lost_connection)
        change = {"current_password": PASSWORD, "new_password": new_password}
        response = await http.post("/api/v1/me/password", json=change, headers=_bearer(laptop))
        monkeypatch.undo()
        phone_after = await http.get("/api/v1/me", headers=_bearer(phone))
        old_login = await http.post(
            "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
        )
    assert (response.status_code, phone_after.status_code, old_login.status_code) == (
        500,
        200,
        200,
    )  # the whole change rolled back: old password and other devices still work
    assert new_password not in response.text
    # The right password's slot is freed although the write failed (review round 8, M1).
    # (three sessions: phone, laptop, and the login with the old password above)
    assert await reauth_counters(db, email) == [(0, 0)] * 3


async def test_s3_6_16_ending_the_same_session_twice_is_404_the_second_time(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    async with api_client(db_connection) as http:
        email, (_phone, laptop) = await _account(http, devices=2)
        listing = (await http.get("/api/v1/me/sessions", headers=_bearer(laptop))).json()
        phone_id = next(s["id"] for s in listing["items"] if not s["current"])
        first = await _end(http, laptop, phone_id)
        second = await _end(http, laptop, phone_id)
    assert (first.status_code, second.status_code) == (204, 404)
    assert second.json()["code"] == "session.not_found"
    ended = await db.execute(select(AuditLog).where(AuditLog.action == "auth.session_ended"))
    assert len(ended.scalars().all()) == 1
    # The right password released both slots and cleared failures, 404 or not.
    assert await reauth_counters(db, email) == [(0, 0)]


@pytest.mark.over_limits
@pytest.mark.skipif(LIMITS_ON, reason="exceeds the default rate limits on purpose")
async def test_s3_6_21_typos_then_right_password_404_clicks_keep_the_owner_signed_in(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    """Review round 6, H1, ordered so it fails without that fix (round 7, M1): the phone is
    already signed out; two typos, then two clicks with the right password that are 404,
    then a third typo. The 404 clicks must clear the typos, so the owner stays signed in."""
    async with api_client(db_connection) as http:
        email, (phone, laptop) = await _account(http, devices=2)
        phone_id = await _session_id(http, phone)
        path = f"/api/v1/me/sessions/{phone_id}/revoke"
        assert (await _end(http, laptop, phone_id)).status_code == 204
        for typo in ("Typo-Number-0001", "Typo-Number-0002"):
            await http.post(path, json={"current_password": typo}, headers=_bearer(laptop))
        clicks = [await _end(http, laptop, phone_id) for _ in range(2)]
        third_typo = await http.post(
            path, json={"current_password": "Typo-Number-0003"}, headers=_bearer(laptop)
        )
        still_in = await http.get("/api/v1/me", headers=_bearer(laptop))
    assert [c.status_code for c in clicks] == [404, 404]
    assert (third_typo.status_code, third_typo.json()["code"]) == (401, "auth.invalid_credentials")
    assert still_in.status_code == 200
    assert await reauth_counters(db, email) == [(1, 0)]


@pytest.mark.parametrize("action", ["end_other_device", "revoke_others", "logout_all"])
async def test_s3_6_17_ending_other_sessions_needs_the_current_password(
    db: AsyncSession, db_connection: AsyncConnection, action: str
) -> None:
    """ASVS V3.3.4 (level 2): a stolen access token alone can't sign the owner out
    elsewhere. Missing password: 422; wrong: 401, counted against this session's re-entry
    budget (ADR-0012), not the account lockout; right: 204."""
    async with api_client(db_connection) as http:
        email, (phone, stolen) = await _account(http, devices=2)
        phone_id = await _session_id(http, phone)
        path, body_key = {
            "end_other_device": (f"/api/v1/me/sessions/{phone_id}/revoke", "current_password"),
            "revoke_others": ("/api/v1/me/sessions/revoke-others", "current_password"),
            "logout_all": ("/api/v1/auth/logout-all", "current_password"),
        }[action]
        missing = await http.post(path, headers=_bearer(stolen))
        wrong = await http.post(path, json={body_key: "Wrong-Guess-123"}, headers=_bearer(stolen))
        phone_still_in = await http.get("/api/v1/me", headers=_bearer(phone))
        right = await http.post(path, json={body_key: PASSWORD}, headers=_bearer(stolen))
        phone_after = await http.get("/api/v1/me", headers=_bearer(phone))
    assert (missing.status_code, missing.json()["code"]) == (422, "auth.current_password_required")
    assert (wrong.status_code, wrong.json()["code"]) == (401, "auth.invalid_credentials")
    assert (phone_still_in.status_code, right.status_code, phone_after.status_code) == (
        200,
        204,
        401,
    )
    db.expunge_all()
    user = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert user.failed_login_count == 0  # the session's budget, not the account lockout
    failed = await db.execute(select(AuditLog).where(AuditLog.action == "auth.reauth_failed"))
    assert len(failed.scalars().all()) == 1


async def test_s3_6_18_ending_this_session_or_with_reauth_off_needs_no_password(
    db_connection: AsyncConnection,
) -> None:
    async with api_client(db_connection) as http:
        _, (laptop,) = await _account(http)
        this_one = await _session_id(http, laptop)
        own = await http.post(f"/api/v1/me/sessions/{this_one}/revoke", headers=_bearer(laptop))
    async with api_client(db_connection, auth=AuthSettings(reauth_to_end_sessions=False)) as http:
        _, (phone, laptop) = await _account(http, devices=2)
        phone_id = await _session_id(http, phone)
        other = await http.post(f"/api/v1/me/sessions/{phone_id}/revoke", headers=_bearer(laptop))
        others = await http.post("/api/v1/me/sessions/revoke-others", headers=_bearer(laptop))
        everything = await http.post("/api/v1/auth/logout-all", headers=_bearer(laptop))
    assert [r.status_code for r in (own, other, others, everything)] == [204, 204, 204, 204]


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ({"current_password": ""}, "auth.current_password_required"),
        ({"current_password": None}, "auth.current_password_required"),
        ({}, "auth.current_password_required"),
        ({"current_password": PASSWORD, "extra": 1}, "request.validation_failed"),
        ({"current_password": "x" * 1025}, "request.validation_failed"),
    ],
)
async def test_s3_6_19_the_reentry_body_is_validated(
    db: AsyncSession, db_connection: AsyncConnection, body: dict[str, object], code: str
) -> None:
    async with api_client(db_connection) as http:
        email, (tokens, _other) = await _account(http, devices=2)
        response = await http.post(
            "/api/v1/me/sessions/revoke-others", json=body, headers=_bearer(tokens)
        )
    assert (response.status_code, response.json()["code"]) == (422, code)
    # Nothing verified, nothing counted or reserved.
    assert set(await reauth_counters(db, email)) == {(0, 0)}


@pytest.mark.over_limits
@pytest.mark.skipif(LIMITS_ON, reason="exceeds the default rate limits on purpose")
async def test_s3_6_20_a_locked_account_can_still_end_a_thiefs_sessions(
    db: AsyncSession, db_connection: AsyncConnection
) -> None:
    """Review round 5, M1: anonymous wrong logins lock the account, but the owner, signed
    in, can still end every other session with the right password (ADR-0012)."""
    async with api_client(db_connection) as http:
        email, (owner, thief) = await _account(http, devices=2)
        for guess in range(5):
            body = {"email": email, "password": f"Wrong-Guess-Number-{guess}"}
            await http.post("/api/v1/auth/login", json=body, headers={})
        locked_login = await http.post(
            "/api/v1/auth/login", json={"email": email, "password": PASSWORD}
        )
        ended = await _revoke_others(http, owner)
        thief_after = await http.get("/api/v1/me", headers=_bearer(thief))
    assert locked_login.status_code == 401  # the account is locked for logins
    assert (ended.status_code, thief_after.status_code) == (204, 401)


@pytest.mark.parametrize("failing", ["revoke_others_write", "new_password_hash"])
async def test_s3_6_22_typos_then_a_right_password_whose_write_fails_can_be_retried(
    db: AsyncSession, db_connection: AsyncConnection, monkeypatch: pytest.MonkeyPatch, failing: str
) -> None:
    """Review round 8, M1: two typos, then the right password, but the write after it fails
    (a database error, or hashing the new password). The slot it held is freed, so the
    owner's immediate retry is checked (204), not refused as busy, and later never counts
    as a wrong password."""
    async with api_client(db_connection) as http:
        email, (_phone, laptop) = await _account(http, devices=2)
        if failing == "revoke_others_write":
            path, right = "/api/v1/me/sessions/revoke-others", {"current_password": PASSWORD}
            monkeypatch.setattr(SessionRepository, "revoke_all", _lost_connection)
        else:
            path = "/api/v1/me/password"
            right = {"current_password": PASSWORD, "new_password": "Brand-New-Passw0rd-1"}
            monkeypatch.setattr("app.services.me.hash_password", _hash_fails)
        for typo in ("Typo-Number-0001", "Typo-Number-0002"):
            body = {**right, "current_password": typo}
            assert (await http.post(path, json=body, headers=_bearer(laptop))).status_code == 401
        failed = await http.post(path, json=right, headers=_bearer(laptop))
        after_failure = await reauth_counters(db, email)
        monkeypatch.undo()
        retry = await http.post(path, json=right, headers=_bearer(laptop))
    assert failed.status_code == 500
    assert after_failure == [(0, 0), (2, 0)]  # the typos kept, the right check's slot freed
    assert retry.status_code == 204
    assert await reauth_counters(db, email) == [(0, 0)]  # the phone is out; typos cleared


async def _hash_fails(_: str) -> NoReturn:
    raise RuntimeError("hash pool failed")


async def test_s3_6_23_when_freeing_the_slot_also_fails_the_original_error_stands(
    db: AsyncSession,
    db_connection: AsyncConnection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Review round 8, M1 (made to discriminate in round 9, L1): the write fails with one
    error and freeing the slot then fails with another. The error that reaches the client
    and the error boundary is the write's; the cleanup's failure is only a warning naming
    the session; the slot stays held until the timeout frees it."""
    real_release = SessionRepository.release_reauth
    calls: list[int] = []

    async def release_then_fail(self: SessionRepository, **kwargs: Any) -> object:
        calls.append(1)
        if len(calls) == 1:  # lock_and_recheck's release, inside the write's block
            return await real_release(self, **kwargs)
        raise RuntimeError("the cleanup failed")

    async with api_client(db_connection) as http:
        email, (_phone, laptop) = await _account(http, devices=2)
        laptop_id = await _session_id(http, laptop)
        monkeypatch.setattr(SessionRepository, "revoke_all", _lost_connection)
        monkeypatch.setattr(SessionRepository, "release_reauth", release_then_fail)
        with caplog.at_level(logging.WARNING):
            response = await http.post(
                "/api/v1/me/sessions/revoke-others",
                json={"current_password": PASSWORD},
                headers=_bearer(laptop),
            )
        monkeypatch.undo()
    assert (response.status_code, response.json()["code"]) == (500, "server.internal_error")
    # The app's log handler turns exc_info into exc_text before caplog sees the record.
    unhandled = [r for r in caplog.records if r.getMessage() == "unhandled exception"]
    assert len(unhandled) == 1
    traceback = unhandled[0].exc_text or ""
    assert "sqlalchemy.exc.OperationalError: (builtins.ConnectionResetError)" in traceback
    assert "RuntimeError" not in traceback  # the cleanup's error neither replaced nor chained
    warning = next(r for r in caplog.records if r.getMessage() == "freeing a re-entry slot failed")
    fields = vars(warning)["structured_fields"]  # app.core.logging keeps fields here
    assert (fields["error"], str(fields["session_id"])) == ("RuntimeError", laptop_id)
    owner = (await db.execute(select(User).where(User.email == email))).scalar_one()
    assert fields["user_id"] == str(owner.id)
    assert "the cleanup failed" not in caplog.text  # the type only, no message text
    assert len(calls) == 2
    assert await reauth_counters(db, email) == [(0, 0), (0, 1)]  # held until the timeout


SAVEPOINT_FAILURES = [
    ("revoke_one", "audit_insert"),
    ("revoke_others", "audit_insert"),
    ("logout_all", "audit_insert"),
    ("password", "audit_insert"),
    ("password", "user_update"),
]


@pytest.mark.parametrize(("route", "failing"), SAVEPOINT_FAILURES)
async def test_s3_6_24_a_write_failing_when_its_savepoint_closes_frees_the_slot(
    db: AsyncSession,
    db_connection: AsyncConnection,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    route: str,
    failing: str,
) -> None:
    """Review round 9, H1: sessions don't autoflush, so the password UPDATE and the audit
    INSERT reach the database only when the write's savepoint closes. A database refusal
    there (a CHECK constraint here, standing in for any failure at that point) must free the
    right password's slot like a failure inside the block: the typos stay recorded, nothing
    stays held, and the owner's immediate retry succeeds."""
    async with api_client(db_connection) as http:
        email, (phone, laptop) = await _account(http, devices=2)
        path, right = _savepoint_route(route, await _session_id(http, phone))
        for typo in ("Typo-Number-0001", "Typo-Number-0002"):
            body = {**right, "current_password": typo}
            assert (await http.post(path, json=body, headers=_bearer(laptop))).status_code == 401
        _break_at_flush(monkeypatch, failing)
        with caplog.at_level(logging.ERROR):
            failed = await http.post(path, json=right, headers=_bearer(laptop))
        after_failure = await reauth_counters(db, email)
        monkeypatch.undo()
        retry = await http.post(path, json=right, headers=_bearer(laptop))
    assert failed.status_code == 500
    # What is written: the app's formatter, where redaction runs (as in 3.5-16).
    logged = "\n".join(JsonFormatter().format(record) for record in caplog.records)
    assert "unhandled exception" in logged
    # No unmasked password hash and no new password in the log (round 10). PostgreSQL's own
    # "Failing row contains (…)" detail carries the hash, so redaction must mask it there.
    assert re.search(r"\$argon2(?:id|i|d)\$(?!\*\*\*)", logged) is None
    assert "[parameters: (" not in logged
    assert "Brand-New-Passw0rd-1" not in logged
    assert after_failure == [(0, 0), (2, 0)]  # the typos kept, the right check's slot freed
    assert retry.status_code == 204
    assert await reauth_counters(db, email) == ([] if route == "logout_all" else [(0, 0)])


def _savepoint_route(route: str, phone_id: str) -> tuple[str, dict[str, str]]:
    right = {"current_password": PASSWORD}
    paths = {
        "revoke_one": f"/api/v1/me/sessions/{phone_id}/revoke",
        "revoke_others": "/api/v1/me/sessions/revoke-others",
        "logout_all": "/api/v1/auth/logout-all",
        "password": "/api/v1/me/password",
    }
    if route == "password":
        right["new_password"] = "Brand-New-Passw0rd-1"
    return paths[route], right


def _break_at_flush(monkeypatch: pytest.MonkeyPatch, failing: str) -> None:
    """Make the write's flush fail on a CHECK constraint: an audit action the format check
    refuses, or a negative failed-login count on the password UPDATE."""
    if failing == "audit_insert":
        real_record = audit.record

        def bad_action(session: AsyncSession, **kwargs: Any) -> AuditLog:
            return real_record(session, **{**kwargs, "action": "Not A Valid Action"})

        monkeypatch.setattr(audit, "record", bad_action)
        return
    real_replace = me_service._replace_password

    async def negative_count(session: AsyncSession, user: User, *args: Any) -> None:
        await real_replace(session, user, *args)
        user.failed_login_count = -1

    monkeypatch.setattr(me_service, "_replace_password", negative_count)


async def test_s3_6_25_the_unit_of_work_says_whether_a_failure_came_before_the_commit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Review round 9, H1: `reentry_write` frees a slot only when nothing was applied. A
    failure in the block, or when the savepoint writes the block's changes, happens before
    the outer commit (`committing` False); a failing outer commit may have been applied
    (`committing` True)."""
    user = (await signed_in(db)).user
    units: list[UnitOfWork] = []

    async def fails_in_block() -> None:
        async with transaction(db) as unit:
            units.append(unit)
            raise LookupError

    async def fails_at_flush() -> None:
        async with transaction(db) as unit:
            units.append(unit)
            user.failed_login_count = -1  # refused by a CHECK when the savepoint flushes

    async def fails_at_commit() -> None:
        async with transaction(db) as unit:
            units.append(unit)

    async def commit_fails() -> NoReturn:
        raise OperationalError("COMMIT", {}, ConnectionResetError("connection lost"))

    with pytest.raises(LookupError):
        await fails_in_block()
    with pytest.raises(IntegrityError):
        await fails_at_flush()
    monkeypatch.setattr(db, "commit", commit_fails)
    with pytest.raises(OperationalError):
        await fails_at_commit()
    assert [unit.committing for unit in units] == [False, False, True]
