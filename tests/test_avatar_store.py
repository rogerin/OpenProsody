import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest


def _create_generation(
    store,
    *,
    idempotency_key="request-1",
    provider_job_id=None,
    retry_of_id=None,
    consent_version="avatar-consent-v1",
    max_active_jobs=None,
    expires_at=None,
):
    return store.create_generation(
        provider="mock",
        provider_job_id=provider_job_id,
        idempotency_key=idempotency_key,
        retry_of_id=retry_of_id,
        request_fingerprint="f" * 64,
        image_path="/private/avatar/inputs/portrait.png",
        image_sha256="a" * 64,
        image_mime_type="image/png",
        image_size_bytes=1024,
        image_width=720,
        image_height=1280,
        audio_path="/private/avatar/inputs/voice.wav",
        audio_sha256="b" * 64,
        audio_mime_type="audio/wav",
        audio_size_bytes=2048,
        audio_duration_seconds=4.25,
        audio_sample_rate=16000,
        audio_channels=1,
        prompt="Movimento natural.",
        negative_prompt="Movimento brusco.",
        seed=42,
        duration_seconds=4.25,
        fps=25,
        resolution="720p",
        aspect_ratio="9:16",
        settings={"motion": "natural"},
        consent_version=consent_version,
        max_active_jobs=max_active_jobs,
        expires_at=expires_at,
    )


def test_initializes_additive_avatar_schema_without_changing_existing_data(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore
    from myvoice.store import SQLiteStore

    database_path = tmp_path / "myvoice.sqlite3"
    existing_store = SQLiteStore(database_path)
    existing_store.initialize()
    voice = existing_store.create_voice(
        name="Voz preservada",
        transcript="Uma referência.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="c" * 64,
        duration_seconds=5.0,
    )

    avatar_store = AvatarStore(database_path)
    avatar_store.initialize()
    avatar_store.initialize()

    assert existing_store.get_voice(voice["id"]) == voice
    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        columns = {row[1] for row in connection.execute("PRAGMA table_info(avatar_generations)")}
        indexes = {row[1] for row in connection.execute("PRAGMA index_list(avatar_generations)")}

    assert {
        "voices",
        "syntheses",
        "avatar_schema_migrations",
        "avatar_generations",
        "avatar_generation_events",
    }.issubset(tables)
    assert {
        "provider",
        "provider_job_id",
        "retry_of_id",
        "idempotency_key",
        "request_fingerprint",
        "status",
        "progress",
        "image_path",
        "audio_path",
        "settings_json",
        "output_path",
        "error_code",
        "cancellation_requested_at",
        "consent_version",
        "consented_at",
        "created_at",
        "updated_at",
        "cleanup_completed_at",
    }.issubset(columns)
    assert {"retry_count", "max_retries", "last_retry_at"}.isdisjoint(columns)
    with sqlite3.connect(database_path) as connection:
        event_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(avatar_generation_events)")
        }
    assert {"status", "progress"}.issubset(event_columns)
    assert {
        "uq_avatar_generations_idempotency_key",
        "uq_avatar_generations_provider_job",
    }.issubset(indexes)
    with sqlite3.connect(database_path) as connection:
        migrations = connection.execute(
            "SELECT version, applied_at FROM avatar_schema_migrations ORDER BY version"
        ).fetchall()
    assert len(migrations) == 1
    assert migrations[0][0] == 1
    assert migrations[0][1].endswith("Z")


@pytest.mark.parametrize("consent_version", ["", "   ", "\n\t"])
def test_rejects_blank_consent_before_insert(tmp_path, consent_version) -> None:
    from myvoice.avatar.store import AvatarStore

    database_path = tmp_path / "myvoice.sqlite3"
    store = AvatarStore(database_path)
    store.initialize()

    with pytest.raises(ValueError, match="consent_version"):
        _create_generation(store, consent_version=consent_version)

    assert store.list() == []


@pytest.mark.parametrize("invalid_consent", [" ", "\t", "\n"])
def test_sql_rejects_consent_without_alphanumeric_content(tmp_path, invalid_consent) -> None:
    from myvoice.avatar.store import AvatarStore

    database_path = tmp_path / "myvoice.sqlite3"
    store = AvatarStore(database_path)
    store.initialize()
    valid = _create_generation(store, idempotency_key="valid")
    with (
        sqlite3.connect(database_path) as connection,
        pytest.raises(sqlite3.IntegrityError),
    ):
        connection.execute(
            "UPDATE avatar_generations SET consent_version = ? WHERE id = ?",
            (invalid_consent, valid["id"]),
        )


