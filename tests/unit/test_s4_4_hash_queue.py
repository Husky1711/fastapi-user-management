"""Step 4, section 4.4: anonymous password work is bounded (step 3 audit run 2)."""

import asyncio
import threading
from collections.abc import Iterator
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.core import security
from app.core.config import AuthSettings, PolicySettings, RateLimitSettings
from app.core.security import PasswordCheckBusy
from tests.helpers import make_settings

HASH = security._hasher.hash("Correct-Horse-Battery-9")


@pytest.fixture
def blocked_pool(monkeypatch: pytest.MonkeyPatch) -> Iterator[threading.Event]:
    """Every verify waits until released, so work piles up; a queue bound of 2."""
    release = threading.Event()
    real = security._verify

    def waiting(password_hash: str, password: str) -> bool:
        release.wait(timeout=10)
        return real(password_hash, password)

    monkeypatch.setattr(security, "_verify", waiting)
    security.start_password_hashing(workers=1, anonymous_queue=2)
    yield release
    release.set()
    security.start_password_hashing()


async def test_s4_4_07_a_full_queue_refuses_anonymous_work_but_not_signed_in_work(
    blocked_pool: threading.Event,
) -> None:
    queued = [
        asyncio.ensure_future(security.verify_password(HASH, "x", anonymous=True)) for _ in range(2)
    ]
    await asyncio.sleep(0)  # let both enter the queue
    with pytest.raises(PasswordCheckBusy) as refused:
        await security.verify_password(HASH, "x", anonymous=True)
    with pytest.raises(PasswordCheckBusy):
        await security.verify_dummy_password("x")  # unknown-email logins count too
    signed_in = asyncio.ensure_future(security.verify_password(HASH, "Correct-Horse-Battery-9"))
    blocked_pool.set()
    results = await asyncio.wait_for(asyncio.gather(*queued, signed_in), timeout=10)
    assert refused.value.code == "auth.busy"
    assert refused.value.status_code == 503
    assert results == [False, False, True]  # the signed-in check was queued and ran


async def test_s4_4_08_the_bound_is_exact_and_frees_as_work_finishes(
    blocked_pool: threading.Event,
) -> None:
    first = asyncio.ensure_future(security.verify_password(HASH, "x", anonymous=True))
    second = asyncio.ensure_future(security.verify_password(HASH, "x", anonymous=True))
    await asyncio.sleep(0)
    with pytest.raises(PasswordCheckBusy):
        await security.hash_password("Some-Passw0rd-1", anonymous=True)  # the 3rd
    blocked_pool.set()
    await asyncio.wait_for(asyncio.gather(first, second), timeout=10)
    assert await security.verify_password(HASH, "x", anonymous=True) is False  # room again


@pytest.mark.parametrize("queue", [0, 10_001])
def test_s4_4_12_queue_bound_out_of_range_is_refused(queue: int) -> None:
    with pytest.raises(ValidationError):
        AuthSettings(anonymous_hash_queue=queue)


@pytest.mark.parametrize(("burst", "allowed"), [(4, True), (5, False), (9, False)])
def test_s4_4_12_the_source_limit_must_stay_below_the_lockout(burst: int, allowed: bool) -> None:
    limits = RateLimitSettings(
        login_per_ip_email=PolicySettings(rate=burst, period=timedelta(minutes=15), burst=burst)
    )
    if allowed:
        make_settings(rate_limit=limits)  # lockout threshold 5
    else:
        with pytest.raises(ValidationError, match="must be below AUTH__LOCKOUT_THRESHOLD"):
            make_settings(rate_limit=limits)
