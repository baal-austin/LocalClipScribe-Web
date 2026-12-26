"""Explicit local experiment configuration. No credentials are stored in JSON."""

import json
import os
from pathlib import Path

import psycopg

from .resident_resource import ACK


def configuration(flag):
    if os.environ.get(flag) != ACK:
        raise ValueError("REAL_CUDA_EXPERIMENT_DISABLED")
    return json.loads(Path(os.environ["LCS_RESIDENT_CONFIG"]).read_text(encoding="utf-8"))


def connection(dsn, role):
    info = psycopg.conninfo.conninfo_to_dict(dsn)
    if (
        info.get("host") != "127.0.0.1"
        or info.get("port") != "55432"
        or info.get("dbname") != "localclipscribe_test"
        or "service" in info
        or info.get("hostaddr", "127.0.0.1") != "127.0.0.1"
    ):
        raise ValueError("LOCAL_EXPERIMENT_DATABASE_REQUIRED")

    def connect():
        db = psycopg.connect(dsn)
        try:
            if db.execute(
                "SELECT rolsuper,rolbypassrls FROM pg_roles WHERE rolname=session_user"
            ).fetchone() != (False, False):
                raise ValueError("UNPRIVILEGED_LOGIN_REQUIRED")
            db.execute(psycopg.sql.SQL("SET ROLE {}").format(psycopg.sql.Identifier(role)))
            db.execute("SET statement_timeout='3s'")
            db.execute("SET lock_timeout='1s'")
            db.commit()
            return db
        except BaseException:
            db.close()
            raise

    return connect
