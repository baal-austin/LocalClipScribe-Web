"""Explicit loopback-only local API factory with auth, jobs, and uploads."""
import os
from pathlib import Path
from urllib.parse import urlsplit

import psycopg

from app.local_auth import create_local_auth_app
from app.api.v1.assets import build_assets_router
from app.api.v1.jobs import build_jobs_router
from app.services.accounts import AccountService
from app.services.jobs import JobRepository
from app.services.private_resources import PrivateResources
from app.services.storage.local import LocalStorage
from app.api.v1.private_resources import build_private_router
from app.services.mail import LocalSMTPMailer


def create_local_jobs_app():
    dsn = os.environ["TEST_DATABASE_URL"]
    parsed = urlsplit(dsn)
    if parsed.hostname != "127.0.0.1" or parsed.path != "/localclipscribe_test":
        raise ValueError("local test database required")
    if parsed.query or parsed.fragment:
        raise ValueError("database URL options forbidden")

    def connect():
        conn = psycopg.connect(dsn)
        try:
            conn.execute("SET ROLE app_runtime")
            conn.commit()
            return conn
        except BaseException:
            conn.close()
            raise

    app = create_local_auth_app()
    accounts = AccountService(connect, LocalSMTPMailer())
    origin = "http://127.0.0.1:8765"
    app.include_router(build_jobs_router(JobRepository(connect), accounts, origin=origin))
    storage_root = Path(os.environ.get("LOCALCLIPSCRIBE_STORAGE", "./var/private-assets"))
    app.include_router(build_assets_router(connect, accounts, storage_root, origin=origin))
    app.include_router(build_private_router(PrivateResources(connect), accounts, LocalStorage(storage_root)))
    return app
