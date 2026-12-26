"""Real-runtime IPC processing; C1-02 authentication/framing remain unchanged."""

import time

from .protocol import Kind, Rejected
from .server import CLIENT_KINDS, Server


class ResidentEndpoint(Server):
    def __init__(self, runtime, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runtime = runtime
        self.generation = runtime.generation

    def _session(self, session):
        began = last = time.monotonic()
        try:
            for _ in range(self.max_requests):
                while not session.pipe.available():
                    if self.stop.is_set() or not session.peer.alive():
                        return
                    if self.runtime.state in {"STOPPED", "FAILED", "QUARANTINED"}:
                        time.sleep(0.2)
                        return
                    if time.monotonic() - began > 3600 or time.monotonic() - last > 700:
                        raise Rejected("RESIDENT_SESSION_TIMEOUT")
                    time.sleep(0.02)
                kind, rid, data = session.receive(5)
                last = time.monotonic()
                self.registry.request(rid)
                if kind not in CLIENT_KINDS:
                    raise Rejected("MESSAGE_TYPE")
                if kind == Kind.INFER:
                    action = data.get("action")
                    if data == {"action": "reserve"}:
                        self.runtime.reserve(session, rid)
                    elif action == "confirm" and set(data) == {"action", "reservation_id"}:
                        self.runtime.confirm(session, rid, data["reservation_id"])
                    elif action == "execute":
                        self.runtime.execute(session, rid, data)
                    elif action == "chunk_ack" and set(data) == {
                        "action",
                        "target_request_id",
                        "task_id",
                        "ordinal",
                    }:
                        self.runtime.acknowledge(session, rid, data)
                    else:
                        raise Rejected("RESIDENT_SCHEMA")
                elif kind == Kind.CANCEL and set(data) == {"target_request_id"}:
                    self.runtime.cancel(session, rid, data["target_request_id"])
                elif kind == Kind.PING and not data:
                    self.runtime._send(session, Kind.PONG, rid, {})
                elif kind in {Kind.DRAIN, Kind.SHUTDOWN} and not data:
                    if session.peer.sid not in self.admin_sids:
                        self.runtime._send(session, Kind.ERROR, rid, {"code": "FORBIDDEN"})
                        continue
                    self.runtime._send(session, kind, rid, {})
                    self.runtime.drain() if kind == Kind.DRAIN else self.runtime.shutdown()
                else:
                    raise Rejected("RESIDENT_SCHEMA")
        finally:
            self.runtime.disconnect(session)
