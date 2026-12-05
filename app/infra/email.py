"""Sending email behind one small interface: `console` for development and tests, `smtp` for
staging and production (refused otherwise by the safety checks)."""

import asyncio
import smtplib
from collections import deque
from dataclasses import dataclass
from email.message import EmailMessage as MimeMessage
from typing import Protocol

from app.core.config import EmailBackend, EmailSettings, Environment
from app.core.logging import get_logger
from app.core.redaction import mask_email

log = get_logger(__name__)
OUTBOX_SIZE = 100


@dataclass(frozen=True, slots=True)
class Email:
    to: str
    subject: str
    body: str


class EmailSender(Protocol):
    async def send(self, email: Email) -> None:
        """Deliver, or log the failure: a lost email must never fail a request that already
        committed (the user can ask for another)."""


class ConsoleEmailSender:
    """Keeps the last emails in memory (tests read `outbox`) and logs them. The body, which
    holds one-time links, is logged only in development, where it is how a developer clicks
    the link; staging and production refuse this backend."""

    def __init__(self, *, show_body: bool) -> None:
        self.outbox: deque[Email] = deque(maxlen=OUTBOX_SIZE)
        self._show_body = show_body

    async def send(self, email: Email) -> None:
        self.outbox.append(email)
        fields = {"to": mask_email(email.to), "subject": email.subject}
        if self._show_body:
            fields["body"] = email.body
        log.info("email (console backend, not sent)", extra=fields)


class SmtpEmailSender:
    def __init__(self, settings: EmailSettings) -> None:
        self._settings = settings

    async def send(self, email: Email) -> None:
        try:
            await asyncio.to_thread(self._send, email)  # smtplib blocks: never on the loop
        except (OSError, smtplib.SMTPException) as error:
            log.error(
                "email not sent",
                extra={"to": mask_email(email.to), "error": type(error).__name__},
            )

    def _send(self, email: Email) -> None:
        settings = self._settings
        message = MimeMessage()
        message["From"], message["To"], message["Subject"] = (
            settings.from_address,
            email.to,
            email.subject,
        )
        message.set_content(email.body)
        timeout = settings.smtp_timeout_seconds
        with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=timeout) as smtp:
            if settings.smtp_starttls:
                smtp.starttls()
            if settings.smtp_username:
                password = settings.smtp_password.get_secret_value()
                smtp.login(settings.smtp_username, password)
            smtp.send_message(message)


def create_email_sender(settings: EmailSettings, environment: Environment) -> EmailSender:
    if settings.backend is EmailBackend.SMTP:
        return SmtpEmailSender(settings)
    return ConsoleEmailSender(show_body=environment is Environment.DEVELOPMENT)
