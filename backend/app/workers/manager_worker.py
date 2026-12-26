"""Explicit CPU-only C1-04 client Worker. No ASR results or default Worker changes."""

import hashlib
import json
import os
import tempfile
import time
from pathlib import Path
from uuid import UUID, uuid4

import psycopg

from app.core.domain import ASROptions, AssetRef
from app.core.execution import ExecutionContext
from app.manager_ipc.authorization import ClaimAuthorization, register_claim
from app.manager_ipc.client import connect as ipc_connect
from app.manager_ipc.protocol import Kind
from app.manager_ipc.winpipe import current_sid
from app.services.storage.local import LocalStorage
from app.services.transcription.audio_chunks import split_pcm_wav
from app.services.transcription.chunk_payload import pcm_identity, plan_digest
from app.workers.checkpoints import ChunkCheckpoints, ChunkKey
from app.workers.queue import Claim, LeaseLost, Queue

ACK = "C105_CPU_FAKE_ONLY"


class WorkerRejected(RuntimeError):
    pass


class ScopedQueue(Queue):
    ALLOWLIST = 'lcs_manager_lab.job_allowlist'
    def __init__(self, connect, user_id, job_ids):
        super().__init__(connect)
        self.user_id, self.job_ids = UUID(str(user_id)), tuple(UUID(str(x)) for x in job_ids)
        if (
            not self.user_id.int
            or not self.job_ids
            or len(self.job_ids) > 100
            or any(not x.int for x in self.job_ids)
        ):
            raise ValueError("explicit bounded test tenant/job scope required")

    def require_scope(self, claim):
        if claim.user_id != self.user_id or claim.job_id not in self.job_ids:
            raise LeaseLost("laboratory tenant/job scope mismatch")

    def asset(self, claim):
        self.require_scope(claim)
        return super().asset(claim)

    def heartbeat(self, claim):
        self.require_scope(claim)
        return super().heartbeat(claim)

    def cancelled(self, claim):
        self.require_scope(claim)
        return super().cancelled(claim)

    def finish(self, claim, *args, **kwargs):
        self.require_scope(claim)
        return super().finish(claim, *args, **kwargs)

    def claim(self, source_type="upload", *, engine="paraformer", ownership_check=None):
        if source_type != "upload" or engine != "paraformer":
            raise WorkerRejected("LAB_UPLOAD_ONLY")
        token = uuid4()
        with self.connect() as db, db.transaction():
            db.execute("SELECT set_config('app.user_id',%s,true)", (str(self.user_id),))
            row = db.execute(
                f"""WITH candidate AS (
              SELECT j.id FROM public.jobs j JOIN {self.ALLOWLIST} a
                ON a.job_id=j.id AND a.user_id=j.user_id
              WHERE j.user_id=%s AND j.id=ANY(%s) AND j.source_type='upload' AND j.asr_engine='paraformer'
                AND j.state='queued' AND j.asset_id IS NOT NULL AND j.deleted_at IS NULL
                AND j.cancel_requested_at IS NULL AND j.available_at<=clock_timestamp() AND j.attempt_count<3
              ORDER BY j.available_at,j.created_at,j.id FOR UPDATE OF j SKIP LOCKED LIMIT 1)
              UPDATE public.jobs j SET state='running',lease_token=%s,lease_until=clock_timestamp()+interval '60 seconds',
                attempt_count=attempt_count+1,updated_at=now() FROM candidate c WHERE j.id=c.id
              RETURNING j.id,j.user_id,j.asset_id""",
                (self.user_id, list(self.job_ids), token),
            ).fetchone()
            if ownership_check:ownership_check()
            return Claim(row[0], row[1], token, row[2]) if row else None

    def recover(self):
        with self.connect() as db, db.transaction():
            db.execute("SELECT set_config('app.user_id',%s,true)", (str(self.user_id),))
            rows = db.execute(
                f"""WITH expired AS (
              SELECT j.id FROM public.jobs j JOIN {self.ALLOWLIST} a ON a.job_id=j.id AND a.user_id=j.user_id
              WHERE j.user_id=%s AND j.id=ANY(%s) AND j.state='running' AND j.deleted_at IS NULL
                AND j.source_type='upload' AND j.asr_engine='paraformer' AND j.lease_until<=clock_timestamp()
              FOR UPDATE OF j SKIP LOCKED)
              UPDATE public.jobs j SET state=CASE WHEN cancel_requested_at IS NOT NULL THEN 'cancelled'
                WHEN attempt_count>=3 THEN 'failed' ELSE 'queued' END,
                error_code=CASE WHEN cancel_requested_at IS NULL AND attempt_count>=3 THEN 'LEASE_EXPIRED' END,
                available_at=clock_timestamp()+interval '15 seconds',lease_token=NULL,lease_until=NULL,updated_at=now()
              FROM expired e WHERE j.id=e.id RETURNING j.id""",
                (self.user_id, list(self.job_ids)),
            ).fetchall()
            return len(rows)

    def generation(self, claim):
        self.require_scope(claim)
        with self.connect() as db, db.transaction():
            ChunkCheckpoints._fence(db, claim)
            return db.execute(
                "SELECT attempt_count FROM jobs WHERE id=%s AND user_id=%s",
                (claim.job_id, claim.user_id),
            ).fetchone()[0]

    def record_fake(self, claim, authorization, request_id, manifest, before_commit=None):
        self.require_scope(claim)
        with self.connect() as db, db.transaction():
            db.execute("SELECT set_config('app.user_id',%s,true)", (str(claim.user_id),))
            ChunkCheckpoints._fence(db, claim)
            db.execute(
                """INSERT INTO lcs_manager_lab.receipts
             (user_id,job_id,claim_token,claim_generation,plan_sha256,manager_generation,worker_instance_id,
              request_id,test_only,fake_result,pcm_manifest) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,true,'CPU_TEST_ONLY',%s::jsonb)""",
                (
                    claim.user_id,
                    claim.job_id,
                    claim.token,
                    authorization.claim_generation,
                    authorization.plan_sha256,
                    authorization.manager_generation,
                    authorization.worker_instance_id,
                    request_id,
                    json.dumps(manifest),
                ),
            )
            if before_commit:
                before_commit()
            row = db.execute(
                """UPDATE public.jobs SET state='failed',error_code='CPU_TEST_ONLY',summary_state='skipped',
              lease_token=NULL,lease_until=NULL,updated_at=now() WHERE id=%s AND user_id=%s AND lease_token=%s
              AND state='running' AND lease_until>clock_timestamp() AND deleted_at IS NULL
              AND cancel_requested_at IS NULL RETURNING id""",
                (claim.job_id, claim.user_id, claim.token),
            ).fetchone()
            if row is None:
                raise LeaseLost("fake receipt lease lost")


