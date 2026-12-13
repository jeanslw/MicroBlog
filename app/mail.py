"""Email sending utilities: SMTP config is read only from system settings, using stdlib smtplib + email.message."""

import contextlib
import smtplib
from email.message import EmailMessage

from app.crypto import decrypt_secret
from app.settings import get_system_setting


class MailError(Exception):
    """Email sending failed (not configured or SMTP error)."""


def send_mail(to: str, subject: str, body: str) -> None:
    """Send a plain-text email; raise MailError if SMTP is not configured or sending fails."""
    setting = get_system_setting()
    if setting is None:
        raise MailError("Mail service is not configured")

    host = (setting.mail_host or "").strip()
    port = int(setting.mail_port or 587)
    user = (setting.mail_user or "").strip()
    password = decrypt_secret(setting.mail_password or "")
    sender = (setting.mail_from or "").strip() or user
    use_ssl = bool(setting.mail_use_ssl)
    use_tls = bool(setting.mail_use_tls)

    if not host or not sender:
        raise MailError("Mail service is not configured")

    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = to
    msg.set_content(body)

    server: smtplib.SMTP | None = None
    try:
        if use_ssl:
            server = smtplib.SMTP_SSL(host, port, timeout=15)
        else:
            server = smtplib.SMTP(host, port, timeout=15)
            if use_tls:
                server.starttls()
        if user:
            server.login(user, password)
        server.send_message(msg)
    except Exception as e:
        raise MailError(str(e)) from e
    finally:
        if server is not None:
            with contextlib.suppress(Exception):
                server.quit()
