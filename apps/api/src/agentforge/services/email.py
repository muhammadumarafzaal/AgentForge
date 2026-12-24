"""Outgoing email. Off until an operator configures an SMTP server."""

import json
import smtplib
import ssl
from email.message import EmailMessage

from agentforge.core.config import get_settings
from agentforge.core.security import encrypt_secret
from agentforge.execution.queue import get_queue

_TIMEOUT_SECONDS = 20


async def enqueue_email(to: str, subject: str, body: str) -> None:
    """Queue a message. It is encrypted because links in it grant access."""
    payload = encrypt_secret(json.dumps({"to": to, "subject": subject, "body": body}))
    await get_queue().enqueue_job("send_email", payload)


def deliver(to: str, subject: str, body: str) -> None:
    """Send one message. Blocking, so call it from a thread."""
    settings = get_settings()
    if not settings.smtp_host:
        raise RuntimeError("SMTP_HOST is not set")
    message = EmailMessage()
    message["From"] = settings.email_from
    message["To"] = to
    # Names chosen by users end up in subjects; a line break there would be a header injection.
    message["Subject"] = " ".join(subject.split())
    message.set_content(body)

    context = ssl.create_default_context()
    implicit_tls = settings.smtp_security == "tls"
    connection = (
        smtplib.SMTP_SSL(
            settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS, context=context
        )
        if implicit_tls
        else smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=_TIMEOUT_SECONDS)
    )
    with connection:
        if settings.smtp_security == "starttls":
            connection.starttls(context=context)
        if settings.smtp_username and settings.smtp_password:
            connection.login(settings.smtp_username, settings.smtp_password.get_secret_value())
        connection.send_message(message)
