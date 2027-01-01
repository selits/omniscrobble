"""Incognito I1 pause, identity, persistence, and restoration contracts."""

from __future__ import annotations

import io
import json
import os
import sqlite3
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Event

import pytest

from app.operations import (
    EndpointReference,
    HistoryItem,
    HistoryWrite,
    MediaIdentity,
    OperationContext,
    OperationIdentity,
    OperationOrigin,
    OperationProvenance,
    OperationTiming,
    ProviderIdentifier,
)
from app.plex_parser import ParsedMedia
from app.services.incognito_manager import IncognitoManager, PlaybackSessionIdentity
from app.services.operation_conversion import saved_observation_context, source_facts_from_media
from app.services.retained_activity import ACTIVITY_SESSION_KEY, visible_activity_json


class FakeClock:
    def __init__(self, now: float = 1_800_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now


@pytest.fixture
def incognito(tmp_path: Path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    manager = IncognitoManager(IncognitoStore(tmp_path / "incognito.db"), clock=clock)
    return manager, clock


def identity(session: str = "play-session", **values) -> PlaybackSessionIdentity:
    return PlaybackSessionIdentity(
        source_service="jellyfin",
        server_instance_id="server-a",
        upstream_account_id="account-a",
        playback_session_id=session,
        **values,
    )


def test_saved_media_check_uses_one_snapshot_during_concurrent_pause(incognito, monkeypatch):
    manager, _ = incognito
    original_read = manager._saved_exclusions
    media = MediaIdentity(media_type="movie", ids=(ProviderIdentifier("tmdb", "42"),))

    def read_exclusions(connection):
        manager.activate_pause("global")
        return original_read(connection)

    monkeypatch.setattr(manager, "_saved_exclusions", read_exclusions)
    assert manager.allows_saved_media(media)
    assert not manager.allows_saved_media(media)


def test_incognito_disclosure_checks_do_not_open_write_transactions(incognito, monkeypatch):
    manager, clock = incognito
    media = ParsedMedia(event="media.play", username="viewer", media_type="episode", title="A viewing")
    manager.decide_viewing(identity(), owner_id=None, started_at=clock.now - 1)

    def reject_write():
        pytest.fail("Read-only Incognito check attempted a write transaction")

    monkeypatch.setattr(manager.store, "transaction", reject_write)
    assert manager.active_pauses() == ()
    assert manager.get_decision(identity()).decision == "allowed"
    assert manager.allows_active_playback(media, clock.now)
    assert manager.list_exclusions() == ()
    assert manager.allows_operation(None)
    assert manager.allows_saved_media(media)
    assert not manager.allows_manual_history_override(media)
    assert manager.allows_anime_progress(media, {})
    event = {"action": "scrobble", "title": "A viewing"}
    assert manager.visible_activity([event]) == [event]
    assert manager.log_disclosure()(clock.now)


def test_default_state_allows_viewing_and_persists_minimal_provider_identity(incognito):
    manager, clock = incognito
    result = manager.decide_viewing(
        identity(),
        owner_id="local-user-a",
        started_at=clock.now - 20,
        ended_at=clock.now - 1,
        media_type="episode",
        canonical_ids={"tmdb": 42, "title": "must-not-be-stored", "path": "/private/file.mkv"},
        season_number=2,
        episode_number=3,
        source_event_ids=("webhook-event-1",),
    )

    assert result.decision == "allowed"
    assert result.canonical_ids == (("tmdb", "42"),)
    assert result.reason_code == "no_matching_pause"
    stored_bytes = manager.store.db_path.read_bytes()
    assert b"must-not-be-stored" not in stored_bytes
    assert b"/private/file.mkv" not in stored_bytes
    assert os.stat(manager.store.db_path).st_mode & 0o777 == 0o600


def test_timed_pause_uses_half_open_interval_and_keeps_decision_after_expiry(incognito):
    manager, clock = incognito
    pause = manager.activate_pause("personal", "local-user-a", duration_seconds=60)
    assert pause.active_at(clock.now)
    assert not pause.active_at(clock.now + 60)

    result = manager.decide_viewing(
        identity(), owner_id="local-user-a", started_at=clock.now - 1, ended_at=clock.now + 1
    )
    assert result.decision == "private"
    clock.now += 61
    assert manager.active_pauses("local-user-a") == ()
    repeated = manager.decide_viewing(
        identity(), owner_id="local-user-a", started_at=clock.now - 62, ended_at=clock.now - 60
    )
    assert repeated.decision == "private"
    assert len(manager.store.rows("session_decisions")) == 1


def test_saved_history_stays_held_after_resume_but_allows_a_later_rewatch(incognito):
    manager, clock = incognito
    manager.activate_pause("global", None, duration_seconds=60)
    manager.decide_viewing(
        identity(),
        owner_id="local-user-a",
        started_at=clock.now + 10,
        ended_at=clock.now + 20,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    clock.now += 61
    film = ParsedMedia(event="reconciliation", username="", media_type="movie", title="Film", ids={"tmdb": 42})

    assert not manager.allows_saved_media(film, clock.now - 45)
    assert not manager.allows_saved_media(film)
    coarse_day = datetime.fromtimestamp(clock.now - 45, timezone.utc).date().isoformat()
    assert not manager.allows_saved_media(film, coarse_day)
    unidentified = film.model_copy(update={"ids": {}})
    assert not manager.allows_saved_media(unidentified, clock.now + 30)
    assert manager.allows_saved_media(film, clock.now + 30)


def test_saved_history_holds_when_catalog_namespaces_cannot_be_compared(incognito):
    manager, clock = incognito
    manager.activate_pause("global", None, duration_seconds=60)
    manager.decide_viewing(
        identity(),
        owner_id="local-user-a",
        started_at=clock.now + 10,
        ended_at=clock.now + 20,
        media_type="movie",
        canonical_ids={"tmdb": 42},
    )
    clock.now += 61

    disjoint = ParsedMedia(
        event="manual.scrobble", username="admin", media_type="movie", title="Film", ids={"imdb": "tt0042"}
    )
    different_comparable = disjoint.model_copy(update={"ids": {"tmdb": 43}})

    assert not manager.allows_saved_media(disjoint, clock.now + 30)
    assert manager.allows_saved_media(different_comparable, clock.now + 30)


@pytest.mark.parametrize("protected_type", ["series", "episode"])
def test_saved_exclusions_compare_series_scope_before_catalog_namespaces(incognito, protected_type):
    manager, clock = incognito
    manager.activate_pause("global", duration_seconds=60)
    ids = {"tvdb": 10} if protected_type == "series" else {"tmdb": 20, "series:tvdb": 10}
    manager.decide_viewing(
        identity(), owner_id=None, started_at=clock.now, media_type=protected_type, canonical_ids=ids
    )
    clock.now += 61
    show = MediaIdentity(media_type="show", ids=(ProviderIdentifier("tvdb", "10"),))
    episode = MediaIdentity(media_type="episode", series_ids=(ProviderIdentifier("tvdb", "10"),))
    movie = MediaIdentity(media_type="movie", ids=(ProviderIdentifier("imdb", "tt100"),))
    other_show = MediaIdentity(media_type="show", ids=(ProviderIdentifier("tvdb", "11"),))

    assert not manager.allows_saved_media(show)
    assert manager.allows_saved_media(movie)
    assert manager.allows_saved_media(other_show)
    if protected_type == "series":
        assert not manager.allows_saved_media(episode)


def test_activation_marks_running_session_private_and_resume_does_not_unmark_it(incognito):
    manager, clock = incognito
    session = identity()
    assert manager.decide_viewing(session, owner_id="local-user-a", started_at=clock.now - 10).decision == "allowed"

    manager.activate_pause("global")
    decision = manager.get_decision(session)
    assert decision is not None and decision.decision == "private"
    assert manager.resume_pause("global")
    assert manager.get_decision(session).decision == "private"
    assert manager.close_viewing(session, clock.now + 5)
    assert manager.get_decision(session).ended_at == clock.now + 5


@pytest.mark.parametrize("has_start", [True, False])
def test_zero_length_pause_does_not_hold_new_or_restored_viewings(incognito, tmp_path, has_start):
    from app.services.incognito_store import IncognitoStore

    manager, clock = incognito
    manager.activate_pause("global")
    assert manager.resume_pause("global")
    started_at = clock.now - 10 if has_start else None
    clock.now += 10
    session = identity()
    assert manager.decide_viewing(session, owner_id=None, started_at=started_at).decision == "allowed"
    media = ParsedMedia(event="media.play", username="viewer", media_type="movie", title="Current viewing")
    assert manager.allows_active_playback(media, first_observed_at=clock.now - 20)
    event = {"action": "scrobble", "title": "Playback without a timestamp"}
    assert manager.visible_activity([event]) == [event]

    target = IncognitoManager(IncognitoStore(tmp_path / "target.db"), clock=clock)
    local_session = identity("local-only")
    assert target.decide_viewing(local_session, owner_id=None, started_at=started_at).decision == "allowed"
    target.store.restore_snapshot(manager.store.backup_snapshot())
    assert target.get_decision(session).decision == "allowed"
    assert target.get_decision(local_session).decision == "allowed"


def test_personal_and_global_pauses_are_isolated_and_global_pause_is_additive(incognito):
    manager, clock = incognito
    manager.activate_pause("personal", "local-user-a")
    assert (
        manager.decide_viewing(identity("alice-session"), owner_id="local-user-a", started_at=clock.now).decision
        == "private"
    )
    assert (
        manager.decide_viewing(identity("bob-session"), owner_id="local-user-b", started_at=clock.now).decision
        == "allowed"
    )

    manager.activate_pause("global")
    assert {pause.scope for pause in manager.active_pauses("local-user-b")} == {"global"}
    assert (
        manager.decide_viewing(identity("bob-session-2"), owner_id="local-user-b", started_at=clock.now).decision
        == "private"
    )
    assert manager.resume_pause("global")
    personal_pauses = manager.active_pauses("local-user-a")
    assert len(personal_pauses) == 1
    assert personal_pauses[0].scope == "personal"


def test_personal_pause_decisions_survive_restore_expiry_and_resume(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    source_path = tmp_path / "source.db"
    source = IncognitoManager(IncognitoStore(source_path), clock=clock)
    source.activate_pause("personal", "member-a", duration_seconds=10)
    private_session = identity("member-a-private-session")
    private_decision = source.decide_viewing(private_session, owner_id="member-a", started_at=clock.now - 1)
    other_session = identity("member-b-eligible-session")
    assert source.decide_viewing(other_session, owner_id="member-b", started_at=clock.now).decision == "allowed"
    snapshot = source.store.backup_snapshot()

    restored = IncognitoManager(IncognitoStore(tmp_path / "restored.db"), clock=clock)
    restored.store.restore_snapshot(snapshot)
    assert restored.active_pauses("member-a")[0].scope == "personal"
    assert restored.get_decision(private_session).decision == "private"
    assert restored.get_decision(other_session).decision == "allowed"

    clock.now += 11
    assert restored.active_pauses("member-a") == ()
    assert restored.get_decision(private_session).decision == "private"
    assert (
        restored.decide_viewing(identity("member-a-later-session"), owner_id="member-a", started_at=clock.now).decision
        == "allowed"
    )
    restored.activate_pause("personal", "member-a", duration_seconds=60)
    assert restored.resume_pause("personal", "member-a") is True
    assert restored.get_decision(private_session).decision == private_decision.decision == "private"


def test_missing_session_identity_during_pause_is_held_as_ambiguous_and_sticky(incognito):
    manager, clock = incognito
    manager.activate_pause("personal", "local-user-a")
    candidate = PlaybackSessionIdentity(
        "plex",
        "server-a",
        "account-a",
        player_id="plex-player-uuid",
        native_item_id="rating-key-42",
        upstream_event_id="event-7",
    )
    result = manager.decide_viewing(candidate, owner_id="local-user-a", started_at=clock.now)
    assert result.decision == "ambiguous"
    assert result.identity_confidence == "possible"
    manager.resume_pause("personal", "local-user-a")
    assert manager.decide_viewing(candidate, owner_id="local-user-a", started_at=clock.now).decision == "ambiguous"


def test_plex_candidate_identity_keeps_concurrent_players_separate(incognito):
    manager, clock = incognito
    manager.activate_pause("personal", "local-user-a")
    first_player = PlaybackSessionIdentity(
        "plex", "plex-server", "plex-account", player_id="player-one", native_item_id="rating-key"
    )
    second_player = PlaybackSessionIdentity(
        "plex", "plex-server", "plex-account", player_id="player-two", native_item_id="rating-key"
    )

    first = manager.decide_viewing(first_player, owner_id="local-user-a", started_at=clock.now)
    second = manager.decide_viewing(second_player, owner_id="local-user-a", started_at=clock.now)
    assert first.decision == second.decision == "ambiguous"
    assert first.decision_id != second.decision_id
    assert len(manager.list_exclusions("local-user-a")) == 2


def test_possible_plex_match_requires_explicit_private_skip(incognito):
    manager, clock = incognito
    candidate = PlaybackSessionIdentity(
        "plex", "plex-server", "plex-account", player_id="player-one", native_item_id="rating-key"
    )
    decision = manager.decide_viewing(candidate, owner_id="local-user-a", started_at=clock.now)
    assert decision.identity_confidence == "possible"
    assert not manager.skip_session(decision.decision_id)
    assert manager.skip_session(decision.decision_id, allow_possible_plex_match=True)
    assert manager.get_decision(candidate).decision == "private"


def test_restart_duplicate_and_late_webhook_retain_private_decision(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    path = tmp_path / "incognito.db"
    manager = IncognitoManager(IncognitoStore(path), clock=clock)
    manager.activate_pause("global", duration_seconds=2)
    session = identity()
    original = manager.decide_viewing(session, owner_id="local-user-a", started_at=clock.now - 1)
    clock.now += 5

    restarted = IncognitoManager(IncognitoStore(path), clock=clock)
    late = restarted.decide_viewing(session, owner_id="local-user-a", started_at=clock.now - 6)
    assert late.decision_id == original.decision_id
    assert late.decision == "private"
    assert len(restarted.list_exclusions("local-user-a")) == 1


def test_personal_pause_with_unknown_owner_holds_possible_matching_viewing(incognito):
    manager, clock = incognito
    manager.activate_pause("personal", "local-user-a")
    result = manager.decide_viewing(identity(), owner_id=None, started_at=clock.now)
    assert result.decision == "ambiguous"


def test_saved_operation_without_source_session_keeps_pause_hold_after_resume(incognito):
    manager, clock = incognito
    context = OperationContext(
        identity=OperationIdentity(operation_id="queued-operation-a"),
        action="sync_history",
        payload=HistoryWrite((HistoryItem(MediaIdentity("movie", ids=(ProviderIdentifier("tmdb", "42"),))),)),
        source=EndpointReference("plex"),
        timing=OperationTiming(queued_at=clock.now),
        provenance=OperationProvenance(OperationOrigin.QUEUE, "media.scrobble"),
    )
    manager.activate_pause("global")

    assert not manager.allows_operation(context)
    assert manager.resume_pause("global")
    assert not manager.allows_operation(context)
    decisions = manager.store.rows("session_decisions")
    assert len(decisions) == 1
    assert decisions[0]["decision"] == "ambiguous"


def test_restore_unions_protection_and_rejects_invalid_snapshot_without_mutation(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    first = IncognitoManager(IncognitoStore(tmp_path / "first.db"), clock=clock)
    first.activate_pause("global")
    snapshot = first.store.backup_snapshot()
    assert snapshot is not None

    # A stale backup's private decision must upgrade a conflicting allow row.
    session = identity()
    first.decide_viewing(session, owner_id="local-user-b", started_at=clock.now)
    private_copy = first.store.backup_snapshot()
    assert private_copy is not None

    second = IncognitoManager(IncognitoStore(tmp_path / "second.db"), clock=clock)
    second.decide_viewing(session, owner_id="local-user-b", started_at=clock.now)
    second.store.restore_snapshot(private_copy)
    assert second.get_decision(session).decision == "private"

    second.activate_pause("personal", "local-user-b")
    second.store.restore_snapshot(snapshot)
    scopes = {row["scope"] for row in second.store.rows("pauses")}
    assert scopes == {"global", "personal"}

    before = second.store.rows("pauses")
    with pytest.raises(ValueError, match="failed validation"):
        second.store.restore_snapshot(b"not a sqlite database")
    assert second.store.rows("pauses") == before


def test_restore_applies_imported_pause_to_local_only_sessions(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    source = IncognitoManager(IncognitoStore(tmp_path / "source.db"), clock=clock)
    target = IncognitoManager(IncognitoStore(tmp_path / "target.db"), clock=clock)
    source.activate_pause("personal", "member-a", duration_seconds=30)
    for session, owner, start, end in (
        ("overlapping", "member-a", clock.now + 10, None),
        ("earlier", "member-a", clock.now - 30, clock.now),
        ("later", "member-a", clock.now + 30, None),
        ("other-owner", "member-b", clock.now + 10, None),
    ):
        decision = target.decide_viewing(identity(session), owner_id=owner, started_at=start, ended_at=end)
        assert decision.decision == "allowed"

    target.store.restore_snapshot(source.store.backup_snapshot())

    assert target.get_decision(identity("overlapping")).reason_code == "restored_pause_overlap"
    assert target.get_decision(identity("overlapping")).decision == "ambiguous"
    for session in ("earlier", "later", "other-owner"):
        assert target.get_decision(identity(session)).decision == "allowed"


@pytest.mark.parametrize(
    ("field", "value"), [("canonical_ids", "{}!"), ("source_event_ids", "{}"), ("upstream_account_id", None)]
)
def test_restore_preview_rejects_invalid_protection_rows(tmp_path, field, value):
    from app.services.incognito_store import IncognitoStore

    source = IncognitoManager(IncognitoStore(tmp_path / "source.db"), clock=FakeClock())
    source.decide_viewing(identity(), owner_id=None, started_at=1)
    with sqlite3.connect(source.store.db_path) as connection:
        connection.execute(f"UPDATE session_decisions SET {field}=?", (value,))
    with pytest.raises(ValueError, match="failed validation"):
        IncognitoStore.read_snapshot(source.store.backup_snapshot())


def test_restore_preserves_earliest_start_and_keeps_colliding_decisions(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    source = IncognitoManager(IncognitoStore(tmp_path / "source.db"), clock=clock)
    target = IncognitoManager(IncognitoStore(tmp_path / "target.db"), clock=clock)
    common, incoming = identity("common"), identity("incoming")
    existing = target.decide_viewing(common, owner_id=None, started_at=20)
    source.decide_viewing(common, owner_id=None, started_at=5, ended_at=15)
    protected = source.decide_viewing(incoming, owner_id=None, started_at=10)
    assert source.skip_session(protected.decision_id)
    with sqlite3.connect(source.store.db_path) as connection:
        connection.execute(
            "UPDATE session_decisions SET decision_id=? WHERE decision_id=?",
            (existing.decision_id, protected.decision_id),
        )

    snapshot = source.store.backup_snapshot()
    for _ in range(2):
        target.store.restore_snapshot(snapshot)
        merged = target.get_decision(common)
        assert merged.started_at == 5
        assert merged.ended_at is None
        restored = target.get_decision(incoming)
        assert restored.decision == "private"
        assert restored.decision_id != existing.decision_id
        assert len(target.store.rows("session_decisions")) == 2


def test_restore_keeps_reused_session_items_and_activity_references_separate(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    source = IncognitoManager(IncognitoStore(tmp_path / "source.db"), clock=clock)
    target = IncognitoManager(IncognitoStore(tmp_path / "target.db"), clock=clock)
    first = identity(native_item_id="first-item")
    second = identity(native_item_id="second-item")
    target.decide_viewing(first, owner_id=None, started_at=clock.now)
    source_second = source.decide_viewing(second, owner_id=None, started_at=clock.now)
    assert source.skip_session(source_second.decision_id)
    source.decide_viewing(first, owner_id=None, started_at=clock.now)

    keys = target.store.restore_snapshot(source.store.backup_snapshot())

    assert target.get_decision(first).decision == "allowed"
    assert target.get_decision(second).decision == "private"
    assert len(keys) == 2
    original_key, _ = second.key_and_confidence()
    activity = json.dumps([{"event": "media.play", ACTIVITY_SESSION_KEY: original_key}]).encode()
    projected = visible_activity_json(activity, target.visible_activity, session_keys=keys)
    assert json.loads(projected) == []


def test_legacy_restore_without_incognito_file_preserves_current_protection(tmp_path):
    from app.services.incognito_store import IncognitoStore

    manager = IncognitoManager(IncognitoStore(tmp_path / "incognito.db"), clock=FakeClock())
    manager.activate_pause("global")
    old_snapshot = manager.store.backup_snapshot()
    assert old_snapshot is not None
    restored = IncognitoManager(IncognitoStore(tmp_path / "restored.db"), clock=FakeClock())
    restored.store.restore_snapshot(old_snapshot)
    protected_before = restored.store.rows("pauses")
    # A legacy archive without data/incognito.db performs no store operation.
    assert restored.store.rows("pauses") == protected_before


def test_zero_version_store_migrates_and_future_version_fails_closed(tmp_path):
    from app.services.incognito_store import INCOGNITO_SCHEMA_VERSION, IncognitoStore, IncognitoStoreError

    legacy = tmp_path / "legacy.db"
    with sqlite3.connect(legacy) as connection:
        connection.execute("PRAGMA user_version=0")
    migrated = IncognitoStore(legacy)
    assert migrated.available
    with sqlite3.connect(legacy) as connection:
        assert connection.execute("PRAGMA user_version").fetchone() == (INCOGNITO_SCHEMA_VERSION,)

    future = tmp_path / "future.db"
    with sqlite3.connect(future) as connection:
        connection.execute("PRAGMA user_version=99")
    unsupported = IncognitoManager(IncognitoStore(future), clock=FakeClock())
    assert not unsupported.available
    with pytest.raises(IncognitoStoreError):
        unsupported.decide_viewing(identity(), owner_id="local-user-a", started_at=1)


def test_corrupt_or_unavailable_store_never_returns_an_allow_decision(tmp_path):
    from app.services.incognito_store import IncognitoStore, IncognitoStoreError

    path = tmp_path / "corrupt.db"
    path.write_bytes(b"not a sqlite database")
    manager = IncognitoManager(IncognitoStore(path), clock=FakeClock())
    assert not manager.available
    with pytest.raises(IncognitoStoreError):
        manager.decide_viewing(identity(), owner_id="local-user-a", started_at=1)


@pytest.mark.parametrize("replacement", ["missing", "empty"])
def test_restart_keeps_an_initialized_store_held_until_original_is_recovered(incognito, tmp_path, replacement):
    from app.services.incognito_store import IncognitoStore, IncognitoStoreError

    manager, clock = incognito
    pause = manager.activate_pause("global")
    session = identity("held-session")
    assert manager.decide_viewing(session, owner_id=None, started_at=clock.now).decision == "private"
    path = manager.store.db_path
    marker = path.with_name(f".{path.name}.initialized")
    assert marker.is_file()
    assert marker.stat().st_mode & 0o777 == 0o600
    retained = tmp_path / "retained-protection.db"
    path.rename(retained)
    if replacement == "empty":
        path.touch()

    restarted = IncognitoManager(IncognitoStore(path), clock=clock)
    assert restarted.global_status().coverage == "unavailable"
    assert restarted.global_status().viewing_held
    with pytest.raises(IncognitoStoreError):
        restarted.decide_viewing(session, owner_id=None, started_at=clock.now)
    assert marker.is_file()
    if replacement == "missing":
        assert not path.exists()
    else:
        assert path.read_bytes() == b""

    retained.replace(path)
    recovered = IncognitoManager(IncognitoStore(path), clock=clock)
    assert recovered.global_status().pause == pause
    assert recovered.decide_viewing(session, owner_id=None, started_at=clock.now).decision == "private"


def test_existing_versioned_protection_is_marked_without_resetting_coverage(incognito):
    from app.services.incognito_store import IncognitoStore

    manager, clock = incognito
    path = manager.store.db_path
    marker = path.with_name(f".{path.name}.initialized")
    manager.mark_restore_incomplete()
    marker.unlink()

    upgraded = IncognitoManager(IncognitoStore(path), clock=clock)
    assert upgraded.global_status().coverage == "incomplete"
    assert marker.is_file()

    # A previously versioned store cannot silently turn missing protection metadata into complete coverage.
    with sqlite3.connect(path) as connection:
        connection.execute("DELETE FROM store_meta WHERE key='protection_coverage'")
    restarted = IncognitoManager(IncognitoStore(path), clock=clock)
    assert restarted.global_status().coverage == "unavailable"
    with sqlite3.connect(path) as connection:
        assert connection.execute("SELECT value FROM store_meta WHERE key='protection_coverage'").fetchone() is None


def test_concurrent_pause_updates_serialize_without_losing_intervals(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    path = tmp_path / "incognito.db"
    managers = [IncognitoManager(IncognitoStore(path), clock=clock) for _ in range(4)]
    with ThreadPoolExecutor(max_workers=len(managers)) as executor:
        pauses = list(executor.map(lambda pair: pair[1].activate_pause("global"), enumerate(managers)))
    assert len({pause.pause_id for pause in pauses}) == len(managers)
    rows = managers[0].store.rows("pauses")
    assert len(rows) == len(managers)
    assert sum(row["resumed_at"] is None for row in rows) == 1


def test_pause_timestamp_uses_write_order_when_requests_arrive_out_of_order(incognito, monkeypatch):
    from app.services.incognito_store import IncognitoStore

    manager, clock = incognito
    first_waiting = Event()
    second_committed = Event()
    transaction = manager.store.transaction
    second_manager = IncognitoManager(IncognitoStore(manager.store.db_path), clock=clock)

    @contextmanager
    def delay_first_transaction():
        first_waiting.set()
        assert second_committed.wait(5)
        with transaction() as connection:
            yield connection

    monkeypatch.setattr(manager.store, "transaction", delay_first_transaction)
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(manager.activate_pause, "global", duration_seconds=60)
        try:
            assert first_waiting.wait(5)
            clock.now += 1
            second = second_manager.activate_pause("global")
            clock.now += 1
        finally:
            second_committed.set()
        first = pending.result(timeout=5)

    pauses = {row["pause_id"]: row for row in manager.store.rows("pauses")}
    assert pauses[second.pause_id]["resumed_at"] == first.started_at == clock.now
    assert first.expires_at == clock.now + 60
    assert pauses[first.pause_id]["resumed_at"] is None


@pytest.mark.asyncio
async def test_application_backup_includes_and_unions_incognito_store(runtime):
    from unittest.mock import patch

    from tests.helpers import make_async_test_client

    runtime.incognito_mgr.activate_pause("global")
    client = make_async_test_client(runtime.app)
    with patch.object(runtime.Config, "WEBHOOK_SECRET", "incognito-backup-secret"):
        client.headers["x-webhook-secret"] = "incognito-backup-secret"
        backup = await client.get("/api/backup")
        assert backup.status_code == 200
        with zipfile.ZipFile(io.BytesIO(backup.content)) as archive:
            assert "data/incognito.db" in archive.namelist()
            assert archive.read("data/incognito.db").startswith(b"SQLite format 3")

        runtime.incognito_mgr.activate_pause("personal", "local-owner-b")
        restored = await client.post(
            "/api/restore", files={"backup_file": ("incognito.zip", backup.content, "application/zip")}
        )
        assert restored.status_code == 200, restored.text
        scopes = {row["scope"] for row in runtime.incognito_mgr.store.rows("pauses")}
        assert scopes == {"global", "personal"}

        previously_allowed = identity("legacy-allowed-session")
        assert (
            runtime.incognito_mgr.decide_viewing(
                previously_allowed, owner_id="local-owner-c", started_at=1, ended_at=2
            ).decision
            == "allowed"
        )

        legacy = io.BytesIO()
        with zipfile.ZipFile(legacy, "w") as archive:
            archive.writestr("data/settings.json", json.dumps({"version": 1}))
        preview = await client.post(
            "/api/restore/preview", files={"backup_file": ("legacy.zip", legacy.getvalue(), "application/zip")}
        )
        assert preview.status_code == 200
        assert preview.json()["categories"]["Incognito protection"]["preserve"] == ["data/incognito.db"]
        assert any("viewing writes will be held" in warning for warning in preview.json()["warnings"])

        legacy_restore = await client.post(
            "/api/restore", files={"backup_file": ("legacy.zip", legacy.getvalue(), "application/zip")}
        )
        assert legacy_restore.status_code == 200, legacy_restore.text
        assert {row["scope"] for row in runtime.incognito_mgr.store.rows("pauses")} == {"global", "personal"}
        assert not runtime.incognito_mgr.coverage_complete
        complete_preview = await client.post(
            "/api/restore/preview",
            files={"backup_file": ("incognito.zip", backup.content, "application/zip")},
        )
        assert complete_preview.status_code == 200
        assert any(
            "Restoring a backup will keep the hold" in warning for warning in complete_preview.json()["warnings"]
        )
        upgraded = runtime.incognito_mgr.get_decision(previously_allowed)
        assert upgraded is not None
        assert upgraded.decision == "ambiguous"
        assert upgraded.reason_code == "restore_coverage_incomplete"
        held = runtime.incognito_mgr.decide_viewing(
            identity("new-legacy-session"), owner_id="local-owner-c", started_at=1
        )
        assert held.decision == "ambiguous"
        assert held.reason_code == "restore_coverage_incomplete"

        incomplete_backup = await client.get("/api/backup")
        assert incomplete_backup.status_code == 200
        incomplete_preview = await client.post(
            "/api/restore/preview",
            files={"backup_file": ("incomplete.zip", incomplete_backup.content, "application/zip")},
        )
        assert incomplete_preview.status_code == 200
        assert incomplete_preview.json()["categories"]["Incognito protection"] == {
            "replace": [],
            "preserve": [],
            "merge": ["data/incognito.db"],
        }
        assert any("incomplete protection coverage" in warning for warning in incomplete_preview.json()["warnings"])

        invalid = io.BytesIO()
        with zipfile.ZipFile(invalid, "w") as archive:
            archive.writestr("data/incognito.db", b"invalid database")
        for endpoint in ("/api/restore/preview", "/api/restore"):
            response = await client.post(
                endpoint, files={"backup_file": ("invalid.zip", invalid.getvalue(), "application/zip")}
            )
            assert response.status_code == 400
            assert "Incognito protection backup failed validation." in response.json()["detail"]
        assert {row["scope"] for row in runtime.incognito_mgr.store.rows("pauses")} == {"global", "personal"}


def test_dashboard_media_bindings_resolve_only_a_unique_enabled_owner(tmp_path):
    from app.services.dashboard_auth_manager import DashboardAuthManager

    auth = DashboardAuthManager(tmp_path / "accounts.json")
    auth.create_account("member-one", "synthetic-password")
    auth.create_account("member-two", "synthetic-password")
    auth.bind_media_account("member-one", "jellyfin", "server-1", "user-1")

    assert auth.resolve_media_owner("jellyfin", "server-1", "user-1") == "member-one"
    assert auth.resolve_media_owner("jellyfin", "server-1", "other-user") is None
    binding_status = auth.get_media_bindings("member-one")
    assert len(binding_status) == 1
    assert binding_status[0]["server"] == "jellyfin"
    assert binding_status[0]["verified_at"] == auth.get_account("member-one")["updated_at"]
    assert "user-1" not in str(auth.get_media_bindings("member-one"))
    assert auth.unbind_media_account("member-one", "jellyfin") is True
    assert auth.resolve_media_owner("jellyfin", "server-1", "user-1") is None


def test_personal_pause_follows_local_owner_when_media_binding_moves(tmp_path):
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    auth = DashboardAuthManager(tmp_path / "accounts.json", clock=clock)
    auth.create_account("member-one", "synthetic-password")
    auth.create_account("member-two", "synthetic-password")
    auth.bind_media_account("member-one", "jellyfin", "server-1", "upstream-user")
    manager = IncognitoManager(
        IncognitoStore(tmp_path / "incognito.db"), clock=clock, owner_resolver=auth.resolve_media_owner
    )
    manager.activate_pause("personal", "member-one")

    assert (
        manager.decide_viewing(
            identity("before-transfer"),
            owner_id=auth.resolve_media_owner("jellyfin", "server-1", "upstream-user"),
            started_at=clock.now,
        ).decision
        == "private"
    )

    assert auth.unbind_media_account("member-one", "jellyfin")
    auth.bind_media_account("member-two", "jellyfin", "server-1", "upstream-user")
    transferred_owner = auth.resolve_media_owner("jellyfin", "server-1", "upstream-user")
    assert transferred_owner == "member-two"
    assert (
        manager.decide_viewing(identity("after-transfer"), owner_id=transferred_owner, started_at=clock.now).decision
        == "allowed"
    )

    auth.bind_media_account("member-one", "jellyfin", "server-2", "another-upstream-user")
    reassigned_owner = auth.resolve_media_owner("jellyfin", "server-2", "another-upstream-user")
    assert reassigned_owner == "member-one"
    assert (
        manager.decide_viewing(identity("after-relink"), owner_id=reassigned_owner, started_at=clock.now).decision
        == "private"
    )


@pytest.mark.parametrize("pause_before_transfer", [False, True])
def test_existing_session_is_held_when_binding_moves_to_a_paused_owner(tmp_path, pause_before_transfer):
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    auth = DashboardAuthManager(tmp_path / "accounts.json", clock=clock)
    auth.create_account("first-owner", "synthetic-password")
    auth.create_account("new-owner", "synthetic-password")
    auth.bind_media_account("first-owner", "jellyfin", "server-a", "account-a")
    path = tmp_path / "incognito.db"
    manager = IncognitoManager(IncognitoStore(path), clock=clock, owner_resolver=auth.resolve_media_owner)
    session = identity(native_item_id="fixture-item")
    assert manager.decide_viewing(session, owner_id="first-owner", started_at=clock.now).decision == "allowed"

    clock.now += 10
    if pause_before_transfer:
        manager.activate_pause("personal", "new-owner")
        assert manager.get_decision(session).decision == "allowed"
    assert auth.unbind_media_account("first-owner", "jellyfin")
    auth.bind_media_account("new-owner", "jellyfin", "server-a", "account-a")
    if not pause_before_transfer:
        manager.activate_pause("personal", "new-owner")
        assert manager.get_decision(session).decision == "private"

    restarted = IncognitoManager(IncognitoStore(path), clock=clock, owner_resolver=auth.resolve_media_owner)
    media = ParsedMedia(
        event="media.stop",
        username="fixture-profile",
        media_type="movie",
        title="Fixture film",
        server_type="jellyfin",
        rating_key="fixture-item",
        raw_payload={
            "NotificationType": "PlaybackStop",
            "ServerId": "server-a",
            "UserId": "account-a",
            "PlaySessionId": "play-session",
        },
    )
    context = saved_observation_context(media, source_facts_from_media(media))
    assert not restarted.allows_operation(context)
    assert restarted.resume_pause("personal", "new-owner")
    assert not restarted.allows_operation(context)


def test_completed_plex_watch_survives_later_pause_without_log_blackout_and_holds_replay_during_pause(incognito):
    manager, clock = incognito
    day1 = clock.now
    base_raw = {
        "Account": {"id": "7", "title": "viewer"},
        "Server": {"uuid": "plex-server"},
        "Player": {"uuid": "living-room-tv"},
    }

    def plex_media(event: str, *, live: bool = True) -> ParsedMedia:
        media = ParsedMedia(
            event=event,
            username="viewer",
            media_type="movie",
            title="Fixture film",
            server_type="plex",
            rating_key="rk-1",
            ids={"tmdb": 42},
            view_offset_ms=0 if event == "media.play" else 5_400_000,
            raw_payload={"event": event, **base_raw},
        )
        media._live_webhook = live
        return media

    # Day 1: Plex movie starts, scrobbles, and stops cleanly.
    assert manager.allows_operation(
        saved_observation_context(plex_media("media.play"), source_facts_from_media(plex_media("media.play")))
    )
    clock.now += 5_400
    stop_media = plex_media("media.stop")
    assert manager.allows_operation(saved_observation_context(stop_media, source_facts_from_media(stop_media)))
    plex_id = PlaybackSessionIdentity("plex", "plex-server", "7", player_id="living-room-tv", native_item_id="rk-1")
    stopped = manager.get_decision(plex_id)
    assert stopped is not None and stopped.decision == "allowed" and stopped.ended_at == clock.now

    # Day 30: Global pause activates; Day 1 watch and Day 15 logs stay intact.
    day15 = day1 + 15 * 86_400
    clock.now = day1 + 30 * 86_400
    manager.activate_pause("global", duration_seconds=1800)
    still_allowed = manager.get_decision(plex_id)
    assert still_allowed is not None and still_allowed.decision == "allowed"
    day1_event = {
        "event": "media.scrobble",
        "timestamp": datetime.fromtimestamp(day1 + 5_400, timezone.utc).isoformat(),
        "media_payload": {"media_type": "movie", "ids": {"tmdb": 42}},
    }
    assert manager.visible_activity([day1_event]) == [day1_event]
    assert manager.log_disclosure()(datetime.fromtimestamp(day15, timezone.utc).isoformat())

    # Rewatching the same film on the same player during the Day 30 pause is held
    # without retroactively blacking out Day 15 logs.
    replay_during_pause = plex_media("media.play")
    assert not manager.allows_operation(
        saved_observation_context(replay_during_pause, source_facts_from_media(replay_during_pause))
    )
    assert manager.log_disclosure()(datetime.fromtimestamp(day15, timezone.utc).isoformat())


def test_completed_plex_watch_can_rewatch_after_pause_resumes(incognito):
    manager, clock = incognito
    base_raw = {
        "Account": {"id": "7", "title": "viewer"},
        "Server": {"uuid": "plex-server"},
        "Player": {"uuid": "living-room-tv"},
    }

    def plex_media(event: str) -> ParsedMedia:
        media = ParsedMedia(
            event=event,
            username="viewer",
            media_type="movie",
            title="Fixture film",
            server_type="plex",
            rating_key="rk-2",
            ids={"tmdb": 99},
            view_offset_ms=0 if event == "media.play" else 5_400_000,
            raw_payload={"event": event, **base_raw},
        )
        media._live_webhook = True
        return media

    play = plex_media("media.play")
    assert manager.allows_operation(saved_observation_context(play, source_facts_from_media(play)))
    clock.now += 100
    stop = plex_media("media.stop")
    assert manager.allows_operation(saved_observation_context(stop, source_facts_from_media(stop)))

    clock.now += 1_000
    manager.activate_pause("global", duration_seconds=60)
    clock.now += 120
    rewatch = plex_media("media.play")
    assert manager.allows_operation(saved_observation_context(rewatch, source_facts_from_media(rewatch)))
    plex_id = PlaybackSessionIdentity("plex", "plex-server", "7", player_id="living-room-tv", native_item_id="rk-2")
    reopened = manager.get_decision(plex_id)
    assert reopened is not None and reopened.decision == "allowed" and reopened.ended_at is None


def test_dormant_unclosed_session_caps_log_disclosure_span(incognito):
    manager, clock = incognito
    day1 = clock.now
    dormant = identity("dropped-stop")
    assert manager.decide_viewing(dormant, owner_id=None, started_at=day1).decision == "allowed"

    # 30 days later, a pause sweeps the unclosed session; Day 15 logs stay visible.
    day15 = day1 + 15 * 86_400
    clock.now = day1 + 30 * 86_400
    manager.activate_pause("global", duration_seconds=60)
    permits = manager.log_disclosure()
    assert not permits(datetime.fromtimestamp(day1 + 60, timezone.utc).isoformat())
    assert permits(datetime.fromtimestamp(day15, timezone.utc).isoformat())
    assert not permits(datetime.fromtimestamp(clock.now + 10, timezone.utc).isoformat())


def test_restore_preserves_longer_closed_pause_interval(tmp_path):
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    store_a = IncognitoStore(tmp_path / "a.db")
    manager_a = IncognitoManager(store_a, clock=clock)
    pause = manager_a.activate_pause("global")
    clock.now += 60
    assert manager_a.resume_pause("global")
    shorter_snapshot = store_a.backup_snapshot()

    # Simulate a branched copy whose same pause resumed later.
    store_b = IncognitoStore(tmp_path / "b.db")
    store_b.restore_snapshot(shorter_snapshot)
    with store_b.transaction() as connection:
        connection.execute(
            "UPDATE pauses SET resumed_at=?, updated_at=? WHERE pause_id=?",
            (pause.started_at + 180, pause.started_at + 180, pause.pause_id),
        )
    longer_snapshot = store_b.backup_snapshot()

    store_a.restore_snapshot(longer_snapshot)
    merged = store_a.rows("pauses")[0]
    assert merged["resumed_at"] == pause.started_at + 180


def test_plex_reopen_refreshes_owner_and_handles_mid_movie_resume(tmp_path):
    from app.services.dashboard_auth_manager import DashboardAuthManager
    from app.services.incognito_store import IncognitoStore

    clock = FakeClock()
    auth = DashboardAuthManager(tmp_path / "accounts.json", clock=clock)
    auth.create_account("member-a", "synthetic-password")
    manager = IncognitoManager(
        IncognitoStore(tmp_path / "incognito.db"), clock=clock, owner_resolver=auth.resolve_media_owner
    )
    base_raw = {
        "Account": {"id": "7", "title": "viewer"},
        "Server": {"uuid": "plex-server"},
        "Player": {"uuid": "living-room-tv"},
    }

    def plex_event(event: str, *, offset_ms: int) -> ParsedMedia:
        media = ParsedMedia(
            event=event,
            username="viewer",
            media_type="movie",
            title="Fixture film",
            server_type="plex",
            rating_key="rk-resume",
            ids={"tmdb": 77},
            view_offset_ms=offset_ms,
            raw_payload={"event": event, **base_raw},
        )
        media._live_webhook = True
        return media

    play = plex_event("media.play", offset_ms=0)
    assert manager.allows_operation(saved_observation_context(play, source_facts_from_media(play)))
    clock.now += 100
    stop = plex_event("media.stop", offset_ms=1_800_000)
    assert manager.allows_operation(saved_observation_context(stop, source_facts_from_media(stop)))
    plex_id = PlaybackSessionIdentity(
        "plex", "plex-server", "7", player_id="living-room-tv", native_item_id="rk-resume"
    )
    closed = manager.get_decision(plex_id)
    assert closed is not None and closed.ended_at == clock.now and closed.owner_id is None

    # Duplicate stop keeps the session closed.
    clock.now += 5
    dup_stop = plex_event("media.stop", offset_ms=1_800_000)
    assert manager.allows_operation(saved_observation_context(dup_stop, source_facts_from_media(dup_stop)))
    assert manager.get_decision(plex_id).ended_at == closed.ended_at

    # Link the Plex account, then resume mid-movie (offset > 5000ms -> observed_start is None).
    auth.bind_media_account("member-a", "plex", "plex-server", "7")
    clock.now += 60
    resume = plex_event("media.play", offset_ms=1_800_000)
    assert manager.allows_operation(saved_observation_context(resume, source_facts_from_media(resume)))
    reopened = manager.get_decision(plex_id)
    assert reopened is not None and reopened.decision == "allowed"
    assert reopened.ended_at is None
    assert reopened.owner_id == "member-a"


def test_private_watch_does_not_hide_older_disjoint_catalog_entry(incognito):
    manager, clock = incognito
    clock.now = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    manager.activate_pause("global")
    manager.decide_viewing(
        identity("private-tmdb-session"),
        owner_id=None,
        started_at=clock.now,
        ended_at=clock.now + 5400,
        media_type="movie",
        canonical_ids={"tmdb": 999},
    )
    clock.now += 7200
    manager.resume_pause("global")

    imdb_only = MediaIdentity(media_type="movie", ids=(ProviderIdentifier("imdb", "tt0000123"),))
    # Months earlier: non-overlapping dates rule out a match despite disjoint catalog IDs.
    assert manager.allows_saved_media(imdb_only, "2026-06-01")
    # Exact timestamp strictly before started_at also rules out a match.
    before_start = datetime(2026, 12, 6, 11, 0, 0, tzinfo=timezone.utc).timestamp()
    assert manager.allows_saved_media(imdb_only, before_start)
    # Same coarse day or overlapping timestamp stays held when namespaces are disjoint.
    assert not manager.allows_saved_media(imdb_only, "2026-12-06")
    during_session = datetime(2026, 12, 6, 12, 30, 0, tzinfo=timezone.utc).timestamp()
    assert not manager.allows_saved_media(imdb_only, during_session)


def test_reopened_closed_sessions_bound_started_at_to_pause_start(incognito):
    manager, clock = incognito
    clock.now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=timezone.utc).timestamp()

    # 1. Plex (possible) watch closes on June 1.
    plex_raw = {
        "Account": {"id": "7", "title": "viewer"},
        "Server": {"uuid": "plex-server"},
        "Player": {"uuid": "tv-1"},
    }
    plex_play = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Fixture film",
        server_type="plex",
        rating_key="rk-plex",
        ids={"tmdb": 401},
        raw_payload={"event": "media.play", **plex_raw},
    )
    plex_play._live_webhook = True
    plex_stop = plex_play.model_copy(update={"event": "media.stop", "raw_payload": {"event": "media.stop", **plex_raw}})
    assert manager.allows_operation(saved_observation_context(plex_play, source_facts_from_media(plex_play)))
    clock.now += 1200
    assert manager.allows_operation(saved_observation_context(plex_stop, source_facts_from_media(plex_stop)))

    # 2. Jellyfin (confirmed) watch also closes on June 1.
    jf_start = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Fixture film 2",
        server_type="jellyfin",
        rating_key="jf-item",
        ids={"tmdb": 402},
        raw_payload={
            "NotificationType": "PlaybackStart",
            "UtcTimestamp": "2026-06-01T12:00:00Z",
            "ServerId": "jf-srv",
            "UserId": "jf-acct",
            "PlaySessionId": "jf-reused",
        },
    )
    jf_stop = jf_start.model_copy(
        update={
            "event": "media.scrobble",
            "raw_payload": {
                **jf_start.raw_payload,
                "NotificationType": "PlaybackStop",
                "UtcTimestamp": "2026-06-01T12:20:00Z",
            },
        }
    )
    assert manager.allows_operation(saved_observation_context(jf_start, source_facts_from_media(jf_start)))
    assert manager.allows_operation(saved_observation_context(jf_stop, source_facts_from_media(jf_stop)))

    # Two weeks later, activate a pause and reuse both closed sessions without explicit start timestamps.
    pause_start = datetime(2026, 6, 15, 12, 0, 0, tzinfo=timezone.utc).timestamp()
    clock.now = pause_start
    manager.activate_pause("global")
    clock.now = pause_start + 300
    assert not manager.allows_operation(saved_observation_context(plex_play, source_facts_from_media(plex_play)))
    later_jf_stop = jf_stop.model_copy(
        update={
            "raw_payload": {
                **jf_stop.raw_payload,
                "UtcTimestamp": "2026-06-15T12:05:00Z",
            }
        }
    )
    assert not manager.allows_operation(
        saved_observation_context(later_jf_stop, source_facts_from_media(later_jf_stop))
    )

    clock.now = pause_start + 600
    manager.resume_pause("global")

    # Both reopened decisions must bound started_at to pause_start, preserving June 1 history and intervening logs.
    plex_decision = manager.get_decision(
        PlaybackSessionIdentity("plex", "plex-server", "7", player_id="tv-1", native_item_id="rk-plex")
    )
    jf_decision = manager.get_decision(
        PlaybackSessionIdentity("jellyfin", "jf-srv", "jf-acct", "jf-reused", native_item_id="jf-item")
    )
    assert plex_decision is not None and plex_decision.started_at == pause_start
    assert jf_decision is not None and jf_decision.started_at == pause_start
    log_filter = manager.log_disclosure()
    assert log_filter("2026-06-10T12:00:00+00:00")
    assert not log_filter("2026-06-15T12:03:00+00:00")
    assert manager.allows_saved_media(
        MediaIdentity(media_type="movie", ids=(ProviderIdentifier("tmdb", "401"),)), "2026-06-01"
    )


def test_permits_operation_readonly_blocks_reused_closed_confirmed_session_after_close(incognito):
    manager, clock = incognito
    clock.now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    start_media = ParsedMedia(
        event="media.play",
        username="viewer",
        media_type="movie",
        title="Fixture film",
        server_type="jellyfin",
        rating_key="item-1",
        ids={"tmdb": 555},
        raw_payload={
            "NotificationType": "PlaybackStart",
            "UtcTimestamp": "2026-06-01T10:00:00Z",
            "ServerId": "srv",
            "UserId": "acct",
            "PlaySessionId": "sess-1",
        },
    )
    stop_media = start_media.model_copy(
        update={
            "event": "media.scrobble",
            "raw_payload": {
                **start_media.raw_payload,
                "NotificationType": "PlaybackStop",
                "UtcTimestamp": "2026-06-01T10:30:00Z",
            },
        }
    )
    assert manager.allows_operation(saved_observation_context(start_media, source_facts_from_media(start_media)))
    clock.now = datetime(2026, 6, 1, 10, 30, 0, tzinfo=timezone.utc).timestamp()
    assert manager.allows_operation(saved_observation_context(stop_media, source_facts_from_media(stop_media)))

    clock.now = datetime(2026, 6, 1, 11, 0, 0, tzinfo=timezone.utc).timestamp()
    manager.activate_pause("global")

    # Earlier allowed viewing remains permitted on read-only check.
    assert manager.permits_operation_readonly(
        saved_observation_context(start_media, source_facts_from_media(start_media))
    )

    # Reused session ID after close during pause is rejected by read-only check without mutating SQLite.
    reused_start = start_media.model_copy(
        update={"raw_payload": {**start_media.raw_payload, "UtcTimestamp": "2026-06-01T11:05:00Z"}}
    )
    reused_stop = stop_media.model_copy(
        update={"raw_payload": {**stop_media.raw_payload, "UtcTimestamp": "2026-06-01T11:30:00Z"}}
    )
    assert not manager.permits_operation_readonly(
        saved_observation_context(reused_start, source_facts_from_media(reused_start))
    )
    assert not manager.permits_operation_readonly(
        saved_observation_context(reused_stop, source_facts_from_media(reused_stop))
    )


def test_visible_activity_uses_series_ids_for_episodes_against_series_exclusion(incognito):
    manager, clock = incognito
    clock.now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    manager.activate_pause("global")
    manager.decide_viewing(
        identity("private-series"),
        owner_id=None,
        started_at=clock.now,
        ended_at=clock.now + 1800,
        media_type="series",
        canonical_ids={"tmdb": 100},
    )
    clock.now += 3600
    manager.resume_pause("global")

    unrelated_ep = {
        "event_id": "ep-1",
        "event": "media.scrobble",
        "timestamp": "2026-06-01T12:00:00+00:00",
        "media_payload": {
            "media_type": "episode",
            "ids": {"tmdb": 9001},
            "series_ids": {"tmdb": 200},
            "season": 1,
            "episode": 1,
        },
    }
    same_series_ep = {
        **unrelated_ep,
        "event_id": "ep-2",
        "media_payload": {
            "media_type": "episode",
            "ids": {"tmdb": 9002},
            "series_ids": {"tmdb": 100},
            "season": 1,
            "episode": 2,
        },
    }
    visible = manager.visible_activity([unrelated_ep, same_series_ep])
    assert [row["event_id"] for row in visible] == ["ep-1"]


def test_unverified_completion_stays_held_after_pause_resumes(incognito):
    manager, clock = incognito
    clock.now = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    manager.activate_pause("global")
    clock.now = datetime(2026, 6, 1, 10, 30, 0, tzinfo=timezone.utc).timestamp()
    manager.resume_pause("global")
    assert manager.list_exclusions() == ()

    clock.now = datetime(2026, 6, 1, 10, 35, 0, tzinfo=timezone.utc).timestamp()
    unverified = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Standalone Film",
        ids={"tmdb": 701},
    )
    ctx_no_time = saved_observation_context(unverified, source_facts_from_media(unverified))
    assert not manager.allows_operation(ctx_no_time)

    # Untrustworthy future timestamp must also stay held.
    future_facts = {**source_facts_from_media(unverified), "occurred_at": "2026-06-01T12:00:00Z"}
    assert not manager.allows_operation(saved_observation_context(unverified, future_facts))

    # A trustworthy timestamp strictly after the pause ended is allowed.
    after_facts = {**source_facts_from_media(unverified), "occurred_at": "2026-06-01T10:34:00Z"}
    assert manager.allows_operation(saved_observation_context(unverified, after_facts))


def test_reopen_closed_confirmed_decision_handles_clock_skew_and_merges_canonical_ids(incognito):
    manager, clock = incognito
    t0 = datetime(2026, 6, 1, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    clock.now = t0
    sid = PlaybackSessionIdentity("jellyfin", "srv", "acct", "skew-sess", native_item_id="item-skew")
    # Initial watch recorded with empty canonical_ids and closed at t0.
    first = manager.decide_viewing(sid, owner_id=None, started_at=t0 - 600, ended_at=t0, media_type="movie")
    assert first.decision == "allowed" and first.canonical_ids == ()

    # Pause starts at t0 + 600; host clock is skewed behind explicit_end (t0 + 900).
    clock.now = t0 + 600
    manager.activate_pause("global")
    clock.now = t0 + 300  # Host clock behind pause_start and explicit_end.
    reopened = manager.decide_viewing(
        sid,
        owner_id=None,
        started_at=None,
        ended_at=clock.now,
        explicit_end=t0 + 900,
        media_type="movie",
        canonical_ids={"tmdb": 888},
    )
    assert reopened.decision == "ambiguous"
    assert reopened.started_at is not None and reopened.ended_at is not None
    assert reopened.started_at <= reopened.ended_at
    assert ("tmdb", "888") in reopened.canonical_ids


def test_saved_series_exclusion_matches_episode_show_ids_and_allows_other_series(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("global", None, duration_seconds=60)
    saved = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "series-priv-1", player_id="Player"),
        owner_id="owner",
        started_at=t0,
        ended_at=t0 + 100,
        media_type="series",
        canonical_ids={"tvdb": "371980"},
    )
    assert saved.decision == "private"
    clock.now = t0 + 101
    # Timestamp inside the excluded session (t0..t0+100) but strictly after the 60s pause expired
    probe_ts = t0 + 70

    matching_ep = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        show_title="Private Show",
        season=1,
        episode=1,
        ids={},
        show_ids={"tvdb": "371980"},
    )
    other_ep = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        show_title="Public Show",
        season=1,
        episode=1,
        ids={},
        show_ids={"tvdb": "111222"},
    )
    unknown_ep = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        show_title="Unknown Show",
        season=1,
        episode=1,
        ids={},
        show_ids={},
    )
    assert not manager.allows_saved_media(matching_ep, probe_ts)
    assert manager.allows_saved_media(other_ep, probe_ts)
    assert not manager.allows_saved_media(unknown_ep, probe_ts)


def test_saved_episode_series_id_exclusion_matches_same_episode_and_allows_other(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("global", None, duration_seconds=60)
    saved = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ep-priv-1", player_id="Player"),
        owner_id="owner",
        started_at=t0,
        ended_at=t0 + 100,
        media_type="episode",
        canonical_ids={"series:tvdb": "371980"},
        season_number=1,
        episode_number=1,
    )
    assert saved.decision == "private"
    clock.now = t0 + 101
    probe_ts = t0 + 70

    same_ep = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        season=1,
        episode=1,
        ids={},
        show_ids={"tvdb": "371980"},
    )
    other_coord = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 2",
        season=1,
        episode=2,
        ids={},
        show_ids={"tvdb": "371980"},
    )
    other_show = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        season=1,
        episode=1,
        ids={},
        show_ids={"tvdb": "111222"},
    )
    no_ids = ParsedMedia(
        event="reconciliation",
        username="",
        media_type="episode",
        title="Ep 1",
        season=1,
        episode=1,
        ids={},
        show_ids={},
    )
    assert not manager.allows_saved_media(same_ep, probe_ts)
    assert manager.allows_saved_media(other_coord, probe_ts)
    assert manager.allows_saved_media(other_show, probe_ts)
    assert not manager.allows_saved_media(no_ids, probe_ts)


