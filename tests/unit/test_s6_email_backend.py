"""Step 6: the email backends."""

import logging

import pytest

from app.core.config import EmailBackend, EmailSettings, Environment
from app.infra.email import ConsoleEmailSender, Email, SmtpEmailSender, create_email_sender
from tests.helpers import strict_settings


def test_s6_4_01_strict_environments_refuse_the_console_backend() -> None:
    assert strict_settings().safety_problems() == []
    console = strict_settings(email=EmailSettings(backend=EmailBackend.CONSOLE))
    assert "EMAIL__BACKEND must be smtp (console only logs emails)" in console.safety_problems()


async def test_s6_4_02_a_failed_smtp_send_is_logged_never_raised(
    caplog: pytest.LogCaptureFixture,
) -> None:
    unreachable = EmailSettings(
        backend=EmailBackend.SMTP, smtp_host="127.0.0.1", smtp_port=1, smtp_timeout_seconds=1
    )
    sender = create_email_sender(unreachable, Environment.PRODUCTION)
    assert isinstance(sender, SmtpEmailSender)
    await sender.send(Email(to="someone@example.com", subject="Hi", body="secret-link"))
    assert "email not sent" in caplog.text
    assert "someone@example.com" not in caplog.text  # masked
    assert "secret-link" not in caplog.text


async def test_s6_4_03_the_console_backend_shows_bodies_only_in_development(
    caplog: pytest.LogCaptureFixture,
) -> None:
    for environment, shown in ((Environment.DEVELOPMENT, True), (Environment.TEST, False)):
        caplog.clear()
        sender = create_email_sender(EmailSettings(), environment)
        assert isinstance(sender, ConsoleEmailSender)
        with caplog.at_level(logging.INFO):
            await sender.send(Email(to="a@example.com", subject="S", body="the-link"))
        assert [mail.body for mail in sender.outbox] == ["the-link"]
        assert ("the-link" in str([r.__dict__ for r in caplog.records])) is shown
