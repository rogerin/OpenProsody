import pytest


def test_avatar_status_values_and_terminal_states_are_stable() -> None:
    from myvoice.avatar.domain import AvatarStatus

    assert [status.value for status in AvatarStatus] == [
        "queued",
        "processing",
        "encoding",
        "completed",
        "failed",
        "cancelled",
        "expired",
    ]
    assert AvatarStatus.FAILED.is_terminal is True
    assert AvatarStatus.CANCELLED.is_terminal is True
    assert AvatarStatus.EXPIRED.is_terminal is True
    assert AvatarStatus.COMPLETED.is_terminal is True


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("queued", "processing"),
        ("queued", "cancelled"),
        ("processing", "encoding"),
        ("processing", "completed"),
        ("processing", "failed"),
        ("processing", "cancelled"),
        ("encoding", "completed"),
        ("encoding", "failed"),
        ("encoding", "cancelled"),
        ("completed", "expired"),
    ],
)
def test_accepts_only_declared_avatar_status_transitions(current, target) -> None:
    from myvoice.avatar.domain import AvatarStatus, ensure_transition

    assert ensure_transition(current, target) is AvatarStatus(target)


@pytest.mark.parametrize(
    ("current", "target"),
    [
        ("queued", "completed"),
        ("processing", "queued"),
        ("encoding", "processing"),
        ("completed", "failed"),
        ("failed", "processing"),
        ("cancelled", "processing"),
        ("expired", "queued"),
    ],
)
def test_rejects_invalid_avatar_status_transitions(current, target) -> None:
    from myvoice.avatar.domain import AvatarDomainError, ensure_transition

    with pytest.raises(AvatarDomainError, match=f"{current}.*{target}"):
        ensure_transition(current, target)


def test_accepts_bounded_monotonic_progress() -> None:
    from myvoice.avatar.domain import ensure_progress

    assert ensure_progress(None, None) is None
    assert ensure_progress(None, 10) == 10
    assert ensure_progress(10, None) == 10
    assert ensure_progress(0, 0) == 0
    assert ensure_progress(25, 60) == 60
    assert ensure_progress(99, 100) == 100


@pytest.mark.parametrize(
    ("current", "target"),
    [
        (0, -1),
        (0, 101),
        (60, 59),
    ],
)
def test_rejects_out_of_bounds_or_decreasing_progress(current, target) -> None:
    from myvoice.avatar.domain import AvatarDomainError, ensure_progress

    with pytest.raises(AvatarDomainError, match="progresso"):
        ensure_progress(current, target)
