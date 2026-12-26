"""Opt-in CPU-laboratory orchestration. No default Worker or inference integration."""

import json
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from app.workers.gpu_admission import DeviceHandle
from app.workers.manager_modes import GPU_KEY, ModeRejected

from .authorization import AuthorizationDenied, ClaimGate, identifier
from .fake_resource import CleanupUnconfirmed, FakeResourceAdapter
from .monitoring import EventBuffer

TRANSITIONS = {
    "STOPPED": {"ATTESTING"},
    "ATTESTING": {"LOADING", "FAILED", "QUARANTINED"},
    "LOADING": {"READY", "DRAINING", "FAILED", "QUARANTINED"},
    "READY": {"RUNNING", "LOADING", "DRAINING", "FAILED", "QUARANTINED"},
    "RUNNING": {"READY", "LOADING", "DRAINING", "FAILED", "QUARANTINED"},
    "DRAINING": {"LOADING", "STOPPED", "FAILED", "QUARANTINED"},
    "FAILED": {"DRAINING", "QUARANTINED"},
    "QUARANTINED": set(),
}


class StateRejected(RuntimeError):
    pass


class AuditState:
    def __init__(self, generation, journal):
        self.generation, self.journal = generation, Path(journal)
        self.state = "STOPPED"
        self.events = EventBuffer()
        self.persist = True

    def transition(self, target, reason):
        if target not in TRANSITIONS[self.state]:
            raise StateRejected("ILLEGAL_STATE_TRANSITION")
        if (
            not isinstance(reason, str)
            or not reason
            or len(reason) > 64
            or not reason.replace("_", "").isalnum()
        ):
            raise StateRejected("REASON_CODE")
        event = {
            "from": self.state,
            "to": target,
            "reason": reason,
            "generation": str(self.generation),
            "timestamp": datetime.now(UTC).isoformat(),
        }
        if not self.persist:
            self.events.append(event)
            self.state = target
            return
        self.journal.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.journal.with_name(self.journal.name + "." + uuid4().hex)
        try:
            with temporary.open("x", encoding="utf-8") as stream:
                json.dump(event, stream)
                stream.flush()
                __import__("os").fsync(stream.fileno())
            __import__("os").replace(temporary, self.journal)
        finally:
            temporary.unlink(missing_ok=True)
        self.events.append(event)
        self.state = target


class Protection:
    """C1-01 native mode handle plus advisory and inherited physical GPU handle.

    The connection is reader-only. Advisory locks do not modify business tables.
    Mode selection is administrator pre-provisioned; this class never switches it.
    """

    def __init__(self, registry):
        self.registry = registry
        self.participant = None
        self.device = DeviceHandle(registry.gpu_path)

    def acquire(self):
        if self.registry.read()["state"] == "QUARANTINED":
            raise CleanupUnconfirmed("MODE_QUARANTINED")
        self.participant = self.registry.participate("manager")
        if self.participant.execute("SELECT current_user").fetchone() != ("lcs_manager_reader",):
            raise StateRejected("READER_CONTROL_ROLE_REQUIRED")
        if not self.participant.execute("SELECT pg_try_advisory_lock(%s,%s)", GPU_KEY).fetchone()[
            0
        ]:
            raise StateRejected("GPU_BUSY")
        if not self.device.acquire():
            self.registry.quarantine("manager")
            raise CleanupUnconfirmed("PHYSICAL_OWNER_UNCONFIRMED")

    def checkpoint(self):
        self.participant.checkpoint()

    def child_options(self):
        self.checkpoint()
        return self.device.child_options()

    def close(self):
        self.device.close()
        if self.participant:
            self.participant.close()
            self.participant = None


@dataclass
class Slot:
    session: object
    request_id: object
    reservation: object = field(default_factory=uuid4)
    cancelled: threading.Event = field(default_factory=threading.Event)
    execution: object = None
    ticket: object = None
    admitted_at: float = 0


