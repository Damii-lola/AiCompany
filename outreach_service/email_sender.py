"""Real SMTP sending (and IMAP reply reading) for the AI-driven cold-outreach
pipeline to SBA lenders. No third-party AI involved here at all — this is
plain email-protocol automation (smtplib/imaplib), same as any transactional
mailer. The AI's job is drafting (draft_email.py) and deciding who/when to
contact (send_batch.py); this module only knows how to actually get a
message onto the wire and pull replies back off it.

Configured via env vars so the real mailbox credentials never live in code:
  SMTP_HOST, SMTP_PORT (default 465, implicit TLS), SMTP_USER, SMTP_PASS
  IMAP_HOST, IMAP_PORT (default 993)
Defaults assume Zoho Mail (smtp.zoho.com / imap.zoho.com) since that's the
provider chosen for this business's outreach domain, but any real
SMTP/IMAP-over-SSL mailbox works unchanged.

SMTP_PASS must be an app-specific password (Zoho requires this for
SMTP/IMAP automation, not the account login password) — never the real
account password.
"""
import os
import re
import ssl
import smtplib
import imaplib
import email
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr
from dataclasses import dataclass
from typing import Optional


class EmailSendError(Exception):
    """Raised when a real send attempt fails (bad creds, recipient refused,
    connection error, etc). Deliberately NOT swallowed here — unlike the
    enrichment tiers (best-effort, never raise), an outreach send either
    worked or it didn't, and the caller (send_batch.py) needs to know which
    so it can log the real outcome per-recipient rather than silently
    pretending every email went out."""


@dataclass
class SmtpConfig:
    host: str
    port: int
    user: str
    password: str
    from_name: str = "SBA Trade Area Reports"

    @classmethod
    def from_env(cls) -> "SmtpConfig":
        user = os.environ.get("SMTP_USER")
        password = os.environ.get("SMTP_PASS")
        if not user or not password:
            raise EmailSendError(
                "SMTP_USER / SMTP_PASS are not set. This outreach pipeline needs a "
                "real mailbox on the outreach domain (e.g. reports@yourdomain.com) "
                "with an app-specific password — see the project notes for the "
                "exact Zoho Mail setup steps."
            )
        return cls(
            host=os.environ.get("SMTP_HOST", "smtp.zoho.com"),
            port=int(os.environ.get("SMTP_PORT", "465")),
            user=user,
            password=password,
            from_name=os.environ.get("SMTP_FROM_NAME", "SBA Trade Area Reports"),
        )


def _build_message(cfg: SmtpConfig, to_addr: str, subject: str, text_body: str,
                    html_body: Optional[str] = None,
                    attachments: Optional[list] = None) -> MIMEMultipart:
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg.from_name, cfg.user))
    msg["To"] = to_addr

    body = MIMEMultipart("alternative")
    body.attach(MIMEText(text_body, "plain"))
    if html_body:
        body.attach(MIMEText(html_body, "html"))
    msg.attach(body)

    for att in (attachments or []):
        part = MIMEText("")  # placeholder type, replaced below if binary needed
        from email.mime.application import MIMEApplication
        with open(att["path"], "rb") as f:
            part = MIMEApplication(f.read(), Name=att.get("filename", os.path.basename(att["path"])))
        part["Content-Disposition"] = f'attachment; filename="{att.get("filename", os.path.basename(att["path"]))}"'
        msg.attach(part)

    return msg


def send_email(to_addr: str, subject: str, text_body: str, html_body: Optional[str] = None,
               attachments: Optional[list] = None, cfg: Optional[SmtpConfig] = None) -> dict:
    """Sends one real email. Raises EmailSendError on any failure (bad
    creds, connection refused, recipient rejected) rather than swallowing
    it — the caller must know which sends actually succeeded. Returns a
    dict with the accepted recipient on success."""
    if not re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", to_addr or ""):
        raise EmailSendError(f"Refusing to send to an invalid-looking address: {to_addr!r}")

    cfg = cfg or SmtpConfig.from_env()
    msg = _build_message(cfg, to_addr, subject, text_body, html_body, attachments)

    try:
        if cfg.port == 465:
            # Implicit TLS — real Zoho Mail / Gmail SMTPS endpoint.
            context = ssl.create_default_context()
            with smtplib.SMTP_SSL(cfg.host, cfg.port, context=context, timeout=30) as server:
                server.login(cfg.user, cfg.password)
                refused = server.sendmail(cfg.user, [to_addr], msg.as_string())
                if refused:
                    raise EmailSendError(f"Recipient(s) refused by server: {refused}")
        else:
            # Plain SMTP, STARTTLS if the server offers it — used for local
            # test servers (no TLS) and STARTTLS-style submission ports
            # (e.g. 587) alike.
            with smtplib.SMTP(cfg.host, cfg.port, timeout=30) as server:
                server.ehlo()
                if server.has_extn("starttls"):
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
                if cfg.password:
                    try:
                        server.login(cfg.user, cfg.password)
                    except smtplib.SMTPNotSupportedError:
                        pass  # local test servers often don't implement AUTH at all
                refused = server.sendmail(cfg.user, [to_addr], msg.as_string())
                if refused:
                    raise EmailSendError(f"Recipient(s) refused by server: {refused}")
    except smtplib.SMTPException as e:
        raise EmailSendError(f"SMTP error sending to {to_addr}: {e}") from e
    except OSError as e:
        raise EmailSendError(f"Connection error sending to {to_addr}: {e}") from e

    return {"to": to_addr, "subject": subject, "status": "sent"}


def fetch_unread_replies(cfg: Optional[SmtpConfig] = None, mailbox: str = "INBOX",
                          imap_host: Optional[str] = None, imap_port: int = 993) -> list:
    """Reads real unread messages from the outreach mailbox (the
    'Negotiate' stage's input — not yet wired to an AI responder, this
    just gets real replies off the wire in a structured form). Marks
    nothing as read on failure; always returns a list, never raises for
    an empty inbox."""
    cfg = cfg or SmtpConfig.from_env()
    host = imap_host or os.environ.get("IMAP_HOST", "imap.zoho.com")
    port = int(os.environ.get("IMAP_PORT", str(imap_port)))

    results = []
    try:
        with imaplib.IMAP4_SSL(host, port) as imap:
            imap.login(cfg.user, cfg.password)
            imap.select(mailbox)
            status, data = imap.search(None, "UNSEEN")
            if status != "OK":
                return results
            for num in data[0].split():
                status, msg_data = imap.fetch(num, "(RFC822)")
                if status != "OK" or not msg_data or not msg_data[0]:
                    continue
                raw = msg_data[0][1]
                parsed = email.message_from_bytes(raw)
                body = ""
                if parsed.is_multipart():
                    for part in parsed.walk():
                        if part.get_content_type() == "text/plain":
                            body = part.get_payload(decode=True).decode(errors="replace")
                            break
                else:
                    body = parsed.get_payload(decode=True).decode(errors="replace")
                results.append({
                    "from": parsed.get("From"),
                    "subject": parsed.get("Subject"),
                    "body": body.strip(),
                })
    except (imaplib.IMAP4.error, OSError) as e:
        raise EmailSendError(f"IMAP error reading replies: {e}") from e

    return results
