"""Transactional account service. Only trusted server code may use this connection."""
from contextlib import contextmanager
from uuid import uuid4

from app.core.auth import hash_password, issue_token, normalize_email, token_digest, verify_password


class AuthRejected(Exception):
    pass


class AccountService:
    def __init__(self, connection_factory, mailer):
        self.connection_factory = connection_factory
        self.mailer = mailer
        self.dummy_hash = hash_password(issue_token().plaintext)

    @contextmanager
    def transaction(self):
        with self.connection_factory() as conn, conn.transaction():
            yield conn

    def register(self, email, password):
        email = normalize_email(email)
        encoded = hash_password(password)
        token = issue_token()
        with self.transaction() as db:
            row = db.execute(
                """INSERT INTO users(id,email,password_hash,status)
                   VALUES (%s,%s,%s,'pending') ON CONFLICT (email) DO NOTHING
                   RETURNING id""", (uuid4(), email, encoded)
            ).fetchone()
            if row is None:
                return
            self._insert_token(db, row[0], "verify_email", token.digest)
        self.mailer(email, "verify_email", token.plaintext)

    def resend_verification(self, email):
        email = normalize_email(email)
        token = issue_token()
        with self.transaction() as db:
            row = db.execute(
                """SELECT id FROM users WHERE email=%s AND status='pending'
                   AND password_hash IS NOT NULL FOR UPDATE""", (email,)
            ).fetchone()
            if row is None:
                return
            recent = db.execute(
                """SELECT 1 FROM email_tokens WHERE user_id=%s AND purpose='verify_email'
                   AND created_at>now()-interval '60 seconds' LIMIT 1""", (row[0],)
            ).fetchone()
            if recent:
                return
            db.execute(
                """UPDATE email_tokens SET consumed_at=now() WHERE user_id=%s
                   AND purpose='verify_email' AND consumed_at IS NULL""", (row[0],)
            )
            self._insert_token(db, row[0], "verify_email", token.digest)
        self.mailer(email, "verify_email", token.plaintext)

    def _insert_token(self, db, user_id, purpose, digest):
        db.execute(
            """INSERT INTO email_tokens(id,user_id,purpose,token_hash,expires_at)
               VALUES (%s,%s,%s,%s,now()+interval '30 minutes')""",
            (uuid4(), user_id, purpose, digest),
        )

    def _consume(self, db, token, purpose):
        digest = token_digest(token)
        # All account mutations lock the user before changing tokens or sessions.
        row = db.execute(
            """SELECT u.id,u.status FROM users u JOIN email_tokens t ON t.user_id=u.id
               WHERE t.token_hash=%s AND t.purpose=%s FOR UPDATE OF u""",
            (digest, purpose),
        ).fetchone()
        if row is None or row[1] == "disabled":
            raise AuthRejected()
        consumed = db.execute(
            """UPDATE email_tokens SET consumed_at=now()
               WHERE token_hash=%s AND purpose=%s AND user_id=%s
                 AND consumed_at IS NULL AND expires_at>now() RETURNING id""",
            (digest, purpose, row[0]),
        ).fetchone()
        if consumed is None:
            raise AuthRejected()
        return row[0], row[1]

    def verify_email(self, token):
        with self.transaction() as db:
            user_id, status = self._consume(db, token, "verify_email")
            if status != "pending":
                raise AuthRejected()
            db.execute(
                """UPDATE users SET status='active',email_verified_at=now(),updated_at=now()
                   WHERE id=%s""", (user_id,)
            )

    def login(self, email, password):
        email = normalize_email(email)
        if not isinstance(password, str) or len(password)>1024:
            raise AuthRejected()
        with self.transaction() as db:
            row = db.execute(
                """SELECT id,password_hash,status,email_verified_at FROM users
                   WHERE email=%s FOR UPDATE""", (email,)
            ).fetchone()
            valid = verify_password((row[1] if row else None) or self.dummy_hash, password)
            if not valid or row is None or not row[1] or row[2]!="active" or row[3] is None:
                raise AuthRejected()
            token = issue_token()
            db.execute(
                """INSERT INTO auth_sessions(id,user_id,token_hash,expires_at)
                   VALUES (%s,%s,%s,now()+interval '7 days')""",
                (uuid4(), row[0], token.digest),
            )
        return token.plaintext

    def current_user(self, token):
        with self.transaction() as db:
            row = db.execute(
                """SELECT u.id,u.email FROM users u JOIN auth_sessions s ON s.user_id=u.id
                   WHERE s.token_hash=%s AND s.revoked_at IS NULL AND s.expires_at>now()
                     AND u.status='active' AND u.email_verified_at IS NOT NULL""",
                (token_digest(token),),
            ).fetchone()
            if row is None:
                raise AuthRejected()
            return {"id": str(row[0]), "email": row[1]}

    def logout(self, token):
        with self.transaction() as db:
            db.execute(
                "UPDATE auth_sessions SET revoked_at=now() WHERE token_hash=%s AND revoked_at IS NULL",
                (token_digest(token),),
            )

    def forgot_password(self, email):
        email = normalize_email(email)
        token = issue_token()
        with self.transaction() as db:
            row = db.execute(
                """SELECT id FROM users WHERE email=%s AND status='active'
                   AND email_verified_at IS NOT NULL FOR UPDATE""", (email,)
            ).fetchone()
            if row is None:
                return
            db.execute(
                """UPDATE email_tokens SET consumed_at=now() WHERE user_id=%s
                   AND purpose='reset_password' AND consumed_at IS NULL""", (row[0],)
            )
            self._insert_token(db, row[0], "reset_password", token.digest)
        self.mailer(email, "reset_password", token.plaintext)

    def reset_password(self, token, password):
        encoded = hash_password(password)
        with self.transaction() as db:
            user_id, status = self._consume(db, token, "reset_password")
            if status != "active":
                raise AuthRejected()
            db.execute("UPDATE users SET password_hash=%s,updated_at=now() WHERE id=%s",
                       (encoded, user_id))
            db.execute("UPDATE auth_sessions SET revoked_at=now() WHERE user_id=%s AND revoked_at IS NULL",
                       (user_id,))
            db.execute("""UPDATE email_tokens SET consumed_at=now()
                          WHERE user_id=%s AND purpose='reset_password' AND consumed_at IS NULL""",
                       (user_id,))