def test_visible_activity_keeps_confirmed_allowed_session_despite_empty_id_ambiguous_row(incognito):
    manager, clock = incognito
    t0 = clock.now
    allowed_sid = PlaybackSessionIdentity("plex", "srv", "acct", "allowed-1", player_id="Player")
    allowed = manager.decide_viewing(
        allowed_sid,
        owner_id=None,
        started_at=t0 - 10,
        ended_at=t0,
        media_type="movie",
        canonical_ids={"tmdb": "901"},
    )
    assert allowed.decision == "allowed"

    manager.activate_pause("personal", "owner", duration_seconds=60)
    ambiguous = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-empty-1", player_id="Player"),
        owner_id=None,
        started_at=t0 + 10,
        ended_at=None,
        media_type="episode",
        canonical_ids={},
    )
    assert ambiguous.decision == "ambiguous"
    assert ambiguous.reason_code == "ambiguous_pause_overlap"
    assert ambiguous.canonical_ids == ()

    event = {
        "event": "media.scrobble",
        "title": "Public Film",
        "timestamp": t0 + 120,
        "media_payload": {"media_type": "movie", "ids": {"tmdb": "901"}},
        ACTIVITY_SESSION_KEY: allowed_sid.key_and_confidence()[0],
    }
    assert manager.visible_activity([event]) == [event]


