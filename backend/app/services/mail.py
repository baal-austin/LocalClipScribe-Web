"""Local-only SMTP delivery. Do not use cleartext SMTP for remote production mail."""
from email.message import EmailMessage
import smtplib
import logging

log = logging.getLogger(__name__)


class MailDeliveryError(Exception):
    pass


class LocalSMTPMailer:
    def __init__(self, *, host="127.0.0.1", port=1025, sender="no-reply@example.test"):
        if host != "127.0.0.1":
            raise ValueError("local SMTP requires loopback")
        self.host, self.port, self.sender = host, port, sender

    def __call__(self, email, purpose, token):
        subjects = {"verify_email": "Verify your email", "reset_password": "Reset your password"}
        if purpose not in subjects:
            raise ValueError("unknown email purpose")
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = email
        message["Subject"] = subjects[purpose]
        message.set_content(
            "Use the following one-time token in the LocalClipScribe verification form.\n"
            + token + "\nExpires in 30 minutes. Ignore if you did not request this.\n"
        )
        try:
            with smtplib.SMTP(self.host, self.port, timeout=5) as smtp:
                smtp.send_message(message)
        except (OSError, smtplib.SMTPException):
            log.warning("Local authentication email delivery failed")
            raise MailDeliveryError() from None
