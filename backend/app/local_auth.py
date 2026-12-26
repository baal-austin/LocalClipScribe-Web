"""Explicit local-only development ASGI factory. Run on 127.0.0.1, never publicly."""
import os
from urllib.parse import urlsplit

from app.main import create_app
from app.api.v1.auth import build_auth_router
from app.core.local_limiter import LocalLimiter
from app.services.accounts import AccountService
from app.services.mail import LocalSMTPMailer


def create_local_auth_app():
    import psycopg

    dsn = os.environ["TEST_DATABASE_URL"]
    parsed = urlsplit(dsn)
    if parsed.hostname != "127.0.0.1" or parsed.path != "/localclipscribe_test":
        raise ValueError("local test database required")
    if parsed.query or parsed.fragment:
        raise ValueError("database URL options forbidden in local factory")

    def connect():
        conn = psycopg.connect(dsn)
        try:
            conn.execute("SET ROLE app_runtime")
            conn.commit()
            return conn
        except BaseException:
            conn.close()
            raise

    app = create_app()
    service = AccountService(connect, LocalSMTPMailer())
    app.include_router(build_auth_router(service, origin="http://127.0.0.1:8765",
                                         secure_cookie=False, limiter=LocalLimiter()))
    return app
