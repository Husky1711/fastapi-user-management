"""The emails the app sends, as plain text. Links carry the token in the URL fragment
(`#token=`), which browsers never send to a server or in a Referer header."""

from datetime import timedelta

from app.infra.email import Email


def _duration(ttl: timedelta) -> str:
    """7 days, 24 hours, 30 minutes."""
    minutes = int(ttl.total_seconds() // 60)
    for unit, size in (("day", 1440), ("hour", 60)):
        if minutes >= size and minutes % size == 0:
            count = minutes // size
            return f"{count} {unit}{'s' if count != 1 else ''}"
    return f"{minutes} minute{'s' if minutes != 1 else ''}"


def verify_email(to: str, token: str, *, app_url: str, ttl: timedelta) -> Email:
    return Email(
        to=to,
        subject="Confirm your email address",
        body=(
            "Confirm your email address to finish setting up your account:\n\n"
            f"{app_url}/verify-email#token={token}\n\n"
            f"The link works once and expires in {_duration(ttl)}. "
            "If you didn't sign up, ignore this email.\n"
        ),
    )


def password_reset(to: str, token: str, *, app_url: str, ttl: timedelta) -> Email:
    return Email(
        to=to,
        subject="Reset your password",
        body=(
            "Someone asked to reset the password of your account. To choose a new one:\n\n"
            f"{app_url}/reset-password#token={token}\n\n"
            f"The link works once and expires in {_duration(ttl)}. If it wasn't you, ignore "
            "this email: your password stays the same.\n"
        ),
    )


def password_changed(to: str) -> Email:
    return Email(
        to=to,
        subject="Your password was changed",
        body=(
            "The password of your account was just changed, and every other device was "
            "signed out.\n\nIf this wasn't you, reset your password now and contact support.\n"
        ),
    )


def invitation(to: str, token: str, *, organization: str, app_url: str, ttl: timedelta) -> Email:
    return Email(
        to=to,
        subject=f"You're invited to join {organization}",
        body=(
            f"You've been invited to join {organization}.\n\n"
            f"{app_url}/invitations#token={token}\n\n"
            f"The invitation expires in {_duration(ttl)}. If you weren't expecting it, ignore "
            "this email.\n"
        ),
    )
