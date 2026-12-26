"""Single task scheduler. All three models run under one D1 handle at a time."""

import asyncio
import logging
import subprocess
from time import monotonic
from pathlib import Path

import psycopg

from app.release import compute, qwen
from app.release.config import Limits
from app.release.ledger import Ledger
from app.workers.whisper_worker import build_provider


# Admission estimates in MiB, not hard allocations. Leave headroom for WDDM.
# D2-A can fall back to D2-B, so never admit it below the Whisper threshold.
HEADROOM = 2048
REQUIRED = {"paraformer": 6144, "whisper": 4096, "qwen": 6144}


def capacity(device, probe):
    try:
        identity, free = probe("--query-gpu=uuid,memory.free").split(",")
        value, unit = free.split()
        if identity.strip() != device or unit != "MiB" or not value.isdecimal():
            return frozenset()
        return frozenset(k for k, size in REQUIRED.items() if int(value) >= HEADROOM + size)
    except (ValueError, OSError, subprocess.SubprocessError):
        return frozenset()


class Tasks:
    def __init__(self, connect, db, paraformer, storage, env, live, device):
        from app.release.single_gpu import smi
        self.live = live
        self.device = device
        self.probe = smi
        self.next_probe = 0
        self.db = db
        self.ledger = Ledger(connect, qwen.load(), Limits.load())
        root = Path(__file__).resolve().parents[3]
        whisper = build_provider(
            storage,
            dict(
                env,
                LOCALCLIPSCRIBE_ASR_ENGINE="whisper",
                WHISPER_CPP_PATH=str(root / "whisper-cuda-new/Release/whisper-cli.exe"),
                WHISPER_MODEL_PATH=str(root / "models/ggml-large-v3-turbo.bin"),
                WHISPER_MODEL_VERSION="whisper-large-v3-turbo-cuda",
                LCS_WHISPER_MODE="multi-file",
            ),
        )
        paraformer.fallback = whisper
        self.providers = {"paraformer": paraformer, "whisper": whisper, "qwen": self.summarize}
        from app.release.reuse import LinkedMedia

        paraformer.linked = LinkedMedia("paraformer-d2a")
        whisper.linked = LinkedMedia("whisper-d2b")
        self.first = True

    def refresh(self):
        self.allowed = capacity(self.device, self.probe)
        self.next_probe = monotonic() + 5

    def __call__(self):
        policy = compute.current()
        enabled = {k for k in REQUIRED if policy.permits(k, "gpu")}
        if not enabled:
            self.live.route(set())
            self.next_probe = 0
            return None, None
        fresh = monotonic() >= self.next_probe
        if fresh:
            self.refresh()
        allowed = self.allowed & enabled
        self.live.route(allowed)
        if self.first:
            # Initial model identity check still goes through the normal GPU gate.
            if "paraformer" not in self.allowed:
                self.live.route(set())
                return None, None
            self.first = False
            self.live.route(allowed, busy="paraformer")
            return "paraformer", self.providers["paraformer"]
        if not allowed:
            return None, None
        limits = self.ledger.limits
        row = self.db.execute(
            """SELECT engine FROM (
            SELECT asr_engine AS engine,available_at AS queued,user_id FROM jobs WHERE state='queued'
            AND source_type='upload' AND deleted_at IS NULL AND available_at<=clock_timestamp()
            AND asset_id IS NOT NULL AND cancel_requested_at IS NULL AND attempt_count<3
            AND (SELECT count(*) FROM jobs WHERE state='running' AND source_type='upload')<%s
            UNION ALL SELECT 'qwen',r.consented_at,r.user_id FROM summary_runs r
            JOIN jobs j ON j.id=r.job_id AND j.user_id=r.user_id
            WHERE r.state='queued' AND r.policy=%s AND j.deleted_at IS NULL AND j.state='completed'
        ) pending WHERE engine=ANY(%s)
          AND (SELECT count(*) FROM jobs j WHERE j.user_id=pending.user_id AND j.state='running')+
              (SELECT count(*) FROM summary_runs r WHERE r.user_id=pending.user_id AND r.state='running')<%s
          ORDER BY queued LIMIT 1""",
            (limits.parallel, self.ledger.model.policy, list(allowed), limits.running),
        ).fetchone()
        if not row:
            return None, None
        engine = row[0]
        if not fresh:
            self.refresh()
        allowed = self.allowed & enabled
        self.live.route(allowed)
        if engine not in allowed:
            return None, None
        # Other engine families can now use CPU. Claims still share the DB lock.
        self.live.route(allowed, busy=engine)
        return engine, self.providers[engine]

    async def summarize(self, authority):
        ticket = self.ledger.claim(local_device="gpu")
        if not ticket:
            return False
        task = asyncio.create_task(
            self.ledger.dispatch(ticket, gpu_options=authority.child_options())
        )
        try:
            while not task.done():
                await asyncio.wait([task], timeout=1)
                authority.checkpoint()
        finally:
            # A thread-backed child can outlive cancellation. Never hand its lock to ASR.
            try:
                await asyncio.shield(task)
            except psycopg.Error:
                logging.getLogger(__name__).error(
                    "Summary database error; retaining run for reconciliation"
                )
                authority.checkpoint()
        return True
