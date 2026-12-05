"""Application settings.

One `Settings` object, loaded from environment variables (and `.env` in development).
Nested sections use a double underscore: `DATABASE__URL`, `JWT__SECRET_KEY`, ...

Get settings through `get_settings()`; never read `os.environ` directly. Settings, including
every nested section, are immutable once loaded, so they can't be changed after the startup
safety check has passed.
"""

from datetime import timedelta
from enum import StrEnum
from functools import lru_cache
from typing import Any, Literal, Self
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_JWT_SECRET = "insecure-development-secret-change-me-before-production"  # noqa: S105
MIN_JWT_SECRET_LENGTH = 32
HMAC_KEY_BYTES = {"HS256": 32, "HS384": 48, "HS512": 64}
MIN_JWT_SECRET_DISTINCT_CHARS = 10  # rejects "aaaa…" or "abababab…" style secrets
DEV_REDIS_PASSWORD = "redis-dev-password"  # noqa: S105 - published in .env.example and Compose
# Passwords published in this repository or used as image defaults. Never allowed in strict
# environments.
WELL_KNOWN_PASSWORDS = frozenset({"postgres", DEV_REDIS_PASSWORD, "password", "changeme"})


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


# Staging is usually internet-facing and often holds copies of real data, so it gets the same
# safety checks as production.
STRICT_ENVIRONMENTS = frozenset({Environment.STAGING, Environment.PRODUCTION})
DOCS_ENVIRONMENTS = frozenset({Environment.DEVELOPMENT, Environment.TEST})


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class DatabaseSettings(_Section):
    # SecretStr: the URL carries the password, so it must not appear in repr, dumps or logs.
    # Unwrapped only in app/infra/.
    url: SecretStr = SecretStr("postgresql+asyncpg://postgres:postgres@localhost:5432/usermgmt")
    pool_size: int = Field(default=5, ge=1, le=100)
    max_overflow: int = Field(default=5, ge=0, le=100)
    pool_timeout_seconds: float = Field(default=10.0, gt=0)
    # Fail fast when the host doesn't answer (asyncpg's own default is 60 s).
    connect_timeout_seconds: float = Field(default=5.0, gt=0, le=60)
    echo: bool = False


class RedisSettings(_Section):
    url: SecretStr = SecretStr(f"redis://:{DEV_REDIS_PASSWORD}@localhost:6379/0")
    # Connections per app process. A request waits up to `pool_timeout_seconds` for a free
    # one instead of failing at once, so a burst doesn't look like Redis being down.
    max_connections: int = Field(default=50, ge=1, le=1000)
    pool_timeout_seconds: float = Field(default=2.0, gt=0, le=30)


class JwtSettings(_Section):
    secret_key: SecretStr = SecretStr(DEFAULT_JWT_SECRET)
    # HMAC only: an asymmetric algorithm would need a key pair, and "none" must never be possible.
    algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    issuer: str = Field(default="user-management-api", min_length=1, max_length=200)
    audience: str = Field(default="user-management-clients", min_length=1, max_length=200)
    # Short-lived: revocation is also checked per request (session lookup), but a short TTL
    # limits what a leaked token can do if that check is ever bypassed.
    access_ttl_seconds: int = Field(default=900, ge=60, le=3600)
    # Clock difference tolerated between servers when checking `exp` / `iat`.
    leeway_seconds: int = Field(default=10, ge=0, le=60)


class SessionStrategy(StrEnum):
    ALLOW_MULTIPLE = "allow_multiple"  # every login adds a session
    REPLACE_ALL = "replace_all"  # a login ends every other session
    LIMIT_SESSIONS = "limit_sessions"  # at most `max_sessions`; the oldest is ended
    REPLACE_SAME_DEVICE = "replace_same_device"  # a login ends sessions with the same user agent


MIN_REFRESH_TTL = timedelta(minutes=5)
MAX_REFRESH_TTL = timedelta(days=90)
MAX_SESSION_AGE = timedelta(days=365)