class ManagerWorker:
    def __init__(
        self,
        *,
        enabled=False,
        acknowledgement=None,
        queue,
        storage,
        key_path,
        server_sids,
        reserve_timeout=5,
        request_timeout=15,
        duration_ms=100,
        observe=None,
    ):
        if enabled is not True or acknowledgement != ACK:
            raise WorkerRejected("EXPERIMENT_DISABLED")
        if (
            not isinstance(queue, ScopedQueue)
            or not 0.1 <= reserve_timeout <= 30
            or not 0.1 <= request_timeout <= 30
        ):
            raise ValueError("bounded experimental worker required")
        if type(duration_ms) is not int or not 0 <= duration_ms <= 10000:
            raise ValueError("invalid fake duration")
        self.queue, self.storage, self.key_path, self.server_sids = (
            queue,
            storage,
            key_path,
            server_sids,
        )
        self.reserve_timeout, self.request_timeout, self.duration = (
            reserve_timeout,
            request_timeout,
            duration_ms,
        )
        self.instance = uuid4()
        self.observe = observe or (lambda event, data: None)

    def event(self, event, **data):
        self.observe(event, data)  # test metadata only, no credentials or plaintext

    @staticmethod
    def response(session, rid, timeout):
        kind, actual, data = session.receive(timeout)
        if actual != rid or session.closed:
            raise WorkerRejected("RESPONSE_IDENTITY")
        return kind, data

    def run_once(self):
        session = None
        claim = None
        target = None
        last_heartbeat = time.monotonic()
        try:
            session = ipc_connect(
                self.key_path, self.server_sids, worker=self.instance, timeout=self.reserve_timeout
            )
            reserve = target = uuid4()
            session.send(Kind.INFER, reserve, {"action": "reserve"})
            end = time.monotonic() + self.reserve_timeout
            for expected in ("queued", "admitted"):
                kind, data = self.response(session, reserve, max(0.01, end - time.monotonic()))
                if (
                    kind != Kind.INFER_ACCEPTED
                    or data.get("phase") != expected
                    or data.get("test_only") is not True
                ):
                    raise WorkerRejected("RESERVATION_REJECTED")
            reservation = data["reservation_id"]
            self.event("admitted", manager_generation=str(session.generation))
            confirm = uuid4()
            session.send(Kind.INFER, confirm, {"action": "confirm", "reservation_id": reservation})
            kind, data = self.response(session, confirm, self.reserve_timeout)
            if kind != Kind.INFER_ACCEPTED or data != {
                "phase": "confirmed",
                "reservation_id": reservation,
                "test_only": True,
            }:
                raise WorkerRejected("ADMISSION_EXPIRED")
            self.queue.recover()  # scoped normal expiry recovery; still never claims before admission
            claim = self.queue.claim()
            if claim is None:
                return "EMPTY"
            self.event(
                "claimed",
                job_id=str(claim.job_id),
                claim_token_sha256=hashlib.sha256(claim.token.bytes).hexdigest(),
            )

            def cancelled():
                nonlocal last_heartbeat
                if time.monotonic() - last_heartbeat >= 15:
                    if not self.queue.heartbeat(claim):
                        return True
                    last_heartbeat = time.monotonic()
                return self.queue.cancelled(claim)

            ctx = ExecutionContext(
                claim.user_id,
                claim.job_id,
                claim.token,
                time.monotonic() + 30,
                is_cancelled=cancelled,
            )
            source = self.storage.path_for(AssetRef(claim.user_id, claim.asset_id), ctx)
            asset = self.queue.asset(claim)
            if (
                not asset
                or source.stat().st_size != asset[1]
                or hashlib.sha256(source.read_bytes()).hexdigest() != asset[2].strip()
            ):
                raise WorkerRejected("ASSET_INTEGRITY")
            implementation = Path(__file__).resolve().parents[1] / "manager_ipc"
            fingerprint = hashlib.sha256(
                b"".join(
                    hashlib.sha256((implementation / name).read_bytes()).digest()
                    for name in ("fake_resource.py", "state_machine.py", "laboratory_endpoint.py")
                )
            ).hexdigest()
            plan = plan_digest(
                source,
                "paraformer",
                "CPU_TEST_ONLY_C105",
                ASROptions(model="CPU_TEST_ONLY"),
                300,
                ctx,
                fingerprint,
            )
            authorization = ClaimAuthorization(
                claim.user_id,
                claim.job_id,
                claim.token,
                plan,
                self.queue.generation(claim),
                "paraformer",
                current_sid(),
                self.instance,
                session.generation,
            )
            register_claim(self.queue.connect, authorization)
            self.event(
                "bound",
                job_id=str(claim.job_id),
                plan_sha256=plan,
                claim_generation=authorization.claim_generation,
            )
            manifest = []
            with tempfile.TemporaryDirectory(prefix="lcs-c105-") as temporary:
                for ordinal, chunk in enumerate(split_pcm_wav(source, Path(temporary))):
                    pcm, start, frames = pcm_identity(chunk, ctx)
                    ChunkCheckpoints(self.queue.connect).load(
                        claim, ChunkKey(plan, ordinal, pcm, start, frames)
                    )
                    manifest.append(
                        {
                            "ordinal": ordinal,
                            "pcm_sha256": pcm,
                            "start_frame": start,
                            "frame_count": frames,
                        }
                    )
            execution = target = uuid4()
            auth = {
                "user_id": str(claim.user_id),
                "job_id": str(claim.job_id),
                "claim_token": str(claim.token),
                "claim_generation": authorization.claim_generation,
                "plan_sha256": plan,
                "engine": "paraformer",
            }
            session.send(
                Kind.INFER,
                execution,
                {
                    "action": "execute",
                    "reservation_id": reservation,
                    "authorization": auth,
                    "fake_duration_ms": self.duration,
                },
            )
            self.event("execute_sent", request_id=str(execution))
            deadline = time.monotonic() + self.request_timeout
            running = False
            while True:
                ctx.checkpoint()
                if time.monotonic() >= deadline:
                    raise WorkerRejected("EXECUTE_TIMEOUT")
                if not session.pipe.available():
                    time.sleep(0.02)
                    continue
                kind, data = self.response(
                    session, execution, max(0.01, deadline - time.monotonic())
                )
                if (
                    kind == Kind.INFER_ACCEPTED
                    and data == {"phase": "running", "test_only": True}
                    and not running
                ):
                    running = True
                    self.event("running", job_id=str(claim.job_id))
                    continue
                if (
                    not running
                    or kind != Kind.INFER_RESULT
                    or data != {"test_only": True, "fake_result": "CPU_TEST_ONLY"}
                ):
                    raise WorkerRejected("FAKE_RESPONSE_REQUIRED")
                break
            self.event("result_validated", request_id=str(execution))
            ctx.checkpoint()
            ping = uuid4()
            session.send(Kind.PING, ping, {})
            if self.response(session, ping, self.reserve_timeout) != (
                Kind.PONG,
                {"test_only": True},
            ):
                raise WorkerRejected("MANAGER_SESSION_ENDED")

            def manager_current():
                if session.closed or not session.peer.alive() or session.pipe.available():
                    raise WorkerRejected("MANAGER_SESSION_ENDED")

            self.queue.record_fake(claim, authorization, execution, manifest, manager_current)
            self.event("recorded", job_id=str(claim.job_id))
            return "CPU_TEST_ONLY"
        except Exception as error:  # noqa: BLE001 -- fail closed; leave real lease for recovery
            if claim is not None:
                try:
                    if self.queue.cancelled(claim):
                        self.queue.finish(claim, "CPU_TEST_INTERRUPTED")
                except Exception as cleanup_error:  # noqa: BLE001
                    self.event("cancel_finalize_failed", error_type=type(cleanup_error).__name__)
            self.event("failed", error_type=type(error).__name__)
            return "FAILED"
        finally:
            if session:
                if target:
                    try:
                        session.send(Kind.CANCEL, uuid4(), {"target_request_id": str(target)}, 0.2)
                    except Exception as delivery_error:  # noqa: BLE001
                        self.event(
                            "cancel_delivery_failed", error_type=type(delivery_error).__name__
                        )
                session.close()


