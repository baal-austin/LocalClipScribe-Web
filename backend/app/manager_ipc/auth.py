"""Mutual transcript authentication, directional session keys and replay budgets."""

import hashlib
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from uuid import UUID, uuid4

from .protocol import ZERO, Kind, Rejected, decode, encode, mac, read_wire, strict_json
from .winpipe import Peer, checked_sids, read_key_file


@dataclass(frozen=True)
class Key:
    installation: UUID
    key_id: str
    version: int
    secret: bytes = field(repr=False)


def provision_key(path, server_sid, worker_sids, *, installation=None, key_id="v1", version=1):
    """Trusted installer API: random key, protected dedicated directory, no overwrite.

    Return public metadata only. Caller must run as the intended key owner.
    """
    from .protocol import json_bytes
    from .winpipe import create_key_file

    installation = uuid4() if installation is None else uuid_string(str(installation))
    if (
        installation == ZERO
        or not isinstance(key_id, str)
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", key_id)
        or type(version) is not int
        or not 1 <= version < 1 << 31
    ):
        raise Rejected("KEY_SCHEMA")
    metadata = {"installation_id": str(installation), "key_id": key_id, "key_version": version}
    value = {**metadata, "secret": secrets.token_hex(32)}
    create_key_file(path, json_bytes(value), server_sid, worker_sids)
    return metadata


def load_key(path, allowed_sids, owners=None):
    value = strict_json(read_key_file(path, checked_sids(allowed_sids), owners))
    if set(value) != {"installation_id", "key_id", "key_version", "secret"}:
        raise Rejected("KEY_SCHEMA")
    try:
        installation = uuid_string(value["installation_id"])
        key_id = value["key_id"]
        version = value["key_version"]
        secret = value["secret"]
        if installation == ZERO:
            raise Rejected("KEY_INSTALLATION")
        if not isinstance(key_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,32}", key_id):
            raise Rejected("KEY_ID")
        if type(version) is not int or not 1 <= version < 1 << 31:
            raise Rejected("KEY_VERSION")
        if not isinstance(secret, str) or not re.fullmatch("[0-9a-f]{64}", secret):
            raise Rejected("KEY_SECRET")
        return Key(installation, key_id, version, bytes.fromhex(secret))
    except (ValueError, TypeError, KeyError):
        raise Rejected("KEY_SCHEMA") from None


def uuid_string(value):
    try:
        if not isinstance(value, str) or str(UUID(value)) != value:
            raise ValueError
        return UUID(value)
    except (ValueError, TypeError, AttributeError):
        raise Rejected("UUID") from None


