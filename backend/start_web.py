"""Single-machine preview. Bootstrap a separate loopback PostgreSQL cluster once."""

import asyncio
import os
import secrets
import shutil
import subprocess
import sys
from pathlib import Path

import psycopg
import uvicorn
from psycopg import sql

BASE = Path(__file__).resolve().parent
HOME = Path(os.environ["LOCALAPPDATA"]) / "LocalClipScribeWeb"
DATA = HOME / "postgres"
BIN = Path(os.environ.get("PG_BIN", r"C:\Program Files\PostgreSQL\18\bin"))
PORT = 55438


def pg(command, *args, check=True):
    return subprocess.run(
        [BIN / (command + ".exe"), *args],
        check=check,
        creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        env={
            k: v
            for k, v in os.environ.items()
            if k not in ("LLM_API_KEY", "LCS_GPU_CONTROL_DSN", "LCS_WEB_WORKER_DSN")
        },
    ).returncode


def secret(name):
    path = HOME / name
    if not path.exists():
        with path.open("x", encoding="ascii") as file:
            file.write(secrets.token_urlsafe(32))
    return path.read_text(encoding="ascii").strip()


def connect(role):
    return psycopg.connect(
        host="127.0.0.1",
        port=PORT,
        user=role,
        password=secret(role),
        dbname="postgres",
        connect_timeout=5,
    )


def install_v1(db, password):
    """Explicit, additive upgrade of a local Web database. Never registers a GPU."""
    with db.transaction():
        db.execute("SELECT pg_advisory_xact_lock(780014)")
        if db.execute("SELECT to_regclass('public.local_v1')").fetchone()[0]:
            db.execute((BASE / "migrations/015_local_organize.sql").read_text("utf8"))
            db.execute((BASE / "migrations/016_codes.sql").read_text("utf8"))
            db.execute((BASE / "migrations/017_local_speaker_read.sql").read_text("utf8"))
            return
        if (
            not db.execute("""SELECT current_database()='postgres' AND current_user='web_owner'
                AND to_regclass('public.job_chunks') IS NOT NULL
                AND to_regclass('public.gpu_admission') IS NULL
                AND to_regclass('public.worker_status') IS NULL
                AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname='web_text')
                AND EXISTS (SELECT 1 FROM pg_roles WHERE rolname='app_worker' AND NOT rolcanlogin)
                """).fetchone()[0]
            or len(password) < 32
        ):
            raise RuntimeError("Only the standalone preview schema is eligible")
        db.execute((BASE / "migrations/014_beta_web.sql").read_text(encoding="utf-8-sig"))
        db.execute(
            sql.SQL(
                "CREATE ROLE v1_worker LOGIN NOSUPERUSER NOBYPASSRLS IN ROLE app_worker PASSWORD {}"
            ).format(sql.Literal(password))
        )
        # Only the local website can record a real offline run at zero API cost.
        db.execute("""ALTER TABLE summary_runs DROP CONSTRAINT summary_runs_reserved_check,
            ADD CONSTRAINT summary_runs_reserved_check CHECK (
              (endpoint='local://cpu' AND input_rate=0 AND output_rate=0
                AND reserved=0 AND COALESCE(charged,0)=0)
              OR (endpoint<>'local://cpu' AND reserved>0)
            )""")
        db.execute("CREATE TABLE local_v1(installed_at timestamptz DEFAULT now())")
        db.execute("INSERT INTO local_v1 DEFAULT VALUES")
        db.execute((BASE / "migrations/015_local_organize.sql").read_text("utf8"))
        db.execute((BASE / "migrations/016_codes.sql").read_text("utf8"))
        db.execute((BASE / "migrations/017_local_speaker_read.sql").read_text("utf8"))


def prepare():
    HOME.mkdir(exist_ok=True)
    if not DATA.exists():
        secret("web_owner")
        pg(
            "initdb",
            "-D",
            DATA,
            "-U",
            "web_owner",
            "-E",
            "UTF8",
            "--locale=C",
            "--auth=scram-sha-256",
            "--pwfile",
            HOME / "web_owner",
        )
    if pg("pg_ctl", "status", "-D", DATA, check=False):
        pg(
            "pg_ctl",
            "start",
            "-D",
            DATA,
            "-l",
            HOME / "postgres.log",
            "-o",
            f"-h 127.0.0.1 -p {PORT}",
            "-w",
        )
    with connect("web_owner") as db:
        if db.execute("SELECT to_regclass('public.jobs')").fetchone()[0]:
            return
        db.execute("CREATE ROLE app_worker NOLOGIN")
        for name in ("app_runtime", "web_text"):
            db.execute(
                sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                    sql.Identifier(name), sql.Literal(secret(name))
                )
            )
        for migration in sorted((BASE / "migrations").glob("00[1-9]_*.sql")):
            db.execute(migration.read_text(encoding="utf-8-sig"))
        db.execute("""
            GRANT SELECT,INSERT,UPDATE ON users,email_tokens,auth_sessions,jobs TO app_runtime;
            GRANT SELECT,INSERT ON documents,assets TO app_runtime;
            GRANT SELECT ON segments TO app_runtime;
            GRANT SELECT,UPDATE ON jobs TO web_text;
            GRANT SELECT ON documents TO web_text;
            CREATE POLICY text_jobs ON jobs TO web_text
              USING (source_type='text' AND deleted_at IS NULL)
              WITH CHECK (source_type='text' AND deleted_at IS NULL);
            CREATE POLICY text_docs ON documents FOR SELECT TO web_text
              USING (kind='raw' AND origin='manual');
        """)


