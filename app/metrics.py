import threading
from typing import Any

_ALLOWED_COLLECTION_ORIGINS = frozenset({"plex_library_new", "plex_routed", "sonarr", "radarr", "queue_drain"})
_ALLOWED_COLLECTION_OUTCOMES = frozenset({"attempted", "blocked", "succeeded", "failed"})
_ALLOWED_COLLECTION_SOURCES = frozenset({"dashboard", "environment", "policy", "unknown"})
_ALLOWED_TRACKERS = frozenset({"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd", "other"})
_ALLOWED_SERVERS = frozenset({"plex", "jellyfin", "emby", "tautulli", "standalone", "dashboard", "other"})
_ALLOWED_INGESTION_OUTCOMES = frozenset({"processed", "ignored", "auth_rejected", "disabled", "error", "other"})
_ALLOWED_DISPATCH_OUTCOMES = frozenset({"success", "queued", "failed", "skipped", "partial", "uncertain", "other"})
_ALLOWED_MEDIA_TYPES = frozenset({"movie", "episode", "show", "unknown"})


class MetricsRegistry:
    """Thread-safe in-memory Prometheus metrics registry for Omniscrobble."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total: dict[tuple[str, int], int] = {}
        self.scrobbles_total: dict[tuple[str, str], int] = {}
        self.ratings_total: dict[str, int] = {}
        self.collections_total: dict[tuple[str, str], int] = {}
        self.cowatch_total: dict[str, int] = {}
        self.collection_policy_total: dict[tuple[str, str, str], int] = {}
        self.failure_alerts_total: dict[tuple[str, str, str, str], int] = {}
        self.tracker_dispatches_total: dict[tuple[str, str, str], int] = {}
        self.webhook_ingestions_total: dict[tuple[str, str], int] = {}

    def record_request(self, endpoint: str, status: int) -> None:
        key = (endpoint, status)
        with self._lock:
            self.requests_total[key] = self.requests_total.get(key, 0) + 1

    def record_scrobble(self, media_type: str, status: str = "success") -> None:
        key = (media_type or "unknown", status)
        with self._lock:
            self.scrobbles_total[key] = self.scrobbles_total.get(key, 0) + 1

    def record_rating(self, status: str = "success") -> None:
        with self._lock:
            self.ratings_total[status] = self.ratings_total.get(status, 0) + 1

    def record_collection(self, media_type: str, status: str = "success") -> None:
        key = (media_type or "unknown", status)
        with self._lock:
            self.collections_total[key] = self.collections_total.get(key, 0) + 1

    def record_cowatch(self, status: str = "success") -> None:
        with self._lock:
            self.cowatch_total[status] = self.cowatch_total.get(status, 0) + 1

    def record_tracker_dispatch(self, tracker: str, media_type: str, outcome: str) -> None:
        safe_tracker = (tracker or "").strip().lower()
        if safe_tracker not in _ALLOWED_TRACKERS:
            safe_tracker = "other"
        safe_media_type = (media_type or "").strip().lower()
        if safe_media_type not in _ALLOWED_MEDIA_TYPES:
            safe_media_type = "unknown"
        safe_outcome = (outcome or "").strip().lower()
        if safe_outcome not in _ALLOWED_DISPATCH_OUTCOMES:
            safe_outcome = "other"
        key = (safe_tracker, safe_media_type, safe_outcome)
        with self._lock:
            self.tracker_dispatches_total[key] = self.tracker_dispatches_total.get(key, 0) + 1

    def record_webhook_ingestion(self, server: str, outcome: str) -> None:
        safe_server = (server or "").strip().lower()
        if safe_server not in _ALLOWED_SERVERS:
            safe_server = "other"
        safe_outcome = (outcome or "").strip().lower()
        if safe_outcome not in _ALLOWED_INGESTION_OUTCOMES:
            safe_outcome = "other"
        key = (safe_server, safe_outcome)
        with self._lock:
            self.webhook_ingestions_total[key] = self.webhook_ingestions_total.get(key, 0) + 1

    def record_collection_policy(self, origin: str, outcome: str, source: str = "unknown") -> None:
        safe_origin = origin if origin in _ALLOWED_COLLECTION_ORIGINS else "other"
        safe_outcome = outcome if outcome in _ALLOWED_COLLECTION_OUTCOMES else "other"
        safe_source = source if source in _ALLOWED_COLLECTION_SOURCES else "unknown"
        key = (safe_origin, safe_outcome, safe_source)
        with self._lock:
            self.collection_policy_total[key] = self.collection_policy_total.get(key, 0) + 1

    def get_collection_policy_summary(self) -> dict[str, Any]:
        with self._lock:
            snapshot = dict(self.collection_policy_total)
        by_origin: dict[str, dict[str, int]] = {}
        totals = {"attempted": 0, "blocked": 0, "succeeded": 0, "failed": 0}
        for (origin, outcome, _source), count in sorted(snapshot.items()):
            origin_counts = by_origin.setdefault(origin, {})
            origin_counts[outcome] = origin_counts.get(outcome, 0) + count
            if outcome in totals:
                totals[outcome] += count
        return {"totals": totals, "by_origin": by_origin}

    def record_failure_alert(self, category: str, tracker: str, reason: str, disposition: str) -> None:
        allowed_categories = {
            "watch_history",
            "collection_quota",
            "collection_failure",
            "realtime_playback",
            "reconciliation",
            "cowatch",
            "rating",
            "operational",
        }
        allowed_trackers = {"trakt", "simkl", "anilist", "mal", "tmdb", "letterboxd", "system"}
        allowed_reasons = {
            "collection_limit_reached",
            "id_err",
            "not_found",
            "rate_limited",
            "transient",
            "auth_required",
            "uncertain_history",
            "permanent",
            "unknown_failure",
        }
        allowed_dispositions = {"sent", "partial", "suppressed", "disabled", "failed", "recovered"}
        key = (
            category if category in allowed_categories else "operational",
            tracker if tracker in allowed_trackers else "other",
            reason if reason in allowed_reasons else "unknown_failure",
            disposition if disposition in allowed_dispositions else "other",
        )
        with self._lock:
            self.failure_alerts_total[key] = self.failure_alerts_total.get(key, 0) + 1

    def generate_prometheus_text(
        self,
        uptime_seconds: float,
        queue_pending: int = 0,
        active_streams: int = 0,
    ) -> str:
        """Produce Prometheus exposition text (version 0.0.4)."""
        lines: list[str] = [
            "# HELP plex_trakt_uptime_seconds Total runtime of the plex-trakt-webhook service in seconds.",
            "# TYPE plex_trakt_uptime_seconds gauge",
            f"plex_trakt_uptime_seconds {uptime_seconds:.1f}",
            "",
            "# HELP plex_trakt_active_streams Current count of active Plex playback sessions.",
            "# TYPE plex_trakt_active_streams gauge",
            f"plex_trakt_active_streams {active_streams}",
            "",
            "# HELP plex_trakt_queue_pending Count of items awaiting retry in offline SQLite queue.",
            "# TYPE plex_trakt_queue_pending gauge",
            f"plex_trakt_queue_pending {queue_pending}",
            "",
        ]

        with self._lock:
            req_snapshot = dict(self.requests_total)
            scrobble_snapshot = dict(self.scrobbles_total)
            rating_snapshot = dict(self.ratings_total)
            col_snapshot = dict(self.collections_total)
            cowatch_snapshot = dict(self.cowatch_total)
            col_policy_snapshot = dict(self.collection_policy_total)
            failure_alert_snapshot = dict(self.failure_alerts_total)
            tracker_dispatch_snapshot = dict(self.tracker_dispatches_total)
            webhook_ingestion_snapshot = dict(self.webhook_ingestions_total)

        # Requests
        lines.append("# HELP plex_trakt_requests_total Total HTTP requests handled by endpoint.")
        lines.append("# TYPE plex_trakt_requests_total counter")
        if req_snapshot:
            for (ep, code), count in sorted(req_snapshot.items()):
                lines.append(f'plex_trakt_requests_total{{endpoint="{ep}",status="{code}"}} {count}')
        else:
            lines.append('plex_trakt_requests_total{endpoint="webhook",status="200"} 0')
        lines.append("")

        # Scrobbles
        lines.append("# HELP plex_trakt_scrobbles_total Total scrobble events sent to Trakt.")
        lines.append("# TYPE plex_trakt_scrobbles_total counter")
        if scrobble_snapshot:
            for (mtype, st), count in sorted(scrobble_snapshot.items()):
                lines.append(f'plex_trakt_scrobbles_total{{media_type="{mtype}",status="{st}"}} {count}')
        else:
            lines.append('plex_trakt_scrobbles_total{media_type="movie",status="success"} 0')
            lines.append('plex_trakt_scrobbles_total{media_type="episode",status="success"} 0')
        lines.append("")

        # Ratings
        lines.append("# HELP plex_trakt_ratings_total Total ratings synchronized to Trakt.")
        lines.append("# TYPE plex_trakt_ratings_total counter")
        if rating_snapshot:
            for st, count in sorted(rating_snapshot.items()):
                lines.append(f'plex_trakt_ratings_total{{status="{st}"}} {count}')
        else:
            lines.append('plex_trakt_ratings_total{status="success"} 0')
        lines.append("")

        # Collection
        lines.append("# HELP plex_trakt_collections_total Total media items synced to Trakt collection.")
        lines.append("# TYPE plex_trakt_collections_total counter")
        if col_snapshot:
            for (mtype, st), count in sorted(col_snapshot.items()):
                lines.append(f'plex_trakt_collections_total{{media_type="{mtype}",status="{st}"}} {count}')
        else:
            lines.append('plex_trakt_collections_total{media_type="movie",status="success"} 0')
            lines.append('plex_trakt_collections_total{media_type="episode",status="success"} 0')
        lines.append("")

        # Co-Watch
        lines.append("# HELP plex_trakt_cowatch_total Total co-watch dual-scrobbles executed.")
        lines.append("# TYPE plex_trakt_cowatch_total counter")
        if cowatch_snapshot:
            for st, count in sorted(cowatch_snapshot.items()):
                lines.append(f'plex_trakt_cowatch_total{{status="{st}"}} {count}')
        else:
            lines.append('plex_trakt_cowatch_total{status="success"} 0')
        lines.append("")

        # Collection Policy Enforcement
        lines.append("# HELP omniscrobble_collection_policy_total Collection write attempts and policy blocks.")
        lines.append("# TYPE omniscrobble_collection_policy_total counter")
        for (origin, outcome, source), count in sorted(col_policy_snapshot.items()):
            lines.append(
                "omniscrobble_collection_policy_total"
                f'{{origin="{origin}",outcome="{outcome}",source="{source}"}} {count}'
            )
        lines.append("")

        # Failure Alert Policy
        lines.append("# HELP omniscrobble_failure_alerts_total Failure alert policy outcomes.")
        lines.append("# TYPE omniscrobble_failure_alerts_total counter")
        for (category, tracker, reason, disposition), count in sorted(failure_alert_snapshot.items()):
            lines.append(
                "omniscrobble_failure_alerts_total"
                f'{{category="{category}",tracker="{tracker}",reason="{reason}",disposition="{disposition}"}} {count}'
            )
        lines.append("")

        # Per-Tracker Dispatches (allowlisted low-cardinality labels only)
        lines.append("# HELP omniscrobble_tracker_dispatches_total Total tracker dispatch outcomes by destination.")
        lines.append("# TYPE omniscrobble_tracker_dispatches_total counter")
        for (tracker, mtype, outcome), count in sorted(tracker_dispatch_snapshot.items()):
            lines.append(
                "omniscrobble_tracker_dispatches_total"
                f'{{tracker="{tracker}",media_type="{mtype}",outcome="{outcome}"}} {count}'
            )
        lines.append("")

        # Per-Server Webhook Ingestions (allowlisted low-cardinality labels only)
        lines.append("# HELP omniscrobble_webhook_ingestions_total Total webhook ingestion outcomes by server.")
        lines.append("# TYPE omniscrobble_webhook_ingestions_total counter")
        for (server, outcome), count in sorted(webhook_ingestion_snapshot.items()):
            lines.append(f'omniscrobble_webhook_ingestions_total{{server="{server}",outcome="{outcome}"}} {count}')
        lines.append("")

        return "\n".join(lines) + "\n"


def __getattr__(name: str) -> Any:
    if name == "metrics_registry":
        from app.main import runtime

        return runtime.metrics_registry
    raise AttributeError(name)
