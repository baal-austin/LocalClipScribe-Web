"""R3-D3 verifier. Only an independently qualified witness may attest kernel epochs.

No local clock, event-log, registry, firmware, PID or GUID fallback. The
production allow-list is intentionally empty until the platform trials pass.
"""

import hashlib
import json
import secrets
from typing import Annotated, Literal, Protocol
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

Hash = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
Serial = Annotated[int, Field(gt=0, lt=2**63)]
QUALIFIED_PRODUCTION_POLICIES: frozenset[str] = frozenset()


class Denied(RuntimeError):
    pass


def check(ok, code):
    if not ok:
        raise Denied(code)


class Record(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="forbid",
        ser_json_bytes="base64",
        val_json_bytes="base64",
        strict=True,
        revalidate_instances="always",
    )


def canonical(value):
    return json.dumps(
        value.model_dump(mode="json"), separators=(",", ":"), sort_keys=True, allow_nan=False
    ).encode("ascii")


def fingerprint(value):
    return hashlib.sha256(canonical(value)).hexdigest()


class Verify(Protocol):
    def __call__(self, key: str, data: bytes, signature: bytes) -> bool: ...


class Policy(Record):
    installation: UUID
    anchor: Hash
    host: Hash
    platform: Name
    build: Name
    backend: Name
    backend_version: Name
    integrity_source: Name
    witness_key: Name
    validation_digest: Hash


class Epoch(Record):
    policy: Hash
    challenge: Hash
    kernel: Hash
    sequence: Serial
    transition: Name
    previous: Hash | None
    restart_request: Hash | None
    continuity: Literal["verified"]
    rollback: Literal["excluded"]
    evidence_digest: Hash


class Attestation(Record):
    epoch: Epoch
    signature: Annotated[bytes, Field(min_length=1, max_length=1024)]


class Witness(Protocol):
    def __call__(self, challenge: str) -> Attestation: ...


class BootEpoch:
    def __init__(self, policy: Policy, verify: Verify, read: Witness, *, laboratory=False):
        self.policy = Policy.model_validate(policy)
        check(
            self.policy.installation.int
            and all(
                getattr(policy, k) != "0" * 64 for k in ("host", "anchor", "validation_digest")
            ),
            "MISSING_PLATFORM_BINDING",
        )
        if laboratory:
            check(policy.backend == "isolated-test-witness", "NOT_A_TEST_WITNESS")
        else:
            check(
                fingerprint(self.policy) in QUALIFIED_PRODUCTION_POLICIES,
                "NO_QUALIFIED_PLATFORM_WITNESS",
            )
        self.laboratory = laboratory
        self.verify = verify
        self.read = read

    def validate(self, evidence):
        evidence = Attestation.model_validate(evidence)
        epoch = evidence.epoch
        check(
            epoch.policy == fingerprint(self.policy)
            and epoch.kernel != "0" * 64
            and epoch.evidence_digest != "0" * 64,
            "BOOT_BINDING",
        )
        check(
            self.verify(
                self.policy.witness_key, b"lcs-boot-v1\0" + canonical(epoch), evidence.signature
            )
            is True,
            "BOOT_SIGNATURE",
        )
        return epoch

    def sample(self):
        nonce = secrets.token_hex(32)
        evidence = Attestation.model_validate(self.read(nonce))
        epoch = self.validate(evidence)
        check(epoch.challenge == nonce, "STALE_CHALLENGE")
        return evidence

    def baseline(self):
        b0 = self.sample()
        check(
            b0.epoch.transition == "baseline"
            and b0.epoch.previous is None
            and b0.epoch.restart_request is None,
            "NOT_PRE_RESTART",
        )
        return b0

    def validate_pair(self, b0, b1, request):
        original = self.validate(b0)
        check(
            original.transition == "baseline"
            and not original.previous
            and not original.restart_request,
            "INVALID_BASELINE",
        )
        current = self.validate(b1)
        check(
            current.transition == "full-restart"
            and current.kernel != original.kernel
            and current.sequence == original.sequence + 1
            and current.previous == fingerprint(original)
            and current.restart_request == request
            and request not in (None, "0" * 64)
            and current.challenge != original.challenge,
            "UNPROVEN_RESTART",
        )

    def after(self, b0, request):
        b1 = self.sample()
        self.validate_pair(b0, b1, request)
        return b1
