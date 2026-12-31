"""Unit tests for the versioned SQLite WAL EventStore service."""

from __future__ import annotations

import json
import os
import sqlite3
import stat
from pathlib import Path

import pytest

from app.services.event_store import EVENTS_SCHEMA_VERSION, EventStore


def _sample_events() -> list[dict[str, object]]:
    return [
        {
            "event_id": "evt-3",
            "timestamp": "2026-12-31T10:00:00Z",
            "user": "Alice",
            "type": "episode",
            "delivery_status": "success",
            "source_type": "stream",
            "title": "Severance S02E01",
        },
        {
            "event_id": "evt-2",
            "timestamp": "2026-12-30T22:00:00Z",
            "user": "Bob",
            "type": "movie",
            "delivery_status": "failed",
            "source_type": "manual_reconcile",
            "title": "Dune: Part Two",
        },
        {
            "event_id": "evt-1",
            "timestamp": "2026-12-29T18:00:00Z",
            "user": "Alice",
            "type": "movie",
            "delivery_status": "success",
            "source_type": "stream",
            "title": "Inception",
        },
    ]


def test_event_store_schema_wal_permissions_and_order(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    store = EventStore(db_path)

    with sqlite3.connect(str(db_path)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        mode = conn.execute("PRAGMA journal_mode").fetchone()[0]
    assert version == EVENTS_SCHEMA_VERSION
    assert str(mode).lower() == "wal"

    if os.name == "posix":
        assert stat.S_IMODE(db_path.stat().st_mode) == 0o600

    sample = _sample_events()
    store.replace_all(sample)
    assert store.has_events() is True
    assert store.count() == 3
    assert [e["event_id"] for e in store.load_events()] == ["evt-3", "evt-2", "evt-1"]
    assert [e["event_id"] for e in store.load_events(limit=2)] == ["evt-3", "evt-2"]


def test_event_store_idempotent_legacy_json_migration(tmp_path: Path) -> None:
    legacy_json = tmp_path / "events.json"
    legacy_json.write_text(json.dumps(_sample_events()), encoding="utf-8")
    db_path = tmp_path / "events.db"

    store = EventStore(db_path, legacy_json_path=legacy_json)
    assert store.count() == 3
    assert [e["event_id"] for e in store.load_events()] == ["evt-3", "evt-2", "evt-1"]

    # Second migration call is a no-op when table is already populated
    assert store.migrate_from_json_if_needed(legacy_json) == 0
    assert store.count() == 3


def test_event_store_indexed_query_and_pagination(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.db")
    store.replace_all(_sample_events())

    rows, total = store.query_events(user="alice", status="success")
    assert total == 2
    assert [r["event_id"] for r in rows] == ["evt-3", "evt-1"]

    paged, paged_total = store.query_events(source_type="stream", limit=1, offset=1)
    assert paged_total == 2
    assert [r["event_id"] for r in paged] == ["evt-1"]

    movies, movie_total = store.query_events(media_type="movie")
    assert movie_total == 2
    assert [r["event_id"] for r in movies] == ["evt-2", "evt-1"]

    offset_only, offset_total = store.query_events(offset=1)
    assert offset_total == 3
    assert [r["event_id"] for r in offset_only] == ["evt-2", "evt-1"]


def test_event_store_refuses_writes_on_future_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "events.db"
    with sqlite3.connect(str(db_path)) as conn:
        conn.execute(f"PRAGMA user_version = {EVENTS_SCHEMA_VERSION + 1}")
        conn.commit()

    store = EventStore(db_path)
    assert store.future_schema_version == EVENTS_SCHEMA_VERSION + 1
    with pytest.raises(RuntimeError, match="newer schema"):
        store.replace_all(_sample_events())


def test_event_store_export_and_restore_roundtrip(tmp_path: Path) -> None:
    store = EventStore(tmp_path / "events.db")
    store.replace_all(_sample_events())
    exported = store.export_json_bytes()

    target = EventStore(tmp_path / "restored.db")
    restored_count = target.restore_from_json_bytes(exported)
    assert restored_count == 3
    assert [e["event_id"] for e in target.load_events()] == ["evt-3", "evt-2", "evt-1"]

    with pytest.raises(ValueError, match="JSON array"):
        target.restore_from_json_bytes(b'{"not": "a list"}')

    target.clear()
    assert target.count() == 0
    assert target.has_events() is False


def test_event_store_migrate_filters_viewing_bypass_rows(tmp_path: Path) -> None:
    legacy_json = tmp_path / "events.json"
    legacy_json.write_text(
        json.dumps(
            [
                {"event_id": "keep-1", "action": "scrobble", "type": "movie", "title": "Dune"},
                {"event_id": "drop-1", "action": "bypassed", "viewing_bypass": True, "type": "movie"},
            ]
        ),
        encoding="utf-8",
    )
    store = EventStore(tmp_path / "events.db", legacy_json_path=legacy_json)
    assert [e["event_id"] for e in store.load_events()] == ["keep-1"]


def test_digest_manager_does_not_fallback_when_incognito_hides_store_rows(tmp_path: Path) -> None:
    from app.services.digest_manager import DigestManager

    legacy_json = tmp_path / "events.json"
    legacy_json.write_text(
        json.dumps(
            [
                {
                    "event_id": "stale-1",
                    "action": "scrobble",
                    "type": "movie",
                    "title": "Stale Movie",
                    "timestamp": "2026-12-31T08:00:00Z",
                }
            ]
        ),
        encoding="utf-8",
    )
    store = EventStore(tmp_path / "events.db")
    store.replace_all(
        [
            {
                "event_id": "priv-1",
                "action": "scrobble",
                "type": "movie",
                "title": "Private Movie",
                "timestamp": "2026-12-31T09:00:00Z",
            }
        ]
    )
    digest = DigestManager(
        events_file=legacy_json,
        clock=lambda: 1798718400.0,
        project_activity=lambda _rows: [],
        event_store=store,
    )
    stats = digest.generate_digest_stats(days=7)
    assert stats["movies_watched"] == 0
    assert stats["total_scrobbles"] == 0


def test_backup_export_includes_events_from_sqlite_only(runtime) -> None:
    import zipfile

    runtime.recent_events.clear()
    runtime.recent_events.append(
        {
            "event_id": "sqlite-only-1",
            "action": "scrobble",
            "type": "movie",
            "title": "SQLite Only Film",
            "timestamp": "2026-12-31T09:00:00Z",
        }
    )
    runtime.save_recent_events()
    if runtime.EVENTS_FILE.exists():
        runtime.EVENTS_FILE.unlink()
    assert not runtime.EVENTS_FILE.exists()
    assert runtime.event_store.has_events()

    backup_bytes, _filename, _media_type = runtime._backup_manager().build_backup_bytes()
    import io

    with zipfile.ZipFile(io.BytesIO(backup_bytes), "r") as zf:
        assert "data/events.json" in zf.namelist()
        archived = json.loads(zf.read("data/events.json").decode("utf-8"))
        assert [row["event_id"] for row in archived] == ["sqlite-only-1"]


@pytest.mark.asyncio
async def test_backup_restore_rejects_future_schema_preflight(runtime) -> None:
    from fastapi import HTTPException

    runtime.event_store._future_schema_version = EVENTS_SCHEMA_VERSION + 2
    try:
        with pytest.raises(HTTPException) as exc_info:
            await runtime._backup_manager().apply_restore(
                {"data/events.json": b"[]"},
                {"data/events.json": runtime.EVENTS_FILE},
                "digest-test",
            )
        assert exc_info.value.status_code == 409
    finally:
        runtime.event_store._future_schema_version = None


@pytest.mark.asyncio
async def test_clear_events_persists_across_reload(runtime, monkeypatch) -> None:
    from tests.helpers import make_async_test_client

    monkeypatch.setattr(runtime.Config, "ALLOW_OPEN_ADMIN", True)
    runtime.recent_events.clear()
    runtime.recent_events.append({"event_id": "to-clear-1", "action": "scrobble", "type": "movie", "title": "Temp"})
    runtime.save_recent_events()
    assert runtime.event_store.count() == 1

    async with make_async_test_client(runtime.app) as client:
        res = await client.post("/api/events/clear")
        assert res.status_code == 200

    assert runtime.event_store.count() == 0
    runtime.reload_recent_events_in_place()
    assert list(runtime.recent_events) == []
