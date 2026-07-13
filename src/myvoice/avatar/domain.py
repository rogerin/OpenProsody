"""State-machine rules shared by avatar orchestration and persistence."""

from enum import StrEnum


class AvatarDomainError(ValueError):
    """Raised when an avatar generation violates a domain invariant."""


class AvatarStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    ENCODING = "encoding"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    EXPIRED = "expired"

    @property
    def is_terminal(self) -> bool:
        return self in {self.COMPLETED, self.FAILED, self.CANCELLED, self.EXPIRED}


_ALLOWED_TRANSITIONS: dict[AvatarStatus, frozenset[AvatarStatus]] = {
    AvatarStatus.QUEUED: frozenset({AvatarStatus.PROCESSING, AvatarStatus.CANCELLED}),
    AvatarStatus.PROCESSING: frozenset(
        {
            AvatarStatus.ENCODING,
            AvatarStatus.COMPLETED,
            AvatarStatus.FAILED,
            AvatarStatus.CANCELLED,
        }
    ),
    AvatarStatus.ENCODING: frozenset(
        {AvatarStatus.COMPLETED, AvatarStatus.FAILED, AvatarStatus.CANCELLED}
    ),
    AvatarStatus.COMPLETED: frozenset({AvatarStatus.EXPIRED}),
    AvatarStatus.FAILED: frozenset(),
    AvatarStatus.CANCELLED: frozenset(),
    AvatarStatus.EXPIRED: frozenset(),
}


def ensure_transition(current: AvatarStatus | str, target: AvatarStatus | str) -> AvatarStatus:
    """Return the normalized target or reject an invalid state change."""
    current_status = _status(current)
    target_status = _status(target)
    if target_status not in _ALLOWED_TRANSITIONS[current_status]:
        raise AvatarDomainError(
            f"Transição de avatar inválida: {current_status.value} -> {target_status.value}"
        )
    return target_status


def ensure_progress(current: int | None, target: int | None) -> int | None:
    """Return a bounded monotonic percentage, preserving indeterminate progress."""
    _ensure_progress_value(current)
    _ensure_progress_value(target)
    if target is None:
        return current
    if current is not None and target < current:
        raise AvatarDomainError("O progresso não pode diminuir")
    return target


def _ensure_progress_value(value: int | None) -> None:
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise AvatarDomainError("O progresso deve ser um número inteiro entre 0 e 100")
    if not 0 <= value <= 100:
        raise AvatarDomainError("O progresso deve ficar entre 0 e 100")


def _status(value: AvatarStatus | str) -> AvatarStatus:
    try:
        return AvatarStatus(value)
    except ValueError as error:
        raise AvatarDomainError(f"Status de avatar inválido: {value}") from error
