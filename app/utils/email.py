import json
import os
import smtplib
import urllib.error
import urllib.request
from email.message import EmailMessage
from email.utils import parseaddr

from flask import current_app

from app.utils.smtp import resolve_smtp_ipv4


def send_platform_email(
    recipient_email: str,
    subject: str,
    text_body: str,
    html_body: str,
) -> bool:
    brevo_api_key = os.environ.get("BREVO_API_KEY", "").strip()
    brevo_timeout = current_app.config.get("BREVO_TIMEOUT_SECONDS", 8)
    smtp_timeout = current_app.config.get("SMTP_TIMEOUT_SECONDS", 10)
    raw_sender = (
        os.environ.get("MAIL_DEFAULT_SENDER")
        or os.environ.get("MAIL_USERNAME")
        or ""
    ).strip()
    sender_name, sender_email = parseaddr(raw_sender)
    sender_name = sender_name or "BuildCompare"
    sender_email = sender_email or raw_sender

    if brevo_api_key and sender_email:
        payload = json.dumps(
            {
                "sender": {"name": sender_name, "email": sender_email},
                "to": [{"email": recipient_email}],
                "subject": subject,
                "htmlContent": html_body,
                "textContent": text_body,
            }
        ).encode("utf-8")
        req = urllib.request.Request(
            "https://api.brevo.com/v3/smtp/email",
            data=payload,
            headers={
                "accept": "application/json",
                "api-key": brevo_api_key,
                "content-type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=brevo_timeout) as response:
                if 200 <= response.status < 300:
                    return True
                current_app.logger.error(
                    "Brevo API unexpected status %s for %s",
                    response.status,
                    recipient_email,
                )
                return False
        except urllib.error.HTTPError as exc:
            error_detail = exc.read().decode("utf-8", errors="ignore")
            current_app.logger.error(
                "Brevo API HTTP error (%s) for %s: %s",
                exc.code,
                recipient_email,
                error_detail,
            )
            return False
        except Exception as exc:
            current_app.logger.error(
                "Brevo API request failed for %s: %s",
                recipient_email,
                exc,
            )
            return False

    smtp_server = os.environ.get("MAIL_SERVER", "smtp.gmail.com").strip()
    try:
        smtp_port = int(os.environ.get("MAIL_PORT", "587"))
    except ValueError:
        current_app.logger.error("Invalid MAIL_PORT; email not sent to %s", recipient_email)
        return False
    use_tls = os.environ.get("MAIL_USE_TLS", "true").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    use_ssl = os.environ.get("MAIL_USE_SSL", "false").lower() in (
        "1",
        "true",
        "yes",
        "on",
    )
    username = os.environ.get("MAIL_USERNAME", "").strip()
    password = os.environ.get("MAIL_PASSWORD", "").strip()
    if not username or not password:
        current_app.logger.warning(
            "Email credentials are not configured; email not sent to %s.",
            recipient_email,
        )
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = raw_sender or username
    message["To"] = recipient_email
    message.set_content(text_body)
    message.add_alternative(html_body, subtype="html")

    try:
        connect_host = resolve_smtp_ipv4(smtp_server, smtp_port)
        if smtp_port == 465 or use_ssl:
            with smtplib.SMTP_SSL(
                connect_host,
                smtp_port,
                timeout=smtp_timeout,
            ) as server:
                server.ehlo()
                server.login(username, password)
                server.send_message(message)
        else:
            with smtplib.SMTP(
                connect_host,
                smtp_port,
                timeout=smtp_timeout,
            ) as server:
                server.ehlo()
                if use_tls:
                    server.starttls()
                    server.ehlo()
                server.login(username, password)
                server.send_message(message)
        return True
    except Exception as exc:
        current_app.logger.error("SMTP send failed for %s: %s", recipient_email, exc)
        return False
