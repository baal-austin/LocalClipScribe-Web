"""Opt-in read-only Claim gate. Never imported by the default Worker or TEST server.

Only trusted server code may supply Session objects and call the registration
helper with a trusted Worker connection. No inference or business writes here.
"""

import re
import threading
from dataclasses import dataclass
from uuid import UUID

from .auth import Session


class AuthorizationDenied(Exception):
    """Deliberately does not disclose database errors or authorization fields."""


def identifier(value):
    try:
        parsed = UUID(str(value))
        if not parsed.int or str(parsed) != str(value):
            raise ValueError
        return parsed
    except (ValueError, TypeError, AttributeError):
        raise AuthorizationDenied("CLAIM_DENIED") from None


@dataclass(frozen=True, repr=False)
class ClaimAuthorization:
    user_id: UUID
    job_id: UUID
    claim_token: UUID
    plan_sha256: str
    claim_generation: int
    engine: str
    worker_sid: str
    worker_instance_id: UUID
    manager_generation: UUID

    def __post_init__(self):
        for name in (
            "user_id",
            "job_id",
            "claim_token",
            "worker_instance_id",
            "manager_generation",
        ):
            identifier(getattr(self, name))
        if (
            type(self.claim_generation) is not int
            or not 1 <= self.claim_generation <= 2147483647
            or self.engine != "paraformer"
            or not isinstance(self.plan_sha256, str)
            or not re.fullmatch("[0-9a-f]{64}", self.plan_sha256)
            or not isinstance(self.worker_sid, str)
            or len(self.worker_sid) > 184
            or not re.fullmatch(r"S-1-[0-9]+(?:-[0-9]+){1,15}", self.worker_sid)
        ):
            raise AuthorizationDenied("CLAIM_DENIED")

    def parameters(self):
        return (
            self.user_id,
            self.job_id,
            self.claim_token,
            self.plan_sha256,
            self.claim_generation,
            self.engine,
            self.worker_sid,
            self.worker_instance_id,
            self.manager_generation,
        )


VERIFY = "SELECT lcs_manager_auth.verify_claim(%s,%s,%s,%s,%s,%s,%s,%s,%s)"


class ClaimVerifier:
    def __init__(self, connect):
        """connect returns a fresh restricted-role connection, never administrator DSN."""
        self.connect = connect

    def require(self, authorization):
        if not isinstance(authorization, ClaimAuthorization):
            raise AuthorizationDenied("CLAIM_DENIED")
        try:
            with self.connect() as db, db.transaction():
                # Must be first command in this fresh transaction; no long-lived snapshot.
                db.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED, READ ONLY")
                db.execute("SET LOCAL statement_timeout='2s'")
                db.execute("SET LOCAL lock_timeout='500ms'")
                if db.execute("SELECT current_user").fetchone()[0] != "lcs_manager_reader":
                    raise AuthorizationDenied("CLAIM_DENIED")
                if db.execute(VERIFY, authorization.parameters()).fetchone() != (True,):
                    raise AuthorizationDenied("CLAIM_DENIED")
        except AuthorizationDenied:
            raise
        except Exception:  # noqa: BLE001 -- any DB/connection failure must deny, with no credential leak
            # No DSN, token, SQL parameters or server exception in outward error.
            raise AuthorizationDenied("CLAIM_UNAVAILABLE") from None


def register_claim(connect, authorization):
    """Trusted Worker only: immutable plan registration, not a Manager capability.

    Refuse re-registration, even identical input. Reconnect/restart requires a new
    Claim. Source plan is computed by the Worker, never accepted from web input.
    """
    a = authorization
    if not isinstance(a, ClaimAuthorization):
        raise AuthorizationDenied("CLAIM_DENIED")
    with connect() as db, db.transaction():
        if db.execute("SELECT current_user").fetchone()[0] != "app_worker":
            raise AuthorizationDenied("WORKER_ROLE_REQUIRED")
        db.execute("SELECT set_config('app.user_id',%s,true)", (str(a.user_id),))
        row = db.execute(
            """SELECT id FROM public.jobs WHERE id=%s AND user_id=%s
            AND lease_token=%s AND attempt_count=%s AND asr_engine=%s
            AND source_type='upload' AND state='running' AND deleted_at IS NULL
            AND cancel_requested_at IS NULL AND lease_until>clock_timestamp() FOR UPDATE""",
            (a.job_id, a.user_id, a.claim_token, a.claim_generation, a.engine),
        ).fetchone()
        if row is None:
            raise AuthorizationDenied("CLAIM_DENIED")
        db.execute(
            """INSERT INTO lcs_manager_auth.claim_bindings
            (user_id,job_id,claim_token,plan_sha256,claim_generation,engine,worker_sid,
             worker_instance_id,manager_generation) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            a.parameters(),
        )


@dataclass(frozen=True, repr=False)
class AuthorizationTicket:
    authorization: ClaimAuthorization
    session_id: UUID
    request_id: UUID


class ClaimGate:
    def __init__(self, verifier, manager_generation, capacity=4096):
        self.verifier = verifier
        self.generation = identifier(manager_generation)
        if type(capacity) is not int or not 1 <= capacity <= 65536:
            raise ValueError("invalid authorization budget")
        self.capacity = capacity
        self.lock = threading.Lock()
        self.seen = set()
        self.active = {}

    def _session(self, session):
        if (
            not isinstance(session, Session)
            or session.client_side
            or session.closed
            or session.generation != self.generation
            or not session.peer.alive()
        ):
            raise AuthorizationDenied("SESSION_DENIED")

    def begin(self, session, request_id, data):
        self._session(session)
        rid = identifier(request_id)
        if not isinstance(data, dict) or set(data) != {
            "user_id",
            "job_id",
            "claim_token",
            "plan_sha256",
            "claim_generation",
            "engine",
        }:
            raise AuthorizationDenied("CLAIM_DENIED")
        a = ClaimAuthorization(
            identifier(data["user_id"]),
            identifier(data["job_id"]),
            identifier(data["claim_token"]),
            data["plan_sha256"],
            data["claim_generation"],
            data["engine"],
            session.peer.sid,
            session.worker,
            session.generation,
        )
        ticket = AuthorizationTicket(a, session.session_id, rid)
        with self.lock:
            if rid in self.seen or len(self.seen) >= self.capacity:
                raise AuthorizationDenied("REQUEST_DENIED")
            self.seen.add(rid)
        self.verifier.require(a)
        with self.lock:
            self.active[rid] = ticket
        return ticket

    def finish(self, session, ticket):
        self._session(session)
        if not isinstance(ticket, AuthorizationTicket):
            raise AuthorizationDenied("REQUEST_DENIED")
        a = ticket.authorization
        if (
            session.session_id != ticket.session_id
            or session.worker != a.worker_instance_id
            or session.peer.sid != a.worker_sid
        ):
            raise AuthorizationDenied("SESSION_DENIED")
        with self.lock:
            # Do not consume another session's live ticket on a failed attempt.
            if self.active.get(ticket.request_id) is not ticket:
                raise AuthorizationDenied("REQUEST_DENIED")
            del self.active[ticket.request_id]
        self.verifier.require(a)

    def cancel(self, ticket):
        with self.lock:
            if self.active.get(ticket.request_id) is ticket:
                del self.active[ticket.request_id]
