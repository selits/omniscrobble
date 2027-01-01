from __future__ import annotations

import datetime
from functools import lru_cache
from typing import Any, Optional

from app.clocks import Clock, resolve_clock


class DemoManager:
    """Provides realistic simulated data for Demo Mode previews."""

    def __init__(self, *, analytics: Any = None, clock: Clock | None = None) -> None:
        self._clock = resolve_clock(clock)
        self.analytics = analytics

    DEMO_SHOWS = [
        "A Knight of the Seven Kingdoms",
        "Fallout",
        "Lanterns",
        "MacGyver",
        "Quantum Leap (1989)",
        "Rick and Morty",
        "Severance",
        "Shōgun",
        "Succession",
        "The Expanse",
        "The Last of Us",
        "The Office",
        "The White Lotus",
        "Widow's Bay",
    ]

    SONARR_CATALOG: list[dict[str, Any]] = [
        {"title": "Severance", "year": 2022, "status": "continuing"},
        {"title": "Lanterns", "year": 2026, "status": "continuing"},
        {"title": "Succession", "year": 2018, "status": "ended"},
        {"title": "Shōgun", "year": 2024, "status": "continuing"},
        {"title": "Widow's Bay", "year": 2025, "status": "continuing"},
        {"title": "Fallout", "year": 2024, "status": "continuing"},
        {"title": "Rick and Morty", "year": 2013, "status": "continuing"},
        {"title": "The Last of Us", "year": 2023, "status": "continuing"},
        {"title": "The White Lotus", "year": 2021, "status": "continuing"},
        {"title": "The Office", "year": 2005, "status": "ended"},
        {"title": "The Expanse", "year": 2015, "status": "ended"},
        {"title": "A Knight of the Seven Kingdoms", "year": 2025, "status": "continuing"},
        {"title": "MacGyver", "year": 1985, "status": "ended"},
        {"title": "Quantum Leap", "year": 1989, "status": "ended"},
        {"title": "Yellowstone", "year": 2018, "status": "continuing"},
        {"title": "True Detective", "year": 2014, "status": "continuing"},
        {"title": "Better Call Saul", "year": 2015, "status": "ended"},
    ]

    def get_demo_playback(self) -> dict[str, Any]:
        return {
            "state": "playing",
            "title": "Severance S02E01 - Hello, Kier",
            "username": "demo_viewer",
            "player": "Living Room Apple TV",
            "device": "tvOS 18.2",
            "progress": 68.4,
            "trakt_url": "https://trakt.tv/search?q=Severance",
            "poster_url": "https://images.metahub.space/poster/medium/tt11280740/img",
            "backdrop_url": "https://images.metahub.space/background/medium/tt11280740/img",
        }

    def get_demo_stats(self) -> dict[str, int]:
        return {
            "total": 1428,
            "movies": 312,
            "episodes": 1064,
            "ratings": 52,
            "collections": 148,
        }

    DEMO_DEVICES = [
        "Living Room Apple TV",
    ]

    def get_demo_cowatch_shows(self) -> list[str]:
        return list(self.DEMO_SHOWS)

    def get_demo_cowatch_devices(self) -> list[str]:
        return list(self.DEMO_DEVICES)

    def add_demo_cowatch_device(self, device: str) -> list[str]:
        clean = (device or "").strip()
        if clean and not any(d.lower() == clean.lower() for d in self.DEMO_DEVICES):
            self.DEMO_DEVICES.append(clean)
            self.DEMO_DEVICES.sort(key=lambda x: x.lower())
        return list(self.DEMO_DEVICES)

    def remove_demo_cowatch_device(self, device: str) -> list[str]:
        clean = (device or "").strip().lower()
        self.DEMO_DEVICES = [d for d in self.DEMO_DEVICES if d.strip().lower() != clean]
        return list(self.DEMO_DEVICES)

    DEMO_HOUSEHOLD_RULES: list[dict[str, Any]] = [
        {
            "id": "rule_living_room",
            "name": "Family Living Room",
            "targets": ["demo_partner", "demo_kids"],
            "devices": ["Living Room Apple TV"],
            "shows": ["*"],
            "media_types": ["movie", "episode"],
            "enabled": True,
        },
        {
            "id": "rule_kids_room",
            "name": "Kids Playroom",
            "targets": ["demo_kids"],
            "devices": ["Playroom Shield"],
            "shows": ["*"],
            "media_types": ["episode"],
            "enabled": True,
        },
    ]

    def get_demo_household_rules(self) -> list[dict[str, Any]]:
        return [dict(r) for r in self.DEMO_HOUSEHOLD_RULES]

    def add_demo_household_rule(self, rule: dict[str, Any]) -> dict[str, Any]:
        new_rule = {
            "id": rule.get("id") or f"rule_{len(self.DEMO_HOUSEHOLD_RULES) + 1}",
            "name": str(rule.get("name", "New Rule")).strip(),
            "targets": [str(t).strip() for t in (rule.get("targets") or []) if str(t).strip()],
            "devices": [str(d).strip() for d in (rule.get("devices") or []) if str(d).strip()],
            "shows": [str(s).strip() for s in (rule.get("shows") or []) if str(s).strip()],
            "media_types": [str(m).strip().lower() for m in (rule.get("media_types") or []) if str(m).strip()],
            "enabled": bool(rule.get("enabled", True)),
        }
        self.DEMO_HOUSEHOLD_RULES.append(new_rule)
        return dict(new_rule)

    def delete_demo_household_rule(self, rule_id: str) -> bool:
        init_len = len(self.DEMO_HOUSEHOLD_RULES)
        self.DEMO_HOUSEHOLD_RULES = [r for r in self.DEMO_HOUSEHOLD_RULES if r["id"] != rule_id]
        return len(self.DEMO_HOUSEHOLD_RULES) < init_len

    def toggle_demo_household_rule(self, rule_id: str) -> Optional[bool]:
        for r in self.DEMO_HOUSEHOLD_RULES:
            if r["id"] == rule_id:
                r["enabled"] = not r["enabled"]
                return bool(r["enabled"])
        return None

    def get_demo_users(self) -> list[dict[str, Any]]:
        return [
            {
                "username": "demo_viewer",
                "is_default": True,
                "is_cowatch_target": False,
                "authenticated": True,
            },
            {
                "username": "demo_partner",
                "is_default": False,
                "is_cowatch_target": True,
                "authenticated": True,
            },
            {
                "username": "demo_kids",
                "is_default": False,
                "is_cowatch_target": False,
                "authenticated": True,
            },
        ]

    def get_demo_events(self) -> list[dict[str, Any]]:
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        fmt = "%Y-%m-%d %H:%M:%S"

        def _time_ago(minutes: int) -> str:
            return (now - datetime.timedelta(minutes=minutes)).strftime(fmt)

        events: list[dict[str, Any]] = [
            {
                "timestamp": _time_ago(22),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Frieren: Beyond Journey's End S01E01 - The Journey's End",
                "type": "episode",
                "show_title": "Frieren: Beyond Journey's End",
                "is_anime": True,
                "media_payload": {
                    "media_type": "episode",
                    "title": "The Journey's End",
                    "year": 2023,
                    "season": 1,
                    "episode": 1,
                    "ids": {"mal": 52991},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "event_id": "demo_evt_001",
                "tracker_delivery": {"trakt": "success", "anilist": "success", "simkl": "success"},
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "100.0% >= 80.0% episode threshold"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok, anilist: ok, simkl: ok"},
                ],
            },
            {
                "timestamp": _time_ago(4),
                "user": "demo_viewer",
                "event": "media.play",
                "action": "play",
                "title": "Severance S02E01 - Hello, Kier",
                "type": "episode",
                "show_title": "Severance",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Hello, Kier",
                    "year": 2025,
                    "season": 2,
                    "episode": 1,
                    "ids": {"imdb": "tt11280740"},
                },
                "progress": "68.4%",
                "result_status": "ok",
                "event_id": "demo_evt_002",
                "tracker_delivery": {"trakt": "success"},
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "Live playback (68.4%)"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok"},
                ],
            },
            {
                "timestamp": _time_ago(38),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Lanterns S01E01 - Pilot",
                "type": "episode",
                "show_title": "Lanterns",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Pilot",
                    "year": 2026,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt20885210"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "event_id": "demo_evt_003",
                "tracker_delivery": {"trakt": "success", "simkl": "success"},
                "cowatch_status": {"synced": True, "target": "demo_partner", "reason": "Shared show whitelist match"},
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "100.0% >= 80.0% episode threshold"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok, simkl: ok"},
                ],
            },
            {
                "timestamp": _time_ago(52),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Friday Night Lights S01E11 - Nevermind",
                "type": "episode",
                "show_title": "Friday Night Lights",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Nevermind",
                    "show_title": "Friday Night Lights",
                    "year": 2007,
                    "season": 1,
                    "episode": 11,
                    "ids": {"imdb": "tt0937345"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "delivery_status": "partial",
                "event_id": "demo_evt_fix_match",
                "tracker_delivery": {"trakt": "success", "simkl": "failed"},
                "tracker_delivery_details": {
                    "trakt": {
                        "state": "success",
                        "category": "delivered",
                        "reason": "Delivered successfully.",
                        "attempts": 1,
                    },
                    "simkl": {
                        "state": "failed",
                        "category": "permanent",
                        "reason": "The provider did not match this item in its catalog.",
                        "attempts": 1,
                    },
                },
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "100.0% >= 80.0% episode threshold"},
                    {"gate": "delivery", "status": "fail", "detail": "trakt: ok, simkl: failed"},
                ],
            },
            {
                "timestamp": _time_ago(85),
                "user": "demo_viewer",
                "event": "media.rate",
                "action": "rate",
                "title": "Dune: Part Two (2024)",
                "type": "movie",
                "show_title": None,
                "media_payload": {
                    "media_type": "movie",
                    "title": "Dune: Part Two",
                    "year": 2024,
                    "ids": {"imdb": "tt15239678"},
                },
                "progress": "9/10",
                "result_status": "ok",
                "event_id": "demo_evt_004",
                "tracker_delivery": {"trakt": "success", "tmdb": "success"},
                "cowatch_status": {"synced": False, "reason": "Movie co-watching is disabled"},
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "Rating event"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok, tmdb: ok"},
                ],
            },
            {
                "timestamp": _time_ago(190),
                "user": "demo_partner",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Succession S04E03 - Connor's Wedding",
                "type": "episode",
                "show_title": "Succession",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Connor's Wedding",
                    "year": 2023,
                    "season": 4,
                    "episode": 3,
                    "ids": {"imdb": "tt19363162"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "cowatch_status": {"synced": True, "target": "demo_viewer", "reason": "Shared show whitelist match"},
            },
            {
                "timestamp": _time_ago(320),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Widow's Bay S01E01 - Pilot",
                "type": "episode",
                "show_title": "Widow's Bay",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Pilot",
                    "year": 2025,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt21876404"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "cowatch_status": {"synced": True, "target": "demo_partner", "reason": "Shared show whitelist match"},
            },
            {
                "timestamp": _time_ago(480),
                "user": "demo_viewer",
                "event": "media.pause",
                "action": "pause",
                "title": "Shōgun S01E01 - Anjin",
                "type": "episode",
                "show_title": "Shōgun",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Anjin",
                    "year": 2024,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt8888322"},
                },
                "progress": "42.1%",
                "result_status": "ok",
            },
            {
                "timestamp": _time_ago(600),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Quantum Leap S01E01 - Genesis: Part 1",
                "type": "episode",
                "show_title": "Quantum Leap",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Genesis: Part 1",
                    "year": 1989,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt0096684"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "cowatch_status": {"synced": True, "target": "demo_partner", "reason": "Shared show whitelist match"},
            },
            {
                "timestamp": _time_ago(720),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Fallout S01E01 - The End",
                "type": "episode",
                "show_title": "Fallout",
                "media_payload": {
                    "media_type": "episode",
                    "title": "The End",
                    "year": 2024,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt12637874"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "cowatch_status": {"synced": True, "target": "demo_partner", "reason": "Shared show whitelist match"},
            },
            {
                "timestamp": _time_ago(850),
                "user": "demo_viewer",
                "event": "media.rate",
                "action": "rate",
                "title": "Oppenheimer (2023)",
                "type": "movie",
                "show_title": None,
                "media_payload": {
                    "media_type": "movie",
                    "title": "Oppenheimer",
                    "year": 2023,
                    "ids": {"imdb": "tt15398776"},
                },
                "progress": "10/10",
                "result_status": "ok",
                "cowatch_status": {"synced": False, "reason": "Movie co-watching is disabled"},
            },
            {
                "timestamp": _time_ago(1000),
                "user": "demo_partner",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "The Last of Us S01E01 - When You're Lost in the Darkness",
                "type": "episode",
                "show_title": "The Last of Us",
                "media_payload": {
                    "media_type": "episode",
                    "title": "When You're Lost in the Darkness",
                    "year": 2023,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt14500888"},
                },
                "progress": "100.0%",
                "result_status": "ok",
                "cowatch_status": {"synced": True, "target": "demo_viewer", "reason": "Shared show whitelist match"},
            },
            {
                "timestamp": _time_ago(1200),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "The White Lotus S02E01 - Ciao",
                "type": "episode",
                "show_title": "The White Lotus",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Ciao",
                    "year": 2022,
                    "season": 2,
                    "episode": 1,
                    "ids": {"imdb": "tt15214040"},
                },
                "progress": "100.0%",
                "result_status": "ok",
            },
            {
                "timestamp": _time_ago(1440),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "The Expanse S01E01 - Dulcinea",
                "type": "episode",
                "show_title": "The Expanse",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Dulcinea",
                    "year": 2015,
                    "season": 1,
                    "episode": 1,
                    "ids": {"imdb": "tt3463140"},
                },
                "progress": "100.0%",
                "result_status": "ok",
            },
            {
                "timestamp": _time_ago(1800),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Rick and Morty S07E01 - How Poopy Got His Poop Back",
                "type": "episode",
                "show_title": "Rick and Morty",
                "media_payload": {
                    "media_type": "episode",
                    "title": "How Poopy Got His Poop Back",
                    "year": 2023,
                    "season": 7,
                    "episode": 1,
                    "ids": {"imdb": "tt29297298"},
                },
                "progress": "100.0%",
                "result_status": "ok",
            },
            {
                "timestamp": _time_ago(2100),
                "user": "demo_viewer",
                "event": "media.scrobble",
                "action": "scrobble",
                "title": "Better Call Saul S06E01 - Wine and Roses",
                "type": "episode",
                "show_title": "Better Call Saul",
                "media_payload": {
                    "media_type": "episode",
                    "title": "Wine and Roses",
                    "year": 2022,
                    "season": 6,
                    "episode": 1,
                    "ids": {"imdb": "tt12154866"},
                },
                "progress": "100.0%",
                "result_status": "ok",
            },
        ]
        for event in events:
            if not event.get("tracker_delivery"):
                event["tracker_delivery"] = {"trakt": "success"}
                if event.get("is_anime"):
                    event["tracker_delivery"].update({"anilist": "success", "mal": "success"})
                elif event.get("action") in {"scrobble", "rate"}:
                    event["tracker_delivery"]["simkl"] = "success"
        return events

    def get_demo_sonarr_shows(self, query: str = "") -> list[dict[str, Any]]:
        q = (query or "").lower().strip()
        if not q:
            return self.SONARR_CATALOG[:8]
        return [s for s in self.SONARR_CATALOG if q in s["title"].lower()]

    def get_demo_logs(self, lines: int = 40) -> list[str]:
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        date_str = now.strftime("%b %d")
        iso = now.strftime("%Y-%m-%d")
        prefix = f"{date_str} 08:"
        prefix9 = f"{date_str} 09:"
        log_pfx = f"mediaserver python[5678]: {iso}"
        logs = [
            f"{date_str} 08:00:01 mediaserver systemd[1]: Started Plex to Trakt Webhook Scrobbler.",
            f"{prefix}00:02 {log_pfx} 08:00:02 [INFO] plex_trakt_scrobbler: "
            "Startup Diagnostics: Token health verified (valid for 84 days).",
            f"{prefix}00:02 {log_pfx} 08:00:02 [INFO] plex_trakt_scrobbler: "
            "Startup Diagnostics: Multi-user co-watching enabled for partner @demo_partner.",
            f"{prefix}00:02 {log_pfx} 08:00:02 [INFO] plex_trakt_scrobbler: "
            "Startup Diagnostics: Sonarr integration enabled (https://sonarr.demo.internal).",
            f"{prefix}00:02 {log_pfx} 08:00:02 [INFO] uvicorn.error: "
            "Uvicorn running on http://0.0.0.0:8000 (Press CTRL+C to quit)",
            f"{prefix}15:32 {log_pfx} 08:15:32 [INFO] plex_trakt_scrobbler: "
            "Webhook received: media.play for 'Lanterns S01E01 - Pilot' by user 'demo_viewer'",
            f"{prefix}15:33 {log_pfx} 08:15:33 [INFO] plex_trakt_scrobbler: "
            "Trakt scrobble: start payload dispatched for Lanterns S01E01",
            f"{prefix}15:33 {log_pfx} 08:15:33 [INFO] plex_trakt_scrobbler: Trakt scrobble response: 201 Created",
            f"{prefix}48:12 {log_pfx} 08:48:12 [INFO] plex_trakt_scrobbler: "
            "Webhook received: media.scrobble for 'Lanterns S01E01 - Pilot' (progress: 100.0%)",
            f"{prefix}48:12 {log_pfx} 08:48:12 [INFO] plex_trakt_scrobbler: "
            "Co-watching dual-sync triggering for partner @demo_partner: Lanterns",
            f"{prefix}48:13 {log_pfx} 08:48:13 [INFO] plex_trakt_scrobbler: "
            "Co-watch dual-sync succeeded for partner @demo_partner: Lanterns",
            f"{prefix}48:13 {log_pfx} 08:48:13 [INFO] plex_trakt_scrobbler: Trakt scrobble response: 201 Created",
            f"{prefix}55:01 {log_pfx} 08:55:01 [INFO] plex_trakt_scrobbler: "
            "Webhook received: media.rate for 'Dune: Part Two (2024)' (rating: 9/10)",
            f"{prefix}55:02 {log_pfx} 08:55:02 [INFO] plex_trakt_scrobbler: "
            "Trakt rating successfully submitted: 201 Created",
            f"{prefix9}02:45 {log_pfx} 09:02:45 [INFO] plex_trakt_scrobbler: "
            "Webhook received: media.play for 'Severance S02E01 - Hello, Kier' by user 'demo_viewer'",
            f"{prefix9}02:46 {log_pfx} 09:02:46 [INFO] plex_trakt_scrobbler: "
            "Trakt scrobble: start dispatched for Severance S02E01",
            f"{prefix9}02:46 {log_pfx} 09:02:46 [INFO] plex_trakt_scrobbler: Trakt scrobble response: 201 Created",
            f"{prefix9}18:20 {log_pfx} 09:18:20 [INFO] plex_trakt_scrobbler: "
            "Webhook received: media.pause for 'Severance S02E01 - Hello, Kier' (progress: 68.4%)",
            f"{prefix9}18:21 {log_pfx} 09:18:21 [INFO] plex_trakt_scrobbler: "
            "Trakt scrobble: pause dispatched for Severance S02E01",
        ]
        return logs[-lines:]

    def get_demo_reconciliation(self) -> list[dict[str, Any]]:
        """Return simulated library discrepancies for demo mode."""
        return [
            {
                "id": "movie:101",
                "type": "movie",
                "title": "Interstellar",
                "series_title": None,
                "season": None,
                "episode": None,
                "year": 2014,
                "rating_key": "101",
                "ids": {"imdb": "tt0816692", "tmdb": "157336"},
                "status": "trakt_only",
                "plex_watched": False,
                "trakt_watched": True,
                "plex_rating": None,
                "trakt_rating": 10,
                "action_recommended": "mark_plex_watched",
            },
            {
                "id": "movie:102",
                "type": "movie",
                "title": "Dune: Part Two",
                "series_title": None,
                "season": None,
                "episode": None,
                "year": 2024,
                "rating_key": "102",
                "ids": {"imdb": "tt15239678", "tmdb": "693134"},
                "status": "rating_mismatch",
                "plex_watched": True,
                "trakt_watched": True,
                "plex_rating": 8.0,
                "trakt_rating": 9,
                "action_recommended": "sync_rating_to_plex",
            },
            {
                "id": "episode:201",
                "type": "episode",
                "title": "Pilot",
                "series_title": "Lanterns",
                "season": 1,
                "episode": 1,
                "year": 2026,
                "rating_key": "201",
                "ids": {"imdb": "tt20885210"},
                "status": "plex_only",
                "plex_watched": True,
                "trakt_watched": False,
                "plex_rating": None,
                "trakt_rating": None,
                "action_recommended": "sync_to_trakt",
            },
            {
                "id": "episode:202",
                "type": "episode",
                "title": "Felina",
                "series_title": "Breaking Bad",
                "season": 5,
                "episode": 16,
                "year": 2013,
                "rating_key": "202",
                "ids": {"imdb": "tt2301451"},
                "status": "trakt_only",
                "plex_watched": False,
                "trakt_watched": True,
                "plex_rating": None,
                "trakt_rating": 10,
                "action_recommended": "mark_plex_watched",
            },
        ]

    def get_demo_up_next(self) -> dict[str, Any]:
        """Return simulated Up Next episodes and upcoming 7-day Sonarr/Radarr drops."""
        return {
            "up_next": [
                {
                    "show_title": "Severance",
                    "last_season": 2,
                    "last_episode": 1,
                    "last_watched_code": "S02E01",
                    "next_season": 2,
                    "next_episode": 2,
                    "next_code": "S02E02",
                    "last_watched_at": "2026-12-21T21:15:00Z",
                    "watch_lists": ["Friday Night"],
                    "cowatch": True,
                },
                {
                    "show_title": "Frieren: Beyond Journey's End",
                    "last_season": 1,
                    "last_episode": 12,
                    "last_watched_code": "S01E12",
                    "next_season": 1,
                    "next_episode": 13,
                    "next_code": "S01E13",
                    "last_watched_at": "2026-12-20T19:40:00Z",
                    "watch_lists": ["Anime Queue"],
                    "cowatch": False,
                },
            ],
            "upcoming": [
                {
                    "source": "sonarr",
                    "media_type": "episode",
                    "title": "Severance",
                    "subtitle": "S02E02 • Goodbye, Mrs. Selvig",
                    "series_title": "Severance",
                    "episode_title": "Goodbye, Mrs. Selvig",
                    "season": 2,
                    "episode": 2,
                    "date": "2026-12-24T05:00:00Z",
                    "has_file": False,
                    "monitored": True,
                    "watch_lists": ["Friday Night"],
                    "cowatch": True,
                },
                {
                    "source": "radarr",
                    "media_type": "movie",
                    "title": "Dune: Part Two",
                    "subtitle": "2024",
                    "year": 2024,
                    "date": "2026-12-26T00:00:00Z",
                    "has_file": True,
                    "monitored": True,
                    "watch_lists": ["Movie Night"],
                },
            ],
            "up_next_count": 2,
            "upcoming_count": 2,
            "hidden_shows": [],
            "hidden_count": 0,
            "masked": False,
            "sources": {"sonarr": True, "radarr": True},
            "days": 7,
        }

    def get_demo_simkl_reconciliation(self, server: str = "plex") -> list[dict[str, Any]]:
        """Return simulated Media Server <-> Simkl reconciliation discrepancies for demo mode."""
        srv = (server or "plex").strip().lower()
        if srv not in ("plex", "jellyfin", "emby"):
            srv = "plex"
        return [
            {
                "id": f"simkl:{srv}:movie:501",
                "mode": "server_to_simkl",
                "tracker": "simkl",
                "server": srv,
                "type": "movie",
                "title": "Spirited Away",
                "series_title": None,
                "season": None,
                "episode": None,
                "year": 2001,
                "rating_key": "501",
                "ids": {"imdb": "tt0245429", "tmdb": "129", "simkl": "2608"},
                "status": "simkl_only",
                "server_watched": False,
                "plex_watched": False,
                "simkl_watched": True,
                "trakt_watched": False,
                "server_rating": None,
                "plex_rating": None,
                "simkl_rating": 10,
                "trakt_rating": None,
                "action_recommended": f"mark_{srv}_watched",
                "watched_at": "2026-09-26T18:30:00Z",
            },
            {
                "id": f"simkl:{srv}:episode:502",
                "mode": "server_to_simkl",
                "tracker": "simkl",
                "server": srv,
                "type": "episode",
                "title": "The End of the Journey",
                "series_title": "Frieren: Beyond Journey's End",
                "season": 1,
                "episode": 1,
                "year": 2023,
                "series_year": 2023,
                "rating_key": "502",
                "ids": {},
                "series_ids": {"imdb": "tt29930773", "tvdb": "424759"},
                "status": f"{srv}_only",
                "server_watched": True,
                "plex_watched": True,
                "simkl_watched": False,
                "trakt_watched": False,
                "server_rating": 9.0,
                "plex_rating": 9.0,
                "simkl_rating": None,
                "trakt_rating": None,
                "action_recommended": "sync_to_simkl",
                "watched_at": "2026-09-25T14:10:00Z",
            },
        ]

    def get_demo_server_to_server_reconciliation(
        self, source_server: str = "plex", target_server: str = "jellyfin"
    ) -> list[dict[str, Any]]:
        """Return simulated direct server-to-server library discrepancies for demo mode."""
        src = (source_server or "plex").strip().lower()
        tgt = (target_server or "jellyfin").strip().lower()
        if src not in ("plex", "jellyfin", "emby"):
            src = "plex"
        if tgt not in ("plex", "jellyfin", "emby") or tgt == src:
            tgt = "jellyfin" if src != "jellyfin" else "plex"
        return [
            {
                "id": f"s2s:{src}:{tgt}:movie:{src}:jf-301",
                "mode": "server_to_server",
                "server": tgt,
                "source_server": src,
                "target_server": tgt,
                "origin_server": src,
                "destination_server": tgt,
                "direction": "source_to_target",
                "type": "movie",
                "title": "Dune: Part Two",
                "series_title": None,
                "season": None,
                "episode": None,
                "year": 2024,
                "rating_key": "jf-301",
                "origin_rating_key": "plex-301",
                "source_rating_key": "plex-301",
                "target_rating_key": "jf-301",
                "ids": {"imdb": "tt15239678", "tmdb": "693134"},
                "status": "source_only",
                "source_watched": True,
                "target_watched": False,
                "source_rating": 9.0,
                "target_rating": None,
                "rating_to_apply": None,
                "action_recommended": f"mark_{tgt}_watched",
                "match_confidence": "high",
                "matched_by": ["imdb", "tmdb"],
            },
            {
                "id": f"s2s:{src}:{tgt}:episode:{tgt}:plex-401",
                "mode": "server_to_server",
                "server": src,
                "source_server": src,
                "target_server": tgt,
                "origin_server": tgt,
                "destination_server": src,
                "direction": "target_to_source",
                "type": "episode",
                "title": "Hello, Ms. Cobel",
                "series_title": "Severance",
                "season": 2,
                "episode": 1,
                "year": 2025,
                "rating_key": "plex-401",
                "origin_rating_key": "jf-401",
                "source_rating_key": "plex-401",
                "target_rating_key": "jf-401",
                "ids": {},
                "series_ids": {"imdb": "tt11280740", "tvdb": "371980"},
                "status": "target_only",
                "source_watched": False,
                "target_watched": True,
                "source_rating": None,
                "target_rating": None,
                "rating_to_apply": None,
                "action_recommended": f"mark_{src}_watched",
                "match_confidence": "high",
                "matched_by": ["imdb", "tvdb"],
            },
            {
                "id": f"s2s:{src}:{tgt}:movie:{src}:jf-302",
                "mode": "server_to_server",
                "server": tgt,
                "source_server": src,
                "target_server": tgt,
                "origin_server": src,
                "destination_server": tgt,
                "direction": "source_to_target",
                "type": "movie",
                "title": "Interstellar",
                "series_title": None,
                "season": None,
                "episode": None,
                "year": 2014,
                "rating_key": "jf-302",
                "origin_rating_key": "plex-302",
                "source_rating_key": "plex-302",
                "target_rating_key": "jf-302",
                "ids": {"imdb": "tt0816692", "tmdb": "157336"},
                "status": "rating_mismatch",
                "source_watched": True,
                "target_watched": True,
                "source_rating": 10.0,
                "target_rating": 8.0,
                "rating_to_apply": 10.0,
                "action_recommended": f"sync_rating_to_{tgt}",
                "match_confidence": "high",
                "matched_by": ["imdb", "tmdb"],
            },
            {
                "id": f"s2s:{src}:{tgt}:episode:{src}:jf-402",
                "mode": "server_to_server",
                "server": tgt,
                "source_server": src,
                "target_server": tgt,
                "origin_server": src,
                "destination_server": tgt,
                "direction": "source_to_target",
                "type": "episode",
                "title": "Pilot",
                "series_title": "Lanterns",
                "season": 1,
                "episode": 1,
                "year": 2026,
                "rating_key": "jf-402",
                "origin_rating_key": "plex-402",
                "source_rating_key": "plex-402",
                "target_rating_key": "jf-402",
                "ids": {"imdb": "tt20885210"},
                "series_ids": {"tvdb": "442190"},
                "status": "source_only",
                "source_watched": True,
                "target_watched": False,
                "source_rating": None,
                "target_rating": None,
                "rating_to_apply": None,
                "action_recommended": f"mark_{tgt}_watched",
                "match_confidence": "high",
                "matched_by": ["imdb", "tvdb"],
            },
        ]

    def get_demo_cross_tracker_diff(self) -> list[dict[str, Any]]:
        """Return simulated cross-tracker discrepancies between Trakt and Simkl."""
        return [
            {
                "id": "diff_movie_t2s_tt15239678",
                "media_type": "movie",
                "title": "Dune: Part Two",
                "year": 2024,
                "season": None,
                "episode": None,
                "show_title": None,
                "direction": "trakt_to_simkl",
                "sync_type": "watched",
                "source_status": "watched",
                "target_status": "unwatched",
                "source_rating": None,
                "target_rating": None,
                "ids": {"imdb": "tt15239678", "tmdb": "693134"},
                "watched_at": "2026-09-27T21:40:00Z",
            },
            {
                "id": "diff_ep_t2s_tt11280740_s2e1",
                "media_type": "episode",
                "title": "S02E01",
                "year": 2025,
                "season": 2,
                "episode": 1,
                "show_title": "Severance",
                "direction": "trakt_to_simkl",
                "sync_type": "watched",
                "source_status": "watched",
                "target_status": "unwatched",
                "source_rating": None,
                "target_rating": None,
                "ids": {"imdb": "tt11280740", "tvdb": "371980"},
                "watched_at": "2026-09-28T02:15:00Z",
            },
            {
                "id": "diff_movie_s2t_tt0245429",
                "media_type": "movie",
                "title": "Spirited Away",
                "year": 2001,
                "season": None,
                "episode": None,
                "show_title": None,
                "direction": "simkl_to_trakt",
                "sync_type": "watched",
                "source_status": "watched",
                "target_status": "unwatched",
                "source_rating": None,
                "target_rating": None,
                "ids": {"imdb": "tt0245429", "tmdb": "129", "simkl": "2608"},
                "watched_at": "2026-09-26T18:30:00Z",
            },
            {
                "id": "diff_ep_s2t_tt29930773_s1e1",
                "media_type": "episode",
                "title": "S01E01",
                "year": 2023,
                "season": 1,
                "episode": 1,
                "show_title": "Frieren: Beyond Journey's End",
                "direction": "simkl_to_trakt",
                "sync_type": "watched",
                "source_status": "watched",
                "target_status": "unwatched",
                "source_rating": None,
                "target_rating": None,
                "ids": {"imdb": "tt29930773", "tvdb": "424759", "simkl": "2029530"},
                "watched_at": "2026-09-25T14:10:00Z",
            },
            {
                "id": "diff_movie_rating_t2s_tt15398776",
                "media_type": "movie",
                "title": "Oppenheimer",
                "year": 2023,
                "season": None,
                "episode": None,
                "show_title": None,
                "direction": "trakt_to_simkl",
                "sync_type": "rating",
                "source_status": "10/10",
                "target_status": "unrated",
                "source_rating": 10,
                "target_rating": None,
                "ids": {"imdb": "tt15398776", "tmdb": "872585"},
                "watched_at": None,
            },
            {
                "id": "diff_ep_rating_s2t_tt2560140_s4e28",
                "media_type": "episode",
                "title": "S04E28",
                "year": 2022,
                "season": 4,
                "episode": 28,
                "show_title": "Attack on Titan",
                "direction": "simkl_to_trakt",
                "sync_type": "rating",
                "source_status": "9/10",
                "target_status": "unrated",
                "source_rating": 9,
                "target_rating": None,
                "ids": {"imdb": "tt2560140", "tvdb": "267440", "simkl": "40316"},
                "watched_at": None,
            },
        ]

    def get_demo_anilist_status(self) -> dict[str, Any]:
        """Return simulated AniList connectivity status for demo previews."""
        return {
            "configured": True,
            "enabled": True,
            "authenticated": True,
            "status": "connected",
            "user": "demo_otaku",
            "avatar": "https://s4.anilist.co/file/anilistcdn/user/avatar/large/default.png",
            "id": 842105,
        }

    def get_demo_mal_status(self) -> dict[str, Any]:
        """Return simulated MyAnimeList connectivity status for demo previews."""
        return {
            "configured": True,
            "enabled": True,
            "authenticated": True,
            "status": "connected",
            "user": "demo_otaku",
            "avatar": "https://cdn.myanimelist.net/images/userimages/default.jpg",
            "id": 1492084,
        }

    def get_demo_tmdb_status(self) -> dict[str, Any]:
        """Return simulated TMDb connectivity status for demo previews."""
        return {
            "configured": True,
            "enabled": True,
            "authenticated": True,
            "status": "connected",
            "user": "demo_cinephile",
            "account_id": 9876543,
            "avatar": "https://secure.gravatar.com/avatar/demo.jpg",
        }

    def get_demo_letterboxd_status(self) -> dict[str, Any]:
        """Return simulated Letterboxd diary status for demo previews."""
        return {
            "configured": True,
            "enabled": True,
            "authenticated": True,
            "status": "connected",
            "user": "demo_critic",
            "diary_count": 48,
            "last_export": "2026-10-02T18:00:00Z",
        }

    def get_demo_trackers_status(self) -> dict[str, Any]:
        """Return complete simulated multi-tracker diagnostics across all 3 categories."""
        trackers = {
            "trakt": {
                "id": "trakt",
                "name": "Trakt.tv",
                "category": "universal",
                "media_types": ["movie", "episode", "show"],
                "supports_realtime_scrobble": True,
                "supports_ratings": True,
                "supports_watchlist": True,
                "badge_color": "#ed1c24",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_viewer",
            },
            "simkl": {
                "id": "simkl",
                "name": "Simkl",
                "category": "universal",
                "media_types": ["movie", "episode", "show"],
                "supports_realtime_scrobble": True,
                "supports_ratings": True,
                "supports_watchlist": True,
                "badge_color": "#00aaff",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_viewer",
            },
            "tmdb": {
                "id": "tmdb",
                "name": "TMDb",
                "category": "universal",
                "media_types": ["movie", "episode", "show"],
                "supports_realtime_scrobble": False,
                "supports_ratings": True,
                "supports_watchlist": True,
                "badge_color": "#01d277",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_cinephile",
            },
            "anilist": {
                "id": "anilist",
                "name": "AniList",
                "category": "anime",
                "media_types": ["episode", "movie", "show"],
                "supports_realtime_scrobble": False,
                "supports_ratings": True,
                "supports_watchlist": False,
                "badge_color": "#02a9ff",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_otaku",
            },
            "myanimelist": {
                "id": "myanimelist",
                "name": "MyAnimeList",
                "category": "anime",
                "media_types": ["episode", "movie", "show"],
                "supports_realtime_scrobble": False,
                "supports_ratings": True,
                "supports_watchlist": False,
                "badge_color": "#2e51a2",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_otaku",
            },
            "letterboxd": {
                "id": "letterboxd",
                "name": "Letterboxd",
                "category": "social_diary",
                "media_types": ["movie"],
                "supports_realtime_scrobble": False,
                "supports_ratings": True,
                "supports_watchlist": False,
                "badge_color": "#00e054",
                "configured": True,
                "authenticated": True,
                "enabled": True,
                "status": "connected",
                "user": "demo_critic",
            },
        }
        capability_map = {
            "trakt": ["realtime_playback", "history", "progress", "ratings", "watchlist", "collection", "search"],
            "simkl": ["realtime_playback", "history", "progress", "ratings"],
            "tmdb": ["ratings", "watchlist"],
            "anilist": ["progress", "ratings", "search"],
            "myanimelist": ["progress", "ratings", "search"],
            "letterboxd": ["history", "ratings"],
        }
        for tracker_id, details in trackers.items():
            capabilities = capability_map[tracker_id]
            details["capabilities"] = capabilities
            details["supports_realtime_scrobble"] = "realtime_playback" in capabilities
            details["supports_history"] = "history" in capabilities
            details["supports_progress"] = "progress" in capabilities
            details["supports_ratings"] = "ratings" in capabilities
            details["supports_watchlist"] = "watchlist" in capabilities
            details["supports_collection"] = "collection" in capabilities
            details["supports_search"] = "search" in capabilities
        return {
            "categories": {
                "universal": ["trakt", "simkl", "tmdb"],
                "anime": ["anilist", "myanimelist"],
                "social_diary": ["letterboxd"],
            },
            "active_trackers": list(trackers.keys()),
            "trackers": trackers,
            **trackers,
        }

    def get_demo_cowatch_trackers(self) -> dict[str, Any]:
        return {
            "configured": True,
            "user": "demo_partner",
            "masked_user": "de******",
            "trackers": {
                "trakt": {
                    "authenticated": True,
                    "healthy": True,
                    "days_remaining": 88,
                    "status": "healthy",
                    "username": "demo_partner",
                },
                "simkl": {
                    "authenticated": True,
                    "user": "demo_partner",
                    "account_id": 654321,
                },
                "anilist": {
                    "authenticated": True,
                    "user": "demo_partner",
                    "avatar": None,
                },
                "mal": {
                    "authenticated": False,
                    "user": None,
                },
            },
        }

    def get_demo_background_sync_status(self) -> dict[str, Any]:
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        return {
            "last_run_timestamp": (now - datetime.timedelta(hours=2)).isoformat(),
            "last_run_status": "success",
            "duration_seconds": 4.12,
            "items_reconciled": 5,
            "next_scheduled_run": (now + datetime.timedelta(hours=22)).isoformat(),
            "trigger": "scheduled",
            "errors": [],
            "is_running": False,
            "tasks": {
                "letterboxd_export": {
                    "status": "success",
                    "file": "letterboxd_diary.csv",
                    "bytes": 14280,
                },
                "server_reconciliation": {
                    "status": "success",
                    "server": "plex",
                    "items_reconciled": 3,
                },
                "cross_tracker_sync": {
                    "status": "success",
                    "items_reconciled": 2,
                },
                "arr_watchlist": {
                    "status": "success",
                    "result": {"added": 0, "checked": 12},
                },
            },
        }

    def get_demo_webhook_debug_history(self) -> list[dict[str, Any]]:
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        return [
            {
                "id": "wh_demo001",
                "iso_timestamp": (now - datetime.timedelta(minutes=3)).isoformat(),
                "timestamp": (now - datetime.timedelta(minutes=3)).isoformat(),
                "source": "plex",
                "endpoint": "/webhook",
                "headers": {"host": "omniscrobble.local:8080", "user-agent": "PlexMediaServer/1.40.2"},
                "payload": {
                    "event": "media.scrobble",
                    "Account": {"title": "demo_viewer"},
                    "Server": {"title": "HomeLab-Plex"},
                    "Player": {"title": "Living Room Apple TV"},
                    "Metadata": {
                        "type": "episode",
                        "grandparentTitle": "Severance",
                        "title": "Good News About Hell",
                        "year": 2022,
                        "duration": 3600000,
                        "viewOffset": 3600000,
                    },
                },
                "status": "processed",
                "reason": "Scrobbled to Trakt + Co-Watch dual-sync (@demo_partner)",
                "event": "media.scrobble",
                "media_title": "Severance - Good News About Hell",
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "plex"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "100.0% >= 80.0% episode threshold"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok, household: ok"},
                ],
            },
            {
                "id": "wh_demo002",
                "iso_timestamp": (now - datetime.timedelta(minutes=45)).isoformat(),
                "timestamp": (now - datetime.timedelta(minutes=45)).isoformat(),
                "source": "jellyfin",
                "endpoint": "/webhook/jellyfin",
                "headers": {"host": "omniscrobble.local:8080", "user-agent": "Jellyfin-Webhook/10.9"},
                "payload": {
                    "NotificationType": "PlaybackStop",
                    "ItemType": "Movie",
                    "Name": "Dune: Part Two",
                    "Year": 2024,
                    "PlayedToCompletion": True,
                    "PlaybackPositionTicks": 99600000000,
                },
                "status": "processed",
                "reason": "Scrobbled to Trakt & Simkl (100%)",
                "event": "PlaybackStop",
                "media_title": "Dune: Part Two (2024)",
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "jellyfin"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "pass", "detail": "100.0% >= 90.0% movie threshold"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok, simkl: ok"},
                ],
            },
            {
                "id": "wh_demo003",
                "timestamp": (now - datetime.timedelta(hours=2)).strftime("%Y-%m-%d %H:%M:%S"),
                "iso_timestamp": (now - datetime.timedelta(hours=2)).isoformat(),
                "source": "standalone",
                "endpoint": "/api/scrobble",
                "headers": {"host": "omniscrobble.local:8080", "user-agent": "Infuse/7.7"},
                "payload": {
                    "action": "stop",
                    "media_type": "movie",
                    "title": "Gladiator II",
                    "year": 2024,
                    "progress": 64.2,
                    "player": "Infuse Apple TV",
                },
                "status": "processed",
                "reason": "Stopped below 90.0% movie threshold (64.2%)",
                "event": "media.stop",
                "media_title": "Gladiator II (2024)",
                "decision_trace": [
                    {"gate": "auth", "status": "pass"},
                    {"gate": "server_enabled", "status": "pass", "detail": "standalone"},
                    {"gate": "user_allowed", "status": "pass"},
                    {"gate": "media_filter", "status": "pass"},
                    {"gate": "incognito", "status": "pass"},
                    {"gate": "automation_rule", "status": "pass"},
                    {"gate": "threshold", "status": "skip", "detail": "64.2% < 90.0% movie threshold"},
                    {"gate": "delivery", "status": "pass", "detail": "trakt: ok"},
                ],
            },
        ]

    def get_demo_diagnostics_bundle(self, app_version: str = "4.10.1") -> dict[str, Any]:
        """Return a synthetic, secret-free diagnostic support bundle for Demo Mode."""
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc)
        return {
            "bundle_version": 1,
            "generated_at": now.isoformat(),
            "demo": True,
            "redaction_notice": {
                "included": [
                    "Application, Python, OS/runtime mode, and local schema versions",
                    "Feature flags, server/tracker enablement, and scrobble thresholds",
                    "Read-only setup and recovery check summary",
                    "Webhook auth rejection counts by endpoint",
                    "Local tracker token health summary (without usernames or URLs)",
                    "Offline queue status/event-type counts and redacted recent errors",
                    "Last 200 sanitized and Incognito-filtered application log lines",
                ],
                "excluded": [
                    "OAuth tokens, API keys, passwords, and WEBHOOK_SECRET",
                    "Server URLs, hostnames, IP addresses, and webhook URLs",
                    "Usernames, partner accounts, email addresses, and library names",
                    "Queue payloads, media titles in queue items, and Incognito-protected viewings or logs",
                ],
            },
            "runtime": {
                "app_name": "Omniscrobble",
                "app_version": app_version,
                "git_sha": None,
                "git_sha_source": "unknown",
                "python_version": "3.13.0",
                "os_system": "Linux",
                "os_machine": "x86_64",
                "runtime_mode": "docker",
                "uptime": "4d 12h 18m",
            },
            "schema_versions": {
                "queue_db": {"observed_version": 4, "current_version": 4, "status": "supported"},
                "incognito_db": {
                    "observed_version": 2,
                    "current_version": 2,
                    "status": "supported",
                    "coverage": "complete",
                    "viewing_held": False,
                    "global_pause_active": False,
                },
                "notification_incidents_db": {
                    "observed_version": 1,
                    "current_version": 1,
                    "status": "supported",
                },
                "watch_lists_json": {"observed_version": 1, "current_version": 1, "status": "supported"},
                "settings_json": {"observed_version": 1, "current_version": 1, "status": "supported"},
                "automation_rules_json": {"observed_version": 1, "current_version": 1, "status": "supported"},
                "dashboard_accounts_json": {"observed_version": 1, "current_version": 1, "status": "supported"},
            },
            "feature_flags": {
                "servers": {"plex": True, "jellyfin": True, "emby": False},
                "trackers": {
                    "trakt": True,
                    "simkl": True,
                    "anilist": True,
                    "mal": False,
                    "tmdb": True,
                    "letterboxd": True,
                },
                "scrobble_mode": "scrobble",
                "thresholds": {"episode": 80.0, "movie": 90.0, "min_duration_seconds": 300},
                "multi_server_mirroring": True,
                "sync_collection": True,
                "sync_collection_info": {
                    "override": None,
                    "environment": True,
                    "effective": True,
                    "source": "environment",
                },
                "webhook_secret_enabled": True,
                "allow_open_admin": False,
                "cookie_samesite": "lax",
                "allowed_users_configured": True,
                "allowed_libraries_configured": False,
                "excluded_libraries_configured": True,
                "configured_notification_channels": ["discord"],
            },
            "recovery_summary": {
                "checked_at": now.isoformat(),
                "read_only": True,
                "checks": [
                    {
                        "id": "compatibility",
                        "label": "Version and data compatibility",
                        "status": "healthy",
                        "summary": "Runtime and saved local formats are compatible.",
                        "last_checked": now.isoformat(),
                    },
                    {
                        "id": "trackers",
                        "label": "Tracker authentication",
                        "status": "healthy",
                        "summary": "Connected trackers: Trakt, Simkl, AniList, TMDb, Letterboxd.",
                        "last_checked": now.isoformat(),
                    },
                    {
                        "id": "incognito",
                        "label": "Incognito protection",
                        "status": "healthy",
                        "summary": "Incognito protection coverage is complete.",
                        "last_checked": now.isoformat(),
                    },
                ],
            },
            "webhook_auth_rejections": {
                "window_seconds": 86400,
                "count": 0,
                "last_attempt": None,
                "by_endpoint": {},
            },
            "token_health": {
                "trackers": {
                    "trakt": {
                        "enabled": True,
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "days_remaining": 84,
                        "needs_reauth": False,
                    },
                    "simkl": {
                        "enabled": True,
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "days_remaining": 28,
                        "needs_reauth": False,
                    },
                    "anilist": {
                        "enabled": True,
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "days_remaining": None,
                        "needs_reauth": False,
                    },
                    "mal": {
                        "enabled": False,
                        "configured": False,
                        "authenticated": False,
                        "status": "unconfigured",
                        "days_remaining": 0,
                        "needs_reauth": False,
                    },
                    "tmdb": {
                        "enabled": True,
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "days_remaining": None,
                        "needs_reauth": False,
                    },
                    "letterboxd": {
                        "enabled": True,
                        "configured": True,
                        "authenticated": True,
                        "status": "healthy",
                        "days_remaining": None,
                        "needs_reauth": False,
                    },
                },
                "partners": {
                    "configured_count": 1,
                    "authenticated_count": 1,
                    "healthy_count": 1,
                    "needs_reauth_count": 0,
                },
            },
            "offline_queue": {
                "status": "supported",
                "counts_by_status": {"pending": 0, "processing": 0, "failed": 0, "completed": 14},
                "counts_by_event_type": {"sync_history": {"completed": 10}, "simkl_sync_history": {"completed": 4}},
                "recent_errors": [],
            },
            "manual_playback": {
                "schema_version": 3,
                "active_manual_counts": {
                    "timed": 0,
                    "start_only": 0,
                    "legacy_stuck": 0,
                    "paused": 0,
                    "confirmation_required": 0,
                    "superseded_by_native": 0,
                },
                "earliest_due_at": None,
                "telemetry_counts": {},
                "recent_events": [],
            },
            "logs": {
                "source": "demo",
                "line_count": 3,
                "lines": [
                    f"{now.isoformat()} [INFO] omniscrobble: Demo diagnostic bundle generated.",
                    f"{now.isoformat()} [INFO] omniscrobble: Workers healthy (queue, token_monitor, heartbeat).",
                    f"{now.isoformat()} [INFO] omniscrobble: Offline queue drained (0 pending, 0 failed).",
                ],
            },
        }

    def get_demo_match_overrides(self) -> list[dict[str, Any]]:
        now = datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat()
        return [
            {
                "id": "demo-override-fnl",
                "media_type": "episode",
                "server_type": "plex",
                "match_title": "Friday Night Lights",
                "normalized_title": "friday night lights",
                "match_year": 2006,
                "show_rating_key": None,
                "ids": {"imdb": "tt0758745", "tmdb": 2178, "tvdb": 79480},
                "ids_scope": "show",
                "override_title": "Friday Night Lights",
                "override_show_year": 2006,
                "override_year": None,
                "notes": "Demo show-level catalog override",
                "hit_count": 7,
                "last_applied_at": now,
                "created_at": now,
                "updated_at": now,
            }
        ]

    def get_demo_analytics_summary(self, period: str = "all") -> dict[str, Any]:
        if self.analytics is not None:
            result: dict[str, Any] = self.analytics.get_summary(period=period, demo=True)
            return result
        from app.services.analytics_manager import analytics_mgr

        fallback: dict[str, Any] = analytics_mgr.get_summary(period=period, demo=True)
        return fallback


@lru_cache(maxsize=1)
def _legacy_default() -> DemoManager:
    """Construct the compatibility default only when explicitly requested."""
    return DemoManager()


def __getattr__(name: str) -> Any:
    if name == "demo_mgr":
        return _legacy_default()
    raise AttributeError(name)