class AuthSettings(_Section):
    signup_enabled: bool = True
    # Login is refused (as a wrong password) until the email is verified. This also closes
    # the signup-then-login probe for whether an email is registered (step 3 review, M3).
    require_verified_email: bool = True
    verify_email_ttl: timedelta = timedelta(hours=24)
    password_reset_ttl: timedelta = timedelta(minutes=30)
    # Session limits, ISO 8601 durations (PT30M) or seconds. The defaults are ASVS level 2
    # (V3.3.2): 30 minutes idle (each refresh issues a token that lives this long) and
    # 12 hours from the first login, whatever the use. Longer is a product decision (ADR-0011).
    refresh_ttl: timedelta = timedelta(minutes=30)
    session_max_age: timedelta = timedelta(hours=12)
    # ASVS V3.3.4 (level 2): ending other sessions (one other device, revoke-others,
    # logout-all) needs the current password again.
    reauth_to_end_sessions: bool = True
    # Wrong password re-entries allowed per session before that session is ended (ADR-0012).
    reauth_max_failures: int = Field(default=3, ge=1, le=10)
    # A reserved password check that hasn't reported back after this long (the request was
    # cancelled or the process died) counts as a wrong password (ADR-0012).
    reauth_pending_timeout_seconds: int = Field(default=120, ge=30, le=900)
    lockout_threshold: int = Field(default=5, ge=3, le=20)
    # Anonymous password checks (login, signup) running or queued per process; more are
    # refused at once with 503 auth.busy, so signed-in re-entries never wait behind a flood.
    anonymous_hash_queue: int = Field(default=32, ge=1, le=10_000)
    lockout_minutes: int = Field(default=15, ge=1, le=1440)
    session_strategy: SessionStrategy = SessionStrategy.ALLOW_MULTIPLE
    max_sessions: int = Field(default=5, ge=1, le=100)
    # Argon2id uses 64 MiB per hash: at most this many run at once (memory = workers x 64 MiB).
    password_hash_workers: int = Field(default=4, ge=1, le=32)

    @model_validator(mode="after")
    def _session_limits_are_sane(self) -> Self:
        if not MIN_REFRESH_TTL <= self.refresh_ttl <= MAX_REFRESH_TTL:
            raise ValueError("AUTH__REFRESH_TTL must be between 5 minutes and 90 days")
        if not self.refresh_ttl <= self.session_max_age <= MAX_SESSION_AGE:
            raise ValueError(
                "AUTH__SESSION_MAX_AGE must be at least AUTH__REFRESH_TTL and at most 365 days"
            )
        return self


class EmailBackend(StrEnum):
    CONSOLE = "console"  # development and tests: kept in memory and logged, never sent
    SMTP = "smtp"


class EmailSettings(_Section):
    backend: EmailBackend = EmailBackend.CONSOLE
    from_address: str = "no-reply@example.com"
    # Links in emails point here: the frontend's page that posts the token to the API.
    app_url: str = "http://localhost:3000"
    smtp_host: str = "localhost"
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str = ""
    smtp_password: SecretStr = SecretStr("")
    smtp_starttls: bool = True
    smtp_timeout_seconds: int = Field(default=10, ge=1, le=60)


class CorsSettings(_Section):
    allow_origins: tuple[str, ...] = ()
    allow_credentials: bool = True

    @model_validator(mode="after")
    def _reject_wildcard_with_credentials(self) -> Self:
        # Browsers forbid this combination, and Starlette would "fix" it by reflecting any
        # origin, which lets every website make credentialed requests. Never allow it.
        if "*" in self.allow_origins and self.allow_credentials:
            raise ValueError("CORS allow_origins '*' cannot be combined with allow_credentials")
        return self


class LogSettings(_Section):
    level: LogLevel = LogLevel.INFO
    # Records waiting to be written. When full (stdout stuck), new records are dropped and
    # counted instead of using unbounded memory.
    queue_size: int = Field(default=10_000, ge=100, le=1_000_000)


class HealthSettings(_Section):
    check_timeout_seconds: float = Field(default=2.0, gt=0, le=30)
    # Readiness results are reused for this long, so a flood of probes costs at most one
    # database and one Redis round trip per window. 0 disables the cache.
    cache_seconds: float = Field(default=1.0, ge=0, le=30)


class RequestSettings(_Section):
    # Largest request body accepted, in bytes. Checked before the body is read whole, so a
    # huge body can't exhaust memory (every API body is a few KiB at most). A proxy limit
    # in front is still recommended.
    max_body_bytes: int = Field(default=64 * 1024, ge=1024, le=10 * 1024 * 1024)


class UnsafeConfigurationError(RuntimeError):
    """Raised at startup when settings are unsafe for a staging or production environment."""

    def __init__(self, environment: Environment, problems: list[str]) -> None:
        self.problems = problems
        super().__init__(f"Unsafe configuration for {environment}: " + "; ".join(problems))