def test_ended_empty_id_ambiguous_pause_overlap_does_not_hide_newer_viewing_events(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("personal", "owner", duration_seconds=60)
    ended_ambiguous = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-ended", player_id="Player"),
        owner_id=None,
        started_at=t0,
        ended_at=t0 + 50,
        explicit_end=t0 + 50,
        media_type="episode",
        canonical_ids={},
    )
    assert ended_ambiguous.decision == "ambiguous"
    assert ended_ambiguous.reason_code == "ambiguous_pause_overlap"
    assert ended_ambiguous.ended_at == t0 + 50
    assert ended_ambiguous.canonical_ids == ()

    clock.now = t0 + 120
    newer_event = {
        "event": "media.scrobble",
        "title": "Newer Public Episode",
        "timestamp": t0 + 120,
        "media_payload": {"media_type": "episode", "ids": {"tvdb": "555"}, "season": 1, "episode": 2},
    }
    assert manager.visible_activity([newer_event]) == [newer_event]


def test_active_open_ended_ambiguous_and_private_empty_id_rows_stay_hidden(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("personal", "owner", duration_seconds=60)
    # 1. During active pause
    during_pause = {
        "event": "media.scrobble",
        "title": "During Pause",
        "timestamp": t0 + 30,
        "media_payload": {"media_type": "movie", "ids": {"tmdb": "101"}},
    }
    assert manager.visible_activity([during_pause]) == []

    # 2. Open-ended (ended_at IS NULL) empty-ID ambiguous_pause_overlap stays hidden
    open_ambiguous = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-open", player_id="Player"),
        owner_id=None,
        started_at=t0,
        ended_at=None,
        media_type="episode",
        canonical_ids={},
    )
    assert open_ambiguous.decision == "ambiguous" and open_ambiguous.ended_at is None
    assert open_ambiguous.reason_code == "ambiguous_pause_overlap"
    clock.now = t0 + 120
    after_pause = {
        "event": "media.scrobble",
        "title": "After Pause",
        "timestamp": t0 + 120,
        "media_payload": {"media_type": "episode", "ids": {"tvdb": "202"}, "season": 1, "episode": 1},
    }
    assert manager.visible_activity([after_pause]) == []