def main():
    from app.release.compute import configure
    configure(HOME)
    if sys.argv[1:] not in ([], ["--install-v1"]):
        raise SystemExit("Expected --install-v1 or no arguments")
    import socket

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 8788))
    prepare()
    with connect("web_owner") as db:
        if sys.argv[1:]:
            actual = Path(db.execute("SHOW data_directory").fetchone()[0])
            if not actual.samefile(DATA):
                raise RuntimeError("Unexpected preview cluster")
            install_v1(db, secret("v1_worker"))
            print("Local V1 schema installed")
        v1 = bool(db.execute("SELECT to_regclass('public.local_v1')").fetchone()[0])
    local_weights = HOME / "qwen-model.txt"
    if v1 and "LLM_MODE" not in os.environ and local_weights.is_file():
        os.environ["LLM_MODE"] = "local"
        os.environ["QWEN_CPU_BIN"] = str(HOME / "qwen-cpu")
        os.environ["QWEN_GGUF"] = local_weights.read_text(encoding="utf-8-sig").strip()
    if not v1 and os.getenv("LLM_MODE", "off") == "external":
        raise RuntimeError("Install the local V1 schema before enabling summaries")
    if not shutil.which("ffprobe") and not os.getenv("FFPROBE_PATH"):
        probe = next((BASE.parents[1] / "tools/ffmpeg").glob("*/bin/ffprobe.exe"), None)
        if probe:
            os.environ["FFPROBE_PATH"] = str(probe)
    import logging

    from app.release.config import Limits
    from app.release.windows_cpu import provider
    from app.web import create_web

    cpu = None
    use_cpu = v1 and (HOME / "whisper-model.txt").is_file()
    if use_cpu:
        try:
            os.environ.setdefault("FFPROBE_PATH", shutil.which("ffprobe") or "")
            cpu = provider(HOME, Limits.load())
        except (ValueError, OSError):
            logging.getLogger(__name__).error("Whisper CPU bundle unavailable")

    def mailbox(email, purpose, token):
        with (HOME / "mailbox.txt").open("a", encoding="utf-8") as file:
            file.write(f"{email}  {purpose}  {token}\n")

    application = create_web(
        lambda: connect("app_runtime"),
        lambda: connect("web_text"),
        HOME / "assets",
        secret("invite.txt"),
        mailbox,
        BASE.parent / "frontend/dist",
        v1=v1,
        cpu=use_cpu,
    )
    asyncio.run(run_site(application, v1, cpu, use_cpu))


async def run_site(application, v1, cpu=None, use_cpu=False):
    from app.release.config import Limits
    from app.release.local import services

    stop = HOME / "stop-web.request"
    stop.unlink(missing_ok=True)
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=8788,
            proxy_headers=False,
            access_log=False,
            limit_concurrency=32,
        )
    )

    async def monitor():
        while not server.should_exit:
            if stop.is_file():
                server.should_exit = True
            await asyncio.sleep(0.5)

    async def serve():
        try:
            await server.serve()
        finally:
            server.should_exit = True

    async with asyncio.TaskGroup() as group:
        group.create_task(serve())
        group.create_task(monitor())
        if cpu:
            from app.release.windows_cpu import consume

            group.create_task(
                consume(
                    lambda: connect("v1_worker"), Limits.load(), cpu, lambda: server.should_exit
                )
            )
        if v1:
            group.create_task(
                services(
                    lambda: connect("v1_worker"),
                    Limits.load(),
                    application.state.summary_model,
                    lambda: server.should_exit,
                    use_cpu,
                    automatic=application.state.organizer,
                )
            )


if __name__ == "__main__":
    os.environ["LCS_PUBLIC_INDEX"] = str(HOME / "public-index.sqlite3")
    main()
