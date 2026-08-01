"""SMTP sending — one message, one recipient, always.

Recipients are never batched onto To/CC/BCC. Every message is addressed to a
single person, which is what makes it a genuine 1:1 email rather than a mailshot
wearing a disguise.

One connection is held for the whole batch. At ~1 minute between sends a run
lasts close to an hour, which is long enough for Gmail to drop an idle
connection, so a dropped socket is reconnected and the row retried once before
it is counted as failed.
"""

from __future__ import annotations

import mimetypes
import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid
from pathlib import Path

from .config import Config

SMTP_TIMEOUT = 60.0

# Gmail says this when the daily quota is gone. Every later send would fail the
# same way, so the run stops instead of burning through rows marking them failed.
QUOTA_MARKERS = (
    "daily sending quota exceeded",
    "daily user sending limit exceeded",
    "5.4.5",
    "4.2.2",
)


class MailerError(RuntimeError):
    """Base class for send failures."""


class AuthError(MailerError):
    """Credentials rejected. Aborts the run."""


class QuotaError(MailerError):
    """Provider daily quota exhausted. Aborts the run."""


class SendError(MailerError):
    """This one message failed. The batch continues."""


def _is_quota(message: str) -> bool:
    lowered = message.lower()
    return any(marker in lowered for marker in QUOTA_MARKERS)


class Mailer:
    """An SMTP_SSL connection with reconnect-on-drop."""

    def __init__(self, config: Config):
        self.config = config
        self._smtp: smtplib.SMTP_SSL | None = None
        self._attachment: tuple[bytes, str, str, str] | None = None

    # -- attachment ------------------------------------------------------

    def load_attachment(self) -> tuple[bytes, str, str, str]:
        """Read and cache the resume once, not once per email."""
        if self._attachment is not None:
            return self._attachment

        path = self.config.resume_path
        if path is None:
            raise MailerError(
                "A template attaches a resume but RESUME_PATH is not set in .env"
            )
        path = Path(path)
        if not path.exists():
            raise MailerError(
                f"Resume file not found: {path}\n"
                "Set RESUME_PATH in .env to the correct location."
            )

        guessed, _ = mimetypes.guess_type(path.name)
        maintype, _, subtype = (guessed or "application/octet-stream").partition("/")
        self._attachment = (path.read_bytes(), maintype, subtype or "octet-stream", path.name)
        return self._attachment

    # -- connection ------------------------------------------------------

    def connect(self) -> None:
        """Open and authenticate. Auth failure aborts the whole run."""
        if self._smtp is not None:
            return
        try:
            smtp = smtplib.SMTP_SSL(
                self.config.smtp_host, self.config.smtp_port, timeout=SMTP_TIMEOUT
            )
            smtp.login(self.config.sender_email, self.config.sender_app_password)
        except smtplib.SMTPAuthenticationError as exc:
            raise AuthError(
                "SMTP login rejected.\n"
                "  - Use a Gmail App Password, not your account password\n"
                "  - App Passwords require 2-factor auth on the account\n"
                "  - Check SENDER_EMAIL matches the account the password belongs to\n"
                f"Server said: {exc.smtp_code} {exc.smtp_error!r}"
            ) from exc
        except (OSError, smtplib.SMTPException) as exc:
            raise MailerError(
                f"Could not connect to {self.config.smtp_host}:{self.config.smtp_port} — {exc}"
            ) from exc
        self._smtp = smtp

    def close(self) -> None:
        if self._smtp is not None:
            try:
                self._smtp.quit()
            except (smtplib.SMTPException, OSError):
                pass  # Already gone; nothing useful to do.
            self._smtp = None

    def _reconnect(self) -> None:
        self.close()
        self.connect()

    # -- sending ---------------------------------------------------------

    def build_message(
        self, to_address: str, subject: str, body: str, *, attach: bool = False
    ) -> EmailMessage:
        message = EmailMessage()
        message["From"] = self.config.from_header
        message["To"] = to_address
        message["Subject"] = subject
        message["Date"] = formatdate(localtime=True)
        message["Message-ID"] = make_msgid(domain=self.config.sender_email.split("@")[-1])
        if self.config.reply_to:
            message["Reply-To"] = self.config.reply_to

        message.set_content(body)

        if attach:
            data, maintype, subtype, filename = self.load_attachment()
            message.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
        return message

    def send(self, to_address: str, subject: str, body: str, *, attach: bool = False) -> str:
        """Send one message. Returns its Message-ID.

        Raises SendError for a row-level failure, or AuthError/QuotaError when
        the run itself should stop.
        """
        if self._smtp is None:
            self.connect()

        message = self.build_message(to_address, subject, body, attach=attach)

        # Clause order matters: smtplib.SMTPException subclasses OSError, so a
        # broad OSError clause placed first would swallow every specific SMTP
        # error and mis-handle rejections as dropped connections. Most specific
        # exceptions first, raw socket errors last.
        for attempt in (1, 2):
            try:
                assert self._smtp is not None
                self._smtp.send_message(message)
                return str(message["Message-ID"])

            # -- permanent, this row only: retrying cannot help ----------
            except smtplib.SMTPRecipientsRefused as exc:
                detail = "; ".join(
                    f"{code} {msg.decode(errors='replace') if isinstance(msg, bytes) else msg}"
                    for code, msg in exc.recipients.values()
                )
                raise self._quota_or_send_error(detail, f"recipient refused: {detail}") from exc

            except smtplib.SMTPSenderRefused as exc:
                detail = f"{exc.smtp_code} {exc.smtp_error!r}"
                raise self._quota_or_send_error(detail, f"sender refused: {detail}") from exc

            # -- transient: reconnect and retry once ---------------------
            except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError) as exc:
                if attempt == 1 and self._try_reconnect(exc):
                    continue
                raise SendError(f"connection lost: {exc}") from exc

            # -- any other SMTP response is permanent for this row -------
            except smtplib.SMTPResponseException as exc:
                detail = f"{exc.smtp_code} {exc.smtp_error!r}"
                raise self._quota_or_send_error(detail, detail) from exc

            except smtplib.SMTPException as exc:
                raise SendError(str(exc)) from exc

            # -- raw socket failure: also worth one reconnect ------------
            except OSError as exc:
                if attempt == 1 and self._try_reconnect(exc):
                    continue
                raise SendError(f"connection lost: {exc}") from exc

        raise SendError("send failed after retry")  # pragma: no cover

    def _quota_or_send_error(self, detail: str, message: str) -> MailerError:
        """QuotaError when the provider says we are done for the day."""
        if _is_quota(detail):
            return QuotaError(f"daily sending quota reached: {detail}")
        return SendError(message)

    def _try_reconnect(self, cause: Exception) -> bool:
        """Reopen the connection. Auth failures still abort the run."""
        try:
            self._reconnect()
            return True
        except AuthError:
            raise
        except MailerError as exc:
            raise SendError(f"reconnect failed: {exc}") from cause

    # -- context manager -------------------------------------------------

    def __enter__(self) -> "Mailer":
        self.connect()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()
