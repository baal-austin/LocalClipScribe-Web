import logging
import os
import smtplib
import ssl
from email.message import EmailMessage
from uuid import uuid4

from app.core.auth import hash_password, issue_token, normalize_email, token_digest
from app.services.accounts import AccountService, AuthRejected
from app.services.mail import MailDeliveryError


class SMTP:
    def __init__(self):
        self.host = os.environ["SMTP_HOST"]
        self.user = os.environ["SMTP_USER"]
        self.password = os.environ["SMTP_PASSWORD"]
        self.sender = os.environ["SMTP_FROM"]
        if not all([self.host, self.user, self.password, self.sender]):
            raise ValueError("Mail configuration required")

    def __call__(self, email, purpose, token):
        message = EmailMessage()
        message["From"] = self.sender
        message["To"] = email
        message["Subject"] = "LocalClipScribe · " + (
            "验证邮箱" if purpose == "verify_email" else "重置密码"
        )
        message.set_content(
            f"请在网站输入一次性令牌，有效期 30 分钟。若非本人申请，请忽略。\n\n{token}"
        )
        try:
            with smtplib.SMTP_SSL(
                self.host, 465, context=ssl.create_default_context(), timeout=10
            ) as client:
                client.login(self.user, self.password)
                client.send_message(message)
        except (OSError, smtplib.SMTPException):
            logging.getLogger(__name__).warning("SMTP delivery failed")
            raise MailDeliveryError() from None


class Accounts(AccountService):
    def __init__(self, connect, mailer, limits):
        super().__init__(connect, mailer)
        self.limits = limits

    def enroll(self, email, code):
        email = normalize_email(email)
        token = issue_token()
        with self.transaction() as db:
            db.execute("SELECT pg_advisory_xact_lock(780015)")
            if db.execute("SELECT count(*) FROM users").fetchone()[0] >= self.limits.invites:
                raise AuthRejected()
            if not db.execute(
                """UPDATE invitations SET claimed_at=now()
                WHERE digest=%s AND email=%s AND claimed_at IS NULL AND expires_at>now()
                RETURNING email""",
                (token_digest(code), email),
            ).fetchone():
                raise AuthRejected()
            owner = uuid4()
            if not db.execute(
                """INSERT INTO users(id,email,status) VALUES(%s,%s,'pending')
                  ON CONFLICT DO NOTHING RETURNING id""",
                (owner, email),
            ).fetchone():
                raise AuthRejected()
            self._insert_token(db, owner, "verify_email", token.digest)
        self.mailer(email, "verify_email", token.plaintext)

    def resend_verification(self, email):
        email = normalize_email(email)
        token = issue_token()
        with self.transaction() as db:
            row = db.execute(
                """SELECT id FROM users WHERE email=%s AND status='pending'
                 AND password_hash IS NULL FOR UPDATE""",
                (email,),
            ).fetchone()
            if (
                not row
                or db.execute(
                    """SELECT 1 FROM email_tokens WHERE user_id=%s
                AND created_at>now()-interval '1 minute'""",
                    (row[0],),
                ).fetchone()
            ):
                return
            db.execute(
                """UPDATE email_tokens SET consumed_at=now() WHERE user_id=%s
                   AND purpose='verify_email' AND consumed_at IS NULL""",
                (row[0],),
            )
            self._insert_token(db, row[0], "verify_email", token.digest)
        self.mailer(email, "verify_email", token.plaintext)

    def activate(self, token, password):
        encoded = hash_password(password)
        with self.transaction() as db:
            owner, state = self._consume(db, token, "verify_email")
            if state != "pending":
                raise AuthRejected()
            db.execute(
                """UPDATE users SET password_hash=%s,status='active',email_verified_at=now(),
                       updated_at=now() WHERE id=%s""",
                (encoded, owner),
            )
            db.execute(
                "UPDATE email_tokens SET consumed_at=now() WHERE user_id=%s AND consumed_at IS NULL",
                (owner,),
            )
