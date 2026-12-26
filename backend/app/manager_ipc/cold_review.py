"""Cold evidence transaction rehearsal, structurally separate from D1 receipts.

No filesystem, mode, reboot, GPU or database access. A private append-only
witness must compare-and-append under its own lock. Only a laboratory backend
can be exercised here. The final event cannot authorize a start.
"""

import hashlib
from collections.abc import Callable
from contextlib import AbstractContextManager
from typing import Annotated, Literal, Protocol
from uuid import UUID, uuid4

from pydantic import Field

from .boot_epoch import (
    Attestation,
    BootEpoch,
    Hash,
    Name,
    Record,
    Verify,
    canonical,
    check,
    fingerprint,
)


class Incident(Record):
    installation: UUID
    anchor: Hash
    host: Hash
    root_and_volume: Hash
    mode_generation: UUID
    manager_generation: UUID
    reason: Name
    incident_epoch: None = None
    mode: Hash
    journal: Hash
    status: Hash
    file_identities: Hash
    database_identity: Hash
    resource_registration: Hash
    lifetime_identity: Hash
    physical_identity: Hash
    code_and_config: Hash
    verified_backup: Hash
    operator_sid: Annotated[Name, Field(pattern=r"^S-1-5-21-(?:[0-9]+-){3}[0-9]+$")]
    admin_key: Name


class Inspection(Record):
    """Supplied by an independent examiner under continuous exclusion, never IPC."""

    incident: Incident
    exclusion: tuple[str, ...]
    old_endpoint_absent: bool
    sessions_revoked: bool
    process_inventory_clear: bool
    single_attempt: bool
    protected_bootstrap: bool
    entry_fences: bool
    live_session: Hash
    observations: Hash


ORDER = ("admin", "lifetime", "pg-mode", "pg-gpu", "physical")


class Statement(Record):
    domain: Literal["rehearsal-only"] = "rehearsal-only"
    evidence_kind: Literal["cold-kernel-reboot-v1"] = "cold-kernel-reboot-v1"
    schema_version: Literal[1] = 1
    state: Literal["PREPARED", "POST_VERIFIED", "INDEX_STAGED", "COMMITTED"]
    transaction: UUID
    attempt: UUID
    incident: Hash
    previous: Hash | None
    sequence: Annotated[int, Field(ge=1, le=4)]
    epoch: Attestation
    control: Hash
    recovery_generation: UUID | None
    confirmation_before: Hash | None
    confirmation_after: Hash | None


class Event(Record):
    statement: Statement
    signature: Annotated[bytes, Field(min_length=1, max_length=1024)]


class AppendOnly(Protocol):
    """Archive and first record must be bound atomically, across competing admins."""

    def history(self, installation: UUID) -> tuple[Event, ...]: ...
    def archive(self, installation: UUID) -> tuple[bytes, ...]: ...
    def append(
        self, installation: UUID, event: Event, archive: tuple[bytes, ...] | None
    ) -> None: ...


def check_archive(incident, files):
    check(
        type(files) is tuple
        and len(files) == 3
        and all(
            type(data) is bytes
            and 0 < len(data) <= 1024 * 1024
            and hashlib.sha256(data).hexdigest() == expected
            for data, expected in zip(
                files, (incident.mode, incident.journal, incident.status), strict=True
            )
        ),
        "INCIDENT_ARCHIVE_CHANGED",
    )


def signed_bytes(statement):
    return b"lcs-cold-review-v1\0" + canonical(statement)


def inspect_current(current, incident):
    result = Inspection.model_validate(current())
    check(
        result.incident == incident
        and result.exclusion == ORDER
        and result.old_endpoint_absent
        and result.sessions_revoked
        and result.process_inventory_clear
        and result.single_attempt
        and result.protected_bootstrap
        and result.entry_fences
        and result.live_session != "0" * 64
        and result.observations != "0" * 64,
        "EXCLUSION_INCOMPLETE",
    )
    return fingerprint(result)


