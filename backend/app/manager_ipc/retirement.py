"""Offline retirement protocol. Only D2 CPU fixtures have a storage/inspection adapter.

The lab registration protects the test harness. It is never evidence of a
historical installation UUID. No transition here issues a runtime capability.
"""

import hashlib
import json
import secrets
import socket
from contextlib import closing, contextmanager
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field

from app.workers.mode_authority import (
    authority_transaction,
    digest,
    file_identity,
    protected_create,
    protected_read,
    retirement_dir,
    retirement_fenced,
    retirement_veto,
)

from .boot_epoch import Attestation, Hash, Name, Record, canonical, check, fingerprint
from .handoff import check_session, lab_anchor, lab_locks
from .suspended_job import SuspendedJob
from .winpipe import checked_sids, current_sid

DOMAIN = b"lcs-lab-retirement-v1\0"


def sha(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


class Inspection(Record):
    # Trusted inventory adapter is required for each observation, not just at enrollment.
    hardware: Hash
    backup: Hash
    code_config: Hash
    admin_sid: Name
    old_sid: Name
    worker_sid: Name
    admin_key: Name
    old_entries_disabled: bool
    credentials_revoked: bool
    sessions_drained: bool
    processes_and_ipc_clear: bool
    device_idle: bool
    independent_control: bool


class Scope(Record):
    resource: Hash
    host: Hash
    locks_and_database: Hash
    incident: Hash
    mode_generation: UUID
    manager_generation: UUID
    inspection: Inspection
    old_installation: None = None


class Statement(Record):
    scope: Scope
    policy: Hash
    successor: UUID
    previous: Hash | None
    epoch: Attestation
    attempt: UUID
    session: Hash
    old: Literal["RETIREMENT_PENDING", "RETIRED"]
    new: Literal["UNISSUED", "STOPPED"]
    engine: Literal["paraformer"] = "paraformer"
    runtime_grant: Literal[False] = False


class Event(Record):
    statement: Statement
    signature: bytes = Field(min_length=1, max_length=1024)


def snapshot(r, binding, inspect):
    lab_anchor(r)
    mode = r.read()
    ledger = protected_read(r.authority_path)
    files = [r.path, r.path.parent / "state.journal", r.path.parent / "status.json"]
    evidence = [(str(p), file_identity(p), digest(p)) for p in files]
    journal = json.loads(files[1].read_bytes())
    check(
        mode["mode"] == "manager"
        and mode["state"] == journal["to"] == "QUARANTINED"
        and journal["reason"]
        and files[2].stat().st_size
        and ledger["recovery_required"]
        and ledger["journal_sha256"] == evidence[1][2]
        and not {"start_pending", "cold_transaction", "evidence_kind"}.intersection(ledger)
        and not (r.authority_path.parent / "start.pending.json").exists(),
        "INCIDENT",
    )
    i = Inspection.model_validate(inspect())
    check(
        current_sid() == i.admin_sid
        and len(checked_sids([i.admin_sid, i.old_sid, i.worker_sid])) == 3,
        "ADMIN_SEPARATION",
    )
    check(
        i.old_entries_disabled
        and i.credentials_revoked
        and i.sessions_drained
        and i.processes_and_ipc_clear
        and i.device_idle
        and i.independent_control
        and "0" * 64 not in (i.hardware, i.backup, i.code_config),
        "NOT_ISOLATED",
    )
    scope = Scope(
        resource=sha(str(r.gpu_path).casefold()),
        host=sha(socket.gethostname()),
        locks_and_database=sha(binding),
        incident=sha(evidence),
        mode_generation=UUID(mode["generation"]),
        manager_generation=UUID(journal["generation"]),
        inspection=i,
    )
    check(
        scope.mode_generation.int
        and scope.manager_generation.int
        and scope.mode_generation != scope.manager_generation,
        "GENERATIONS",
    )
    return scope


@contextmanager
def guarded(r, inspect):
    lab_anchor(r)
    tag = (1279476553, secrets.randbelow(2**31 - 1))
    with (
        authority_transaction(r),
        lab_locks(r, tag) as (binding, proof, db, verify),
        db.transaction(),
    ):

        def check_role():
            check(
                db.execute("""SELECT current_user=session_user AND current_user='d2_transfer'
              AND rolcanlogin AND NOT (rolsuper OR rolcreaterole OR rolcreatedb OR rolbypassrls OR rolreplication)
              AND has_table_privilege(current_user,'public.retirement_events','INSERT')
              AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=pg_roles.oid)
              AND NOT has_table_privilege(current_user,'public.retirement_events','UPDATE,DELETE,TRUNCATE')
              AND NOT has_table_privilege(current_user,'public.gpu_admission','INSERT,UPDATE,DELETE,TRUNCATE')
              FROM pg_roles WHERE rolname=current_user""").fetchone()
                == (True,),
                "TRANSFER_ROLE",
            )

        check_role()

        def observe():
            value = snapshot(r, binding, inspect)
            check_role()
            verify()
            check_session(db, binding, proof, tag, "d2_transfer")
            return value

        yield db, observe, sha([proof, tag])


def identify(r, inspect):
    with guarded(r, inspect) as (_, observe, _):
        return observe()


class Retirement:
    def __init__(self, registry, boot, inspect):
        check(boot.laboratory and registry.laboratory_only, "LAB_ONLY")
        self.r, self.boot, self.inspect = registry, boot, inspect
        self.root = retirement_dir(registry.gpu_path)
        self.veto = retirement_veto(registry.gpu_path) / "deny.json"

    def _verify(self, event, scope, first):
        s = event.statement
        p = self.boot.policy
        check(
            s.scope == scope
            and s.policy == fingerprint(p)
            and s.successor == p.installation
            and self.boot.verify(scope.inspection.admin_key, DOMAIN + canonical(s), event.signature)
            is True,
            "ADMIN_APPROVAL",
        )
        self.boot.validate(s.epoch)
        if first is None:
            check(
                (s.old, s.new, s.previous) == ("RETIREMENT_PENDING", "UNISSUED", None),
                "BAD_PREPARE",
            )
        else:
            check(
                (s.old, s.new, s.previous) == ("RETIRED", "STOPPED", fingerprint(first))
                and s.attempt != first.statement.attempt
                and s.session != first.statement.session,
                "BAD_TRANSFER",
            )
            self.boot.validate_pair(first.statement.epoch, s.epoch, s.previous)

    def _history(self, db, scope):
        rows = db.execute(
            """SELECT phase,successor,event FROM public.retirement_events
                             WHERE resource=%s ORDER BY phase""",
            (scope.resource,),
        ).fetchall()
        if not rows:
            check(
                not retirement_fenced(self.r.gpu_path),
                "PARTIAL_FENCE",
            )
            return []
        events = []
        for phase, successor, raw in rows:
            event = Event.model_validate_json(raw)
            check(
                phase == len(events) + 1
                and successor == event.statement.successor
                and raw == canonical(event)
                and protected_read(self.root / f"{phase}.json") == {"event": fingerprint(event)},
                "RECEIPT",
            )
            self._verify(event, scope, events[0] if events else None)
            events.append(event)
        check(protected_read(self.veto) == {"deny": fingerprint(events[0])}, "LOST_FENCE")
        check(len(rows) == 2 or not (self.root / "2.json").exists(), "PARTIAL_TRANSFER")
        return events

    def prepare(self, approve):
        return self._run(1, approve)

    def transfer(self, approve):
        return self._run(2, approve)

    def audit(self):
        return self._run(3, None)

    def _run(self, phase, approve):
        p = self.boot.policy
        with guarded(self.r, self.inspect) as (db, observe, session):
            scope = observe()
            check(
                self.boot.laboratory
                and p.anchor == fingerprint(scope)
                and p.host == scope.host
                and p.witness_key != scope.inspection.admin_key
                and p.installation.version == 4
                and p.installation
                not in (
                    scope.mode_generation,
                    scope.manager_generation,
                    UUID(lab_anchor(self.r)["installation_id"]),
                ),
                "POLICY_BINDING",
            )
            events = self._history(db, scope)
            check(len(events) == phase - 1, "WRONG_PHASE")
            first = events[0] if events else None
            previous = fingerprint(first) if first else None

            def sample():
                return (
                    self.boot.after(first.statement.epoch, previous)
                    if first
                    else self.boot.baseline()
                )

            epoch = sample()
            if phase == 3:
                check(epoch.epoch.kernel == events[1].statement.epoch.epoch.kernel, "BOOT_CHANGED")
                return events[1]
            attempt = uuid4()
            with closing(SuspendedJob(str(p.installation), attempt)) as job:
                job.check_tree()
                s = Statement(
                    scope=scope,
                    policy=fingerprint(p),
                    successor=p.installation,
                    previous=previous,
                    epoch=epoch,
                    attempt=attempt,
                    session=session,
                    old="RETIRED" if first else "RETIREMENT_PENDING",
                    new="STOPPED" if first else "UNISSUED",
                )
                event = Event(statement=s, signature=approve(DOMAIN + canonical(s)))
                self._verify(event, scope, first)
                again = sample().epoch
                check(
                    (again.kernel, again.sequence) == (epoch.epoch.kernel, epoch.epoch.sequence),
                    "BOOT_CHANGED",
                )
                check(self._history(db, scope) == events and observe() == scope, "SCOPE_CHANGED")
                job.check_tree()
                # Either marker alone is a veto. Both markers and the committed chain
                # are required for audit. No automatic resumption after a split write.
                protected_create(self.root / f"{phase}.json", {"event": fingerprint(event)})
                if not first:
                    protected_create(self.veto, {"deny": fingerprint(event)})
                db.execute(
                    "INSERT INTO public.retirement_events VALUES (%s,%s,%s,%s)",
                    (scope.resource, phase, p.installation, canonical(event)),
                )
                check(
                    self._history(db, scope) == [*events, event] and observe() == scope,
                    "COMMIT_CHECK",
                )
                job.check_tree()
        return event
