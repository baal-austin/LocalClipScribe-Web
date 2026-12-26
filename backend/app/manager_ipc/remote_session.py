"""Worker-side real session implementing the existing D2-A Provider interface."""

import asyncio
import base64
import hashlib
import json
import shutil
import time
import wave
from pathlib import Path
from uuid import uuid4

from app.manager_ipc.authorization import ClaimAuthorization, register_claim
from app.services.transcription.audio_chunks import AudioChunk
from app.services.transcription.chunk_payload import load_chunk, pcm_identity

from .protocol import Kind
from .resident_resource import PROTOCOL
from .winpipe import current_sid


class RemoteSession:
    def __init__(
        self,
        root,
        ctx,
        *,
        session,
        queue,
        claim,
        spool,
        reservation,
        identity,
        model_generation,
        model_version,
        observe=None,
    ):
        self.root, self.ctx = Path(root), ctx
        self.session, self.queue, self.claim = session, queue, claim
        self.spool = Path(spool).resolve()
        self.task_id = str(uuid4())
        self.directory = self.spool / self.task_id
        self.reservation, self.identity, self.model_generation = (
            reservation,
            identity,
            model_generation,
        )
        self.model_version = model_version
        self.plan = None
        self.execution = None
        self.last = None
        self.closed = False
        self.parts_budget = 0
        self.observe = observe or (lambda event, **data: None)

    def _validate(self, rid):
        end = time.monotonic() + 650
        while True:
            self.ctx.checkpoint()
            if time.monotonic() > end:
                raise TimeoutError("real Manager result deadline")
            if self.session.pipe.available():
                break
            time.sleep(0.03)
        kind, actual, data = self.session.receive(5)
        if (
            actual != rid
            or data.get("test_only") is not False
            or data.get("runtime") != PROTOCOL
            or data.get("runtime_identity") != self.identity
            or data.get("model_generation") != self.model_generation
            or data.get("model_version") != self.model_version
        ):
            raise ValueError("real response identity rejected")
        if kind == Kind.ERROR:
            raise RuntimeError("Manager rejected real task")
        return kind, data

    def _start(self, hotwords):
        self.directory.mkdir(parents=True, exist_ok=False)
        chunks = []
        with wave.open(str(self.root / "audio.wav"), "rb") as stream:
            total_frames = stream.getnframes()
        offset_frames = 0
        for ordinal, path in enumerate(sorted(self.root.glob("chunk-*.wav"))):
            with wave.open(str(path), "rb") as stream:
                frames = stream.getnframes()
                duration = (frames * 1000 + 15999) // 16000
            chunk = AudioChunk(path, offset_frames // 16, duration)
            offset_frames += frames
            if load_chunk(self.ctx, self.plan, ordinal, chunk, self.model_version) is not None:
                continue
            pcm, start, frames = pcm_identity(chunk, self.ctx)
            cid = str(uuid4())
            shutil.copyfile(path, self.directory / (cid + ".wav"))
            chunks.append(
                {
                    "ordinal": ordinal,
                    "chunk_id": cid,
                    "pcm_sha256": pcm,
                    "start_frame": start,
                    "frame_count": frames,
                    "duration_ms": duration,
                }
            )
        hid = None
        hsha = None
        if hotwords is not None:
            hid = str(uuid4())
            target = self.directory / (hid + ".txt")
            shutil.copyfile(hotwords, target)
            hsha = hashlib.sha256(target.read_bytes()).hexdigest()
        a = ClaimAuthorization(
            self.claim.user_id,
            self.claim.job_id,
            self.claim.token,
            self.plan,
            self.queue.generation(self.claim),
            "paraformer",
            current_sid(),
            self.session.worker,
            self.session.generation,
        )
        register_claim(self.queue.connect, a)
        self.execution = uuid4()
        authorization = {
            "user_id": str(a.user_id),
            "job_id": str(a.job_id),
            "claim_token": str(a.claim_token),
            "claim_generation": a.claim_generation,
            "plan_sha256": a.plan_sha256,
            "engine": "paraformer",
        }
        self.session.send(
            Kind.INFER,
            self.execution,
            {
                "action": "execute",
                "reservation_id": self.reservation,
                "authorization": authorization,
                "task_id": self.task_id,
                "chunks": chunks,
                "hotwords_id": hid,
                "hotwords_sha256": hsha,
                "model_generation": self.model_generation,
                "total_frames": total_frames,
            },
        )
        kind, data = self._validate(self.execution)
        if (
            kind != Kind.INFER_ACCEPTED
            or data.get("phase") != "running"
            or data.get("task_id") != self.task_id
        ):
            raise ValueError("real admission failed")
        self.observe(
            "real_running", job_id=str(self.claim.job_id), chunks=len(chunks), plan_sha256=self.plan
        )

    def _ack(self):
        if self.last is not None:
            self.session.send(
                Kind.INFER,
                uuid4(),
                {
                    "action": "chunk_ack",
                    "target_request_id": str(self.execution),
                    "task_id": self.task_id,
                    "ordinal": self.last,
                },
            )
            self.last = None

    def _infer(self, chunk, index, hotwords):
        if self.execution is None:
            self._start(hotwords)
        else:
            self._ack()
        content = bytearray()
        expected_parts = None
        digest = None
        for part in range(256):
            kind, data = self._validate(self.execution)
            if (
                kind != Kind.INFER_RESULT
                or data.get("type") != "chunk"
                or data.get("task_id") != self.task_id
                or data.get("ordinal") != index
                or data.get("part") != part
                or type(data.get("parts")) is not int
                or not 1 <= data["parts"] <= 256
                or not isinstance(data.get("blocks"), list)
                or not 1 <= len(data["blocks"]) <= 6
            ):
                raise ValueError("real chunk envelope")
            if expected_parts is None:
                expected_parts = data["parts"]
                digest = data["sha256"]
            if data["parts"] != expected_parts or data["sha256"] != digest:
                raise ValueError("inconsistent chunk fragments")
            raw = base64.b64decode("".join(data["blocks"]), validate=True)
            if len(raw) > 32768:
                raise ValueError("fragment size")
            content.extend(raw)
            self.parts_budget += len(raw)
            if self.parts_budget > 8 * 1024 * 1024:
                raise ValueError("result budget")
            if part + 1 == expected_parts:
                break
        else:
            raise ValueError("incomplete result")
        if hashlib.sha256(content).hexdigest() != digest:
            raise ValueError("result digest")
        self.last = index
        return json.loads(content)

    async def infer(self, chunk, index, hotwords=None):
        return await asyncio.to_thread(self._infer, chunk, index, hotwords)

    async def close(self, force=False):
        if self.closed:
            return
        self.closed = True
        try:
            if force:
                if self.execution:
                    self.session.send(
                        Kind.CANCEL, uuid4(), {"target_request_id": str(self.execution)}
                    )
                return
            if self.execution is None:
                self._start(
                    self.root / "hotwords.txt" if (self.root / "hotwords.txt").exists() else None
                )
            self._ack()
            kind, data = self._validate(self.execution)
            if (
                kind != Kind.INFER_RESULT
                or data.get("type") != "task_complete"
                or data.get("task_id") != self.task_id
            ):
                raise ValueError("task completion identity")
        finally:
            # Manager closes pinned input handles before its task_complete marker.
            self.session.close()
            for attempt in range(20):
                try:
                    if self.directory.exists():
                        shutil.rmtree(self.directory)
                    break
                except PermissionError:
                    if attempt == 19:
                        raise
                    await asyncio.sleep(0.1)
