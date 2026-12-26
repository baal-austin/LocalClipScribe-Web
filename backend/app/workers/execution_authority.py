"""Explicit capabilities for the shared upload Worker library; no implicit authority."""

from app.workers.gpu_admission import GpuAdmission
from app.workers.manager_modes import ModeRejected, Participation


class LegacyAuthority:
    def __init__(self, participation):
        if (
            type(participation) is not Participation
            or participation.registry.laboratory_only
            or participation.mode != "legacy"
        ):
            raise ModeRejected("formal Legacy participation required")
        self.participation = participation
        self.gpu = None
        self.retained = False

    def checkpoint(self):
        self.participation.checkpoint()
        if (
            not isinstance(self.gpu, GpuAdmission)
            or self.gpu.db is None
            or not self.gpu.device.handle
        ):
            raise ModeRejected("GPU admission required before claim")
        try:
            self.gpu.db.execute("SELECT 1")
        except Exception as error:
            self.participation.registry.quarantine("legacy")
            raise ModeRejected("GPU participation connection lost") from error
        self.gpu.checkpoint()

    @property
    def engine(self):
        self.checkpoint()
        return self.gpu.engine

    def child_options(self):
        self.checkpoint()
        return self.gpu.child_options()


class ManagerRequestAuthority:
    def __init__(self, session, worker, confirmation):
        from app.manager_ipc.auth import Session

        if (
            type(session) is not Session
            or not session.client_side
            or session.worker != worker
            or confirmation.get("phase") != "confirmed"
            or confirmation.get("test_only") is not False
            or confirmation.get("runtime") != "lcs-paraformer-resident-v2"
        ):
            raise ModeRejected("authenticated real Manager confirmation required")
        self.session = session
        self.generation = session.generation
        self.reservation = confirmation["reservation_id"]

    def checkpoint(self):
        if (
            self.session.closed
            or self.session.generation != self.generation
            or not self.session.peer.alive()
        ):
            raise ModeRejected("Manager request ownership lost")

    def child_options(self):
        # CPU FFmpeg helpers receive no GPU ownership handles.
        self.checkpoint()
        return {}


def require_authority(value):
    if type(value) not in {LegacyAuthority, ManagerRequestAuthority}:
        raise ModeRejected("explicit execution authority required")
    value.checkpoint()
    return value
