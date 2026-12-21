"""Integration tests for Incognito Mode V2 permanent exclusion rules and schedule policy."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

from app.clients.letterboxd_client import LetterboxdClient
from app.plex_parser import ParsedMedia
from app.services.eligibility import EligibilityPolicy
from app.services.incognito_manager import (
    IncognitoManager,
    PlaybackSessionIdentity,
    schedule_overlaps_interval,
)
from app.services.incognito_store import IncognitoStore
from app.services.retained_activity import ACTIVITY_SESSION_KEY


def _make_manager(
    tmp_path: Path,
    now_ts: list[float],
    owner_map: dict[str, str] | None = None,
) -> tuple[IncognitoStore, IncognitoManager]:
    store = IncognitoStore(tmp_path / "incognito.db")
    mapping = owner_map or {}

    def resolve_owner(service: str, instance: str, account: str) -> str | None:
        return mapping.get(account)

    mgr = IncognitoManager(store, clock=lambda: now_ts[0], owner_resolver=resolve_owner if owner_map else None)
    return store, mgr


def _make_policy(mgr: IncognitoManager) -> EligibilityPolicy:
    return EligibilityPolicy(
        media_filter=lambda _m: (True, "Allowed"),
        tracker_enabled=lambda _t: True,
        incognito_guard=mgr.allows_operation,
        readonly_incognito_guard=mgr.permits_operation_readonly,
        saved_viewing_guard=mgr.allows_saved_media,
        manual_override_guard=mgr.allows_manual_history_override,
        anime_progress_guard=mgr.allows_anime_progress,
    )


def _plex_episode_media(
    *,
    account: str = "alice_plex",
    session_id: str = "sess-ep-1",
    show_ids: dict[str, str] | None = None,
    ep_ids: dict[str, str] | None = None,
    season: int = 1,
    episode: int = 3,
    event: str = "media.scrobble",
) -> ParsedMedia:
    ids = ep_ids if ep_ids is not None else {"tvdb": "999999"}
    s_ids = show_ids if show_ids is not None else {"tmdb": "1396", "imdb": "tt0903747"}
    return ParsedMedia(
        event=event,
        username=account,
        media_type="episode",
        title="And the Bag's in the River",
        show_title="Breaking Bad",
        show_year=2008,
        season=season,
        episode=episode,
        progress=95.0,
        ids=ids,
        show_ids=s_ids,
        ids_scope="episode",
        server_type="plex",
        rating_key="ep-3",
        raw_payload={
            "event": event,
            "Account": {"id": account, "title": account},
            "Server": {"uuid": "srv-1"},
            "Player": {"uuid": "player-1"},
            "Metadata": {"ratingKey": "ep-3", "sessionKey": session_id},
        },
    )


def _plex_movie_media(
    *,
    account: str = "alice_plex",
    session_id: str = "sess-mov-1",
    ids: dict[str, str] | None = None,
    event: str = "media.scrobble",
) -> ParsedMedia:
    movie_ids = ids if ids is not None else {"tmdb": "27205", "imdb": "tt1375666"}
    return ParsedMedia(
        event=event,
        username=account,
        media_type="movie",
        title="Inception",
        year=2010,
        progress=95.0,
        ids=movie_ids,
        server_type="plex",
        rating_key="mov-1",
        raw_payload={
            "event": event,
            "Account": {"id": account, "title": account},
            "Server": {"uuid": "srv-1"},
            "Player": {"uuid": "player-1"},
            "Metadata": {"ratingKey": "mov-1", "sessionKey": session_id},
        },
    )


def test_matching_exclusion_rule_movie_series_and_episode(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now)
    store.create_exclusion_rule("global", None, "movie", {"tmdb": "27205"}, label="Inception", now=now[0])
    store.create_exclusion_rule("global", None, "series", {"tmdb": "1396"}, label="Breaking Bad", now=now[0])
    store.create_exclusion_rule(
        "global", None, "episode", {"tmdb": "555"}, season=2, episode=4, label="Other S02E04", now=now[0]
    )

    assert mgr.matching_exclusion_rule({"imdb": "tt1375666"}, "movie") is None
    matched_movie = mgr.matching_exclusion_rule({"tmdb": "27205", "imdb": "tt1375666"}, "movie")
    assert matched_movie is not None and matched_movie["media_kind"] == "movie"
    assert mgr.matching_exclusion_rule({"tmdb": "27205"}, "series") is None
    assert mgr.matching_exclusion_rule({"tmdb": "27205"}, "episode", season=1, episode=1) is None

    # Series rule matches show and any episode via series_ids (not episode-scoped ids).
    assert mgr.matching_exclusion_rule({"tmdb": "1396"}, "show") is not None
    assert mgr.matching_exclusion_rule({"tmdb": "1396"}, "series") is not None
    assert mgr.matching_exclusion_rule({"tvdb": "999"}, "episode", season=1, episode=1, series_ids={"tmdb": "1396"})
    assert mgr.matching_exclusion_rule({"tmdb": "1396"}, "episode", season=1, episode=1) is None

    # Episode rule matches exact (season, episode) only.
    assert mgr.matching_exclusion_rule({"tvdb": "111"}, "episode", season=2, episode=4, series_ids={"tmdb": "555"})
    assert (
        mgr.matching_exclusion_rule({"tvdb": "111"}, "episode", season=2, episode=5, series_ids={"tmdb": "555"}) is None
    )
    assert (
        mgr.matching_exclusion_rule({"tvdb": "111"}, "episode", season=1, episode=4, series_ids={"tmdb": "555"}) is None
    )


def test_personal_rule_isolates_household_members_and_fails_closed_when_unattributed(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "Alice", "bob_plex": "Bob"})
    store.create_exclusion_rule("personal", "alice", "movie", {"tmdb": "27205"}, label="Alice Private", now=now[0])

    # Case-insensitive owner match: Alice blocked, Bob allowed, unknown owner fails closed.
    assert mgr.matching_exclusion_rule({"tmdb": "27205"}, "movie", owner_id="Alice") is not None
    assert mgr.matching_exclusion_rule({"tmdb": "27205"}, "movie", owner_id="Bob") is None
    assert mgr.matching_exclusion_rule({"tmdb": "27205"}, "movie", owner_id=None) is not None

    policy = _make_policy(mgr)
    assert not policy.live_viewing(_plex_movie_media(account="alice_plex", session_id="a1")).eligible
    assert policy.live_viewing(_plex_movie_media(account="bob_plex", session_id="b1")).eligible
    assert not policy.live_viewing(_plex_movie_media(account="unknown_plex", session_id="u1")).eligible


def test_series_rule_deactivation_allows_future_watch_without_backfill(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)
    rule = store.create_exclusion_rule("global", None, "series", {"tmdb": "1396"}, label="Breaking Bad", now=now[0])

    first = _plex_episode_media(session_id="sess-1", season=1, episode=1)
    decision = policy.live_viewing(first)
    assert not decision.eligible
    assert decision.code == "viewing_excluded"

    # Sticky private session decision was committed before suppression.
    identity = PlaybackSessionIdentity(
        source_service="plex",
        server_instance_id="srv-1",
        upstream_account_id="alice_plex",
        player_id="player-1",
        native_item_id="ep-3",
    )
    stored = mgr.get_decision(identity)
    assert stored is not None
    assert stored.decision == "private"
    assert stored.reason_code == "exclusion_rule_match"

    # Deactivate rule: future distinct viewing (different player/item) is allowed,
    # while historical watch stays held.
    now[0] += 3600.0
    store.set_exclusion_rule_active(rule["rule_id"], active=False, now=now[0])

    second = _plex_episode_media(session_id="sess-2", season=1, episode=2)
    second.rating_key = "ep-2"
    second.raw_payload["Metadata"]["ratingKey"] = "ep-2"
    assert policy.live_viewing(second).eligible
    assert not mgr.allows_saved_media(
        SimpleNamespace(media_type="episode", ids={"tvdb": "999999"}, series_ids={"tmdb": "1396"}, season=1, episode=1),
        occurred_at=1_700_000_000.0,
    )


def test_rule_added_mid_session_transitions_open_allowed_session_to_private(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)

    ep = _plex_episode_media(session_id="sess-open", event="media.play")
    assert policy.live_viewing(ep).eligible

    now[0] += 300.0
    store.create_exclusion_rule("global", None, "series", {"tmdb": "1396"}, now=now[0])

    heartbeat = _plex_episode_media(session_id="sess-open", event="media.scrobble")
    assert not policy.live_viewing(heartbeat).eligible

    identity = PlaybackSessionIdentity(
        source_service="plex",
        server_instance_id="srv-1",
        upstream_account_id="alice_plex",
        player_id="player-1",
        native_item_id="ep-3",
    )
    stored = mgr.get_decision(identity)
    assert stored is not None
    assert stored.decision == "private"
    assert stored.reason_code == "exclusion_rule_match"


def test_schedule_window_live_admission_personal_isolation_and_log_disclosure(tmp_path: Path) -> None:
    # Monday 2026-01-05 23:00 UTC (inside overnight 22:00-02:00 window starting Monday).
    inside_ts = datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).timestamp()
    outside_ts = datetime(2026, 1, 5, 20, 0, tzinfo=timezone.utc).timestamp()
    now = [outside_ts]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice", "bob_plex": "bob"})
    policy = _make_policy(mgr)

    sched = store.create_pause_schedule(
        "personal",
        "alice",
        "Late Night",
        days_mask=1,  # Monday
        start_minute=22 * 60,
        end_minute=2 * 60,
        timezone_name="UTC",
        now=outside_ts,
    )
    assert schedule_overlaps_interval(sched, outside_ts, inside_ts + 60, fallback_now=inside_ts + 60) is not None

    # Open session started outside window is allowed.
    open_ep = _plex_movie_media(account="alice_plex", session_id="sess-sched", event="media.play")
    assert policy.live_viewing(open_ep).eligible

    # Move clock into Alice's overnight window: Alice transitions to private; Bob stays allowed.
    now[0] = inside_ts
    assert not policy.live_viewing(
        _plex_movie_media(account="alice_plex", session_id="sess-sched", event="media.scrobble")
    ).eligible
    assert policy.live_viewing(
        _plex_movie_media(account="bob_plex", session_id="sess-bob", event="media.scrobble")
    ).eligible
    assert not policy.live_viewing(
        _plex_movie_media(account="unmapped_plex", session_id="sess-unk", event="media.scrobble")
    ).eligible

    permits_time = mgr.log_disclosure()
    # Before the open session began at 20:00, logs remain visible;
    # the swept session [20:00, 23:00] and overnight schedule [22:00, 02:00] are redacted.
    assert permits_time(datetime(2026, 1, 5, 19, 0, tzinfo=timezone.utc).isoformat()) is True
    assert permits_time(datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).isoformat()) is False
    assert permits_time(datetime(2026, 1, 6, 1, 30, tzinfo=timezone.utc).isoformat()) is False
    assert permits_time(datetime(2026, 1, 6, 2, 0, tzinfo=timezone.utc).isoformat()) is True


def test_anime_progress_respects_series_and_episode_rules(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now)
    anime_ep = ParsedMedia(
        event="media.scrobble",
        username="alice",
        media_type="episode",
        title="Ep 5",
        show_title="Test Anime",
        season=1,
        episode=5,
        ids={"anilist": "12345"},
        show_ids={"anilist": "12345"},
        ids_scope="show",
    )
    resolved = {"anilist_id": 12345, "episode_number": 5, "episodes": 12}

    assert mgr.allows_anime_progress(anime_ep, resolved) is True

    # Episode rule strictly above current progress (> 5) does not block progress 5.
    ep8_rule = store.create_exclusion_rule(
        "global", None, "episode", {"anilist": "12345"}, season=1, episode=8, now=now[0]
    )
    assert mgr.allows_anime_progress(anime_ep, resolved) is True

    # Completing the series covers episode 8, so it must be held.
    assert mgr.allows_anime_progress(anime_ep, {"anilist_id": 12345, "episode_number": 12, "episodes": 12}) is False

    # Episode rule <= progress blocks cumulative progress.
    store.set_exclusion_rule_active(ep8_rule["rule_id"], active=False, now=now[0])
    ep3_rule = store.create_exclusion_rule(
        "global", None, "episode", {"anilist": "12345"}, season=1, episode=3, now=now[0]
    )
    assert mgr.allows_anime_progress(anime_ep, resolved) is False

    # Series rule blocks all progress.
    store.set_exclusion_rule_active(ep3_rule["rule_id"], active=False, now=now[0])
    store.create_exclusion_rule("global", None, "series", {"anilist": "12345"}, now=now[0])
    assert mgr.allows_anime_progress(anime_ep, resolved) is False


def test_manual_override_blocked_during_rule_or_schedule_and_allowed_after_deactivation(tmp_path: Path) -> None:
    inside_ts = datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).timestamp()
    outside_ts = datetime(2026, 1, 6, 12, 0, tzinfo=timezone.utc).timestamp()
    now = [inside_ts]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)

    # First exclude a movie via permanent rule (commits sticky private decision).
    rule = store.create_exclusion_rule("global", None, "movie", {"tmdb": "27205"}, now=now[0])
    assert not policy.live_viewing(_plex_movie_media(session_id="sess-ov")).eligible

    manual = ParsedMedia(
        event="manual.scrobble",
        username="admin",
        media_type="movie",
        title="Inception",
        year=2010,
        progress=100.0,
        ids={"tmdb": "27205", "imdb": "tt1375666"},
        player="Web Dashboard",
    )
    manual._explicit_viewing = True
    manual._manual_history_action = True

    # Blocked while rule is active — override NOT offered.
    assert mgr.allows_manual_history_override(manual) is False
    decision = policy.live_viewing(manual)
    assert not decision.eligible
    assert decision.code == "viewing_excluded"

    # Blocked while an active schedule window is in force even after rule deactivation.
    store.set_exclusion_rule_active(rule["rule_id"], active=False, now=now[0])
    store.create_pause_schedule(
        "global", None, "Night", days_mask=127, start_minute=22 * 60, end_minute=2 * 60, timezone_name="UTC", now=now[0]
    )
    assert mgr.allows_manual_history_override(manual) is False

    # Outside the schedule window and with the rule inactive, one-time override becomes available.
    now[0] = outside_ts
    assert mgr.allows_manual_history_override(manual) is True
    decision = policy.live_viewing(manual)
    assert not decision.eligible
    assert decision.code == "manual_override_available"


def test_visible_activity_and_playback_snapshots_hide_matching_rules_and_schedules(tmp_path: Path) -> None:
    inside_ts = datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).timestamp()
    outside_ts = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc).timestamp()
    now = [outside_ts]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    store.create_exclusion_rule("global", None, "series", {"tmdb": "1396"}, now=outside_ts)
    store.create_pause_schedule(
        "global",
        None,
        "Night",
        days_mask=127,
        start_minute=22 * 60,
        end_minute=2 * 60,
        timezone_name="UTC",
        now=outside_ts,
    )

    events = [
        {
            "event": "media.scrobble",
            "action": "scrobble",
            "timestamp": datetime.fromtimestamp(outside_ts, tz=timezone.utc).isoformat(),
            "media_payload": {"media_type": "episode", "series_ids": {"tmdb": "1396"}, "season": 1, "episode": 1},
            ACTIVITY_SESSION_KEY: "unused",
        },
        {
            "event": "media.scrobble",
            "action": "scrobble",
            "timestamp": datetime.fromtimestamp(inside_ts, tz=timezone.utc).isoformat(),
            "media_payload": {"media_type": "movie", "ids": {"tmdb": "100"}},
        },
        {
            "event": "media.scrobble",
            "action": "scrobble",
            "timestamp": datetime.fromtimestamp(outside_ts, tz=timezone.utc).isoformat(),
            "media_payload": {"media_type": "movie", "ids": {"tmdb": "100"}},
        },
        {
            "event": "media.rate",
            "action": "rate",
            "timestamp": datetime.fromtimestamp(inside_ts, tz=timezone.utc).isoformat(),
            "media_payload": {"media_type": "movie", "ids": {"tmdb": "100"}},
        },
    ]
    visible = mgr.visible_activity(events)
    assert len(visible) == 2
    assert visible[0]["media_payload"]["ids"]["tmdb"] == "100"
    assert visible[1]["event"] == "media.rate"

    # Playback snapshots hide items covered by an active permanent rule or active schedule.
    assert mgr.allows_active_playback(_plex_episode_media(session_id="pb-1"), outside_ts) is False
    assert mgr.allows_active_playback(_plex_movie_media(session_id="pb-2", ids={"tmdb": "100"}), outside_ts) is True
    now[0] = inside_ts
    assert mgr.allows_active_playback(_plex_movie_media(session_id="pb-2", ids={"tmdb": "100"}), inside_ts) is False


def test_letterboxd_csv_export_holds_excluded_movie(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now)
    policy = _make_policy(mgr)
    store.create_exclusion_rule("global", None, "movie", {"tmdb": "27205"}, now=now[0])

    diary_file = tmp_path / "letterboxd.csv"
    cfg = MagicMock()
    cfg.LETTERBOXD_DIARY_FILE = diary_file
    client = LetterboxdClient(cfg, diary_file=diary_file, eligibility_policy=policy)
    client._entries = [
        {"Title": "Inception", "Year": "2010", "WatchedDate": "2023-11-14", "tmdb_id": "27205"},
        {"Title": "Interstellar", "Year": "2014", "WatchedDate": "2023-11-14", "tmdb_id": "157336"},
    ]

    csv_out = client.generate_csv()
    assert "Inception" not in csv_out
    assert "Interstellar" in csv_out


def test_closed_possible_session_reopens_with_new_decision_when_rule_matches(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)

    first = _plex_movie_media(event="media.play")
    assert policy.live_viewing(first).eligible
    identity = PlaybackSessionIdentity(
        source_service="plex",
        server_instance_id="srv-1",
        upstream_account_id="alice_plex",
        player_id="player-1",
        native_item_id="mov-1",
    )
    initial = mgr.get_decision(identity)
    assert initial is not None
    assert initial.decision == "allowed"
    assert mgr.close_viewing(identity, ended_at=now[0] + 3600.0) is True

    # Rule is created after the first viewing closed; a replay must mint a fresh private decision.
    now[0] += 7200.0
    store.create_exclusion_rule("global", None, "movie", {"tmdb": "27205"}, now=now[0])
    replay = _plex_movie_media(event="media.play")
    assert not policy.live_viewing(replay).eligible

    reopened = mgr.get_decision(identity)
    assert reopened is not None
    assert reopened.decision_id != initial.decision_id
    assert reopened.decision == "private"
    assert reopened.reason_code == "exclusion_rule_match"
    assert reopened.ended_at is None


def test_open_possible_plex_session_catches_schedule_ended_before_scrobble(tmp_path: Path) -> None:
    start_ts = datetime(2026, 1, 5, 21, 45, tzinfo=timezone.utc).timestamp()
    after_window_ts = datetime(2026, 1, 6, 2, 10, tzinfo=timezone.utc).timestamp()
    now = [start_ts]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)

    store.create_pause_schedule(
        "global",
        None,
        "Night",
        days_mask=1,  # Monday 22:00-02:00 UTC
        start_minute=22 * 60,
        end_minute=2 * 60,
        timezone_name="UTC",
        now=start_ts,
    )

    assert policy.live_viewing(_plex_movie_media(event="media.play")).eligible
    now[0] = after_window_ts
    decision = policy.live_viewing(_plex_movie_media(event="media.scrobble"))
    assert not decision.eligible
    assert decision.code == "viewing_excluded"


def test_corrupt_exclusion_rule_canonical_ids_fails_closed(tmp_path: Path) -> None:
    now = [1_700_000_000.0]
    store, mgr = _make_manager(tmp_path, now)
    rule = store.create_exclusion_rule("global", None, "series", {"anilist": "12345"}, now=now[0])
    with store.transaction() as connection:
        connection.execute(
            "UPDATE exclusion_rules SET canonical_ids_json='{not-json' WHERE rule_id=?",
            (rule["rule_id"],),
        )

    assert mgr.matching_exclusion_rule({"tmdb": "999"}, "movie") is not None
    anime_ep = ParsedMedia(
        event="media.scrobble",
        username="alice",
        media_type="episode",
        title="Ep 1",
        show_title="Any Anime",
        season=1,
        episode=1,
        ids={"anilist": "99999"},
        show_ids={"anilist": "99999"},
        ids_scope="show",
    )
    assert mgr.allows_anime_progress(anime_ep, {"anilist_id": 99999, "episode_number": 1, "episodes": 12}) is False


def test_saved_viewing_and_cowatch_precedence_under_rules_and_schedules(tmp_path: Path) -> None:
    inside_ts = datetime(2026, 1, 5, 23, 0, tzinfo=timezone.utc).timestamp()
    outside_ts = datetime(2026, 1, 5, 18, 0, tzinfo=timezone.utc).timestamp()
    now = [outside_ts]
    store, mgr = _make_manager(tmp_path, now, owner_map={"alice_plex": "alice"})
    policy = _make_policy(mgr)

    store.create_exclusion_rule("global", None, "movie", {"tmdb": "27205"}, now=outside_ts)
    store.create_pause_schedule(
        "global",
        None,
        "Night",
        days_mask=127,
        start_minute=22 * 60,
        end_minute=2 * 60,
        timezone_name="UTC",
        now=outside_ts,
    )

    excluded_movie = _plex_movie_media(ids={"tmdb": "27205"})
    other_movie = _plex_movie_media(ids={"tmdb": "100"})

    # saved_viewing (reconciliation / queue replay) holds excluded movie and active schedule windows.
    assert not policy.saved_viewing(excluded_movie, occurred_at=outside_ts, persist=False).eligible
    assert policy.saved_viewing(other_movie, occurred_at=outside_ts, persist=False).eligible
    assert not policy.saved_viewing(other_movie, occurred_at=inside_ts, persist=False).eligible

    # Co-Watch execution path checks EligibilityPolicy.execution("trakt", "history") even for
    # explicit movie Co-Watch / live "include" overrides.
    assert not policy.execution(excluded_movie, "trakt", "history").eligible
    now[0] = inside_ts
    assert not policy.execution(other_movie, "trakt", "history").eligible