class ColdReview:
    def __init__(self, incident: Incident, boot: BootEpoch, log: AppendOnly, verify: Verify):
        self.incident = Incident.model_validate(incident)
        policy = boot.policy
        check(
            boot.laboratory
            and incident.installation == policy.installation
            and incident.host == policy.host
            and incident.anchor == policy.anchor
            and incident.admin_key != policy.witness_key
            and incident.mode_generation != incident.manager_generation
            and all(v not in ("0" * 64, UUID(int=0)) for v in incident.model_dump().values()),
            "INSTALLATION_NOT_VERIFIED",
        )
        self.boot, self.log, self.verify = boot, log, verify

    def validate(self, event):
        event = Event.model_validate(event)
        s = event.statement
        check(
            s.incident == fingerprint(self.incident)
            and self.verify(self.incident.admin_key, signed_bytes(s), event.signature) is True,
            "ADMIN_BINDING",
        )
        self.boot.validate(s.epoch)
        return s

    def _append(self, statement, sign, *, guard, archive=None):
        event = Event(statement=statement, signature=sign(signed_bytes(statement)))
        self.validate(event)
        guard()
        installation = self.incident.installation
        self.log.append(installation, event, archive)
        persisted = self.log.history(installation)
        check(
            len(persisted) == statement.sequence and persisted[-1] == event, "WRITE_NOT_CONFIRMED"
        )
        check_archive(self.incident, self.log.archive(installation))
        return event

    def prepare(self, files, confirm_before):
        """First confirmation covers only the archived incident and B0."""
        check_archive(self.incident, files)
        check(self.log.history(self.incident.installation) == (), "TRANSACTION_EXISTS")
        b0 = self.boot.baseline()
        statement = Statement(
            state="PREPARED",
            transaction=uuid4(),
            attempt=uuid4(),
            incident=fingerprint(self.incident),
            previous=None,
            sequence=1,
            epoch=b0,
            control=self.incident.verified_backup,
            recovery_generation=None,
            confirmation_before=None,
            confirmation_after=None,
        )

        def guard():
            fresh = self.boot.baseline().epoch
            check(
                fresh.kernel == b0.epoch.kernel
                and fresh.sequence == b0.epoch.sequence
                and fresh.challenge != b0.epoch.challenge,
                "BASELINE_CHANGED",
            )

        return self._append(statement, confirm_before, guard=guard, archive=files)

    def review(self, exclusion: Callable[[], AbstractContextManager], confirm_after, seal):
        """One attempt. Any interrupted chain stays blocked, including INDEX_STAGED."""
        installation = self.incident.installation
        with exclusion() as observe:
            history = self.log.history(installation)
            check(len(history) == 1, "CONFLICT_OR_INTERRUPTION")
            before = history[0]
            plan = self.validate(before)
            check(
                plan.state == "PREPARED"
                and plan.sequence == 1
                and plan.previous is None
                and plan.control == self.incident.verified_backup
                and plan.recovery_generation is None
                and plan.confirmation_before is None
                and plan.confirmation_after is None,
                "INCOMPLETE_PREPARATION",
            )
            check_archive(self.incident, self.log.archive(installation))
            request = fingerprint(before)
            current = self.boot.after(plan.epoch, request)
            control = inspect_current(observe, self.incident)
            attempt, generation = uuid4(), uuid4()
            previous, approval = request, None
            for index, state in enumerate(("POST_VERIFIED", "INDEX_STAGED", "COMMITTED"), 2):
                statement = Statement(
                    state=state,
                    transaction=plan.transaction,
                    attempt=attempt,
                    incident=plan.incident,
                    previous=previous,
                    sequence=index,
                    epoch=current,
                    control=control,
                    recovery_generation=generation,
                    confirmation_before=request,
                    confirmation_after=approval,
                )

                def guard():
                    check_archive(self.incident, self.log.archive(installation))
                    fresh = self.boot.after(plan.epoch, request)
                    check(
                        fresh.epoch.kernel == current.epoch.kernel
                        and inspect_current(observe, self.incident) == control,
                        "RECHECK_FAILED",
                    )

                event = self._append(statement, confirm_after if index == 2 else seal, guard=guard)
                previous = fingerprint(event)
                if index == 2:
                    approval = previous
            self.audit()
            guard()
            return previous

    def audit(self):
        """Validate the entire sealed rehearsal. This deliberately returns no capability."""
        chain = self.log.history(self.incident.installation)
        check(len(chain) == 4, "CHAIN_INCOMPLETE")
        check_archive(self.incident, self.log.archive(self.incident.installation))
        first, second, third, last = (self.validate(e) for e in chain)
        check(
            [s.state for s in (first, second, third, last)]
            == ["PREPARED", "POST_VERIFIED", "INDEX_STAGED", "COMMITTED"],
            "EVENT_ORDER",
        )
        check(
            first.previous is None
            and first.sequence == 1
            and first.recovery_generation is None
            and first.control == self.incident.verified_backup
            and first.confirmation_before is None
            and first.confirmation_after is None
            and second.recovery_generation is not None
            and len(
                {
                    first.transaction,
                    first.attempt,
                    second.attempt,
                    second.recovery_generation,
                    self.incident.mode_generation,
                    self.incident.manager_generation,
                    UUID(int=0),
                }
            )
            == 7,
            "ATTEMPT_BINDING",
        )
        for index, s in enumerate((second, third, last), 2):
            check(
                s.previous == fingerprint(chain[index - 2])
                and s.sequence == index
                and s.transaction == first.transaction
                and s.attempt == second.attempt
                and s.recovery_generation == second.recovery_generation
                and s.control == second.control
                and s.epoch == second.epoch
                and s.confirmation_before == fingerprint(chain[0])
                and s.confirmation_after == (None if index == 2 else fingerprint(chain[1])),
                "CHAIN_BINDING",
            )
        self.boot.validate_pair(first.epoch, last.epoch, fingerprint(chain[0]))
        b1 = self.boot.after(first.epoch, fingerprint(chain[0]))
        check(
            b1.epoch.kernel == last.epoch.epoch.kernel
            and b1.epoch.sequence == last.epoch.epoch.sequence
            and b1.epoch.challenge != last.epoch.epoch.challenge,
            "EPOCH_REPLAY",
        )