def test_ended_empty_id_private_row_remains_hidden(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("global", duration_seconds=60)
    priv = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "priv-empty", player_id="Player"),
        owner_id="owner",
        started_at=t0,
        ended_at=t0 + 50,
        explicit_end=t0 + 50,
        media_type="movie",
        canonical_ids={},
    )
    assert priv.decision == "private"
    assert priv.ended_at == t0 + 50
    assert priv.canonical_ids == ()

    clock.now = t0 + 120
    after_event = {
        "event": "media.scrobble",
        "title": "After Private Empty ID",
        "timestamp": t0 + 120,
        "media_payload": {"media_type": "movie", "ids": {"tmdb": "303"}},
    }
    assert manager.visible_activity([after_event]) == []


def test_visible_activity_logs_privacy_safe_debug_diagnostic_on_error(incognito, caplog):
    manager, clock = incognito
    secret_title = "Very Private Film Title"
    event = {
        "event": "media.scrobble",
        "title": secret_title,
        "timestamp": clock.now,
        "media_payload": {"media_type": "movie", "ids": {"tmdb": "999999"}},
    }

    def broken_read():
        raise sqlite3.OperationalError("db locked")

    original = manager.store.read_transaction
    manager.store.read_transaction = broken_read
    try:
        with caplog.at_level("DEBUG", logger="omniscrobble.incognito"):
            assert manager.visible_activity([event]) == []
    finally:
        manager.store.read_transaction = original

    assert "OperationalError" in caplog.text
    assert secret_title not in caplog.text
    assert "999999" not in caplog.text


