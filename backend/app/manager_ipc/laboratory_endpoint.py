"""C1-04 CPU-only endpoint extension. Never selected by existing Server/Worker."""

from .auth import uuid_string
from .protocol import Kind, Rejected
from .server import CLIENT_KINDS, Server


class LaboratoryEndpoint(Server):
    def __init__(self, runtime, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.runtime = runtime
        self.generation = runtime.generation

    def _session(self, session):
        import time

        began = last = time.monotonic()
        try:
            for _ in range(self.max_requests):
                if self.stop.is_set() or self.runtime.state in {"STOPPED", "FAILED", "QUARANTINED"}:
                    time.sleep(0.15)  # bounded delivery window for the final result/control ACK
                    return
                if time.monotonic() - began >= self.session_timeout:
                    raise Rejected("SESSION_TIMEOUT")
                if not session.pipe.available():
                    if time.monotonic() - last >= self.idle_timeout:
                        raise Rejected("IDLE_TIMEOUT")
                    # Empty polling must not consume the per-connection frame budget.
                    while not session.pipe.available():
                        if self.stop.is_set() or session.closed or not session.peer.alive():
                            return
                        if self.runtime.state in {"STOPPED", "FAILED", "QUARANTINED"}:
                            time.sleep(0.15)
                            return
                        if (
                            time.monotonic() - began >= self.session_timeout
                            or time.monotonic() - last >= self.idle_timeout
                        ):
                            raise Rejected("SESSION_TIMEOUT")
                        time.sleep(0.01)
                kind, rid, data = session.receive(self.io_timeout)
                last = time.monotonic()
                self.registry.request(rid)
                if kind not in CLIENT_KINDS:
                    raise Rejected("CLIENT_MESSAGE_TYPE")
                if kind == Kind.PING and not data:
                    session.send(Kind.PONG, rid, {"test_only": True})
                elif kind == Kind.INFER:
                    if data == {"action": "reserve"}:
                        self.runtime.reserve(session, rid)
                    elif (
                        set(data) == {"action", "reservation_id"}
                        and data.get("action") == "confirm"
                    ):
                        self.runtime.confirm(session, rid, data["reservation_id"])
                    elif data.get("action") == "execute":
                        self.runtime.execute(session, rid, data)
                    else:
                        session.send(Kind.ERROR, rid, {"code": "RESERVATION_PROTOCOL_REQUIRED"})
                elif kind == Kind.CANCEL and set(data) == {"target_request_id"}:
                    self.runtime.cancel(session, rid, uuid_string(data["target_request_id"]))
                elif kind in {Kind.DRAIN, Kind.SHUTDOWN} and not data:
                    if session.peer.sid not in self.admin_sids:
                        session.send(Kind.ERROR, rid, {"code": "FORBIDDEN"})
                        continue
                    session.send(kind, rid, {"test_only": True})
                    if kind == Kind.DRAIN:
                        self.runtime.drain()
                    else:
                        self.runtime.shutdown()
                else:
                    raise Rejected("LAB_MESSAGE_SCHEMA")
        finally:
            self.runtime.disconnect(session)