def main():
    if os.getenv("LCS_MANAGER_WORKER_EXPERIMENT") != ACK:
        raise WorkerRejected("EXPERIMENT_DISABLED")
    dsn = os.environ["LCS_MANAGER_WORKER_DATABASE_URL"]
    parsed = psycopg.conninfo.conninfo_to_dict(dsn)
    if (
        parsed.get("host") != "127.0.0.1"
        or parsed.get("dbname") != "localclipscribe_test"
        or parsed.get("port") != "55432"
        or "service" in parsed
        or parsed.get("hostaddr", "127.0.0.1") != "127.0.0.1"
    ):
        raise WorkerRejected("LOCAL_TEST_DATABASE_ONLY")
    cfg = json.loads(Path(os.environ["LCS_MANAGER_WORKER_CONFIG"]).read_text())

    def connect():
        db = psycopg.connect(dsn)
        try:
            if db.execute(
                "SELECT rolsuper FROM pg_roles WHERE rolname=session_user"
            ).fetchone() != (False,):
                raise WorkerRejected("UNPRIVILEGED_LOGIN_REQUIRED")
            db.execute("SET ROLE app_worker")
            db.commit()
            return db
        except BaseException:
            db.close()
            raise

    queue = ScopedQueue(connect, cfg["user_id"], cfg["job_ids"])
    worker = ManagerWorker(
        enabled=True,
        acknowledgement=ACK,
        queue=queue,
        storage=LocalStorage(Path(cfg["storage"])),
        key_path=cfg["key_path"],
        server_sids=cfg["server_sids"],
    )
    result = worker.run_once()
    print(result)
    if result == "FAILED":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