def test_creates_gets_lists_and_finds_generation_by_idempotency_key(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()

    generation = _create_generation(store)

    assert generation["id"]
    assert generation["status"] == "queued"
    assert generation["progress"] is None
    assert generation["retry_of_id"] is None
    assert generation["settings"] == {"motion": "natural"}
    assert generation["consented_at"].endswith("Z")
    assert store.get(generation["id"]) == generation
    assert store.list(limit=10) == [generation]
    assert store.get_by_idempotency_key("request-1") == generation


def test_accepts_a_caller_generated_uuid_and_validates_generation_identity(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation_id = str(uuid4())

    generation = store.create_generation(
        generation_id=generation_id,
        provider="mock",
        request_fingerprint="d" * 64,
        image_path="/private/avatar/inputs/portrait.png",
        image_sha256="a" * 64,
        image_mime_type="image/png",
        image_size_bytes=1024,
        audio_path="/private/avatar/inputs/voice.wav",
        audio_sha256="b" * 64,
        audio_mime_type="audio/wav",
        audio_size_bytes=2048,
        audio_duration_seconds=4.25,
        duration_seconds=4.25,
        consent_version="avatar-consent-v1",
    )

    assert generation["id"] == generation_id
    assert generation["request_fingerprint"] == "d" * 64

    for invalid_id in ("../escape", "not-a-uuid", "", " " * 36):
        with pytest.raises(ValueError, match="generation_id"):
            store.create_generation(
                generation_id=invalid_id,
                provider="mock",
                request_fingerprint="d" * 64,
                image_path="/private/avatar/inputs/portrait.png",
                image_sha256="a" * 64,
                image_mime_type="image/png",
                image_size_bytes=1024,
                audio_path="/private/avatar/inputs/voice.wav",
                audio_sha256="b" * 64,
                audio_mime_type="audio/wav",
                audio_size_bytes=2048,
                audio_duration_seconds=4.25,
                duration_seconds=4.25,
                consent_version="avatar-consent-v1",
            )


@pytest.mark.parametrize("fingerprint", ["", "f" * 63, "g" * 64, "F" * 64])
def test_rejects_noncanonical_sha256_request_fingerprint(tmp_path, fingerprint) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()

    with pytest.raises(ValueError, match="request_fingerprint"):
        store.create_generation(
            provider="mock",
            request_fingerprint=fingerprint,
            image_path="/private/avatar/inputs/portrait.png",
            image_sha256="a" * 64,
            image_mime_type="image/png",
            image_size_bytes=1024,
            audio_path="/private/avatar/inputs/voice.wav",
            audio_sha256="b" * 64,
            audio_mime_type="audio/wav",
            audio_size_bytes=2048,
            audio_duration_seconds=4.25,
            duration_seconds=4.25,
            consent_version="avatar-consent-v1",
        )


def test_retry_creates_a_new_generation_link_and_foreign_key_sets_null_on_delete(
    tmp_path,
) -> None:
    from myvoice.avatar.store import AvatarStore

    database_path = tmp_path / "myvoice.sqlite3"
    store = AvatarStore(database_path)
    store.initialize()
    original = _create_generation(store, idempotency_key="original")
    retry = _create_generation(
        store,
        idempotency_key="retry",
        retry_of_id=original["id"],
    )

    assert retry["id"] != original["id"]
    assert retry["retry_of_id"] == original["id"]
    with pytest.raises(sqlite3.IntegrityError):
        _create_generation(store, idempotency_key="orphan", retry_of_id="missing")

    with sqlite3.connect(database_path) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("DELETE FROM avatar_generations WHERE id = ?", (original["id"],))

    assert store.get(retry["id"])["retry_of_id"] is None


def test_partial_unique_keys_allow_null_but_reject_duplicate_values(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    _create_generation(store, idempotency_key=None, provider_job_id=None)
    _create_generation(store, idempotency_key=None, provider_job_id=None)
    _create_generation(store, idempotency_key="unique", provider_job_id="provider-1")

    with pytest.raises(sqlite3.IntegrityError):
        _create_generation(store, idempotency_key="unique", provider_job_id="provider-2")
    with pytest.raises(sqlite3.IntegrityError):
        _create_generation(store, idempotency_key="other", provider_job_id="provider-1")


def test_rejects_unsafe_provider_job_id_on_creation(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()

    with pytest.raises(ValueError, match="provider_job_id"):
        _create_generation(store, provider_job_id="../provider")


def test_only_one_worker_claims_a_queued_generation_atomically(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)

    first_claim = store.claim(generation["id"])
    second_claim = store.claim(generation["id"])

    assert first_claim is not None
    assert first_claim["status"] == "processing"
    assert first_claim["started_at"].endswith("Z")
    assert second_claim is None


def test_attaches_provider_job_only_to_processing_and_is_idempotent(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarDomainError
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)

    with pytest.raises(AvatarDomainError, match="processing"):
        store.attach_provider_job(generation["id"], "provider-1")

    store.claim(generation["id"])
    attached = store.attach_provider_job(generation["id"], "provider-1")
    repeated = store.attach_provider_job(generation["id"], "provider-1")

    assert attached["provider_job_id"] == "provider-1"
    assert repeated == attached
    with pytest.raises(AvatarDomainError, match="provider"):
        store.attach_provider_job(generation["id"], "provider-2")


def test_counts_active_jobs_and_deletes_only_the_requested_generation(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    queued = _create_generation(store, idempotency_key="queued")
    processing = _create_generation(store, idempotency_key="processing")
    encoding = _create_generation(store, idempotency_key="encoding")
    failed = _create_generation(store, idempotency_key="failed")
    store.claim(processing["id"])
    store.claim(encoding["id"])
    store.transition(encoding["id"], status="encoding", progress=50)
    store.claim(failed["id"])
    store.transition(
        failed["id"],
        status="failed",
        error_code="AVATAR_GENERATION_FAILED",
        error_message="Falha controlada.",
    )

    assert store.count_active() == 3
    assert store.delete(failed["id"]) is True
    assert store.delete(failed["id"]) is False
    assert store.get(queued["id"]) is not None
    assert store.get(processing["id"]) is not None
    assert store.get(encoding["id"]) is not None


def test_capacity_check_and_insert_are_atomic_across_independent_stores(tmp_path) -> None:
    from myvoice.avatar.store import AvatarCapacityError, AvatarStore

    database_path = tmp_path / "myvoice.sqlite3"
    first_store = AvatarStore(database_path)
    second_store = AvatarStore(database_path)
    first_store.initialize()
    barrier = Barrier(2)

    def create(item):
        index, store = item
        barrier.wait()
        try:
            return _create_generation(
                store,
                idempotency_key=f"capacity-{index}",
                max_active_jobs=1,
            )
        except AvatarCapacityError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(create, enumerate((first_store, second_store))))

    assert len([result for result in results if result is not None]) == 1
    assert first_store.count_active() == 1


def test_two_independent_stores_cannot_claim_the_same_generation_concurrently(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    database_path = tmp_path / "myvoice.sqlite3"
    first_store = AvatarStore(database_path)
    second_store = AvatarStore(database_path)
    first_store.initialize()
    generation = _create_generation(first_store)
    barrier = Barrier(2)

    def claim(store):
        barrier.wait()
        return store.claim(generation["id"])

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(claim, (first_store, second_store)))

    claimed = [result for result in results if result is not None]
    assert len(claimed) == 1
    assert claimed[0]["status"] == "processing"


def test_transition_enforces_state_and_monotonic_progress_and_records_outputs(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarDomainError
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)
    store.claim(generation["id"])

    processing = store.get(generation["id"])
    assert processing["progress"] is None
    indeterminate = store.transition(generation["id"], status="encoding", progress=None)
    assert indeterminate["progress"] is None
    progress_generation = _create_generation(store, idempotency_key="progress")
    store.claim(progress_generation["id"])
    store.transition(progress_generation["id"], status="encoding", progress=20)
    preserved = store.transition(
        progress_generation["id"],
        status="completed",
        progress=100,
        output_path="/private/avatar/outputs/progress.mp4",
    )
    assert preserved["progress"] == 100

    completed = store.transition(
        generation["id"],
        status="completed",
        progress=100,
        provider_job_id="mock-job-1",
        output_path="/private/avatar/outputs/result.mp4",
        output_mime_type="video/mp4",
        output_size_bytes=4096,
    )

    assert completed["status"] == "completed"
    assert completed["output_path"].endswith("result.mp4")
    assert completed["completed_at"].endswith("Z")
    with pytest.raises(AvatarDomainError, match="completed.*failed"):
        store.transition(generation["id"], status="failed", progress=100)

    failed_generation = _create_generation(store, idempotency_key="failure")
    store.claim(failed_generation["id"])
    with pytest.raises(AvatarDomainError, match="progresso"):
        store.transition(failed_generation["id"], status="encoding", progress=-1)


def test_updates_indeterminate_progress_atomically_without_changing_active_status(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarDomainError
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)

    with pytest.raises(AvatarDomainError, match="queued"):
        store.update_progress(generation["id"], 10)

    store.claim(generation["id"])
    indeterminate = store.update_progress(generation["id"], None)
    first = store.update_progress(generation["id"], 10)
    second = store.update_progress(generation["id"], 60)
    encoding = store.transition(generation["id"], status="encoding", progress=None)
    final_progress = store.update_progress(generation["id"], 80)

    assert indeterminate["status"] == "processing"
    assert indeterminate["progress"] is None
    assert first["status"] == "processing"
    assert first["progress"] == 10
    assert second["status"] == "processing"
    assert second["progress"] == 60
    assert encoding["progress"] == 60
    assert final_progress["status"] == "encoding"
    assert final_progress["progress"] == 80

    with pytest.raises(AvatarDomainError, match="diminuir"):
        store.update_progress(generation["id"], 70)
    completed = store.transition(
        generation["id"],
        status="completed",
        progress=100,
        output_path="/private/avatar/outputs/progress.mp4",
    )
    with pytest.raises(AvatarDomainError, match="completed"):
        store.update_progress(completed["id"], 100)


def test_transition_records_stable_failure_details(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)
    store.claim(generation["id"])

    failed = store.transition(
        generation["id"],
        status="failed",
        progress=20,
        error_code="AVATAR_PROVIDER_TIMEOUT",
        error_message="O provider excedeu o prazo.",
    )

    assert failed["status"] == "failed"
    assert failed["error_code"] == "AVATAR_PROVIDER_TIMEOUT"
    assert failed["error_message"] == "O provider excedeu o prazo."
    assert failed["completed_at"].endswith("Z")


@pytest.mark.parametrize(
    ("error_code", "error_message"),
    [
        (None, "O provider falhou."),
        ("AVATAR_PROVIDER_FAILED", None),
        (" ", "O provider falhou."),
        ("AVATAR_PROVIDER_FAILED", " "),
    ],
)
def test_failure_requires_non_empty_error_details_and_rolls_back_atomically(
    tmp_path, error_code, error_message
) -> None:
    from myvoice.avatar.domain import AvatarDomainError
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)
    store.claim(generation["id"])

    with pytest.raises(AvatarDomainError, match="código e mensagem"):
        store.transition(
            generation["id"],
            status="failed",
            progress=20,
            error_code=error_code,
            error_message=error_message,
        )

    unchanged = store.get(generation["id"])
    assert unchanged["status"] == "processing"
    assert unchanged["error_code"] is None
    assert unchanged["error_message"] is None


def test_rejects_completion_without_full_progress_and_video_output(tmp_path) -> None:
    from myvoice.avatar.domain import AvatarDomainError
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    missing_progress = _create_generation(store, idempotency_key="missing-progress")
    missing_output = _create_generation(store, idempotency_key="missing-output")
    store.claim(missing_progress["id"])
    store.claim(missing_output["id"])

    with pytest.raises(AvatarDomainError, match="progresso 100"):
        store.transition(
            missing_progress["id"],
            status="completed",
            progress=90,
            output_path="/private/avatar/outputs/incomplete.mp4",
        )
    with pytest.raises(AvatarDomainError, match="vídeo de saída"):
        store.transition(missing_output["id"], status="completed", progress=100)

    assert store.get(missing_progress["id"])["status"] == "processing"
    assert store.get(missing_output["id"])["status"] == "processing"


def test_cancellation_cancels_queued_and_marks_active_generation(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    queued = _create_generation(store, idempotency_key="queued")
    processing = _create_generation(store, idempotency_key="processing")
    encoding = _create_generation(store, idempotency_key="encoding")
    store.claim(processing["id"])
    store.claim(encoding["id"])
    store.transition(encoding["id"], status="encoding", progress=70)

    cancelled = store.request_cancellation(queued["id"])
    marked_processing = store.request_cancellation(processing["id"])
    marked_encoding = store.request_cancellation(encoding["id"])

    assert cancelled["status"] == "cancelled"
    assert cancelled["cancellation_requested_at"].endswith("Z")
    assert cancelled["completed_at"].endswith("Z")
    assert marked_processing["status"] == "processing"
    assert marked_processing["cancellation_requested_at"].endswith("Z")
    assert marked_encoding["status"] == "encoding"
    assert marked_encoding["cancellation_requested_at"].endswith("Z")


def test_appends_and_lists_sanitized_generation_events(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)

    first = store.append_event(
        generation["id"],
        level="info",
        stage="validating",
        message="  Imagem   validada.  ",
        details={"duration_ms": 15},
    )
    store.claim(generation["id"])
    store.transition(generation["id"], status="encoding", progress=40)
    second = store.append_event(
        generation["id"], level="error", stage="provider", message="Falha controlada."
    )

    assert first["message"] == "Imagem validada."
    assert first["status"] == "queued"
    assert first["progress"] is None
    assert first["details"] == {"duration_ms": 15}
    assert second["id"] > first["id"]
    assert second["status"] == "encoding"
    assert second["progress"] == 40
    assert store.list_events(generation["id"]) == [first, second]
    assert json.loads(first["details_json"]) == {"duration_ms": 15}


def test_transitions_and_appends_the_resulting_snapshot_in_one_transaction(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)
    store.claim(generation["id"])

    transitioned, event = store.transition_with_event(
        generation["id"],
        status="encoding",
        progress=40,
        event_level="info",
        event_stage="inference",
        event_message="Frames gerados.",
        event_details={"duration_ms": 120},
    )

    assert transitioned["status"] == "encoding"
    assert transitioned["progress"] == 40
    assert event["status"] == "encoding"
    assert event["progress"] == 40
    assert event["message"] == "Frames gerados."
    assert event["details"] == {"duration_ms": 120}
    assert store.list_events(generation["id"]) == [event]


def test_transition_with_event_rolls_back_state_when_event_is_invalid(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generation = _create_generation(store)
    store.claim(generation["id"])

    with pytest.raises(ValueError, match="Nível"):
        store.transition_with_event(
            generation["id"],
            status="failed",
            progress=20,
            error_code="AVATAR_PROVIDER_FAILED",
            error_message="Falha controlada.",
            event_level="debug",
            event_stage="provider",
            event_message="Falha controlada.",
        )

    unchanged = store.get(generation["id"])
    assert unchanged["status"] == "processing"
    assert unchanged["progress"] is None
    assert unchanged["error_code"] is None
    assert unchanged["error_message"] is None
    assert store.list_events(generation["id"]) == []


def test_recovers_pending_ids_in_fifo_order_without_rewriting_state(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    queued = _create_generation(store, idempotency_key="queued")
    processing = _create_generation(store, idempotency_key="processing")
    completed = _create_generation(store, idempotency_key="completed")
    store.claim(processing["id"])
    store.claim(completed["id"])
    store.transition(
        completed["id"],
        status="completed",
        progress=100,
        output_path="/private/avatar/outputs/completed.mp4",
    )

    recovered_ids = store.recover_pending()

    assert recovered_ids == [queued["id"], processing["id"]]
    assert store.get(processing["id"])["status"] == "processing"


def test_lists_every_due_cleanup_candidate_until_cleanup_is_marked(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    generations = [
        _create_generation(
            store,
            idempotency_key=f"expired-{index}",
            expires_at="2026-01-01T00:00:00.000Z",
        )
        for index in range(3)
    ]
    for generation in generations:
        store.claim(generation["id"])
        store.transition(
            generation["id"],
            status="completed",
            progress=100,
            output_path=f"/private/avatar/outputs/{generation['id']}.mp4",
        )

    due = store.list_due_cleanup("2026-01-02T00:00:00.000Z")
    store.transition(generations[0]["id"], status="expired", progress=100)
    store.mark_cleanup_completed(generations[0]["id"])
    remaining = store.list_due_cleanup("2026-01-02T00:00:00.000Z")

    assert {item["id"] for item in due} == {item["id"] for item in generations}
    assert generations[0]["id"] not in {item["id"] for item in remaining}
    assert len(remaining) == 2


def test_missing_generation_operations_raise_clear_key_error(tmp_path) -> None:
    from myvoice.avatar.store import AvatarStore

    store = AvatarStore(tmp_path / "myvoice.sqlite3")
    store.initialize()

    with pytest.raises(KeyError, match="Geração de avatar não encontrada"):
        store.transition("missing", status="processing")
    with pytest.raises(KeyError, match="Geração de avatar não encontrada"):
        store.request_cancellation("missing")
