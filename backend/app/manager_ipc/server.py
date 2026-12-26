"""Bounded standalone IPC endpoint with a timer-based TEST handler, never a model."""

import threading
import time
from collections import Counter
from uuid import uuid4

from .auth import Registry, load_key, server_auth, uuid_string
from .protocol import Kind, Rejected
from .winpipe import Descriptor, K, Pipe, checked_images, checked_sids, current_sid

CLIENT_KINDS = {Kind.PING, Kind.INFER, Kind.CANCEL, Kind.DRAIN, Kind.SHUTDOWN}


class Server:
    def __init__(
        self,
        key_path,
        worker_sids,
        *,
        worker_images=None,
        admin_sids=(),
        connections=4,
        requests=32,
        handshake_timeout=1,
        io_timeout=1,
        idle_timeout=2,
        session_timeout=20,
        request_timeout=2,
        auth_budget=1024,
        request_budget=4096,
    ):
        if (
            type(connections) is not int
            or type(requests) is not int
            or not 1 <= connections <= 16
            or not 1 <= requests <= 128
        ):
            raise Rejected("LIMIT_CONFIG")
        if any(
            not 0.1 <= x <= 30
            for x in (handshake_timeout, io_timeout, idle_timeout, session_timeout, request_timeout)
        ):
            raise Rejected("TIMEOUT_CONFIG")
        self.worker_images = checked_images(worker_images)
        self.worker_sids = checked_sids(worker_sids)
        self.server_sid = current_sid()
        self.admin_sids = set(admin_sids)
        if self.admin_sids:
            checked_sids(self.admin_sids)
        if not self.admin_sids <= self.worker_sids:
            raise Rejected("ADMIN_POLICY")
        self.key = load_key(key_path, self.worker_sids | {self.server_sid}, [self.server_sid])
        self.generation = uuid4()
        self.registry = Registry(auth_budget, request_budget)
        self.max_connections = connections
        self.max_requests = requests
        self.handshake_timeout = handshake_timeout
        self.io_timeout = io_timeout
        self.idle_timeout = idle_timeout
        self.session_timeout = session_timeout
        self.request_timeout = request_timeout
        self.started = False
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.pipes = []
        self.threads = []
        self.counts = Counter()
        self.active = 0
        self.pending = 0
        self.highwater = 0

    def event(self, code):
        with self.lock:
            self.counts[code] += 1

    def snapshot(self):
        with self.lock:
            return {
                "generation": str(self.generation),
                "active": self.active,
                "pending": self.pending,
                "highwater": self.highwater,
                "events": dict(self.counts),
            }

    def start(self):
        if self.started or self.stop.is_set():
            raise Rejected("SERVER_STATE")
        self.started = True
        descriptor = Descriptor(self.server_sid, self.worker_sids)
        try:
            for index in range(self.max_connections):
                self.pipes.append(
                    Pipe.server(self.key.installation, descriptor, self.max_connections, index == 0)
                )
        except BaseException:
            for pipe in self.pipes:
                pipe.close()
            raise
        finally:
            descriptor.close()
        for pipe in self.pipes:
            thread = threading.Thread(target=self._worker, args=(pipe,), daemon=True)
            self.threads.append(thread)
            thread.start()
        return self

    def _worker(self, pipe):
        while not self.stop.is_set():
            session = None
            connected = False
            try:
                pipe.connect(time.monotonic() + 0.2)
                if self.stop.is_set():
                    break
                connected = True
                with self.lock:
                    self.active += 1
                    self.highwater = max(self.highwater, self.active)
                session = server_auth(
                    pipe,
                    self.key,
                    self.generation,
                    self.registry,
                    self.worker_sids,
                    self.handshake_timeout,
                    self.max_requests,
                    worker_images=self.worker_images,
                )
                self.event("AUTHENTICATED")
                self._session(session)
            except Rejected as error:
                if connected:
                    self.event(error.code)
            except (OSError, ValueError, TypeError):
                if connected:
                    self.event("CONNECTION_FAILED")
            finally:
                if session:
                    session.close()
                pipe.disconnect()
                if connected:
                    with self.lock:
                        self.active -= 1
                    self.event("CONNECTION_CLEANED")

    def _session(self, session):
        began = last = time.monotonic()
        pending = None
        draining = False
        count = 0
        drain_deadline = None
        shutdown = False
        try:
            while not self.stop.is_set():
                now = time.monotonic()
                if now - began >= self.session_timeout:
                    raise Rejected("SESSION_TIMEOUT")
                if not session.peer.alive():
                    raise Rejected("PEER_EXITED")
                if pending:
                    rid, data, due, deadline = pending
                    if now >= deadline:
                        session.send(Kind.ERROR, rid, {"code": "REQUEST_TIMEOUT"}, self.io_timeout)
                        pending = None
                        with self.lock:
                            self.pending -= 1
                        last = now
                    elif now >= due:
                        session.send(
                            Kind.INFER_RESULT, rid, {"test_result": data["text"]}, self.io_timeout
                        )
                        self.event("TEST_RESULT")
                        pending = None
                        with self.lock:
                            self.pending -= 1
                        last = now
                    if pending is None and draining:
                        drain_deadline = time.monotonic() + self.io_timeout
                if draining and pending is None and now >= drain_deadline:
                    return
                if pending is None and now - last >= self.idle_timeout:
                    raise Rejected("IDLE_TIMEOUT")
                if not session.pipe.available():
                    time.sleep(0.01)
                    continue
                kind, rid, data = session.receive(self.io_timeout)
                last = time.monotonic()
                count += 1
                if count > self.max_requests:
                    raise Rejected("REQUEST_LIMIT")
                if kind not in CLIENT_KINDS:
                    raise Rejected("CLIENT_MESSAGE_TYPE")
                self.registry.request(rid)
                if kind == Kind.PING:
                    if data:
                        raise Rejected("PING_SCHEMA")
                    session.send(Kind.PONG, rid, {}, self.io_timeout)
                elif kind == Kind.INFER:
                    if (
                        set(data) != {"text", "delay_ms"}
                        or not isinstance(data["text"], str)
                        or len(data["text"]) > 4096
                        or type(data["delay_ms"]) is not int
                        or not 0 <= data["delay_ms"] <= 5000
                    ):
                        raise Rejected("TEST_INFER_SCHEMA")
                    if draining or pending:
                        session.send(Kind.ERROR, rid, {"code": "BUSY"}, self.io_timeout)
                        continue
                    session.send(Kind.INFER_ACCEPTED, rid, {}, self.io_timeout)
                    pending = (
                        rid,
                        data,
                        time.monotonic() + data["delay_ms"] / 1000,
                        time.monotonic() + self.request_timeout,
                    )
                    with self.lock:
                        self.pending += 1
                elif kind == Kind.CANCEL:
                    if set(data) != {"target_request_id"}:
                        raise Rejected("CANCEL_SCHEMA")
                    target = uuid_string(data["target_request_id"])
                    if not pending or target != pending[0]:
                        session.send(Kind.ERROR, rid, {"code": "UNKNOWN_REQUEST"}, self.io_timeout)
                        continue
                    pending = None
                    with self.lock:
                        self.pending -= 1
                    self.event("TEST_CANCELLED")
                    if draining:
                        drain_deadline = time.monotonic() + self.io_timeout
                    session.send(
                        Kind.CANCELLED, rid, {"target_request_id": str(target)}, self.io_timeout
                    )
                else:
                    if data:
                        raise Rejected("CONTROL_SCHEMA")
                    if session.peer.sid not in self.admin_sids:
                        session.send(Kind.ERROR, rid, {"code": "FORBIDDEN"}, self.io_timeout)
                        continue
                    if kind == Kind.DRAIN:
                        draining = True
                        drain_deadline = time.monotonic() + self.io_timeout
                        session.send(Kind.DRAIN, rid, {"state": "DRAINING"}, self.io_timeout)
                    elif kind == Kind.SHUTDOWN:
                        session.send(Kind.SHUTDOWN, rid, {"state": "STOPPING"}, self.io_timeout)
                        shutdown = True
                        draining = True
                        drain_deadline = time.monotonic() + self.io_timeout
        finally:
            if shutdown:
                self.stop.set()
            if pending:
                with self.lock:
                    self.pending -= 1
                self.event("PENDING_CLEANED")

    def close(self):
        self.stop.set()
        for pipe in self.pipes:
            if pipe.handle:
                K.CancelIoEx(pipe.handle, None)
        end = time.monotonic() + max(self.io_timeout, self.handshake_timeout) + 3
        for thread in self.threads:
            thread.join(max(0, end - time.monotonic()))
        if any(t.is_alive() for t in self.threads):
            raise Rejected("THREAD_CLEANUP_FAILED")
        for pipe in self.pipes:
            pipe.close()