class _LifecycleRuntime:
    ADAPTER = FakeResourceAdapter
    ACK = FakeResourceAdapter.TEST_MARKER
    RESOURCE_TAG = 'FAKE'
    def __init__(
        self,
        *,
        enabled=False,
        laboratory_ack=None,
        registry,
        verifier,
        journal,
        adapter=None,
        idle_seconds=60,
        reservation_seconds=5,
        execution_seconds=10,
    ):
        if enabled is not True or laboratory_ack != self.ACK:
            raise StateRejected("EXPERIMENT_DISABLED")
        if not all(
            type(x) in (float, int) and 0.1 <= x <= 3600
            for x in (idle_seconds, reservation_seconds, execution_seconds)
        ):
            raise ValueError("invalid laboratory timeouts")
        if adapter is not None and type(adapter) is not self.ADAPTER:
            raise StateRejected("FAKE_ADAPTER_REQUIRED")
        self.generation = uuid4()
        self.audit = AuditState(self.generation, journal)
        self.guard = Protection(registry)
        self.verifier = verifier
        self.gate = ClaimGate(verifier, self.generation)
        self.adapter = adapter or self.ADAPTER(laboratory_ack=laboratory_ack)
        self.idle_seconds, self.reservation_seconds, self.execution_seconds = (
            idle_seconds,
            reservation_seconds,
            execution_seconds,
        )
        self.condition = threading.Condition(threading.RLock())
        self.queue = deque()
        self.active = None
        self.draining = False
        self.thread = None
        self.endpoint = None
        self.started = False
        self.stop_loading = threading.Event()
        self.completed = EventBuffer(1024)
        self.outcomes = {"completed": 0, "failed": 0, "cancelled": 0}
        self.last_used = time.monotonic()

    @property
    def state(self):
        return self.audit.state

    def _record_outcome(self, slot, outcome):
        with self.condition:
            if getattr(slot, "outcome_recorded", False):
                return
            slot.outcome_recorded = True
            self.outcomes[outcome] += 1
            if outcome == "completed":
                self.completed.append(str(slot.request_id))

    def _move(self, target, reason):
        if self.audit.persist:
            from app.workers.mode_authority import authority_transaction
            with self.condition,authority_transaction(self.guard.registry):
                self.audit.transition(target,reason)
                self.guard.registry.note_journal()
        else:
            self.audit.transition(target,reason)

    def probe_reader(self):
        with self.verifier.connect() as db, db.transaction():
            db.execute("SET TRANSACTION READ ONLY")
            db.execute("SET LOCAL statement_timeout='2s'")
            row = db.execute("""SELECT current_user,rolsuper,rolbypassrls FROM pg_roles
                WHERE rolname=current_user""").fetchone()
            if row != ("lcs_manager_reader", False, False):
                raise StateRejected("READER_ROLE_REQUIRED")
            if db.execute(
                "SELECT lcs_manager_auth.verify_claim(NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL,NULL)"
            ).fetchone() != (False,):
                raise StateRejected("READER_PROBE_FAILED")

    def start(self, endpoint_factory):
        if self.started:
            raise StateRejected("START_ONCE")
        self.started = True
        self.audit.persist = False
        try:
            # Never overwrite evidence of an unclean prior run or clear quarantine.
            path = self.audit.journal
            self._move("ATTESTING", "EXPLICIT_LAB_START")
            self.guard.acquire()
            self.audit.persist = True
            try:
                prior_unclean = (
                    path.exists()
                    and json.loads(path.read_text(encoding="utf-8"))["to"] != "STOPPED"
                )
            except (ValueError, KeyError, OSError):
                prior_unclean = True
            if prior_unclean:
                from .quarantine_recovery import recovered_start_allowed
                prior_unclean = not recovered_start_allowed(self.guard.registry, path)
            if prior_unclean:
                self._quarantine("PRIOR_EXIT_UNCONFIRMED")
                return
            self.probe_reader()
            # Constructor validates protected IPC key and identity configuration.
            self.endpoint = endpoint_factory(self)
            self.endpoint.start()
            self._move("LOADING", self.RESOURCE_TAG + "_RESOURCE_INIT")
            self._initialize()
            if self.draining:
                self._cleanup()
                self._move("STOPPED", "LOADING_STOP_CONFIRMED")
                return
            self._move("READY", self.RESOURCE_TAG + "_RESOURCE_READY")
            self.last_used = time.monotonic()
            self.thread = threading.Thread(
                target=self._schedule, name="c104-fake-scheduler", daemon=True
            )
            self.thread.start()
        except ModeRejected:
            try:self.guard.registry.installation()
            except (OSError,ValueError,RuntimeError):self._fail("INSTALLATION_REJECTED")
            else:self._quarantine("RECOVERY_AUTHORITY_REJECTED")
        except CleanupUnconfirmed:
            self._quarantine("RESOURCE_UNCONFIRMED")
        except Exception:  # noqa: BLE001 -- startup fails closed without recording secrets
            self._loading_failure("STARTUP_FAILED")

    def _loading_failure(self, reason):
        if self.stop_loading.is_set() and self.draining:
            try:
                self._cleanup()
                self.active = None
                self._move("STOPPED", "LOADING_STOP_CONFIRMED")
            except Exception:  # noqa: BLE001 -- fail closed on uncertain cleanup
                self._quarantine("LOADING_CLEANUP_UNCONFIRMED")
        else:
            self._fail(reason)

    def _initialize(self):
        # The loading context polls this event and the original ownership guard.
        # No business task may be claimed until initialize returns READY.
        self.adapter.stop_loading = self.stop_loading
        self.adapter.initialize(self.guard)
        if self.stop_loading.is_set():
            raise StateRejected("LOADING_STOP_REQUESTED")

    def snapshot(self):
        with self.condition:
            peer, process = self.adapter.peer, self.adapter.process
            return {
                "state": self.state,
                "generation": str(self.generation),
                "queued": len(self.queue),
                "active": None if self.active is None else str(self.active.request_id),
                "events": list(self.audit.events),
                "completed": list(self.completed),
                "completed_budget": self.completed.snapshot(),
                "event_budget": self.audit.events.snapshot(),
                "task_totals": dict(self.outcomes),
                "loads": self.adapter.loads,
                "fake_pid": peer.pid if peer else None,
                "fake_launcher_pid": process.pid if process else None,
            }

    def _send(self, session, kind, rid, data):
        try:
            session.send(kind, rid, dict(data, test_only=True), 0.5)
            return True
        except Exception:  # noqa: BLE001 -- disconnect cannot turn into success
            return False

    def reserve(self, session, rid):
        from .protocol import Kind

        with self.condition:
            if self.state not in {"READY", "RUNNING", "LOADING"} or self.draining:
                return self._send(session, Kind.ERROR, rid, {"code": "NOT_READY"})
            if len(self.queue) >= 32:
                return self._send(session, Kind.ERROR, rid, {"code": "BUSY"})
            slot = Slot(session, rid)
            # FIFO insertion and acknowledgement precede admission notification.
            if self._send(session, Kind.INFER_ACCEPTED, rid, {"phase": "queued"}):
                self.queue.append(slot)
                self.condition.notify_all()

    def execute(self, session, rid, data):
        from .protocol import Kind

        with self.condition:
            slot = self.active
            if (
                slot is None
                or slot.session is not session
                or slot.execution is not None
                or slot.cancelled.is_set()
                or data.get("reservation_id") != str(slot.reservation)
                or self.state not in {"READY", "DRAINING"}
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "NO_ADMISSION"})
            if (
                set(data) != {"action", "reservation_id", "authorization", "fake_duration_ms"}
                or type(data["fake_duration_ms"]) is not int
                or not 0 <= data["fake_duration_ms"] <= 10000
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "EXECUTE_SCHEMA"})
            slot.execution = (rid, data)
            self.condition.notify_all()

    def confirm(self, session, rid, reservation):
        """Revalidate the granted slot immediately before a trusted Worker claims DB work."""
        from .protocol import Kind

        with self.condition:
            slot = self.active
            if (
                slot is None
                or slot.session is not session
                or slot.execution is not None
                or slot.cancelled.is_set()
                or str(slot.reservation) != reservation
                or time.monotonic() - slot.admitted_at >= self.reservation_seconds
                or self.state not in {"READY", "DRAINING"}
            ):
                return self._send(session, Kind.ERROR, rid, {"code": "NO_ADMISSION"})
            self._send(
                session,
                Kind.INFER_ACCEPTED,
                rid,
                {"phase": "confirmed", "reservation_id": reservation},
            )

    def cancel(self, session, rid, target):
        from .protocol import Kind

        target = identifier(target)
        with self.condition:
            for slot in list(self.queue):
                if slot.session is session and slot.request_id == target:
                    self.queue.remove(slot)
                    return self._send(
                        session, Kind.CANCELLED, rid, {"target_request_id": str(target)}
                    )
            slot = self.active
            if (
                slot
                and slot.session is session
                and target in {slot.request_id, slot.execution[0] if slot.execution else None}
            ):
                if slot.cancelled.is_set():
                    return self._send(session, Kind.ERROR, rid, {"code": "CANCEL_PENDING"})
                slot.cancelled.set()
                slot.cancel_reply = (rid, target)
                self.condition.notify_all()
                return
            self._send(session, Kind.ERROR, rid, {"code": "UNKNOWN_REQUEST"})

    def disconnect(self, session):
        with self.condition:
            had_waiters = bool(self.queue)
            self.queue = deque(s for s in self.queue if s.session is not session)
            if had_waiters and not self.queue and self.state == "LOADING":
                self.draining = True
                self.stop_loading.set()
                self._move("DRAINING", "LOADING_WAITERS_DISCONNECTED")
            if self.active and self.active.session is session:
                self.active.cancelled.set()
            self.condition.notify_all()

    def drain(self):
        with self.condition:
            if self.state == "LOADING":
                self.stop_loading.set()
                self.queue.clear()
            if self.state in {"READY", "RUNNING", "LOADING"}:
                self.draining = True
                self._move("DRAINING", "DRAIN_REQUESTED")
                self.condition.notify_all()

    def shutdown(self):
        self.stop_loading.set()
        with self.condition:
            self.draining = True
            self.queue.clear()
            if self.active:
                self.active.cancelled.set()
            if self.state in {"READY", "RUNNING", "LOADING"}:
                self._move("DRAINING", "SHUTDOWN_REQUESTED")
            self.condition.notify_all()

    def _quarantine(self, reason):
        with self.condition:
            if self.state != "QUARANTINED":
                self._move("QUARANTINED", reason)
            self.guard.registry.quarantine("manager")
            self.draining = True
            self.queue.clear()

    def _cleanup(self):
        self.adapter.close()  # query Job Object active count before releasing either lock
        self.guard.close()

    def _fail(self, reason):
        with self.condition:
            if self.state == "STOPPED":
                self._move("ATTESTING", "START_CHECK_FAILED")
            if self.state not in {"FAILED", "QUARANTINED"}:
                self._move("FAILED", reason)
            self.draining = True
            self.queue.clear()
        if self.state == "QUARANTINED":
            return
        try:
            self._move("DRAINING", "FAILURE_CLEANUP")
            self._cleanup()
            self.active = None
            self._move("STOPPED", "CLEANUP_CONFIRMED")
        except Exception:  # noqa: BLE001
            self._quarantine("CLEANUP_UNCONFIRMED")

    def _run(self, slot):
        from .protocol import Kind

        rid, data = slot.execution
        code = None
        try:
            if slot.cancelled.is_set():
                raise AuthorizationDenied("CANCELLED")
            slot.ticket = self.gate.begin(slot.session, rid, data["authorization"])
            with self.condition:
                if not self.draining:
                    self._move("RUNNING", "AUTHORIZED_FAKE_EXECUTION")
            self._send(slot.session, Kind.INFER_ACCEPTED, rid, {"phase": "running"})
            end = time.monotonic() + data["fake_duration_ms"] / 1000
            timeout = time.monotonic() + self.execution_seconds
            while time.monotonic() < end:
                self.guard.checkpoint()
                if slot.cancelled.is_set() or slot.session.closed or not slot.session.peer.alive():
                    raise AuthorizationDenied("CANCELLED")
                if not self.adapter.alive():
                    raise RuntimeError("FAKE_RESOURCE_EXITED")
                if time.monotonic() >= timeout:
                    raise AuthorizationDenied("REQUEST_TIMEOUT")
                slot.cancelled.wait(0.02)
            with self.condition:
                if slot.cancelled.is_set():
                    raise AuthorizationDenied("CANCELLED")
                self.guard.checkpoint()
                self.gate.finish(slot.session, slot.ticket)
                if not self._send(
                    slot.session, Kind.INFER_RESULT, rid, {"fake_result": "CPU_TEST_ONLY"}
                ):
                    slot.cancelled.set()
                    raise AuthorizationDenied("CANCELLED")
                self._record_outcome(slot, "completed")
        except AuthorizationDenied as error:
            if str(error) == "CLAIM_UNAVAILABLE":
                raise RuntimeError("READER_UNAVAILABLE") from None
            code = "CLAIM_CANCELLED_OR_DENIED"
        finally:
            if slot.ticket:
                self.gate.cancel(slot.ticket)
        if code:
            self._record_outcome(slot, "cancelled" if slot.cancelled.is_set() else "failed")
            self._send(slot.session, Kind.ERROR, rid, {"code": code})
            # Cancellation destroys the fake process tree and its context.
            if slot.cancelled.is_set():
                self.adapter.close()
                with self.condition:
                    reload_resource = not self.draining or bool(self.queue)
                    if reload_resource:
                        self._move("LOADING", "CANCEL_CONTEXT_RESET")
                if reload_resource:
                    self._initialize()
                    with self.condition:
                        if self.draining and self.state != "DRAINING":
                            self._move("DRAINING", "DRAIN_RESOURCE_RELOADED")
        if hasattr(slot, "cancel_reply"):
            reply, target = slot.cancel_reply
            self._send(slot.session, Kind.CANCELLED, reply, {"target_request_id": str(target)})

    def _schedule(self):
        from .protocol import Kind

        try:
            while True:
                self.guard.checkpoint()
                if self.draining and self.active is None and not self.queue:
                    break
                if not self.adapter.alive():
                    raise RuntimeError("FAKE_RESOURCE_EXITED")
                with self.condition:
                    if self.state == "QUARANTINED":
                        return
                    if self.active is None and self.queue:
                        slot = self.active = self.queue.popleft()
                        slot.admitted_at = time.monotonic()
                        self._send(
                            slot.session,
                            Kind.INFER_ACCEPTED,
                            slot.request_id,
                            {"phase": "admitted", "reservation_id": str(slot.reservation)},
                        )
                    slot = self.active
                    if slot is None:
                        if self.draining or time.monotonic() - self.last_used >= self.idle_seconds:
                            if not self.draining:
                                self.draining = True
                                self._move("DRAINING", "IDLE_UNLOAD")
                            break
                    elif (
                        slot.cancelled.is_set()
                        or time.monotonic() - slot.admitted_at > self.reservation_seconds
                        and slot.execution is None
                    ):
                        if hasattr(slot, "cancel_reply"):
                            reply, target = slot.cancel_reply
                            self._send(
                                slot.session,
                                Kind.CANCELLED,
                                reply,
                                {"target_request_id": str(target)},
                            )
                        else:
                            self._send(
                                slot.session,
                                Kind.ERROR,
                                slot.request_id,
                                {"code": "RESERVATION_EXPIRED"},
                            )
                        self.active = None
                        self.last_used = time.monotonic()
                    elif slot.execution:
                        pass
                    else:
                        slot = None
                    if slot is None or self.active is None:
                        self.condition.wait(0.02)
                        continue
                    if not slot.execution:
                        self.condition.wait(0.02)
                        continue
                self._run(slot)
                with self.condition:
                    self.active = None
                    self.last_used = time.monotonic()
                    if not self.draining and self.state != "READY":
                        self._move("READY", "REQUEST_FINISHED")
            self._cleanup()
            self._move("STOPPED", "DRAIN_CLEANUP_CONFIRMED")
        except Exception as error:  # noqa: BLE001 -- error type only, never SQL/auth payload
            if self.active is not None:
                self._record_outcome(self.active, "cancelled" if self.active.cancelled.is_set() else "failed")
            self._loading_failure("RUNTIME_" + type(error).__name__.upper()[:48])

    def close(self):
        self.shutdown()
        if self.thread:
            # Loading polls stop within 200 ms; native cleanup has a separate
            # bounded native/transport cleanup budget, rather than model READY.
            self.thread.join(30)
            if self.thread.is_alive():
                self._quarantine("SCHEDULER_EXIT_TIMEOUT")
        if self.endpoint:
            self.endpoint.close()


class LaboratoryRuntime(_LifecycleRuntime):
    """Default-off CPU-only implementation; a real adapter cannot be selected here."""
