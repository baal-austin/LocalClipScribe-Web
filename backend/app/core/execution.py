"""Cooperative execution controls; not a substitute for durable worker leases."""
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic
from uuid import UUID

from app.core.domain import AssetRef, TranscriptResult
from app.core.provider_errors import ProviderError, ProviderErrorCode


def _not_cancelled() -> bool:
    return False


def _no_progress(phase: str, percent: int | None) -> None:
    pass


@dataclass(frozen=True, slots=True)
class ExecutionContext:
    user_id: UUID
    job_id: UUID
    run_id: UUID
    deadline: float  # monotonic clock in this process, not database wall clock
    is_cancelled: Callable[[], bool] = _not_cancelled
    on_progress: Callable[[str, int | None], None] = _no_progress
    clock: Callable[[], float] = monotonic
    on_chunk: Callable[..., None] | None = None
    load_chunk: Callable[..., dict | None] | None = None
    gpu_guard: object | None = None

    def checkpoint(self) -> None:
        if self.gpu_guard is not None:
            self.gpu_guard.checkpoint()
        if self.is_cancelled():
            raise ProviderError(ProviderErrorCode.CANCELLED)
        if self.clock() >= self.deadline:
            raise ProviderError(ProviderErrorCode.DEADLINE_EXCEEDED)

    def require_asset(self, asset: AssetRef) -> None:
        if asset.user_id != self.user_id:
            raise ProviderError(ProviderErrorCode.ACCESS_DENIED)
        self.checkpoint()

    def progress(self, phase: str, percent: int | None = None) -> None:
        self.checkpoint()
        if not phase.strip():
            raise ValueError("progress phase required")
        if percent is not None and (type(percent) is not int or not 0 <= percent <= 100):
            raise ValueError("progress must be an integer percentage or None")
        self.on_progress(phase, percent)