def nonce(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise Rejected("NONCE")
    return value


class Registry:
    def __init__(self, capacity=1024, requests=4096):
        if (
            type(capacity) is not int
            or not 1 <= capacity <= 4096
            or type(requests) is not int
            or not 1 <= requests <= 65536
        ):
            raise Rejected("CACHE_LIMIT")
        self.lock = threading.Lock()
        self.nonces = set()
        self.workers = {}
        self.requests = set()
        self.capacity = capacity
        self.request_capacity = requests

    def hello(self, client_nonce, worker, peer):
        digest = hashlib.sha256(client_nonce.encode()).digest()
        with self.lock:
            if digest in self.nonces:
                raise Rejected("NONCE_REPLAY")
            if len(self.nonces) >= self.capacity:
                raise Rejected("AUTH_BUDGET")
            identity = (peer.pid, peer.creation)
            if worker in self.workers and self.workers[worker] != identity:
                raise Rejected("WORKER_INSTANCE")
            self.nonces.add(digest)
            self.workers[worker] = identity

    def request(self, rid):
        with self.lock:
            if rid in self.requests:
                raise Rejected("REQUEST_REPLAY")
            if len(self.requests) >= self.request_capacity:
                raise Rejected("REQUEST_BUDGET")
            self.requests.add(rid)


def remaining(end):
    value = end - time.monotonic()
    if value <= 0:
        raise Rejected("AUTH_TIMEOUT")
    return value


class Session:
    def __init__(
        self, pipe, key, worker, generation, session_id, client_side, peer, max_requests=32
    ):
        self.pipe, self.worker, self.generation, self.session_id = (
            pipe,
            worker,
            generation,
            session_id,
        )
        if type(max_requests) is not int or not 1 <= max_requests <= 128:
            raise Rejected("SESSION_LIMIT")
        self.client_side = client_side
        self.closed = False
        self.peer = peer
        self.max_requests = max_requests
        self.received = 0
        self.sent = 0
        self.read_sequence = 2
        self.write_sequence = 2
        self.send_key = key[0] if client_side else key[1]
        self.receive_key = key[1] if client_side else key[0]
        self.send_domain = b"session/client" if client_side else b"session/server"
        self.receive_domain = b"session/server" if client_side else b"session/client"
        self.write_lock = threading.Lock()

    def wire(self, kind, rid, data, *, sequence=None, generation=None):
        return encode(
            kind,
            self.write_sequence if sequence is None else sequence,
            rid,
            self.generation if generation is None else generation,
            {
                "session_id": str(self.session_id),
                "worker_instance_id": str(self.worker),
                "data": data,
            },
            self.send_key,
            self.send_domain,
        )

    def send(self, kind, rid, data, timeout=2):
        if self.closed:
            raise Rejected("SESSION_CLOSED")
        try:
            with self.write_lock:
                if self.write_sequence >= (1 << 64) - 1:
                    raise Rejected("SEQUENCE_EXHAUSTED")
                self.pipe.write(self.wire(kind, rid, data), timeout)
                self.write_sequence += 1
                self.sent += 1

        except (Rejected, OSError):
            self.close()
            raise

    def receive(self, timeout=2):
        if self.closed:
            raise Rejected("SESSION_CLOSED")
        try:
            value = decode(read_wire(self.pipe, timeout), self.receive_key, self.receive_domain)
            kind, seq, rid, gen, payload = value
            if gen != self.generation:
                raise Rejected("GENERATION")
            if seq != self.read_sequence or seq >= (1 << 64) - 1:
                raise Rejected("SEQUENCE")
            if (
                set(payload) != {"session_id", "worker_instance_id", "data"}
                or payload["session_id"] != str(self.session_id)
                or payload["worker_instance_id"] != str(self.worker)
                or not isinstance(payload["data"], dict)
            ):
                raise Rejected("SESSION_BINDING")
            if not self.peer.alive():
                raise Rejected("PEER_EXITED")
            self.read_sequence += 1
            self.received += 1
            # A bounded number of responses per request includes ACCEPTED and RESULT.
            if self.received > self.max_requests * 3:
                raise Rejected("SESSION_BUDGET")
            return kind, rid, payload["data"]
        except (Rejected, OSError):
            self.close()
            raise

    def close(self):
        self.closed = True
        self.peer.close()
        if self.client_side:
            self.pipe.close()


def server_auth(
    pipe, key, generation, registry, worker_sids, timeout=2, max_requests=32, worker_images=None
):
    end = time.monotonic() + timeout
    peer = pipe.peer(True)
    try:
        if peer.sid not in checked_sids(worker_sids):
            raise Rejected("SID_NOT_ALLOWED")
        if not worker_images:
            raise Rejected("IMAGE_POLICY")
        peer.verify_image(worker_images)
        hello = read_wire(pipe, remaining(end), 4096)
        kind, seq, rid, gen, payload = decode(hello, key.secret, b"preauth/client/hello")
        if (
            kind != Kind.HELLO
            or seq != 0
            or gen != ZERO
            or set(payload)
            != {
                "installation_id",
                "key_id",
                "key_version",
                "worker_instance_id",
                "worker_identity",
                "client_nonce",
            }
        ):
            raise Rejected("HELLO")
        if (
            payload["installation_id"] != str(key.installation)
            or payload["key_id"] != key.key_id
            or type(payload["key_version"]) is not int
            or payload["key_version"] != key.version
        ):
            raise Rejected("KEY_SELECTION")
        worker = uuid_string(payload["worker_instance_id"])
        client_nonce = nonce(payload["client_nonce"])
        if payload["worker_identity"] != peer.record():
            raise Rejected("PEER_IDENTITY")
        registry.hello(client_nonce, worker, peer)
        sid = uuid4()
        server_nonce = secrets.token_hex(32)
        own = Peer(__import__("os").getpid())
        try:
            identity = own.record()
        finally:
            own.close()
        challenge = encode(
            Kind.CHALLENGE,
            0,
            rid,
            generation,
            {
                "session_id": str(sid),
                "worker_instance_id": str(worker),
                "client_nonce": client_nonce,
                "server_nonce": server_nonce,
                "server_identity": identity,
                "key_id": key.key_id,
                "key_version": key.version,
                "installation_id": str(key.installation),
            },
            key.secret,
            b"preauth/server/challenge/" + hashlib.sha256(hello).digest(),
        )
        pipe.write(challenge, remaining(end))
        transcript = hashlib.sha256(hello + challenge).digest()
        auth_key = mac(key.secret, b"auth/client", transcript)
        kind, seq, auth_rid, auth_gen, payload = decode(
            read_wire(pipe, remaining(end), 4096), auth_key, b"preauth/client/auth"
        )
        if (kind, seq, auth_rid, auth_gen) != (Kind.AUTH, 1, rid, generation) or payload != {
            "session_id": str(sid),
            "worker_instance_id": str(worker),
        }:
            raise Rejected("AUTH")
        if not peer.alive():
            raise Rejected("PEER_EXITED")
        server_key = mac(key.secret, b"auth/server", transcript)
        pipe.write(
            encode(
                Kind.AUTH_OK,
                1,
                rid,
                generation,
                {"session_id": str(sid), "worker_instance_id": str(worker)},
                server_key,
                b"preauth/server/ok",
            ),
            remaining(end),
        )
        keys = (
            mac(key.secret, b"direction/client", transcript),
            mac(key.secret, b"direction/server", transcript),
        )
        return Session(pipe, keys, worker, generation, sid, False, peer, max_requests)
    except BaseException:
        peer.close()
        raise


def client_auth(pipe, key, server_sids, worker=None, timeout=2, client_nonce=None, max_requests=32):
    end = time.monotonic() + timeout
    peer = pipe.peer(False)
    own = Peer(__import__("os").getpid())
    try:
        if peer.sid not in checked_sids(server_sids):
            raise Rejected("SERVER_SID")
        worker = worker or uuid4()
        client_nonce = nonce(client_nonce or secrets.token_hex(32))
        rid = uuid4()
        hello = encode(
            Kind.HELLO,
            0,
            rid,
            ZERO,
            {
                "installation_id": str(key.installation),
                "key_id": key.key_id,
                "key_version": key.version,
                "worker_instance_id": str(worker),
                "worker_identity": own.record(),
                "client_nonce": client_nonce,
            },
            key.secret,
            b"preauth/client/hello",
        )
        pipe.write(hello, remaining(end))
        challenge = read_wire(pipe, remaining(end), 4096)
        kind, seq, challenge_rid, generation, payload = decode(
            challenge, key.secret, b"preauth/server/challenge/" + hashlib.sha256(hello).digest()
        )
        if (
            (kind, seq, challenge_rid) != (Kind.CHALLENGE, 0, rid)
            or generation == ZERO
            or set(payload)
            != {
                "session_id",
                "worker_instance_id",
                "client_nonce",
                "server_nonce",
                "server_identity",
                "key_id",
                "key_version",
                "installation_id",
            }
        ):
            raise Rejected("CHALLENGE")
        sid = uuid_string(payload["session_id"])
        nonce(payload["server_nonce"])
        if (
            payload["client_nonce"] != client_nonce
            or payload["worker_instance_id"] != str(worker)
            or payload["server_identity"] != peer.record()
            or payload["key_id"] != key.key_id
            or payload["key_version"] != key.version
            or payload["installation_id"] != str(key.installation)
        ):
            raise Rejected("SERVER_IDENTITY")
        transcript = hashlib.sha256(hello + challenge).digest()
        auth_key = mac(key.secret, b"auth/client", transcript)
        pipe.write(
            encode(
                Kind.AUTH,
                1,
                rid,
                generation,
                {"session_id": str(sid), "worker_instance_id": str(worker)},
                auth_key,
                b"preauth/client/auth",
            ),
            remaining(end),
        )
        server_key = mac(key.secret, b"auth/server", transcript)
        kind, seq, ok_rid, ok_gen, payload = decode(
            read_wire(pipe, remaining(end), 4096), server_key, b"preauth/server/ok"
        )
        if (kind, seq, ok_rid, ok_gen) != (Kind.AUTH_OK, 1, rid, generation) or payload != {
            "session_id": str(sid),
            "worker_instance_id": str(worker),
        }:
            raise Rejected("AUTH_OK")
        if not peer.alive():
            raise Rejected("PEER_EXITED")
        keys = (
            mac(key.secret, b"direction/client", transcript),
            mac(key.secret, b"direction/server", transcript),
        )
        return Session(pipe, keys, worker, generation, sid, True, peer, max_requests)
    except BaseException:
        peer.close()
        raise
    finally:
        own.close()
