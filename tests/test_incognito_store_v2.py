"""Unit tests for Incognito Mode V2 schema migration, CRUD, and additive restore."""

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from app.services.incognito_store import (
    INCOGNITO_SCHEMA_VERSION,
    IncognitoStore,
    IncognitoStoreError,
    normalize_canonical_ids,
    validate_timezone,
)


def _create_v1_store(db_path: Path, *, coverage: str = "complete") -> None:
    """Create a realistic schema v1 incognito.db with existing pause & decision rows."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as connection:
        connection.executescript(
            f"""
            CREATE TABLE pauses (
                pause_id TEXT PRIMARY KEY,
                scope TEXT NOT NULL CHECK (scope IN ('global', 'personal')),
                owner_id TEXT,
                started_at REAL NOT NULL,
                expires_at REAL,
                resumed_at REAL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE session_decisions (
                decision_id TEXT PRIMARY KEY,
                identity_key TEXT UNIQUE,
                owner_id TEXT,
                source_service TEXT NOT NULL,
                server_instance_id TEXT,
                upstream_account_id TEXT,
                playback_session_id TEXT,
                player_id TEXT,
                native_item_id TEXT,
                upstream_event_id TEXT,
                identity_confidence TEXT NOT NULL,
                media_type TEXT,
                canonical_ids TEXT NOT NULL DEFAULT '{{}}',
                season_number INTEGER,
                episode_number INTEGER,
                started_at REAL,
                ended_at REAL,
                decision TEXT NOT NULL,
                reason_code TEXT NOT NULL,
                source_event_ids TEXT NOT NULL DEFAULT '[]',
                created_at REAL NOT NULL,
                updated_at REAL NOT NULL
            );
            CREATE TABLE store_meta (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            INSERT INTO store_meta(key, value) VALUES ('protection_coverage', '{coverage}');
            INSERT INTO pauses VALUES ('p1', 'global', NULL, 100.0, 200.0, NULL, 100.0);
            INSERT INTO session_decisions VALUES (
                'd1', 'k1', 'alice', 'plex', 'srv1', 'acc1', 'sess1', 'ply1', 'item1', 'evt1',
                'confirmed', 'movie', '{{"imdb":"tt0133093"}}', NULL, NULL, 110.0, 150.0,
                'private', 'active_pause', '["evt1"]', 110.0, 150.0
            );
            PRAGMA user_version = 1;
            """
        )


def test_fresh_v2_store_sets_schema_version_and_private_permissions(tmp_path: Path) -> None:
    db_path = tmp_path / "incognito.db"
    store = IncognitoStore(db_path)
    assert store.available
    assert store.coverage_complete
    assert db_path.stat().st_mode & 0o777 == 0o600
    marker = db_path.with_name(f".{db_path.name}.initialized")
    assert marker.stat().st_mode & 0o777 == 0o600
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (INCOGNITO_SCHEMA_VERSION,)
        tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    assert {"pauses", "session_decisions", "store_meta", "exclusion_rules", "pause_schedules"}.issubset(tables)


@pytest.mark.parametrize("coverage", ["complete", "incomplete"])
def test_v1_to_v2_migration_preserves_existing_rows_and_coverage(tmp_path: Path, coverage: str) -> None:
    db_path = tmp_path / "incognito.db"
    _create_v1_store(db_path, coverage=coverage)

    store = IncognitoStore(db_path)
    assert store.available
    assert store.coverage_complete is (coverage == "complete")
    assert len(store.rows("pauses")) == 1
    assert store.rows("pauses")[0]["pause_id"] == "p1"
    assert len(store.rows("session_decisions")) == 1
    assert store.rows("session_decisions")[0]["decision_id"] == "d1"
    assert store.rows("exclusion_rules") == []
    assert store.rows("pause_schedules") == []
    with sqlite3.connect(db_path) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (INCOGNITO_SCHEMA_VERSION,)


@pytest.mark.parametrize("future_version", [3, 99])
def test_future_schema_version_fails_closed(tmp_path: Path, future_version: int) -> None:
    db_path = tmp_path / "future.db"
    with sqlite3.connect(db_path) as connection:
        connection.execute(f"PRAGMA user_version = {future_version}")
    store = IncognitoStore(db_path)
    assert not store.available
    with pytest.raises(IncognitoStoreError):
        store.list_exclusion_rules()


def test_corrupt_v1_store_missing_meta_fails_closed(tmp_path: Path) -> None:
    db_path = tmp_path / "broken_v1.db"
    _create_v1_store(db_path)
    with sqlite3.connect(db_path) as connection:
        connection.execute("DELETE FROM store_meta WHERE key='protection_coverage'")
    store = IncognitoStore(db_path)
    assert not store.available


def test_normalize_canonical_ids_and_timezone_validation() -> None:
    assert normalize_canonical_ids({"TMDB": 603, "imdb": " tt0133093 ", "tvdb": ""}) == {
        "imdb": "tt0133093",
        "tmdb": "603",
    }
    with pytest.raises(ValueError):
        normalize_canonical_ids({})
    with pytest.raises(ValueError):
        normalize_canonical_ids({"unknown": "123"})
    with pytest.raises(ValueError):
        normalize_canonical_ids({"tmdb": True})

    assert validate_timezone("America/Los_Angeles") == "America/Los_Angeles"
    assert validate_timezone("UTC") == "UTC"
    with pytest.raises(ValueError):
        validate_timezone("Not/A_Timezone")
    with pytest.raises(ValueError):
        validate_timezone("")


def test_exclusion_rule_crud_and_validation(tmp_path: Path) -> None:
    store = IncognitoStore(tmp_path / "incognito.db")

    movie = store.create_exclusion_rule(
        "global",
        None,
        "movie",
        {"IMDB": "tt0133093", "tmdb": 603},
        label="Example Movie (1999)",
        now=1000.0,
    )
    assert movie["rule_id"].startswith("inc_rule_")
    assert movie["canonical_ids"] == {"imdb": "tt0133093", "tmdb": "603"}
    assert movie["active"] is True
    assert movie["owner_username"] == ""

    series = store.create_exclusion_rule(
        "personal",
        "Alice",
        "series",
        {"tvdb": 12345},
        label="Example Show",
        now=1001.0,
    )
    assert series["owner_username"] == "alice"

    ep = store.create_exclusion_rule(
        "personal",
        "alice",
        "episode",
        {"tvdb": 12345},
        season=2,
        episode=5,
        label="Example Episode",
        now=1002.0,
    )
    assert ep["season"] == 2 and ep["episode"] == 5

    # Invalid inputs rejected
    with pytest.raises(ValueError):
        store.create_exclusion_rule("global", "bob", "movie", {"tmdb": 1}, now=1003.0)
    with pytest.raises(ValueError):
        store.create_exclusion_rule("personal", "", "movie", {"tmdb": 1}, now=1003.0)
    with pytest.raises(ValueError):
        store.create_exclusion_rule("global", None, "episode", {"tvdb": 1}, now=1003.0)
    with pytest.raises(ValueError):
        store.create_exclusion_rule("global", None, "movie", {"tvdb": 1}, season=1, episode=1, now=1003.0)
    with pytest.raises(ValueError):
        store.create_exclusion_rule("global", None, "unknown", {"tvdb": 1}, now=1003.0)

    # Scoped listing
    assert [r["rule_id"] for r in store.list_exclusion_rules(scope="global")] == [movie["rule_id"]]
    assert {r["rule_id"] for r in store.list_exclusion_rules(scope="personal", owner_username="alice")} == {
        series["rule_id"],
        ep["rule_id"],
    }

    # Toggle inactive / active
    off = store.set_exclusion_rule_active(movie["rule_id"], active=False, now=1010.0)
    assert off is not None and off["active"] is False and off["deactivated_at"] == 1010.0
    assert store.list_exclusion_rules(scope="global", include_inactive=False) == []
    assert len(store.list_exclusion_rules(scope="global", include_inactive=True)) == 1
    on = store.set_exclusion_rule_active(movie["rule_id"], active=True, now=1020.0)
    assert on is not None and on["active"] is True and on["deactivated_at"] is None
    assert store.set_exclusion_rule_active("missing", active=False, now=1020.0) is None

    # Delete leaves session_decisions untouched
    with store.transaction() as conn:
        conn.execute(
            """INSERT INTO session_decisions (
                decision_id, identity_key, owner_id, source_service, identity_confidence,
                decision, reason_code, created_at, updated_at
            ) VALUES ('dec-keep', 'key-keep', NULL, 'plex', 'unknown', 'private', 'exclusion_rule', 1000.0, 1000.0)"""
        )
    assert store.delete_exclusion_rule(movie["rule_id"]) is True
    assert store.delete_exclusion_rule(movie["rule_id"]) is False
    assert store.get_exclusion_rule(movie["rule_id"]) is None
    assert len(store.rows("session_decisions")) == 1


def test_pause_schedule_crud_and_validation(tmp_path: Path) -> None:
    store = IncognitoStore(tmp_path / "incognito.db")

    sched = store.create_pause_schedule(
        "global",
        None,
        "Late Night",
        days_mask=0b1111100,
        start_minute=22 * 60,
        end_minute=2 * 60,
        timezone_name="America/New_York",
        now=2000.0,
    )
    assert sched["schedule_id"].startswith("inc_sched_")
    assert sched["active"] is True
    assert sched["end_minute"] < sched["start_minute"]

    # Invalid inputs rejected
    with pytest.raises(ValueError):
        store.create_pause_schedule("global", None, "Same", 1, 60, 60, "UTC", now=2001.0)
    with pytest.raises(ValueError):
        store.create_pause_schedule("global", None, "BadDays", 0, 60, 120, "UTC", now=2001.0)
    with pytest.raises(ValueError):
        store.create_pause_schedule("global", None, "BadDaysHigh", 128, 60, 120, "UTC", now=2001.0)
    with pytest.raises(ValueError):
        store.create_pause_schedule("global", None, "BadTZ", 1, 60, 120, "Mars/Olympus", now=2001.0)
    with pytest.raises(ValueError):
        store.create_pause_schedule("global", None, "X" * 65, 1, 60, 120, "UTC", now=2001.0)

    updated = store.update_pause_schedule(
        sched["schedule_id"],
        name="Overnight",
        timezone_name="UTC",
        active=False,
        now=2050.0,
    )
    assert updated is not None
    assert updated["name"] == "Overnight"
    assert updated["timezone"] == "UTC"
    assert updated["active"] is False
    assert updated["updated_at"] == 2050.0
    assert store.list_pause_schedules(scope="global", include_inactive=False) == []
    assert len(store.list_pause_schedules(scope="global", include_inactive=True)) == 1
    assert store.update_pause_schedule("missing", active=True, now=2050.0) is None

    assert store.delete_pause_schedule(sched["schedule_id"]) is True
    assert store.delete_pause_schedule(sched["schedule_id"]) is False


def test_v1_backup_restores_into_v2_without_deleting_local_v2_data(tmp_path: Path) -> None:
    v1_path = tmp_path / "v1_backup.db"
    _create_v1_store(v1_path)
    v1_bytes = v1_path.read_bytes()

    target = IncognitoStore(tmp_path / "target.db")
    rule = target.create_exclusion_rule("global", None, "movie", {"tmdb": 999}, now=500.0)
    sched = target.create_pause_schedule("global", None, "Night", 127, 1320, 120, "UTC", now=500.0)

    target.restore_snapshot(v1_bytes)
    assert any(p["pause_id"] == "p1" for p in target.rows("pauses"))
    assert any(d["decision_id"] == "d1" for d in target.rows("session_decisions"))
    assert target.get_exclusion_rule(rule["rule_id"]) is not None
    assert target.get_pause_schedule(sched["schedule_id"]) is not None


def test_v2_backup_additively_unions_rules_and_schedules(tmp_path: Path) -> None:
    source = IncognitoStore(tmp_path / "source.db")
    shared_rule = source.create_exclusion_rule("global", None, "movie", {"imdb": "tt1111111"}, now=100.0, rule_id="r1")
    source.set_exclusion_rule_active(shared_rule["rule_id"], active=False, now=120.0)
    source_only_rule = source.create_exclusion_rule(
        "personal", "alice", "series", {"tvdb": 42}, now=100.0, rule_id="r2"
    )
    shared_sched = source.create_pause_schedule(
        "global", None, "New Name", 31, 60, 120, "UTC", active=False, now=200.0, schedule_id="s1"
    )
    source_only_sched = source.create_pause_schedule(
        "personal", "alice", "Weekend", 96, 1200, 180, "UTC", active=True, now=150.0, schedule_id="s2"
    )
    snapshot = source.backup_snapshot()

    target = IncognitoStore(tmp_path / "target.db")
    target.create_exclusion_rule("global", None, "movie", {"imdb": "tt1111111"}, now=100.0, rule_id="r1")
    target.create_pause_schedule(
        "global", None, "Old Name", 31, 60, 120, "UTC", active=True, now=100.0, schedule_id="s1"
    )

    target.restore_snapshot(snapshot)
    merged_r1 = target.get_exclusion_rule("r1")
    assert merged_r1 is not None and merged_r1["active"] is True  # additive union keeps active
    assert target.get_exclusion_rule(source_only_rule["rule_id"]) is not None
    merged_s1 = target.get_pause_schedule("s1")
    assert merged_s1 is not None
    assert merged_s1["active"] is True  # additive union keeps active
    assert merged_s1["name"] == shared_sched["name"]  # newer updated_at wins metadata
    assert target.get_pause_schedule(source_only_sched["schedule_id"]) is not None


def test_corrupt_v2_snapshot_fails_atomically(tmp_path: Path) -> None:
    source = IncognitoStore(tmp_path / "source.db")
    source.create_exclusion_rule("global", None, "movie", {"tmdb": 1}, now=100.0, rule_id="r1")
    corrupt_path = tmp_path / "corrupt.db"
    corrupt_path.write_bytes(source.backup_snapshot())
    with closing(sqlite3.connect(corrupt_path)) as conn:
        conn.execute("UPDATE exclusion_rules SET canonical_ids_json=? WHERE rule_id='r1'", (json.dumps({"bad": "1"}),))
        conn.commit()

    target = IncognitoStore(tmp_path / "target.db")
    target.create_exclusion_rule("global", None, "movie", {"tmdb": 2}, now=100.0, rule_id="local")
    before = target.rows("exclusion_rules")
    with pytest.raises(ValueError):
        target.restore_snapshot(corrupt_path.read_bytes())
    assert target.rows("exclusion_rules") == before


def test_exclusion_rule_rejects_overlong_label_and_schedule_updated_at_is_monotonic(tmp_path: Path) -> None:
    store = IncognitoStore(tmp_path / "incognito.db")
    with pytest.raises(ValueError, match="160"):
        store.create_exclusion_rule("global", None, "movie", {"tmdb": 1}, label="A" * 161, now=100.0)

    sched = store.create_pause_schedule("global", None, "Night", 127, 1320, 120, "UTC", now=100.0)
    first = store.update_pause_schedule(sched["schedule_id"], name="Later", now=200.0)
    assert first is not None and first["updated_at"] == 200.0
    second = store.update_pause_schedule(sched["schedule_id"], name="Earlier Clock", now=150.0)
    assert second is not None and second["updated_at"] == 200.0


@pytest.mark.parametrize(
    "sql,params",
    [
        ("UPDATE exclusion_rules SET canonical_ids_json=? WHERE rule_id='r1'", ('{"tmdb": 1}',)),
        ("UPDATE exclusion_rules SET owner_username='Alice' WHERE rule_id='r2'", ()),
        ("UPDATE exclusion_rules SET active=1, deactivated_at=120.0 WHERE rule_id='r1'", ()),
        ("UPDATE exclusion_rules SET label=? WHERE rule_id='r1'", ("X" * 161,)),
        ("UPDATE pause_schedules SET owner_username='Alice' WHERE schedule_id='s1'", ()),
    ],
)
def test_v2_snapshot_validation_rejects_unnormalized_or_inconsistent_rows(
    tmp_path: Path, sql: str, params: tuple[object, ...]
) -> None:
    source = IncognitoStore(tmp_path / "source.db")
    source.create_exclusion_rule("global", None, "movie", {"tmdb": 1}, now=100.0, rule_id="r1")
    source.create_exclusion_rule("personal", "alice", "series", {"tvdb": 2}, now=100.0, rule_id="r2")
    source.create_pause_schedule("personal", "alice", "Night", 127, 1320, 120, "UTC", now=100.0, schedule_id="s1")

    corrupt_path = tmp_path / "corrupt.db"
    corrupt_path.write_bytes(source.backup_snapshot())
    with closing(sqlite3.connect(corrupt_path)) as conn:
        conn.execute(sql, params)
        conn.commit()

    with pytest.raises(ValueError):
        IncognitoStore.read_snapshot(corrupt_path.read_bytes())


def test_migrate_v1_to_v2_is_idempotent_on_already_v2_store(tmp_path: Path) -> None:
    store = IncognitoStore(tmp_path / "incognito.db")
    store.create_exclusion_rule("global", None, "movie", {"tmdb": 42}, now=100.0, rule_id="r1")
    store._migrate_v1_to_v2()
    assert store.get_exclusion_rule("r1") is not None
