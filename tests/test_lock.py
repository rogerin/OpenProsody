from importlib.util import find_spec

import pytest


def test_prevents_two_workers_from_using_the_same_local_data_directory(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.lock")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the local process lock must exist"

    from myvoice.lock import LocalProcessLock

    first = LocalProcessLock(tmp_path / ".worker.lock")
    second = LocalProcessLock(tmp_path / ".worker.lock")

    first.acquire()
    with pytest.raises(RuntimeError, match="já está usando"):
        second.acquire()
    first.release()

    second.acquire()
    second.release()
