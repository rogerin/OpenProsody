import sqlite3
from importlib.util import find_spec


def test_initializes_local_sqlite_schema(tmp_path) -> None:
    try:
        spec = find_spec("myvoice.store")
    except ModuleNotFoundError:
        spec = None
    assert spec is not None, "the SQLite store module must exist"

    from myvoice.store import SQLiteStore

    database_path = tmp_path / "myvoice.sqlite3"
    SQLiteStore(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            ).fetchall()
        }
        journal_mode = connection.execute("PRAGMA journal_mode").fetchone()[0]

    assert {"voices", "adaptations", "syntheses", "synthesis_events"}.issubset(tables)
    assert journal_mode == "wal"


def test_uses_composite_index_for_voice_history(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    database_path = tmp_path / "myvoice.sqlite3"
    SQLiteStore(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        voice_plan = " ".join(
            str(column)
            for row in connection.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT * FROM syntheses
                WHERE voice_id = ?
                ORDER BY created_at DESC, rowid DESC
                """,
                ("voice-1",),
            )
            for column in row
        )
    assert "idx_syntheses_voice_created" in voice_plan


def test_voice_history_preserves_insertion_order_for_equal_timestamps(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz ordenada",
        transcript="Texto",
        reference_path="/tmp/reference.wav",
        reference_sha256="b" * 64,
        duration_seconds=4.0,
    )
    first = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Primeira",
        spoken_text="Primeira",
        speed=1.0,
        steps=16,
    )
    second = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Segunda",
        spoken_text="Segunda",
        speed=1.0,
        steps=16,
    )
    with sqlite3.connect(store.database_path) as connection:
        connection.execute(
            "UPDATE syntheses SET created_at = ? WHERE id IN (?, ?)",
            ("2026-01-01T00:00:00.000+00:00", first["id"], second["id"]),
        )

    assert [item["id"] for item in store.list_syntheses_for_voice(voice["id"])] == [
        second["id"],
        first["id"],
    ]


def test_uses_composite_index_for_active_voice_jobs(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    database_path = tmp_path / "myvoice.sqlite3"
    SQLiteStore(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        plan = " ".join(
            str(column)
            for row in connection.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT 1 FROM syntheses
                WHERE voice_id = ? AND status IN ('queued', 'processing')
                LIMIT 1
                """,
                ("voice-1",),
            )
            for column in row
        )

    assert "idx_syntheses_voice_status" in plan
    assert "voice_id=? AND status=?" in plan


def test_uses_composite_index_for_global_history(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    database_path = tmp_path / "myvoice.sqlite3"
    SQLiteStore(database_path).initialize()

    with sqlite3.connect(database_path) as connection:
        plan = " ".join(
            str(column)
            for row in connection.execute(
                """
                EXPLAIN QUERY PLAN
                SELECT * FROM syntheses
                ORDER BY created_at DESC, id DESC
                LIMIT 25
                """
            )
            for column in row
        )

    assert "idx_syntheses_history" in plan
    assert "TEMP B-TREE" not in plan


def test_persists_lists_and_deletes_a_voice_profile(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    assert callable(getattr(store, "create_voice", None)), "voice persistence must exist"

    voice = store.create_voice(
        name="Minha voz",
        transcript="Oxente, hoje o dia amanheceu bonito.",
        reference_path=str(tmp_path / "voices" / "reference.wav"),
        reference_sha256="a" * 64,
        duration_seconds=7.25,
    )

    assert voice["id"]
    assert voice["name"] == "Minha voz"
    assert voice["duration_seconds"] == 7.25
    assert voice["consented_at"].endswith("Z")
    assert store.get_voice(voice["id"]) == voice
    assert store.list_voices() == [voice]
    assert store.has_active_syntheses_for_voice(voice["id"]) is False
    assert store.delete_voice(voice["id"]) is True
    assert store.get_voice(voice["id"]) is None
    assert store.delete_voice(voice["id"]) is False


def test_persists_original_and_regionally_adapted_text(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    assert callable(getattr(store, "create_adaptation", None)), "adaptation persistence must exist"

    adaptation = store.create_adaptation(
        state_code="CE",
        original_text="Eu estou muito feliz em receber vocês.",
        adapted_text="Tô feliz demais de receber vocês por aqui.",
        model="deepseek-v4-flash",
    )

    assert adaptation["state_code"] == "CE"
    assert adaptation["original_text"] == "Eu estou muito feliz em receber vocês."
    assert adaptation["adapted_text"] == "Tô feliz demais de receber vocês por aqui."
    assert store.get_adaptation(adaptation["id"]) == adaptation


def test_tracks_a_synthesis_from_queue_to_completion(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz de teste",
        transcript="Uma fala de referência.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="b" * 64,
        duration_seconds=6.0,
    )
    adaptation = store.create_adaptation(
        state_code="CE",
        original_text="Estou chegando agora.",
        adapted_text="Tô chegando agora.",
        model="deepseek-v4-flash",
    )
    assert callable(getattr(store, "create_synthesis", None)), "job persistence must exist"

    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=adaptation["id"],
        state_code="CE",
        original_text="Estou chegando agora.",
        spoken_text="Tô chegando agora.",
        speed=1.0,
        steps=32,
    )

    assert synthesis["status"] == "queued"
    assert synthesis["output_path"] is None
    processing = store.update_synthesis_status(synthesis["id"], status="processing")
    assert processing["status"] == "processing"
    completed = store.update_synthesis_status(
        synthesis["id"],
        status="completed",
        output_path=str(tmp_path / "result.wav"),
    )
    assert completed["status"] == "completed"
    assert completed["output_path"].endswith("result.wav")
    assert store.get_synthesis(synthesis["id"]) == completed
    assert store.list_syntheses(limit=10) == [completed]
    assert store.has_active_syntheses_for_voice(voice["id"]) is False


def test_detects_active_syntheses_for_a_voice(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz ativa",
        transcript="Minha transcrição.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="a" * 64,
        duration_seconds=4.0,
    )
    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code="CE",
        original_text="Estou aqui.",
        spoken_text="Tô aqui.",
        speed=1.0,
        steps=16,
    )

    assert store.has_active_syntheses_for_voice(voice["id"]) is True
    store.update_synthesis_status(synthesis["id"], status="completed")
    assert store.has_active_syntheses_for_voice(voice["id"]) is False


def test_persists_ordered_private_progress_events_for_a_synthesis(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz",
        transcript="Transcrição.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="9" * 64,
        duration_seconds=5.0,
    )
    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code="CE",
        original_text="Texto original.",
        spoken_text="Texto falado.",
        speed=1.0,
        steps=16,
    )

    assert callable(getattr(store, "append_synthesis_event", None))
    first = store.append_synthesis_event(
        synthesis["id"], level="info", message="A leitura entrou na fila local."
    )
    second = store.append_synthesis_event(
        synthesis["id"], level="error", message="O modelo avisou de uma falha."
    )

    assert first["synthesis_id"] == synthesis["id"]
    assert first["level"] == "info"
    assert second["id"] > first["id"]
    assert store.list_synthesis_events(synthesis["id"]) == [first, second]


def test_recovers_queued_and_interrupted_jobs_after_restart(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz",
        transcript="Transcrição.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="d" * 64,
        duration_seconds=5.0,
    )
    first = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Primeiro",
        spoken_text="Primeiro",
        speed=1.0,
        steps=16,
    )
    second = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Segundo",
        spoken_text="Segundo",
        speed=1.0,
        steps=16,
    )
    store.update_synthesis_status(second["id"], status="processing")
    assert callable(getattr(store, "recover_pending_syntheses", None)), (
        "pending job recovery must exist"
    )

    recovered_ids = store.recover_pending_syntheses()

    assert recovered_ids == [first["id"], second["id"]]
    assert store.get_synthesis(second["id"])["status"] == "queued"


