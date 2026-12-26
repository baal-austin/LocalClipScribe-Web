"""Explicit migration command for new, dedicated beta databases only."""

import hashlib
import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql

from app.core.auth import issue_token, normalize_email

ROOT = Path(__file__).resolve().parents[2] / "migrations"


def migrate(db, passwords):
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(780014)")
        name, tracked, existing = (
            db.execute("""SELECT current_database(),to_regclass('public.beta_migrations'),
                        to_regclass('public.jobs')""").fetchone()
        )
        if not name.startswith("lcs_beta") or (existing and not tracked):
            raise RuntimeError("Refusing unmanaged or non-beta database")
        if not tracked:
            db.execute("CREATE TABLE beta_migrations(name text PRIMARY KEY,digest text NOT NULL)")
            for role in ("app_runtime", "app_worker"):
                if len(passwords[role]) < 24 or passwords[role].startswith("test-only-"):
                    raise ValueError("Use generated database credentials")
                db.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(passwords[role])
                    )
                )
        # 010-013 are specific to historical GPU installations, never part of this CPU deployment.
        files = sorted(ROOT.glob("00[1-9]_*.sql")) + [ROOT / "014_beta_web.sql"]
        for path in files:
            body = path.read_text(encoding="utf-8-sig")
            digest = hashlib.sha256(body.encode()).hexdigest()
            prior = db.execute(
                "SELECT digest FROM beta_migrations WHERE name=%s", (path.name,)
            ).fetchone()
            if prior:
                if prior[0] != digest:
                    raise RuntimeError(f"Changed migration {path.name}")
                continue
            db.execute(body)
            db.execute("INSERT INTO beta_migrations VALUES(%s,%s)", (path.name, digest))


def invite(db, email, limit):
    token = issue_token()
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(780015)")
        email = normalize_email(email)
        if db.execute("SELECT 1 FROM users WHERE email=%s", (email,)).fetchone():
            raise ValueError("Account exists; use verification or reset")
        if (
            db.execute(
                """SELECT count(*) FROM invitations WHERE email<>%s AND
                (claimed_at IS NOT NULL OR expires_at>now())""",
                (email,),
            ).fetchone()[0]
            >= limit
        ):
            raise ValueError("Invitation capacity reached")
        db.execute(
            """INSERT INTO invitations(digest,email,expires_at)
            VALUES(%s,%s,now()+interval '7 days') ON CONFLICT(email) DO UPDATE SET
            digest=excluded.digest,expires_at=excluded.expires_at WHERE invitations.claimed_at IS NULL""",
            (token.digest, email),
        )
    return token.plaintext


if __name__ == "__main__":
    with psycopg.connect() as db:
        if sys.argv[1:] == ["migrate"]:
            migrate(
                db,
                {
                    "app_runtime": os.environ["WEB_PASSWORD"],
                    "app_worker": os.environ["WORKER_PASSWORD"],
                },
            )
        elif len(sys.argv) == 3 and sys.argv[1] == "invite":
            value = invite(db, sys.argv[2], int(os.getenv("INVITE_LIMIT", "10")))
            db.commit()
            print(value)
        else:
            raise SystemExit("migrate | invite EMAIL")
