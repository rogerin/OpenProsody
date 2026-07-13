from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier


def _create(store, job_id: str, *, key: str = "same", fingerprint: str = "a" * 64):
    return store.create_job(
        job_id=job_id,
        idempotency_key=key,
        fingerprint=fingerprint,
        image_path=f"/{job_id}/image.png",
        audio_path=f"/{job_id}/audio.wav",
        duration_seconds=1,
        prompt="test",
        resolution="480p",
    )


def test_idempotency_is_atomic_across_connections(tmp_path: Path):
    from avatar_service.store import IdempotencyConflict, Store

    database = tmp_path / "jobs.sqlite3"
    first, second = Store(database), Store(database)
    first.initialize()
    barrier = Barrier(2)

    def create(store, identifier):
        barrier.wait()
        try:
            job, created = _create(store, identifier, fingerprint=identifier * 64)
            return job["id"], created
        except IdempotencyConflict:
            return "conflict", False

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(create, (first, second), ("a", "b")))

    assert sum(result[0] == "conflict" for result in results) == 1
    assert len(first.list_jobs()) == 1


def test_replay_and_recovery_are_durable(tmp_path: Path):
    from avatar_service.store import Store

    store = Store(tmp_path / "jobs.sqlite3")
    store.initialize()
    original, created = _create(store, "one")
    replay, replay_created = _create(store, "other")
    _create(store, "two", key="other", fingerprint="b" * 64)
    store.claim("one")

    assert created is True
    assert replay_created is False
    assert replay["id"] == original["id"]
    assert store.recover_pending() == ["one", "two"]