class PolicySettings(_Section):
    """One rate-limit policy: `rate` requests per `period`, up to `burst` at once (ADR-0008).
    Period: ISO 8601 duration (PT1M) or seconds."""

    rate: int = Field(ge=1, le=1_000_000)
    period: timedelta = Field(gt=timedelta(0), le=timedelta(days=1))
    burst: int = Field(ge=1, le=10_000)


def _policy(rate: int, period: timedelta, burst: int) -> Any:  # Any: a pydantic default_factory
    return Field(default_factory=lambda: PolicySettings(rate=rate, period=period, burst=burst))


_MINUTE = timedelta(minutes=1)


class RateLimitSettings(_Section):
    """Named policies, each set with RATE_LIMIT__<NAME>__RATE / __PERIOD / __BURST. An unknown
    name is refused at startup (extra="forbid")."""

    enabled: bool = True
    # When Redis can't answer: authentication routes fail closed (503) unless this is true,
    # which strict environments refuse; other routes fail open.
    auth_fail_open: bool = False
    global_per_ip: PolicySettings = _policy(300, _MINUTE, 100)
    login_per_ip: PolicySettings = _policy(10, _MINUTE, 10)
    login_per_email: PolicySettings = _policy(10, 15 * _MINUTE, 5)
    # Counts failures only (refunded on success). Its burst plus what refills within the
    # lockout window stays below AUTH__LOCKOUT_THRESHOLD, so one source can never lock the
    # account (checked at startup; step 3 review round 5 M1, step 4 review round 1 H1).
    login_per_ip_email: PolicySettings = _policy(3, 30 * _MINUTE, 3)
    # An hourly ceiling per address, as the old code had (step 4 review round 1, M2).
    login_per_ip_hour: PolicySettings = _policy(100, 60 * _MINUTE, 100)
    signup_per_ip: PolicySettings = _policy(10, 60 * _MINUTE, 5)
    refresh_per_ip: PolicySettings = _policy(60, _MINUTE, 30)
    reauth_per_session: PolicySettings = _policy(10, 15 * _MINUTE, 5)
    reauth_per_ip: PolicySettings = _policy(30, 15 * _MINUTE, 10)
    me_per_session: PolicySettings = _policy(120, _MINUTE, 60)
    # Routes that take a one-time token (verify email, reset password, accept invitation).
    token_per_ip: PolicySettings = _policy(30, 15 * _MINUTE, 10)
    # Routes that send an email to an address the caller names (resend, reset request).
    email_send_per_ip: PolicySettings = _policy(10, 60 * _MINUTE, 5)
    email_send_per_email: PolicySettings = _policy(3, 60 * _MINUTE, 3)
    # Invitations sent, per session (each one sends an email).
    invite_per_session: PolicySettings = _policy(30, 60 * _MINUTE, 10)
    admin_per_session: PolicySettings = _policy(120, _MINUTE, 60)
    org_per_session: PolicySettings = _policy(120, _MINUTE, 60)
    # Creating an organization (also bounded in total by ORG__MAX_ORGS_PER_USER).
    org_create_per_session: PolicySettings = _policy(10, 60 * _MINUTE, 5)