def test_ended_time_bounded_ambiguous_row_does_not_block_newer_unmatched_movie(incognito):
    manager, clock = incognito
    t0 = clock.now
    manager.activate_pause("personal", "owner", duration_seconds=60)

    ended_with_ids = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-ended-ids", player_id="Player"),
        owner_id=None,
        started_at=t0,
        ended_at=t0 + 50,
        explicit_end=t0 + 50,
        media_type="movie",
        canonical_ids={"tmdb": 12345},
    )
    assert ended_with_ids.decision == "ambiguous"
    assert ended_with_ids.reason_code == "ambiguous_pause_overlap"
    assert ended_with_ids.ended_at == t0 + 50

    ended_empty_ids = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-ended-empty", player_id="Player"),
        owner_id=None,
        started_at=t0,
        ended_at=t0 + 55,
        explicit_end=t0 + 55,
        media_type="movie",
        canonical_ids={},
    )
    assert ended_empty_ids.decision == "ambiguous"
    assert ended_empty_ids.reason_code == "ambiguous_pause_overlap"
    assert ended_empty_ids.ended_at == t0 + 55

    clock.now = t0 + 120
    unmatched = ParsedMedia(
        event="media.scrobble",
        username="viewer",
        media_type="movie",
        title="Zathura.A.Space.Adventure.2005.1080p.BluRay.x265-RARBG",
        year=2005,
        ids={},
    )
    assert manager.allows_saved_media(unmatched, t0 + 120)
    assert manager.permits_operation_readonly(
        saved_observation_context(
            unmatched,
            {
                "service": "plex",
                "account": "acct",
                "instance": "srv",
                "player_id": "Player",
                "native_item_id": "999",
            },
        ),
        saved_at=t0 + 120,
    )

    # Delayed dashboard activity (has_occurrence_evidence=False) for the same
    # canonical ID as an ended ambiguous session must remain hidden.
    delayed_activity = {
        "event": "media.scrobble",
        "title": "Delayed Ambiguous Movie",
        "timestamp": t0 + 120,
        "media_payload": {"media_type": "movie", "ids": {"tmdb": "12345"}},
    }
    assert manager.visible_activity([delayed_activity]) == []

    # Corrupted canonical_ids JSON on an ended ambiguous row must fail closed.
    for bad_json in ("not-json", "[]"):
        with manager.store.transaction() as connection:
            connection.execute(
                "UPDATE session_decisions SET canonical_ids = ? WHERE playback_session_id = 'ambig-ended-ids'",
                (bad_json,),
            )
        assert not manager.allows_saved_media(unmatched, t0 + 120)
    with manager.store.transaction() as connection:
        connection.execute(
            "UPDATE session_decisions SET canonical_ids = ? WHERE playback_session_id = 'ambig-ended-ids'",
            (json.dumps({"tmdb": 12345}),),
        )
    assert manager.allows_saved_media(unmatched, t0 + 120)

    # An open-ended ambiguous row still fails closed for unmatched items.
    open_ambiguous = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "ambig-open-movie", player_id="Player"),
        owner_id=None,
        started_at=t0,
        ended_at=None,
        media_type="movie",
        canonical_ids={"tmdb": 54321},
    )
    assert open_ambiguous.decision == "ambiguous"
    assert open_ambiguous.ended_at is None
    assert not manager.allows_saved_media(unmatched, t0 + 120)

    # An ended private row also continues to fail closed for unmatched items.
    with manager.store.transaction() as connection:
        connection.execute("DELETE FROM session_decisions WHERE decision = 'ambiguous'")
    priv = manager.decide_viewing(
        PlaybackSessionIdentity("plex", "srv", "acct", "priv-ended-movie", player_id="Player"),
        owner_id="owner",
        started_at=t0,
        ended_at=t0 + 50,
        explicit_end=t0 + 50,
        media_type="movie",
        canonical_ids={"tmdb": 98765},
    )
    assert priv.decision == "private"
    assert priv.ended_at == t0 + 50
    assert not manager.allows_saved_media(unmatched, t0 + 120)