def test_only_one_worker_can_claim_a_queued_synthesis(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz",
        transcript="Transcrição.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="1" * 64,
        duration_seconds=5.0,
    )
    synthesis = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Texto",
        spoken_text="Texto",
        speed=1.0,
        steps=16,
    )
    assert callable(getattr(store, "claim_synthesis", None)), "atomic job claiming must exist"

    first_claim = store.claim_synthesis(synthesis["id"])
    second_claim = store.claim_synthesis(synthesis["id"])

    assert first_claim["status"] == "processing"
    assert second_claim is None


def test_refuses_to_delete_a_voice_with_active_jobs_and_lists_its_full_history(tmp_path) -> None:
    from myvoice.store import SQLiteStore

    store = SQLiteStore(tmp_path / "myvoice.sqlite3")
    store.initialize()
    voice = store.create_voice(
        name="Voz",
        transcript="Transcrição.",
        reference_path=str(tmp_path / "reference.wav"),
        reference_sha256="2" * 64,
        duration_seconds=5.0,
    )
    first = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Um",
        spoken_text="Um",
        speed=1.0,
        steps=16,
    )
    second = store.create_synthesis(
        voice_id=voice["id"],
        adaptation_id=None,
        state_code=None,
        original_text="Dois",
        spoken_text="Dois",
        speed=1.0,
        steps=16,
    )
    assert callable(getattr(store, "list_syntheses_for_voice", None)), (
        "voice-specific history lookup must exist"
    )

    assert {item["id"] for item in store.list_syntheses_for_voice(voice["id"])} == {
        first["id"],
        second["id"],
    }
    assert store.delete_voice(voice["id"]) is False
    assert store.get_voice(voice["id"]) is not None