class OrgSettings(_Section):
    # Organizations a user may belong to (ADR-0003); 1 for one-organization products.
    max_orgs_per_user: int = Field(default=20, ge=1, le=10_000)
    # Custom roles per organization, so role lists stay small.
    max_custom_roles: int = Field(default=50, ge=0, le=1_000)
    invitation_ttl: timedelta = timedelta(days=7)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        env_nested_delimiter="__",
        extra="ignore",
        frozen=True,
    )

    app_name: str = "User Management API"
    environment: Environment = Environment.DEVELOPMENT
    debug: bool = False

    database: DatabaseSettings = Field(default_factory=DatabaseSettings)
    redis: RedisSettings = Field(default_factory=RedisSettings)
    jwt: JwtSettings = Field(default_factory=JwtSettings)
    auth: AuthSettings = Field(default_factory=AuthSettings)
    cors: CorsSettings = Field(default_factory=CorsSettings)
    log: LogSettings = Field(default_factory=LogSettings)
    health: HealthSettings = Field(default_factory=HealthSettings)
    request: RequestSettings = Field(default_factory=RequestSettings)
    rate_limit: RateLimitSettings = Field(default_factory=RateLimitSettings)
    org: OrgSettings = Field(default_factory=OrgSettings)
    email: EmailSettings = Field(default_factory=EmailSettings)

    @model_validator(mode="after")
    def _refresh_outlives_access(self) -> Self:
        """A client refreshes when its access token expires: the refresh token must still be
        alive then, with room to spare, or every session ends at the first refresh."""
        access = timedelta(seconds=self.jwt.access_ttl_seconds)
        if self.auth.refresh_ttl < 2 * access:
            raise ValueError("AUTH__REFRESH_TTL must be at least twice JWT__ACCESS_TTL_SECONDS")
        return self

    @model_validator(mode="after")
    def _source_limited_before_lockout(self) -> Self:
        """One address guessing one account must never reach the lockout: within any lockout
        window it gets at most its burst plus the cells that refill meanwhile."""
        source = self.rate_limit.login_per_ip_email
        window = timedelta(minutes=self.auth.lockout_minutes)
        most = source.burst + (window * source.rate) // source.period
        if most >= self.auth.lockout_threshold:
            raise ValueError(
                "RATE_LIMIT__LOGIN_PER_IP_EMAIL allows a source to reach AUTH__LOCKOUT_THRESHOLD"
                " within AUTH__LOCKOUT_MINUTES; lower its burst or rate"
            )
        return self

    @model_validator(mode="after")
    def _anonymous_queue_drains_before_reauth_timeout(self) -> Self:
        """A queued anonymous check must finish well before a re-entry slot would be declared
        stale (ADR-0012); a hash takes well under 1 s, so 1 s each is a safe bound."""
        worst = self.auth.anonymous_hash_queue / self.auth.password_hash_workers
        if worst >= self.auth.reauth_pending_timeout_seconds:
            raise ValueError(
                "AUTH__ANONYMOUS_HASH_QUEUE / AUTH__PASSWORD_HASH_WORKERS must stay below"
                " AUTH__REAUTH_PENDING_TIMEOUT_SECONDS"
            )
        return self

    @property
    def is_strict(self) -> bool:
        """Staging and production: unsafe settings stop the app from starting."""
        return self.environment in STRICT_ENVIRONMENTS

    @property
    def docs_enabled(self) -> bool:
        """Interactive API docs are served only in development and test."""
        return self.environment in DOCS_ENVIRONMENTS

    def safety_problems(self) -> list[str]:
        """Every reason these settings are unsafe for a strict environment (empty if safe)."""
        if not self.is_strict:
            return []
        problems = _jwt_secret_problems(self.jwt.secret_key.get_secret_value(), self.jwt.algorithm)
        if self.debug:
            problems.append("DEBUG must be false")
        problems += _url_password_problems("DATABASE__URL", self.database.url)
        problems += _url_password_problems("REDIS__URL", self.redis.url)
        if not self.rate_limit.enabled:
            problems.append("RATE_LIMIT__ENABLED must be true")
        if self.rate_limit.auth_fail_open:
            problems.append("RATE_LIMIT__AUTH_FAIL_OPEN must be false")
        if self.database.echo:
            problems.append("DATABASE__ECHO must be false (it logs every statement)")
        if self.email.backend is EmailBackend.CONSOLE:
            problems.append("EMAIL__BACKEND must be smtp (console only logs emails)")
        return problems

    def ensure_safe(self) -> None:
        problems = self.safety_problems()
        if problems:
            raise UnsafeConfigurationError(self.environment, problems)


def _jwt_secret_problems(secret: str, algorithm: str = "HS256") -> list[str]:
    if secret == DEFAULT_JWT_SECRET:
        return ["JWT__SECRET_KEY is the development default"]
    # RFC 7518 §3.2: an HMAC key must be at least as long as the hash output.
    minimum = max(MIN_JWT_SECRET_LENGTH, HMAC_KEY_BYTES.get(algorithm, MIN_JWT_SECRET_LENGTH))
    if len(secret.encode()) < minimum:
        return [f"JWT__SECRET_KEY must be at least {minimum} bytes for {algorithm}"]
    if len(set(secret)) < MIN_JWT_SECRET_DISTINCT_CHARS:
        return ["JWT__SECRET_KEY is too repetitive; generate a random one"]
    return []


def _url_password_problems(name: str, url: SecretStr) -> list[str]:
    try:
        password = urlsplit(url.get_secret_value()).password
    except ValueError:  # malformed URL: we can't prove it carries a real password
        password = None
    if not password:
        return [f"{name} must include a password"]
    if unquote(password).casefold() in WELL_KNOWN_PASSWORDS:  # `p%61ssword`, `Postgres`
        return [f"{name} uses a well-known default password"]
    return []


@lru_cache
def get_settings() -> Settings:
    """Settings for the running process, loaded once."""
    return Settings()
