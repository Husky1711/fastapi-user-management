"""Step 4, section 4.2: rate-limit policies, settings and subjects."""

import uuid
from pathlib import Path

import pytest
from pydantic import ValidationError
from starlette.requests import Request

from app.core.config import Environment, PolicySettings, RateLimitSettings, Settings
from app.core.deps import client_info
from app.core.rate_limiting import ROUTE_LIMITS, RouteLimits, Subject, unknown_policies
from app.infra.rate_limit import (
    email_subject,
    ip_email_subject,
    ip_subject,
    policy,
    session_subject,
)
from tests.helpers import make_settings, strict_settings

POLICY_NAMES = [
    name
    for name, field in RateLimitSettings.model_fields.items()
    if field.annotation is PolicySettings
]


def test_s4_2_01_defaults_load_and_every_policy_is_documented_with_its_default() -> None:
    settings = make_settings()
    documented = Path(".env.example").read_text()
    assert len(POLICY_NAMES) == 17
    for name in POLICY_NAMES:
        built = policy(name, getattr(settings.rate_limit, name))
        prefix = f"RATE_LIMIT__{name.upper()}__"
        assert f"{prefix}RATE={built.rate}\n" in documented
        assert f"{prefix}BURST={built.burst}\n" in documented
        assert f"{prefix}PERIOD=" in documented


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("RATE_LIMIT__LOGIN_PER_IP__RATE", "0"),
        ("RATE_LIMIT__LOGIN_PER_IP__RATE", "-5"),
        ("RATE_LIMIT__LOGIN_PER_IP__BURST", "0"),
        ("RATE_LIMIT__LOGIN_PER_IP__PERIOD", "PT0S"),
        ("RATE_LIMIT__LOGIN_PER_IP__PERIOD", "P2D"),
        ("RATE_LIMIT__NO_SUCH_POLICY__RATE", "5"),
    ],
)
def test_s4_2_02_invalid_or_unknown_policies_are_refused_at_startup(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)
    with pytest.raises(ValidationError):
        Settings(_env_file=None)  # read from the environment, as at startup


@pytest.mark.parametrize(
    ("unsafe", "problem"),
    [
        (RateLimitSettings(enabled=False), "RATE_LIMIT__ENABLED must be true"),
        (RateLimitSettings(auth_fail_open=True), "RATE_LIMIT__AUTH_FAIL_OPEN must be false"),
    ],
)
@pytest.mark.parametrize("environment", [Environment.STAGING, Environment.PRODUCTION])
def test_s4_2_03_strict_environments_refuse_unprotected_auth_routes(
    unsafe: RateLimitSettings, problem: str, environment: Environment
) -> None:
    assert strict_settings(environment).safety_problems() == []
    assert strict_settings(environment, rate_limit=unsafe).safety_problems() == [problem]
    assert make_settings(rate_limit=unsafe).safety_problems() == []  # development: allowed


def test_s4_2_04_each_kind_of_subject_counts_separately() -> None:
    subjects = {
        ip_subject("203.0.113.9"),
        email_subject("ann@example.com"),
        ip_email_subject("203.0.113.9", "ann@example.com"),
        session_subject(uuid.uuid4(), "203.0.113.9"),
        session_subject(uuid.uuid4(), "203.0.113.9"),
    }
    assert len(subjects) == 5


@pytest.mark.parametrize("variant", ["Ann@Example.com", "  ann@example.com ", "ANN@EXAMPLE.COM\t"])
def test_s4_2_05_email_case_and_spaces_map_to_one_subject(variant: str) -> None:
    assert email_subject(variant) == email_subject("ann@example.com")
    assert ip_email_subject("198.51.100.1", variant) == ip_email_subject(
        "198.51.100.1", "ann@example.com"
    )


def test_s4_2_06_a_spoofed_forwarded_header_does_not_change_the_subject() -> None:
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/",
        "headers": [(b"x-forwarded-for", b"1.2.3.4"), (b"forwarded", b"for=1.2.3.4")],
        "client": ("198.51.100.7", 5000),
    }
    caller = client_info(Request(scope))
    assert ip_subject(caller.ip) == ip_subject("198.51.100.7")


def test_s4_2_07_ipv6_is_limited_per_64_and_mapped_ipv4_per_address() -> None:
    same_64 = {ip_subject("2001:db8:1:2::1"), ip_subject("2001:db8:1:2:ffff::9")}
    assert len(same_64) == 1
    assert ip_subject("2001:db8:1:3::1") not in same_64
    assert ip_subject("::ffff:203.0.113.9") == ip_subject("203.0.113.9")


def test_s4_2_09_an_anonymous_caller_is_counted_by_address() -> None:
    assert session_subject(None, "203.0.113.9") == ip_subject("203.0.113.9")
    assert session_subject(None, None) == ip_subject(None) == "ip:unknown"


def test_s4_2_11_every_route_policy_name_is_a_setting() -> None:
    """Review round 2, L5: a typo fails at import, not as a 500 on one route."""
    assert unknown_policies(ROUTE_LIMITS) == set()
    typo = RouteLimits(
        "typo", (("login_per_ipp", Subject.IP),), auth=True, refunded_on_success=("x",)
    )
    assert unknown_policies((typo,)) == {"login_per_ipp", "x"}
