"""Per-application HTTP handlers and runtime state during CQ2 migration."""

import asyncio
import csv
import datetime
import html as html
import io
import json
import logging
import os
import secrets
import sqlite3
import stat
import time
import zipfile
from collections import Counter, deque
from collections.abc import Callable
from contextlib import asynccontextmanager, nullcontext
from datetime import timezone
from hashlib import sha256
from pathlib import Path, PurePosixPath
from typing import Annotated, Any, Literal, Optional

import httpx
import uvicorn as uvicorn
from fastapi import FastAPI, Header, HTTPException, Query, Request, Response
from fastapi import Form as Form
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.responses import JSONResponse as JSONResponse
from pydantic import BaseModel, Field

from app.application import create_app, is_https_request
from app.application import security_and_cache_middleware as security_and_cache_middleware
from app.clients.anilist_client import AniListClient as AniListClient
from app.clients.letterboxd_client import LetterboxdClient as LetterboxdClient
from app.clients.mal_client import MyAnimeListClient as MyAnimeListClient
from app.clients.overseerr_client import OverseerrClient
from app.clients.plex_api_client import PLEX_PLAYBACK_READ_TIMEOUT
from app.clients.plex_api_client import PlexApiClient as PlexApiClient
from app.clients.radarr_client import RadarrClient
from app.clients.simkl_client import SimklClient as SimklClient
from app.clients.sonarr_client import (
    SonarrClient,
)
from app.clients.sonarr_client import parse_radarr_webhook as parse_radarr_webhook
from app.clients.sonarr_client import parse_sonarr_webhook as parse_sonarr_webhook
from app.clients.tmdb_client import TMDbClient as TMDbClient
from app.clients.trakt_client import TraktClient as TraktClient
from app.clocks import Sleep, resolve_sleep, wait_for_event
from app.composition import ProductionServices, build_services
from app.config import Config
from app.dependencies import TrackerClients
from app.emby_parser import parse_emby_webhook as parse_emby_webhook
from app.jellyfin_parser import parse_jellyfin_webhook as parse_jellyfin_webhook
from app.lifecycle import ApplicationLifecycle
from app.media_identity import (
    normalize_plex_account_id,
    normalize_plex_rating_key,
    normalize_plex_uuid,
    playback_source,
)
from app.metrics import MetricsRegistry
from app.plex_parser import ParsedMedia, PlexItemState, PlexSessionObservation
from app.plex_parser import parse_plex_webhook as parse_plex_webhook
from app.resources import construction_scope
from app.routes.accounts import DashboardAccountHandlers
from app.routes.accounts import create_router as create_accounts_router
from app.routes.acquisition import (
    AcquisitionHandlers,
    ArrAddRequest,
    ArrTestConnectionRequest,
)
from app.routes.acquisition import (
    create_router as create_acquisition_router,
)
from app.routes.activity import ActivityHandlers
from app.routes.activity import create_router as create_activity_router
from app.routes.analytics import create_router as create_analytics_router
from app.routes.automation import AutomationEvaluationRequest as AutomationEvaluationRequest
from app.routes.automation import AutomationHandlers
from app.routes.automation import AutomationReviewDecision as AutomationReviewDecision
from app.routes.automation import AutomationRulesPreviewRequest as AutomationRulesPreviewRequest
from app.routes.automation import create_router as create_automation_router
from app.routes.backups import create_router as create_backups_router
from app.routes.dashboard import DashboardHandlers
from app.routes.dashboard import create_router as create_dashboard_router
from app.routes.household import create_router as create_household_router
from app.routes.incognito import IncognitoHandlers
from app.routes.incognito import create_router as create_incognito_router
from app.routes.ingestion import IngestionHandlers
from app.routes.ingestion import StandaloneScrobblePayload as StandaloneScrobblePayload
from app.routes.integrations import (
    DevicePollRequest,
    SimklPollRequest,
    TokenSubmitRequest,
    TrackerAccountHandlers,
    TrackerDiagnosticsHandlers,
)
from app.routes.integrations import (
    create_router as create_integrations_router,
)
from app.routes.manual import ManualScrobbleHandlers
from app.routes.media import create_router as create_media_router
from app.routes.queue import QueueHandlers, QueueInspectorStatus, QueueItemRetryRequest
from app.routes.queue import QueuePruneRequest as QueuePruneRequest
from app.routes.queue import create_router as create_queue_router
from app.routes.reconciliation import (
    CrossSyncExecuteRequest,
    CrossTrackerSyncHandlers,
    MediaServerTestConnectionRequest,
    MediaServerWebhookHandlers,
    ReconcileRequest,
    ReconcileSettingsRequest,
    ReconciliationSettingsHandlers,
    ReconciliationWorkflowHandlers,
    RegisterWebhookRequest,
)
from app.routes.reconciliation import (
    PlexTestConnectionRequest as PlexTestConnectionRequest,
)
from app.routes.reconciliation import (
    create_router as create_reconciliation_router,
)
from app.routes.recovery import RecoveryConnectionTestRequest, RecoveryHandlers
from app.routes.recovery import router as recovery_router
from app.routes.settings import NotificationRoutePreviewRequest as NotificationRoutePreviewRequest
from app.routes.settings import NotificationTestRequest as NotificationTestRequest
from app.routes.settings import SettingsHandlers
from app.routes.settings import SettingsToggleRequest as SettingsToggleRequest
from app.routes.settings import SettingsUpdateRequest as SettingsUpdateRequest
from app.routes.settings import create_router as create_settings_router
from app.routes.system import create_router as create_system_router
from app.routes.watch_lists import create_router as create_watch_lists_router
from app.routes.webhooks import ReplayWebhookRequest as ReplayWebhookRequest
from app.routes.webhooks import TestWebhookRequest as TestWebhookRequest
from app.routes.webhooks import WebhookHandlers
from app.routes.webhooks import create_router as create_webhooks_router
from app.services.activity_delivery import ActivityDeliveryManager, sanitize_activity_delivery_fields
from app.services.anime_resolver import AnimeResolver as AnimeResolver
from app.services.atomic_writer import atomic_write_json
from app.services.automation_review import REVIEW_EVIDENCE_KEY, ReviewEvidence
from app.services.automation_rules import AutomationRuleError as AutomationRuleError
from app.services.automation_rules import AutomationRulesManager as AutomationRulesManager
from app.services.backup_manifest import (
    BACKUP_FILES,
    PRIMARY_TOKENS,
    backup_category,
    checked_backup_path,
    read_backup_upload,
    write_restored_file,
)
from app.services.compatibility_manager import CompatibilityManager as CompatibilityManager
from app.services.cross_tracker_sync import CrossTrackerSyncManager as CrossTrackerSyncManager
from app.services.dashboard_auth_manager import DashboardAuthManager as DashboardAuthManager
from app.services.dashboard_auth_manager import DashboardPrincipal
from app.services.dashboard_renderer import (
    DashboardRenderer,
)
from app.services.dashboard_renderer import (
    format_action_label as format_action_label,
)
from app.services.dashboard_renderer import (
    render_status_badge as render_status_badge,
)
from app.services.dashboard_renderer import (
    render_tracker_delivery_badges as render_tracker_delivery_badges,
)
from app.services.dashboard_renderer import (
    should_display_cowatch_badge as should_display_cowatch_badge,
)
from app.services.dashboard_view import DashboardViewBuilder
from app.services.decision_trace import capture_decision_trace, update_trace_delivery
from app.services.demo_manager import DemoManager
from app.services.eligibility import (
    EligibilityDecision,
    blocked_media_send,
    is_viewing_observation,
    send_with_eligibility,
)
from app.services.household_manager import HouseholdManager as HouseholdManager
from app.services.incognito_store import IncognitoStoreError
from app.services.log_context import install_access_redaction
from app.services.manual_scrobble import ManualScrobbleRequest as ManualScrobbleRequest
from app.services.manual_scrobble import ManualScrobbleWorkflow
from app.services.manual_scrobble import RemoveHistoryRequest as RemoveHistoryRequest
from app.services.media_events import MediaEventProcessor, PlexTerminalProgress
from app.services.multi_tracker import MultiTrackerManager as MultiTrackerManager
from app.services.operation_conversion import observation_from_media
from app.services.playback_manager import (
    PLEX_COMPLETION_OFFSET_MAX_AGE,
    PlexPollCandidate,
    PlexStartDelivery,
    measured_progress,
)
from app.services.queue_manager import LiveCompletionRetry, PreparedSimklCompletion, QueueRestoreBusy, process_queue
from app.services.queue_manager import QueueManager as QueueManager
from app.services.recovery_diagnostics import RecoveryDiagnostics
from app.services.result_normalizer import (
    RetryDisposition,
    aggregate_delivery_states,
    delivery_outcome,
    normalize_result,
    trakt_history_result,
    trakt_rating_result,
)
from app.services.retained_activity import (
    ACTIVITY_SESSION_KEY,
    visible_activity_json,
    visible_activity_rows,
    visible_log_lines,
)
from app.services.token_health_monitor import TokenHealthMonitor
from app.services.tracker_adapters import SimklDeliveryAdapter
from app.services.user_manager import is_valid_named_profile, named_profile_key
from app.services.watch_list_manager import WatchListError
from app.services.watch_list_manager import WatchListManager as WatchListManager
from app.transports import TransportFactory

TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"

COMPONENTS_DIR = TEMPLATES_DIR / "dashboard"

AUTH_LOCKED_HTML = (TEMPLATES_DIR / "auth_locked.html").read_text(encoding="utf-8")

AUTH_HTML = (TEMPLATES_DIR / "auth.html").read_text(encoding="utf-8")

AUTH_SIMKL_HTML = (TEMPLATES_DIR / "auth_simkl.html").read_text(encoding="utf-8")

AUTH_ANILIST_HTML = (TEMPLATES_DIR / "auth_anilist.html").read_text(encoding="utf-8")

AUTH_MAL_HTML = (TEMPLATES_DIR / "auth_mal.html").read_text(encoding="utf-8")


def load_dashboard_template(
    *,
    templates_dir: Path | None = None,
    components_dir: Path | None = None,
) -> str:
    """Assemble dashboard HTML from its shell and reusable feature template components."""
    root_templates = templates_dir or TEMPLATES_DIR
    root_components = (components_dir or COMPONENTS_DIR).resolve()
    marker_start = "<!-- COMPONENT:"

    def _expand(content: str, stack: tuple[str, ...]) -> str:
        rendered = content
        while marker_start in rendered:
            start = rendered.index(marker_start)
            end = rendered.index("-->", start) + 3
            component_name = rendered[start + len(marker_start) : end - 3].strip()
            if not component_name or component_name.startswith("/") or ".." in Path(component_name).parts:
                raise ValueError(f"Invalid dashboard template component name: {component_name!r}")
            if component_name in stack:
                cycle = " -> ".join((*stack, component_name))
                raise ValueError(f"Cyclic dashboard template component include detected: {cycle}")
            component_path = (root_components / f"{component_name}.html").resolve()
            if not component_path.is_relative_to(root_components):
                raise ValueError(f"Dashboard template component escapes components directory: {component_name!r}")
            if not component_path.is_file():
                raise FileNotFoundError(f"Dashboard template component not found: {component_path}")
            component_html = _expand(component_path.read_text(encoding="utf-8"), (*stack, component_name))
            rendered = rendered[:start] + component_html + rendered[end:]
        return rendered

    shell_html = (root_templates / "dashboard.html").read_text(encoding="utf-8")
    return _expand(shell_html, ("dashboard",))


DASHBOARD_HTML = load_dashboard_template()

STYLESHEET_PATH = Path(__file__).resolve().parent / "static" / "dashboard.css"

THEME_STYLESHEET_PATH = Path(__file__).resolve().parent / "static" / "dashboard-theme.css"

SCRIPT_PATH = Path(__file__).resolve().parent / "static" / "dashboard.js"

REPO_URL = "https://github.com/selits/omniscrobble"


OMNISCROBBLE_ICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox='
    '"0 0 512 512" width="100%" height="100%">\n  <def'
    's>\n    <linearGradient id="bgGrad" x1="0%" y1="0'
    '%" x2="100%" y2="100%">\n      <stop offset="0%" '
    'stop-color="#0f172a" />\n      <stop offset="100%'
    '" stop-color="#090d16" />\n    </linearGradient>\n'
    '    <linearGradient id="arrowGradTop" x1="0%" y1'
    '="0%" x2="100%" y2="100%">\n      <stop offset="0'
    '%" stop-color="#38bdf8" />\n      <stop offset="5'
    '0%" stop-color="#0284c7" />\n      <stop offset="'
    '100%" stop-color="#0369a1" />\n    </linearGradie'
    'nt>\n    <linearGradient id="arrowGradBottom" x1='
    '"0%" y1="100%" x2="100%" y2="0%">\n      <stop of'
    'fset="0%" stop-color="#38bdf8" />\n      <stop of'
    'fset="50%" stop-color="#0284c7" />\n      <stop o'
    'ffset="100%" stop-color="#0369a1" />\n    </linea'
    'rGradient>\n    <linearGradient id="highlightGrad'
    '" x1="0%" y1="0%" x2="100%" y2="100%">\n      <st'
    'op offset="0%" stop-color="#7dd3fc" />\n      <st'
    'op offset="100%" stop-color="#0284c7" />\n    </l'
    'inearGradient>\n    <linearGradient id="innerDisc'
    'Grad" x1="0%" y1="0%" x2="0%" y2="100%">\n      <'
    'stop offset="0%" stop-color="#1e293b" />\n      <'
    'stop offset="100%" stop-color="#0f172a" />\n    <'
    '/linearGradient>\n    <filter id="subtleDrop" x="'
    '-15%" y="-15%" width="130%" height="130%">\n     '
    ' <feDropShadow dx="0" dy="6" stdDeviation="10" f'
    'lood-color="#000000" flood-opacity="0.4" />\n    '
    '</filter>\n  </defs>\n\n  <rect width="512" height='
    '"512" rx="112" fill="url(#bgGrad)" />\n\n  <g filt'
    'er="url(#subtleDrop)">\n    <!-- Top-Right Clockw'
    'ise Arrow -->\n    <path d="M 405 285 C 418 200 3'
    "60 98 256 98 C 190 98 135 135 110 188 L 86 160 L"
    " 98 238 L 174 220 L 148 194 C 168 152 210 126 25"
    '6 126 C 340 126 388 206 376 280 Z" fill="url(#ar'
    'rowGradTop)" />\n    \n    <!-- Bottom-Left Clockw'
    'ise Arrow -->\n    <path d="M 107 227 C 94 312 15'
    "2 414 256 414 C 322 414 377 377 402 324 L 426 35"
    "2 L 414 274 L 338 292 L 364 318 C 344 360 302 38"
    '6 256 386 C 172 386 124 306 136 232 Z" fill="url'
    '(#arrowGradBottom)" />\n\n    <!-- Motion Echo Arc'
    's -->\n    <path d="M 390 220 C 378 160 326 122 2'
    '60 122" fill="none" stroke="url(#highlightGrad)"'
    ' stroke-width="6" stroke-linecap="round" opacity'
    '="0.75" />\n    <path d="M 122 292 C 134 352 186 '
    '390 252 390" fill="none" stroke="url(#highlightG'
    'rad)" stroke-width="6" stroke-linecap="round" op'
    'acity="0.75" />\n\n    <!-- Center Disc & Film Fra'
    'me -->\n    <circle cx="256" cy="256" r="114" fil'
    'l="url(#innerDiscGrad)" stroke="#334155" stroke-'
    'width="5" />\n    <rect x="182" y="174" width="14'
    '8" height="164" rx="22" fill="#1e293b" stroke="#'
    '475569" stroke-width="3.5" />\n\n    <!-- Left Spr'
    'ockets -->\n    <rect x="193" y="188" width="14" '
    'height="18" rx="3.5" fill="#0f172a" />\n    <rect'
    ' x="193" y="217" width="14" height="18" rx="3.5"'
    ' fill="#0f172a" />\n    <rect x="193" y="247" wid'
    'th="14" height="18" rx="3.5" fill="#0f172a" />\n '
    '   <rect x="193" y="277" width="14" height="18" '
    'rx="3.5" fill="#0f172a" />\n    <rect x="193" y="'
    '306" width="14" height="18" rx="3.5" fill="#0f17'
    '2a" />\n\n    <!-- Right Sprockets -->\n    <rect x'
    '="305" y="188" width="14" height="18" rx="3.5" f'
    'ill="#0f172a" />\n    <rect x="305" y="217" width'
    '="14" height="18" rx="3.5" fill="#0f172a" />\n   '
    ' <rect x="305" y="247" width="14" height="18" rx'
    '="3.5" fill="#0f172a" />\n    <rect x="305" y="27'
    '7" width="14" height="18" rx="3.5" fill="#0f172a'
    '" />\n    <rect x="305" y="306" width="14" height'
    '="18" rx="3.5" fill="#0f172a" />\n\n    <!-- Play '
    'Button Triangle -->\n    <polygon points="242,216'
    ' 296,256 242,296" fill="#f8fafc" stroke="#f8fafc'
    '" stroke-width="6" stroke-linejoin="round" />\n  '
    "</g>\n</svg>"
)

BACKUP_FORMAT_VERSION = 1

MAX_BACKUP_ENTRIES = 500

MAX_BACKUP_ARCHIVE_BYTES = 300 * 1024 * 1024

MAX_BACKUP_UNCOMPRESSED_BYTES = 256 * 1024 * 1024


class WatchlistRequest(BaseModel):
    media_type: str  # "movie" or "show" or "episode"
    title: str
    year: Optional[int] = None
    ids: dict[str, Any] = {}


class WatchListCreateRequest(BaseModel):
    name: str


class WatchListItemRequest(BaseModel):
    title: str
    media_type: str
    year: Optional[int] = None
    ids: dict[str, Any] = Field(default_factory=dict)
    poster_url: Optional[str] = None
    tags: list[str] = Field(default_factory=list)
    notes: Optional[str] = None


class WatchListItemUpdateRequest(BaseModel):
    title: Optional[str] = None
    media_type: Optional[str] = None
    year: Optional[int] = None
    ids: Optional[dict[str, Any]] = None
    poster_url: Optional[str] = None
    tags: Optional[list[str]] = None
    notes: Optional[str] = None


class WatchListOrderRequest(BaseModel):
    item_ids: list[str]


class WatchListImportRequest(BaseModel):
    data: Any
    replace: bool = False


class WatchListAccessRequest(BaseModel):
    members: dict[str, str] = Field(default_factory=dict)


class WatchListAutomationRequest(BaseModel):
    action: Literal["manual", "request", "acquire"]


class AddShowRequest(BaseModel):
    show: str


class CowatchSyncRequest(BaseModel):
    media_type: str
    title: str
    year: Optional[int] = None
    season: Optional[int] = None
    episode: Optional[int] = None
    ids: dict[str, Any] = {}
    target_user: Optional[str] = None


class AddDeviceRequest(BaseModel):
    device: str


class CowatchSettingsRequest(BaseModel):
    co_watch_movies: Optional[bool] = None


class CowatchSessionOverrideRequest(BaseModel):
    session_key: str
    mode: Literal["include", "exclude", "default"]


class HouseholdRuleRequest(BaseModel):
    id: Optional[str] = None
    name: str
    targets: list[str]
    devices: Optional[list[str]] = None
    shows: Optional[list[str]] = None
    media_types: Optional[list[str]] = None
    enabled: Optional[bool] = True


MAX_FAILED_UNLOCK_ATTEMPTS = 5

UNLOCK_LOCKOUT_SECONDS = 60
PLEX_TERMINAL_RESOLUTION_WINDOW = 30.0
PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS = 5.0
MAX_PLEX_AWAITING_FAST_RETRIES = 6


class AdminUnlockRequest(BaseModel):
    token: str


class ProductionRuntime:
    """Own the complete route graph, state, policy callbacks and worker references."""

    ParsedMedia = ParsedMedia
    TEMPLATES_DIR = TEMPLATES_DIR
    COMPONENTS_DIR = COMPONENTS_DIR
    AUTH_LOCKED_HTML = AUTH_LOCKED_HTML
    AUTH_HTML = AUTH_HTML
    AUTH_SIMKL_HTML = AUTH_SIMKL_HTML
    AUTH_ANILIST_HTML = AUTH_ANILIST_HTML
    AUTH_MAL_HTML = AUTH_MAL_HTML
    DASHBOARD_HTML = DASHBOARD_HTML
    STYLESHEET_PATH = STYLESHEET_PATH
    THEME_STYLESHEET_PATH = THEME_STYLESHEET_PATH
    SCRIPT_PATH = SCRIPT_PATH
    REPO_URL = REPO_URL
    OMNISCROBBLE_ICON_SVG = OMNISCROBBLE_ICON_SVG
    BACKUP_FORMAT_VERSION = BACKUP_FORMAT_VERSION
    MAX_BACKUP_ENTRIES = MAX_BACKUP_ENTRIES
    MAX_BACKUP_ARCHIVE_BYTES = MAX_BACKUP_ARCHIVE_BYTES
    MAX_BACKUP_UNCOMPRESSED_BYTES = MAX_BACKUP_UNCOMPRESSED_BYTES
    MAX_FAILED_UNLOCK_ATTEMPTS = MAX_FAILED_UNLOCK_ATTEMPTS
    UNLOCK_LOCKOUT_SECONDS = UNLOCK_LOCKOUT_SECONDS

    def __init__(
        self,
        config,
        services: ProductionServices | None = None,
        *,
        version: str,
        clock=None,
        monotonic=None,
        transport_factory: TransportFactory | None = None,
        sleep: Sleep | None = None,
    ):
        self.config = config
        self.Config = config
        self.APP_VERSION = version
        self.transport_factory = (
            transport_factory
            if transport_factory is not None
            else (services.transport_factory if services is not None else None)
        )
        self.sleep = resolve_sleep(sleep if sleep is not None else (services.sleep if services is not None else None))
        self.clock = clock or (lambda: time.time())
        self.monotonic = monotonic or (lambda: time.monotonic())
        self.demo_mgr = DemoManager(clock=self.clock)
        self.metrics_registry = MetricsRegistry()
        self.process_queue = process_queue
        self.logger = logging.getLogger("plex_trakt_scrobbler")
        self._plex_poll_status: dict[str, Any] = {}
        self._plex_poll_lock = asyncio.Lock()
        self._plex_poll_failures = 0
        self._plex_retry_at = 0.0
        self._plex_targeted_refresh_task: asyncio.Task[Any] | None = None
        self._plex_targeted_candidates: list[PlexPollCandidate] | None = None
        self._plex_targeted_refresh_pending = False
        self._plex_awaiting_retry_counts: dict[str, int] = {}
        self._resumed_plex_terminals: set[tuple[str, str]] = set()
        self.application_services = (
            services
            if services is not None
            else build_services(config, clock=self.clock, transport_factory=self.transport_factory, sleep=self.sleep)
        )
        with construction_scope() as resources:
            if services is None:
                resources.callback(self.application_services.logs.close)
            archive = self.application_services.logs.archive_handler
            resources.callback(setattr, archive, "maxBytes", archive.maxBytes)
            resources.callback(setattr, archive, "backupCount", archive.backupCount)
            self._assemble()

    def _assemble(self):
        """Register the complete controller before publishing its graph bindings."""
        self.log_mgr = self.application_services.logs
        self.lifecycle = ApplicationLifecycle(
            self.config,
            self.application_services,
            self.logger,
            clock=self.clock,
            monotonic=self.monotonic,
            sleep=self.sleep,
        )
        self.dashboard_renderer = DashboardRenderer(config=self.config, settings=self.application_services.settings)
        self.trakt = self.application_services.trackers.trakt
        self.simkl = self.application_services.trackers.simkl
        self.anilist = self.application_services.trackers.anilist
        self.mal = self.application_services.trackers.mal
        self.tmdb = self.application_services.trackers.tmdb
        self.letterboxd = self.application_services.trackers.letterboxd
        self.settings_mgr = self.application_services.settings
        self.playback_mgr = self.application_services.playback
        self.queue_mgr = self.application_services.queue
        self.user_mgr = self.application_services.users
        self.cowatch_mgr = self.household_mgr = self.application_services.household
        self.reverse_sync_mgr = self.application_services.reconciliation
        self.notifier = self.application_services.notifications
        self.token_health_mgr = TokenHealthMonitor(
            self.config,
            notifications=self.notifier,
            clock=self.clock,
            settings=self.settings_mgr,
        )
        self.arr_bridge = self.application_services.acquisition
        self.cloud_sync_mgr = self.application_services.cloud_sync
        self._diary_snapshot_expiry: float | None = None
        self._diary_expiry_task: asyncio.Task[Any] | None = None
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self.cloud_sync_mgr.on_diary_snapshot_written = self._sync_diary_snapshot_expiry
        self.cross_tracker_sync = self.application_services.cross_sync
        self.dashboard_auth_mgr = self.application_services.auth
        self.incognito_mgr = self.application_services.incognito
        self.anime_resolver = self.application_services.anime_resolver
        self.multi_tracker = self.application_services.multi_tracker
        self.watch_list_mgr = self.application_services.watch_lists
        self.automation_rules_mgr = self.application_services.automation_rules
        self.compatibility_mgr = self.application_services.compatibility
        self.digest_mgr = self.application_services.digest
        self.loop_prevention = self.application_services.loop_prevention
        self.analytics_mgr = self.application_services.analytics
        self.demo_mgr.analytics = self.analytics_mgr
        self.webhook_debugger = self.application_services.webhook_debugger
        self.sonarr = self.application_services.sonarr
        self.radarr = self.application_services.radarr
        self.SERVER_START_TIME = self.clock()
        self.STATS_FILE = self.config.BASE_DIR / "data" / "stats.json"
        self.EVENTS_FILE = self.config.BASE_DIR / "data" / "events.json"
        self.scrobble_stats: dict[str, int] = {
            "total": 0,
            "movies": 0,
            "episodes": 0,
            "ratings": 0,
            "collections": 0,
            "watch_minutes": 0,
        }
        self.scrobble_stats.update(self.load_scrobble_stats())
        self.reverse_sync_config_updated: asyncio.Event = asyncio.Event()
        self.app = create_app(self.config, self.application_services, version=self.APP_VERSION, lifespan=self.lifespan)
        self.MAX_HISTORY = max(10, getattr(self.config, "MAX_EVENT_HISTORY", 100))
        self.recent_events: deque[dict[str, Any]] = deque(maxlen=self.MAX_HISTORY)
        self.reload_recent_events_in_place()
        self.activity_delivery_mgr = ActivityDeliveryManager(
            events=self.recent_events,
            save_events=self.save_recent_events,
            queue=self.queue_mgr,
            log_manager=self.log_mgr,
            notifier=self.notifier,
            task_factory=self.create_task,
            clock=self.clock,
        )
        self._tracker_result_state = self.activity_delivery_mgr._tracker_result_state
        self._tracker_delivery_from_result = self.activity_delivery_mgr._tracker_delivery_from_result
        self.update_event_tracker_delivery = self.activity_delivery_mgr.update_event_tracker_delivery
        self._aggregate_delivery_status = self.activity_delivery_mgr._aggregate_delivery_status
        self._delivery_reason = self.activity_delivery_mgr._delivery_reason
        self._delivery_category = self.activity_delivery_mgr._delivery_category
        self._initial_delivery_details = self.activity_delivery_mgr._initial_delivery_details
        self.record_queue_delivery = self.activity_delivery_mgr.record_queue_delivery
        self.update_event_cowatch_status = self.activity_delivery_mgr.update_event_cowatch_status
        self.record_mirror_delivery = self.activity_delivery_mgr.record_mirror_delivery
        self.app.include_router(
            create_activity_router(
                {
                    "get_events": self.get_events,
                    "clear_events": self.clear_events,
                    "reset_stats_endpoint": self.reset_stats_endpoint,
                    "get_playback_status": self.get_playback_status,
                    "get_system_logs": self.get_system_logs,
                }
            )
        )
        self.app.include_router(
            create_queue_router(
                {
                    "retry_event_delivery": self.retry_event_delivery,
                    "list_queue_items": self.list_queue_items,
                    "retry_queue_item": self.retry_queue_item,
                    "discard_queue_item": self.discard_queue_item,
                    "trigger_queue_retry": self.trigger_queue_retry,
                    "trigger_queue_clear": self.trigger_queue_clear,
                    "trigger_queue_prune": self.trigger_queue_prune,
                }
            )
        )
        self.app.include_router(
            create_settings_router(
                {
                    "get_settings_endpoint": self.get_settings_endpoint,
                    "update_settings_endpoint": self.update_settings_endpoint,
                    "test_notification_endpoint": self.test_notification_endpoint,
                    "preview_notification_route_endpoint": self.preview_notification_route_endpoint,
                    "trigger_weekly_digest_endpoint": self.trigger_weekly_digest_endpoint,
                    "save_all_settings_alias": self.save_all_settings_alias,
                    "get_rules_endpoint": self.get_rules_endpoint,
                    "update_rules_endpoint": self.update_rules_endpoint,
                    "toggle_setting_endpoint": self.toggle_setting_endpoint,
                }
            )
        )
        self.app.include_router(
            create_automation_router(
                {
                    "get_automation_rules": self.get_automation_rules,
                    "replace_automation_rules": self.replace_automation_rules,
                    "evaluate_automation_rules": self.evaluate_automation_rules,
                    "preview_automation_rules": self.preview_automation_rules,
                    "list_automation_review_events": self.list_automation_review_events,
                    "decide_automation_review": self.decide_automation_review,
                }
            )
        )
        self.app.include_router(
            create_webhooks_router(
                {
                    "get_webhook_info": self.get_webhook_info,
                    "plex_webhook": self.plex_webhook,
                    "jellyfin_info": self.jellyfin_info,
                    "jellyfin_webhook": self.jellyfin_webhook,
                    "emby_info": self.emby_info,
                    "emby_webhook": self.emby_webhook,
                    "standalone_scrobble_info": self.standalone_scrobble_info,
                    "standalone_scrobble_endpoint": self.standalone_scrobble_endpoint,
                    "sonarr_info": self.sonarr_info,
                    "sonarr_webhook": self.sonarr_webhook,
                    "radarr_info": self.radarr_info,
                    "radarr_webhook": self.radarr_webhook,
                    "trigger_test_webhook": self.trigger_test_webhook,
                    "get_debug_webhooks": self.get_debug_webhooks,
                    "get_listen_status": self.get_listen_status,
                    "clear_debug_webhooks": self.clear_debug_webhooks,
                    "replay_debug_webhook": self.replay_debug_webhook,
                }
            )
        )
        self.trakt_user_profile: Optional[dict[str, Any]] = None
        self.app.include_router(
            create_system_router(
                {
                    "health_check": self.health_check,
                    "get_health_details": self.get_health_details,
                    "get_token_health": self.get_token_health,
                    "pwa_manifest": self.pwa_manifest,
                    "service_worker": self.service_worker,
                    "pwa_icon": self.pwa_icon,
                    "dashboard_stylesheet": self.dashboard_stylesheet,
                    "dashboard_theme_stylesheet": self.dashboard_theme_stylesheet,
                    "dashboard_script": self.dashboard_script,
                    "get_metrics": self.get_metrics,
                }
            )
        )
        self.app.include_router(
            create_backups_router(
                {
                    "export_backup": self.export_backup,
                    "list_backup_snapshots": self.list_backup_snapshots,
                    "create_backup_snapshot": self.create_backup_snapshot,
                    "preview_backup_restore": self.preview_backup_restore,
                    "import_backup": self.import_backup,
                }
            )
        )
        self.app.include_router(
            create_media_router(
                {
                    "search_media_endpoint": self.search_media_endpoint,
                    "manual_scrobble": self.manual_scrobble,
                    "remove_history_endpoint": self.remove_history_endpoint,
                    "add_to_watchlist": self.add_to_watchlist,
                }
            )
        )
        self.app.include_router(
            create_household_router(
                {
                    "get_cowatch_details": self.get_cowatch_details,
                    "add_cowatch_show": self.add_cowatch_show,
                    "delete_cowatch_show": self.delete_cowatch_show,
                    "add_cowatch_device": self.add_cowatch_device,
                    "delete_cowatch_device": self.delete_cowatch_device,
                    "get_sonarr_shows": self.get_sonarr_shows,
                    "cowatch_manual_sync": self.cowatch_manual_sync,
                    "update_cowatch_settings": self.update_cowatch_settings,
                    "set_cowatch_session_override": self.set_cowatch_session_override,
                    "get_cowatch_trackers_status": self.get_cowatch_trackers_status,
                    "get_household_rules": self.get_household_rules,
                    "save_household_rule": self.save_household_rule,
                    "delete_household_rule": self.delete_household_rule,
                    "toggle_household_rule": self.toggle_household_rule,
                }
            )
        )
        self._failed_unlock_attempts: dict[str, list[float]] = {}
        self.app.include_router(
            create_analytics_router(
                {
                    "get_analytics_summary": self.get_analytics_summary,
                    "get_analytics_wrapped": self.get_analytics_wrapped,
                    "export_analytics": self.export_analytics,
                }
            )
        )
        self.app.include_router(
            create_dashboard_router(
                {
                    "auth_page": self.auth_page,
                    "dashboard_login_page": self.dashboard_login_page,
                    "demo_dashboard": self.demo_dashboard,
                    "dashboard": self.dashboard,
                }
            )
        )
        self.app.state.recovery_health_handler = self._get_recovery_health
        self.app.state.recovery_connection_test_handler = self._test_recovery_connection
        self.app.state.diagnostics_bundle_handler = self._get_diagnostics_bundle
        self.app.include_router(recovery_router)
        self.app.include_router(
            create_watch_lists_router(
                {
                    "get_watch_lists": self.get_watch_lists,
                    "search_watch_list_anime": self.search_watch_list_anime,
                    "create_watch_list": self.create_watch_list,
                    "rename_watch_list": self.rename_watch_list,
                    "delete_watch_list": self.delete_watch_list,
                    "add_watch_list_item": self.add_watch_list_item,
                    "reorder_watch_list_items": self.reorder_watch_list_items,
                    "delete_watch_list_item": self.delete_watch_list_item,
                    "update_watch_list_item": self.update_watch_list_item,
                    "set_watch_list_access": self.set_watch_list_access,
                    "set_watch_list_automation": self.set_watch_list_automation,
                    "refresh_watch_list_availability": self.refresh_watch_list_availability,
                    "request_watch_list_item": self.request_watch_list_item,
                    "preview_watch_list_import": self.preview_watch_list_import,
                    "import_watch_lists": self.import_watch_lists,
                    "export_watch_lists": self.export_watch_lists,
                }
            )
        )
        self.dashboard_account_handlers = DashboardAccountHandlers(
            config=self.config,
            get_auth_manager=lambda: self.dashboard_auth_mgr,
            is_admin_request=self.is_admin_request,
            is_https_request=is_https_request,
            require_dashboard_permission=self.require_dashboard_permission,
            get_dashboard_principal=self.get_dashboard_principal,
            get_settings_manager=lambda: self.settings_mgr,
            get_user_manager=lambda: self.user_mgr,
            get_household_manager=lambda: self.household_mgr,
            transport_factory=self.transport_factory,
            clock=self.clock,
            on_account_deleted=self._close_deleted_account_pause,
            logger=self.logger,
        )
        self.app.include_router(
            create_accounts_router(
                {
                    "dashboard_account_login": self.dashboard_account_handlers.login,
                    "dashboard_account_logout": self.dashboard_account_handlers.logout,
                    "dashboard_account_me": self.dashboard_account_handlers.me,
                    "dashboard_media_bindings": self.dashboard_account_handlers.media_bindings,
                    "bind_dashboard_media_account": self.dashboard_account_handlers.bind_media_account,
                    "unbind_dashboard_media_account": self.dashboard_account_handlers.unbind_media_account,
                    "start_dashboard_plex_binding": self.dashboard_account_handlers.start_plex_binding,
                    "complete_dashboard_plex_binding": self.dashboard_account_handlers.complete_plex_binding,
                    "list_dashboard_accounts": self.dashboard_account_handlers.list_accounts,
                    "create_dashboard_account": self.dashboard_account_handlers.create_account,
                    "update_dashboard_account": self.dashboard_account_handlers.update_account,
                    "delete_dashboard_account": self.dashboard_account_handlers.delete_account,
                    "list_legacy_tokens": self.dashboard_account_handlers.list_legacy_tokens,
                    "reassign_legacy_token": self.dashboard_account_handlers.reassign_legacy_token,
                    "admin_unlock": self.admin_unlock,
                    "admin_lock": self.admin_lock,
                }
            )
        )
        self.acquisition_handlers = AcquisitionHandlers(
            config=self.config,
            arr_bridge=self.arr_bridge,
            settings_mgr=self.settings_mgr,
            cowatch_mgr=self.cowatch_mgr,
            is_admin_request=self.is_admin_request,
            watch_list_actor=self._watch_list_actor,
            sonarr_client=lambda **kwargs: SonarrClient(
                config=self.config, transport_factory=self.transport_factory, clock=self.clock, **kwargs
            ),
            radarr_client=lambda **kwargs: RadarrClient(
                config=self.config, transport_factory=self.transport_factory, clock=self.clock, **kwargs
            ),
            overseerr_client=lambda **kwargs: OverseerrClient(transport_factory=self.transport_factory, **kwargs),
            ecosystem_clients={
                "plex_client": self.reverse_sync_mgr.plex,
                "jellyfin_client": self.reverse_sync_mgr.jellyfin,
                "emby_client": self.reverse_sync_mgr.emby,
                "simkl_client": self.simkl,
                "anilist_client": self.anilist,
                "mal_client": self.mal,
            },
            logger=self.logger,
            monotonic=self.monotonic,
        )
        self._arr_acquisition_config_cache = self.acquisition_handlers._config_cache
        self.reconciliation_settings_handlers = ReconciliationSettingsHandlers(
            settings_mgr=self.settings_mgr,
            reverse_sync_mgr=self.reverse_sync_mgr,
            config_updated=self.reverse_sync_config_updated,
            is_admin_request=self.is_admin_request,
        )
        self.reconciliation_workflow_handlers = ReconciliationWorkflowHandlers(
            reverse_sync_mgr=self.reverse_sync_mgr,
            cloud_sync_mgr=self.cloud_sync_mgr,
            demo_mgr=self.demo_mgr,
            is_admin_request=self.is_admin_request,
            get_dashboard_principal=self.get_dashboard_principal,
            letterboxd_client=self.letterboxd,
            cross_tracker_sync=self.cross_tracker_sync,
            arr_bridge=self.arr_bridge,
        )
        self.cross_tracker_sync_handlers = CrossTrackerSyncHandlers(
            cross_tracker_sync=self.cross_tracker_sync,
            demo_mgr=self.demo_mgr,
            is_admin_request=self.is_admin_request,
            sync_mutex=self.cloud_sync_mgr.sync_mutex,
            get_dashboard_principal=self.get_dashboard_principal,
        )
        self.incognito_handlers = IncognitoHandlers(
            incognito_mgr=self.incognito_mgr,
            playback_mgr=self.playback_mgr,
            dashboard_auth_mgr=self.dashboard_auth_mgr,
            is_admin_request=self.is_admin_request,
            get_dashboard_principal=self.get_dashboard_principal,
            require_dashboard_permission=self.require_dashboard_permission,
            refresh_diary_snapshot=lambda: self.refresh_diary_snapshot(invalidate_existing=True),
            refresh_expired_diary_snapshot=self.refresh_diary_snapshot_if_expired,
        )
        self.app.include_router(
            create_incognito_router(
                {
                    "status": self.incognito_handlers.status,
                    "enable": self.incognito_handlers.enable,
                    "disable": self.incognito_handlers.disable,
                    "sessions": self.incognito_handlers.sessions,
                    "skip": self.incognito_handlers.skip,
                    "personal_status": self.incognito_handlers.personal_status,
                    "enable_personal": self.incognito_handlers.enable_personal,
                    "disable_personal": self.incognito_handlers.disable_personal,
                    "personal_sessions": self.incognito_handlers.personal_sessions,
                    "skip_personal": self.incognito_handlers.skip_personal,
                }
            )
        )
        self.media_server_webhook_handlers = MediaServerWebhookHandlers(
            reverse_sync_mgr=self.reverse_sync_mgr,
            is_admin_request=self.is_admin_request,
        )
        self._reconciliation_previews = self.reconciliation_workflow_handlers.previews
        self.app.include_router(
            create_reconciliation_router(
                {
                    "get_sync_settings": self.reconciliation_settings_handlers.get_settings,
                    "save_sync_settings": self.reconciliation_settings_handlers.save_settings,
                    "test_sync_connection": self.reconciliation_settings_handlers.test_connection,
                    "get_sync_status": self.get_sync_status,
                    "get_sync_diff": self.get_sync_diff,
                    "preview_reconciliation": self.reconciliation_workflow_handlers.preview,
                    "trigger_reconciliation": self.reconciliation_workflow_handlers.execute,
                    "get_sync_progress": self.reconciliation_workflow_handlers.get_progress,
                    "get_background_sync_status": self.reconciliation_workflow_handlers.get_background_status,
                    "trigger_background_sync": self.reconciliation_workflow_handlers.trigger_background_sync,
                    "register_server_webhook": self.media_server_webhook_handlers.register,
                    "get_cross_sync_status": self.cross_tracker_sync_handlers.get_status,
                    "get_cross_sync_diff": self.cross_tracker_sync_handlers.get_diff,
                    "scan_cross_sync_discrepancies": self.cross_tracker_sync_handlers.scan,
                    "execute_cross_sync": self.cross_tracker_sync_handlers.execute,
                    "get_cross_sync_progress": self.cross_tracker_sync_handlers.get_progress,
                    "get_cross_sync_provenance": self.cross_tracker_sync_handlers.get_provenance,
                }
            )
        )
        self.tracker_account_handlers = TrackerAccountHandlers(
            config=self.config,
            demo_mgr=self.demo_mgr,
            user_mgr=self.user_mgr,
            simkl=self.simkl,
            anilist=self.anilist,
            mal=self.mal,
            profile_for_request=self.profile_for_request,
            require_dashboard_permission=self.require_dashboard_permission,
            get_dashboard_principal=self.get_dashboard_principal,
            is_admin_request=self.is_admin_request,
            get_cached_trakt_profile=self.get_cached_trakt_profile,
            invalidate_trakt_profile=self.invalidate_trakt_user_profile,
            logger=self.logger,
            auth_locked_html=AUTH_LOCKED_HTML,
            auth_simkl_html=AUTH_SIMKL_HTML,
            auth_anilist_html=AUTH_ANILIST_HTML,
            auth_mal_html=AUTH_MAL_HTML,
        )
        self.tracker_diagnostics_handlers = TrackerDiagnosticsHandlers(
            demo_mgr=self.demo_mgr,
            multi_tracker=self.multi_tracker,
            settings_mgr=self.settings_mgr,
            is_admin_request=self.is_admin_request,
            mask_username=self.mask_username,
            anime_resolver=self.anime_resolver,
            parsed_media_type=ParsedMedia,
            tmdb=self.tmdb,
            letterboxd=self.letterboxd,
            refresh_expired_diary_snapshot=self.refresh_diary_snapshot_if_expired,
        )
        self.app.include_router(
            create_integrations_router(
                {
                    "auth_start": self.tracker_account_handlers.auth_start,
                    "auth_poll": self.tracker_account_handlers.auth_poll,
                    "get_trakt_status": self.tracker_account_handlers.get_trakt_status,
                    "disconnect_trakt": self.tracker_account_handlers.disconnect_trakt,
                    "get_simkl_status": self.tracker_account_handlers.get_simkl_status,
                    "get_simkl_pin": self.tracker_account_handlers.get_simkl_pin,
                    "poll_simkl_pin": self.tracker_account_handlers.poll_simkl_pin,
                    "disconnect_simkl": self.tracker_account_handlers.disconnect_simkl,
                    "auth_simkl_page": self.tracker_account_handlers.auth_simkl_page,
                    "get_anilist_status": self.tracker_account_handlers.get_anilist_status,
                    "save_anilist_token": self.tracker_account_handlers.save_anilist_token,
                    "disconnect_anilist": self.tracker_account_handlers.disconnect_anilist,
                    "auth_anilist_page": self.tracker_account_handlers.auth_anilist_page,
                    "get_mal_status": self.tracker_account_handlers.get_mal_status,
                    "save_mal_token": self.tracker_account_handlers.save_mal_token,
                    "disconnect_mal": self.tracker_account_handlers.disconnect_mal,
                    "auth_mal_page": self.tracker_account_handlers.auth_mal_page,
                    "resolve_anime_api": self.tracker_diagnostics_handlers.resolve_anime_api,
                    "get_multi_trackers_status": self.tracker_diagnostics_handlers.get_multi_trackers_status,
                    "get_tmdb_status": self.tracker_diagnostics_handlers.get_tmdb_status,
                    "get_letterboxd_status": self.tracker_diagnostics_handlers.get_letterboxd_status,
                    "export_letterboxd_csv": self.tracker_diagnostics_handlers.export_letterboxd_csv,
                    "get_letterboxd_diary": self.tracker_diagnostics_handlers.get_letterboxd_diary,
                }
            )
        )
        self.app.include_router(
            create_acquisition_router(
                {
                    "lookup_arr_media": self.acquisition_handlers.lookup_media,
                    "get_arr_acquisition_config": self.acquisition_handlers.get_config,
                    "add_arr_media": self.acquisition_handlers.add_media,
                    "test_arr_connection": self.acquisition_handlers.test_connection,
                    "get_arr_status": self.acquisition_handlers.get_status,
                    "trigger_arr_sync": self.acquisition_handlers.trigger_sync,
                    "get_ecosystem_status": self.acquisition_handlers.get_ecosystem_status,
                }
            )
        )
        self.app.state.runtime = self
        self.app.add_middleware(RuntimeContextMiddleware, runtime=self)
        install_access_redaction()
        self.log_mgr.reconfigure_archive(
            **{
                "max_bytes": self.settings_mgr.get_log_archive_settings()["max_bytes"],
                "backup_count": self.settings_mgr.get_log_archive_settings()["backup_count"],
            }
        )
        self.cross_tracker_sync.task_factory = self.create_task
        self.multi_tracker.task_factory = self.create_task
        self.application_services.activity = self.activity_delivery_mgr

    @property
    def queue_worker_task(self):
        return self.application_services.worker_tasks.get("queue")

    @property
    def reverse_sync_worker_task(self):
        return self.application_services.worker_tasks.get("reconciliation")

    @property
    def scrobble_heartbeat_worker_task(self):
        return self.application_services.worker_tasks.get("heartbeat")

    @property
    def weekly_digest_worker_task(self):
        return self.application_services.worker_tasks.get("digest")

    @property
    def arr_watchlist_worker_task(self):
        return self.application_services.worker_tasks.get("acquisition")

    @property
    def partner_refresh_worker_task(self):
        return self.application_services.worker_tasks.get("partner_refresh")

    @property
    def background_cloud_sync_task(self):
        return self.application_services.worker_tasks.get("cloud_sync")

    @property
    def token_monitor_task(self):
        return self.application_services.worker_tasks.get("token_monitor")

    def now(self, tz=None):
        return datetime.datetime.fromtimestamp(self.clock(), tz=tz)

    def create_task(self, coroutine):
        return self.lifecycle.create_task(coroutine)

    @property
    def pending_tasks(self):
        return self.lifecycle.pending_tasks

    async def aclose(self):
        await self.lifecycle.aclose()

    @asynccontextmanager
    async def lifespan(self, app):
        self._event_loop = asyncio.get_running_loop()
        try:
            self.refresh_diary_snapshot()
            self.resume_pending_plex_terminals()
            async with self.lifecycle.lifespan(
                {
                    "queue": self.queue_worker_loop,
                    "reconciliation": self.reverse_sync_worker_loop,
                    "heartbeat": self.scrobble_heartbeat_worker_loop,
                    "digest": self.weekly_digest_worker_loop,
                    "acquisition": self.arr_watchlist_worker_loop,
                    "partner_refresh": self.partner_token_refresh_loop,
                    "token_monitor": self.token_monitor_worker_loop,
                    "cloud_sync": self.background_cloud_sync_worker_loop,
                }
            ):
                yield
        finally:
            task = self._diary_expiry_task
            self._diary_expiry_task = None
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
            self._event_loop = None

    def refresh_diary_snapshot(self, *, existing_only: bool = True, invalidate_existing: bool = False) -> None:
        try:
            result = self.cloud_sync_mgr.write_diary_snapshot(
                self.letterboxd, existing_only=existing_only, invalidate_existing=invalidate_existing
            )
        except OSError:
            self.logger.warning("Could not refresh the app-managed Letterboxd snapshot.")
            if invalidate_existing:
                self._set_diary_snapshot_expiry(None)
                raise
            return
        if result is None:
            self._set_diary_snapshot_expiry(None)

    def _sync_diary_snapshot_expiry(self) -> None:
        self._set_diary_snapshot_expiry(self.incognito_mgr.next_pause_expiry())

    def _close_deleted_account_pause(self, username: str) -> None:
        """Close any active personal pause owned by a deleted dashboard account."""
        try:
            resumed = self.incognito_mgr.resume_pause("personal", username)
        except (IncognitoStoreError, OSError, sqlite3.Error) as exc:
            self.logger.warning(
                "Could not close active personal Incognito pause for deleted account: %s",
                self.log_mgr.sanitize_line(str(exc)),
            )
            return
        if resumed:
            self.refresh_diary_snapshot()

    def _set_diary_snapshot_expiry(self, expiry: float | None) -> None:
        self._diary_snapshot_expiry = expiry
        loop = self._event_loop
        if loop is None or loop.is_closed():
            return
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            self._schedule_diary_expiry_refresh()
        else:
            try:
                loop.call_soon_threadsafe(self._schedule_diary_expiry_refresh)
            except RuntimeError:
                pass

    def _schedule_diary_expiry_refresh(self) -> None:
        expiry = self._diary_snapshot_expiry
        task = self._diary_expiry_task
        current = asyncio.current_task()
        if task is not None and task is not current and not task.done():
            task.cancel()
        self._diary_expiry_task = None
        if expiry is None or self._event_loop is None or self._event_loop.is_closed():
            return
        self._diary_expiry_task = self.create_task(self._wait_for_diary_expiry(expiry))

    async def _wait_for_diary_expiry(self, target_expiry: float) -> None:
        try:
            remaining = target_expiry - self.incognito_mgr._clock()
            if remaining > 0:
                await self.sleep(remaining)
            remaining = target_expiry - self.incognito_mgr._clock()
            if 0 < remaining <= 1.0:
                await self.sleep(remaining)
            self.refresh_diary_snapshot_if_expired()
        except asyncio.CancelledError:
            return
        except Exception as exc:
            self.logger.warning(self.log_mgr.sanitize_line(f"Could not refresh expired Letterboxd snapshot: {exc}"))
        finally:
            if self._diary_expiry_task is asyncio.current_task():
                self._diary_expiry_task = None

    def refresh_diary_snapshot_if_expired(self) -> None:
        expiry = self._diary_snapshot_expiry
        if expiry is not None and self.incognito_mgr._clock() >= expiry:
            self.refresh_diary_snapshot()

    def load_scrobble_stats(self) -> dict[str, int]:
        """Load persistent scrobble counters from data/stats.json."""
        stats = {"total": 0, "movies": 0, "episodes": 0, "ratings": 0, "collections": 0, "watch_minutes": 0}
        if self.STATS_FILE.exists():
            try:
                with open(self.STATS_FILE, "r", encoding="utf-8") as f:
                    data = json.load(f)
                    if isinstance(data, dict):
                        for k in stats:
                            stats[k] = int(data.get(k, 0))
                        # Upgrade path: stats.json predates watch_minutes, so estimate it from lifetime counts
                        if "watch_minutes" not in data and stats["total"] > 0:
                            stats["watch_minutes"] = stats["movies"] * 90 + stats["episodes"] * 35
            except Exception as e:
                self.logger.warning(f"Could not load stats from {self.STATS_FILE}: {e}")
        return stats

    def save_scrobble_stats(self) -> None:
        """Persist scrobble counters to data/stats.json."""
        try:
            atomic_write_json(self.STATS_FILE, self.scrobble_stats)
        except Exception as e:
            self.logger.warning(f"Could not save stats to {self.STATS_FILE}: {e}")

    def record_watch_stat(self, media: ParsedMedia) -> None:
        """Increment scrobble counters and accumulate exact or estimated watch minutes."""
        self.scrobble_stats["total"] = self.scrobble_stats.get("total", 0) + 1
        if media.media_type == "movie":
            self.scrobble_stats["movies"] = self.scrobble_stats.get("movies", 0) + 1
            default_mins = 90
        else:
            self.scrobble_stats["episodes"] = self.scrobble_stats.get("episodes", 0) + 1
            default_mins = 35

        item_mins = default_mins
        if media.duration_ms and media.duration_ms > 0:
            item_mins = max(1, round(media.duration_ms / 60000.0))

        self.scrobble_stats["watch_minutes"] = self.scrobble_stats.get("watch_minutes", 0) + item_mins

    def is_temporary_error(self, res: dict[str, Any]) -> bool:
        """Detect transient errors (5xx server errors, 429 rate limits, network timeouts)."""
        return normalize_result(res).retryable

    def get_uptime_str(self) -> str:
        """Return formatted server uptime (e.g. '2d 5h 12m' or '45m 10s')."""
        uptime_seconds = int(self.clock() - self.SERVER_START_TIME)
        days, rem = divmod(uptime_seconds, 86400)
        hours, rem = divmod(rem, 3600)
        minutes, seconds = divmod(rem, 60)
        parts = []
        if days > 0:
            parts.append(f"{days}d")
        if hours > 0:
            parts.append(f"{hours}h")
        if minutes > 0:
            parts.append(f"{minutes}m")
        if not parts or (days == 0 and hours == 0):
            parts.append(f"{seconds}s")
        return " ".join(parts)

    def mask_username(self, username: Optional[str]) -> str:
        """Mask a username for privacy (e.g. 'selits' -> 'se****', 'bob' -> 'b**', 'a' -> '*')."""
        if not username:
            return ""
        if len(username) <= 2:
            return username[0] + "*" * (len(username) - 1) if len(username) == 2 else "*"
        if len(username) <= 4:
            return username[:1] + "*" * (len(username) - 1)
        return username[:2] + "*" * (len(username) - 2)

    _MUTATING_HTTP_METHODS = frozenset({"POST", "DELETE", "PUT", "PATCH"})

    def _resolve_request_auth(self, request: Request) -> tuple[Optional[DashboardPrincipal], str]:
        """Resolve the single effective dashboard principal and credential source for a request."""
        if not self.config.WEBHOOK_SECRET:
            if getattr(self.config, "ALLOW_OPEN_ADMIN", False):
                return DashboardPrincipal("admin", "admin", "legacy_open_mode"), "open"
            return None, "none"

        token = request.query_params.get("token") if getattr(self.config, "ALLOW_QUERY_ADMIN_TOKEN", False) else None
        if token and secrets.compare_digest(token, self.config.WEBHOOK_SECRET):
            return DashboardPrincipal("admin", "admin", "shared_secret"), "secret_query"

        header_token = request.headers.get("x-webhook-secret")
        if header_token and secrets.compare_digest(header_token, self.config.WEBHOOK_SECRET):
            return DashboardPrincipal("admin", "admin", "shared_secret"), "secret_header"

        # Always resolve an active local account session before any legacy admin_token cookie
        # so a member login never inherits admin privileges from a prior unlock.
        session_token = request.cookies.get("dashboard_session", "")
        local_principal = self.dashboard_auth_mgr.resolve_session(session_token)
        if local_principal is not None:
            return local_principal, "local_session"

        cookie_token = request.cookies.get("admin_token")
        if cookie_token and secrets.compare_digest(cookie_token, self.config.WEBHOOK_SECRET):
            return DashboardPrincipal("admin", "admin", "shared_secret"), "admin_cookie"

        return None, "none"

    def _is_csrf_valid(self, request: Request, auth_mode: str) -> bool:
        """Validate CSRF protection consistently for cookie-authenticated mutating requests."""
        if request.method not in self._MUTATING_HTTP_METHODS:
            return True
        if auth_mode in {"open", "secret_header", "secret_query"}:
            return True
        if auth_mode not in {"local_session", "admin_cookie"}:
            return False

        if request.headers.get("sec-fetch-site") == "cross-site":
            if auth_mode == "admin_cookie":
                self.logger.warning(
                    "CSRF check blocked cross-site mutating admin request from %s",
                    request.client.host if request.client else "unknown",
                )
            return False

        cookie_csrf = request.cookies.get("csrf_token", "")
        header_csrf = request.headers.get("x-csrf-token", "")
        if not cookie_csrf or not header_csrf or not secrets.compare_digest(header_csrf, cookie_csrf):
            if auth_mode == "admin_cookie":
                self.logger.warning(
                    "CSRF check failed (missing or mismatched token) on cookie-authenticated admin request from %s",
                    request.client.host if request.client else "unknown",
                )
            return False

        if auth_mode == "local_session":
            session_token = request.cookies.get("dashboard_session", "")
            return self.dashboard_auth_mgr.session_has_csrf(session_token, cookie_csrf)

        return True

    def is_admin_request(self, request: Request) -> bool:
        """Check if the incoming request has administrative privileges and passes CSRF validation."""
        principal, auth_mode = self._resolve_request_auth(request)
        if principal is None or principal.role != "admin":
            return False
        return self._is_csrf_valid(request, auth_mode)

    def get_dashboard_principal(self, request: Request) -> Optional[DashboardPrincipal]:
        """Resolve the current dashboard identity using the unified request-auth helper."""
        principal, _auth_mode = self._resolve_request_auth(request)
        return principal

    def require_dashboard_permission(
        self, request: Request, permission: str, profile_owner: Optional[str] = None
    ) -> DashboardPrincipal:
        principal, auth_mode = self._resolve_request_auth(request)
        if not principal:
            raise HTTPException(status_code=401, detail="Authentication is required.")
        if principal.role != "admin":
            if not self.dashboard_auth_mgr.has_permission(principal.role, permission):
                raise HTTPException(status_code=403, detail="Your dashboard role does not allow this action.")
            if (permission == "manage_personal_trackers" or profile_owner is not None) and not is_valid_named_profile(
                principal.username
            ):
                raise HTTPException(
                    status_code=403,
                    detail="Account username 'default' is reserved; ask an administrator to rename it.",
                )
            if profile_owner is not None and profile_owner.strip().lower() != principal.username.lower():
                raise HTTPException(status_code=403, detail="You can only access your own profile.")
        if not self._is_csrf_valid(request, auth_mode):
            raise HTTPException(status_code=403, detail="CSRF validation failed.")
        return principal

    def profile_for_request(self, request: Request, requested_username: Optional[str]) -> Optional[str]:
        principal = self.get_dashboard_principal(request)
        requested = requested_username.strip() if requested_username else None
        if principal and principal.role == "member":
            if not is_valid_named_profile(principal.username):
                raise HTTPException(
                    status_code=403,
                    detail="Account username 'default' is reserved; ask an administrator to rename it.",
                )
            if requested and requested.lower() != principal.username.lower():
                raise HTTPException(status_code=403, detail="You can only access your own profile.")
            return named_profile_key(principal.username)
        if not principal and requested:
            raise HTTPException(status_code=401, detail="Authentication is required to select a profile.")
        if requested is not None:
            if not is_valid_named_profile(requested):
                raise HTTPException(
                    status_code=400,
                    detail="Profile username is invalid or uses the reserved name 'default'.",
                )
            return named_profile_key(requested)
        return None

    async def queue_worker_loop(self):
        """Background worker periodically checking and retrying offline queued events."""
        last_prune_time = 0.0
        while True:
            try:
                interval = max(5, self.config.QUEUE_RETRY_INTERVAL)
                self.queue_mgr.next_worker_check_at = self.clock() + interval
                await self.sleep(interval)
                self.queue_mgr.next_worker_check_at = None
                self.lifecycle.worker_heartbeat("queue")
                self.refresh_diary_snapshot_if_expired()
                now = self.clock()
                if now - last_prune_time > 86400:  # Daily queue retention maintenance (90-day retention)
                    try:
                        self.queue_mgr.prune_queue(days=90)
                    except Exception as pe:
                        message = f"Error during scheduled offline queue pruning: {pe}"
                        self.logger.warning(self.log_mgr.sanitize_line(message))
                    last_prune_time = now

                if not self.queue_mgr._future_schema_version and self.queue_mgr.get_pending_count() > 0:
                    self.logger.info("Background queue worker draining pending offline items...")
                    await self.process_queue(
                        self.trakt,
                        self.queue_mgr,
                        user_mgr=self.user_mgr,
                        on_result=self.record_queue_delivery,
                        simkl_client=self.simkl,
                        eligibility_policy=self.multi_tracker.eligibility,
                        settings_manager=self.settings_mgr,
                        collection_enabled=self.config.SYNC_COLLECTION,
                    )
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in background queue retry worker: {e}"))
            finally:
                self.queue_mgr.next_worker_check_at = None

    async def reverse_sync_worker_loop(self):
        """Background worker periodically executing reverse sync reconciliation if enabled."""
        self.logger.info("Reverse sync background worker started...")
        while True:
            try:
                recon = self.settings_mgr.get_reconciliation_settings(mask_token=False)
                self.lifecycle.worker_heartbeat("reconciliation")
                interval_minutes = recon.get("interval_minutes", 0)
                enabled = recon.get("enabled", True)

                if enabled and interval_minutes > 0 and self.reverse_sync_mgr.is_configured():
                    interval_seconds = max(60, interval_minutes * 60)
                    if await wait_for_event(self.reverse_sync_config_updated, interval_seconds, self.sleep):
                        self.reverse_sync_config_updated.clear()
                        continue

                    if self.reverse_sync_mgr.is_configured() and not self.reverse_sync_mgr._is_syncing:
                        target_srv = recon.get("server_type", "plex")
                        self.logger.info(
                            "Periodic reverse sync worker: scanning for discrepancies on %s...", target_srv
                        )
                        diff = await self.reverse_sync_mgr.scan_discrepancies(server=target_srv, require_fresh=True)
                        direction = recon.get("direction_default", "trakt_to_server")
                        if direction in ("all", "trakt_to_plex"):
                            direction = "trakt_to_server"
                        await self.reverse_sync_mgr.execute_reconciliation(
                            direction=direction, server=target_srv, preview_items=diff, trigger="periodic"
                        )
                else:
                    await self.reverse_sync_config_updated.wait()
                    self.reverse_sync_config_updated.clear()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in periodic reverse sync worker: {e}"))
                await self.sleep(5.0)

    async def token_monitor_worker_loop(self):
        """Background worker periodically evaluating token validity and dispatching proactive health alerts."""
        # Initial pause after boot before first proactive cycle
        await self.sleep(10.0)
        while True:
            try:
                self.lifecycle.worker_heartbeat("token_monitor")
                await self.token_health_mgr.run_check_cycle(
                    trakt_client=self.trakt,
                    simkl_client=self.simkl,
                    mal_client=self.mal,
                    user_mgr=self.user_mgr,
                )
                # Evaluate every 6 hours
                await self.sleep(21600.0)
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in token monitor worker: {e}"))
                await self.sleep(60.0)

    async def arr_watchlist_worker_loop(self):
        """Background worker periodically polling Trakt Watchlist and adding missing items to Sonarr/Radarr."""
        if not self.config.AUTO_ADD_FROM_WATCHLIST or self.config.ARR_WATCHLIST_INTERVAL <= 0:
            return
        interval_seconds = max(60, self.config.ARR_WATCHLIST_INTERVAL)
        self.logger.info(f"Arr watchlist automation worker started (running every {interval_seconds}s)...")
        while True:
            try:
                await self.sleep(interval_seconds)
                self.lifecycle.worker_heartbeat("acquisition")
                if (
                    self.arr_bridge.sonarr.is_configured or self.arr_bridge.radarr.is_configured
                ) and not self.arr_bridge._is_syncing:
                    self.logger.info("Periodic Arr watchlist worker: checking Trakt watchlist...")
                    await self.arr_bridge.sync_watchlist()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in periodic Arr watchlist worker: {e}"))

    async def partner_token_refresh_loop(self):
        """Background worker periodically refreshing secondary partner and multi-user OAuth tokens before expiration."""
        while True:
            try:
                # Check every 12 hours
                await self.sleep(43200)
                self.lifecycle.worker_heartbeat("partner_refresh")
                users_to_check = set()
                if is_valid_named_profile(self.config.CO_WATCH_USER):
                    users_to_check.add(named_profile_key(self.config.CO_WATCH_USER))
                for u in self.user_mgr.list_configured_users():
                    if u.get("is_default"):
                        continue
                    uname = u.get("username")
                    if is_valid_named_profile(uname):
                        users_to_check.add(named_profile_key(uname))

                for target_user in users_to_check:
                    # 1. Partner Trakt token refresh
                    trakt_client = self.user_mgr.get_client(target_user)
                    if trakt_client and trakt_client.is_authenticated():
                        if getattr(trakt_client, "_reauth_required", False) is True:
                            continue
                        token_info = trakt_client.get_token_info()
                        if token_info.get("days_remaining", 999) <= 2:
                            self.logger.info(f"Proactive token refresh: refreshing Trakt token for @{target_user}...")
                            await trakt_client.refresh_token()
                    # 2. Partner Simkl token refresh
                    simkl_client = self.user_mgr.get_tracker_client(target_user, "simkl", allow_primary=False)
                    if (
                        simkl_client
                        and simkl_client is not self.simkl
                        and simkl_client.is_authenticated()
                        and getattr(simkl_client, "_reauth_required", False) is not True
                        and hasattr(simkl_client, "refresh_access_token")
                    ):
                        simkl_info = getattr(simkl_client, "get_token_info", lambda: {})()
                        if (
                            isinstance(simkl_info, dict)
                            and simkl_info.get("refreshable")
                            and simkl_info.get("days_remaining", 999) <= 2
                        ):
                            self.logger.info(f"Proactive token refresh: refreshing Simkl token for @{target_user}...")
                            await simkl_client.refresh_access_token()
                    # 3. Partner MAL token refresh
                    mal_client = self.user_mgr.get_tracker_client(target_user, "mal")
                    if mal_client and mal_client.is_authenticated() and hasattr(mal_client, "refresh_token"):
                        token_info = getattr(mal_client, "get_token_info", lambda: {})()
                        if token_info.get("expires_in", 999999) < 86400:
                            self.logger.info(f"Proactive token refresh: refreshing MAL token for @{target_user}...")
                            await mal_client.refresh_token()
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in partner token refresh loop: {e}"))

    async def background_cloud_sync_worker_loop(self):
        """Background worker periodically executing automated cloud reconciliation and Letterboxd diary export."""
        interval_hours = max(1, getattr(self.config, "BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS", 24))
        interval_seconds = interval_hours * 3600
        self.logger.info(f"Background cloud sync worker started (running every {interval_hours}h)...")
        while True:
            try:
                await self.sleep(interval_seconds)
                self.lifecycle.worker_heartbeat("cloud_sync")
                self.logger.info("Executing periodic background cloud sync cycle...")
                await self.cloud_sync_mgr.run_sync_cycle(
                    trigger="scheduled",
                    letterboxd_client=self.letterboxd,
                    reverse_sync_mgr=self.reverse_sync_mgr,
                    cross_tracker_sync=self.cross_tracker_sync,
                    arr_bridge=self.arr_bridge,
                )
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in periodic background cloud sync worker: {e}"))

    async def _read_plex_playback(
        self, operation: str, timeout: float | None = None
    ) -> tuple[tuple[str, list[PlexSessionObservation]] | None, str | int | None]:
        try:
            async with asyncio.timeout(timeout):
                return await self.reverse_sync_mgr.plex.get_playback_sessions(), None
        except httpx.HTTPStatusError as exc:
            self.logger.warning("Plex playback %s failed with HTTP %d.", operation, exc.response.status_code)
            return None, exc.response.status_code
        except (httpx.TimeoutException, TimeoutError):
            self.logger.warning("Plex playback %s timed out.", operation)
            return None, "timeout"
        except httpx.RequestError:
            self.logger.warning("Plex playback %s failed to connect.", operation)
            return None, "transport_error"
        except ValueError:
            self.logger.warning("Plex playback %s received invalid data.", operation)
            return None, "invalid_response"

    async def _read_plex_item_state(
        self, rating_key: str, timeout: float | None = None
    ) -> tuple[str, PlexItemState | None] | None:
        if timeout is not None and timeout <= 0:
            return None
        bounded = PLEX_PLAYBACK_READ_TIMEOUT if timeout is None else min(PLEX_PLAYBACK_READ_TIMEOUT, timeout)
        try:
            async with asyncio.timeout(bounded):
                return await self.reverse_sync_mgr.plex.get_item_playback_state(rating_key)
        except (httpx.HTTPStatusError, httpx.RequestError, TimeoutError, ValueError) as exc:
            self.logger.debug("Plex item metadata lookup unavailable (%s).", type(exc).__name__)
            return None

    @staticmethod
    def _is_plex_server_owner(media: ParsedMedia) -> bool:
        raw = media.raw_payload if isinstance(media.raw_payload, dict) else {}
        if raw.get("owner") is False:
            return False
        source = playback_source(media.server_type, media.username, media.player, media.device, media.raw_payload)
        return raw.get("owner") is True or normalize_plex_account_id(source.reference.source.account) == "1"

    def _allows_plex_playback_poll(self, media: ParsedMedia) -> bool:
        allowed_users = self.config.PLEX_ALLOWED_USERS
        return (
            self.settings_mgr.is_server_enabled("plex")
            and (not allowed_users or media.username in allowed_users)
            and self.multi_tracker.eligibility.media(media).eligible
        )

    async def _refresh_due_plex_playback(self, *, kind: Literal["periodic", "targeted"] = "periodic") -> bool:
        # Check again under the lock in case a periodic or targeted read just failed.
        async with self._plex_poll_lock:
            if self.monotonic() < self._plex_retry_at:
                return False
            succeeded = await self._refresh_plex_playback(kind=kind)
            delay = 0
            if succeeded:
                self._plex_poll_failures = 0
                self._plex_retry_at = 0.0
            else:
                self._plex_poll_failures = min(self._plex_poll_failures + 1, 3)
                delay = min(300, 60 * 2**self._plex_poll_failures)
                self._plex_retry_at = self.monotonic() + delay
            if self._plex_poll_status:
                self._plex_poll_status.update(consecutive_failures=self._plex_poll_failures, retry_delay_seconds=delay)
            return succeeded

    async def _refresh_plex_playback(self, *, kind: Literal["periodic", "targeted"] = "periodic") -> bool:
        started_monotonic = self.monotonic()
        plex = self.reverse_sync_mgr.plex
        started_at = self.now(timezone.utc).isoformat()
        outcomes: Counter[str] = Counter()
        poll_diagnostics: dict[str, Any] = {}
        candidate_count = 0
        session_count: int | None = None
        retry_scheduled = False
        read_failure: str | int | None = None
        read_succeeded = False
        if not self.settings_mgr.is_server_enabled("plex"):
            state = "listener_disabled"
            self._plex_awaiting_retry_counts.clear()
        elif not plex.is_configured():
            state = "connection_unconfigured"
            self._plex_awaiting_retry_counts.clear()
        else:
            candidates = self.playback_mgr.plex_poll_candidates(self.config.PLEX_ALLOWED_USERS, outcomes=outcomes)
            candidate_count = len(candidates)
            active_generations = {
                session.get("_generation") for session, _ in candidates if isinstance(session.get("_generation"), str)
            }
            for gen in list(self._plex_awaiting_retry_counts):
                if gen not in active_generations:
                    self._plex_awaiting_retry_counts.pop(gen, None)
            if kind == "targeted":
                self._plex_targeted_candidates = candidates
            if not candidates:
                state = "waiting_for_identity" if outcomes["missing_identity"] else "idle"
            else:
                playback, read_failure = await self._read_plex_playback("session poll")
                read_succeeded = playback is not None
                if playback is None:
                    state = "read_failed"
                elif not self.settings_mgr.is_server_enabled("plex"):
                    state = "listener_disabled"
                else:
                    deferred_starts: list[tuple[PlexStartDelivery, ParsedMedia]] = []
                    self.playback_mgr.apply_plex_poll(
                        *playback,
                        candidates,
                        self._allows_plex_playback_poll,
                        outcomes=outcomes,
                        deferred_starts=deferred_starts,
                        diagnostics=poll_diagnostics,
                    )
                    session_count = getattr(plex, "playback_raw_session_count", len(playback[1]))
                    rejected_rows = getattr(plex, "playback_parse_rejections", {})
                    if rejected_rows:
                        outcomes.update({f"row_{reason}": count for reason, count in rejected_rows.items()})
                    for send, media in deferred_starts:
                        self.create_task(send(media))
                    for session, _ in candidates:
                        gen = session.get("_generation")
                        if (
                            isinstance(gen, str)
                            and self.playback_mgr.viewing_progress_context(session["parsed_media"])[1] is not None
                        ):
                            self._plex_awaiting_retry_counts.pop(gen, None)
                    if not outcomes:
                        state = "no_current_result"
                    elif not outcomes["measured"]:
                        state = "awaiting_measurement"
                    elif outcomes["measured"] < outcomes.total():
                        state = "partial_measurement"
                    else:
                        state = "measured"
                    if state == "awaiting_measurement" and read_failure is None:
                        retry_scheduled = any(
                            isinstance(session.get("_generation"), str)
                            and self.playback_mgr.viewing_progress_context(session["parsed_media"])[1] is None
                            and self._plex_awaiting_retry_counts.get(session["_generation"], 0)
                            < MAX_PLEX_AWAITING_FAST_RETRIES
                            for session, _ in candidates
                        )
        checked_at = self.now(timezone.utc).isoformat()
        status = self._plex_poll_status
        status.update(
            started_at=started_at,
            checked_at=checked_at,
            kind=kind,
            elapsed_ms=max(0, round((self.monotonic() - started_monotonic) * 1000)),
            state=state,
            outcomes=dict(outcomes),
            candidate_count=candidate_count,
            session_count=session_count,
            match_diagnostics=poll_diagnostics,
            retry_scheduled=retry_scheduled,
            read_failure=read_failure,
        )
        if read_succeeded or read_failure is not None:
            status["last_attempt_at"] = started_at
        if read_succeeded:
            status["last_successful_read_at"] = checked_at
        if outcomes["measured"]:
            status["last_measurement_at"] = checked_at
        self.logger.debug("Plex playback session poll state=%s.", state)
        return read_failure is None

    async def _refresh_plex_terminal_progress(self, media: ParsedMedia) -> PlexTerminalProgress:
        """Look up measured progress and reserve at most one deferred check per terminal event."""
        if not self.settings_mgr.is_server_enabled("plex") or not self.reverse_sync_mgr.plex.is_configured():
            return PlexTerminalProgress(media)
        candidate = self.playback_mgr.plex_terminal_poll_candidate(media, self.config.PLEX_ALLOWED_USERS)
        if candidate is None:
            return PlexTerminalProgress(media)
        deadline = media._plex_terminal_retry_deadline
        if deadline is not None:
            if self.monotonic() >= deadline:
                return PlexTerminalProgress(media)
            return PlexTerminalProgress(await self._lookup_plex_terminal_progress(media, candidate, deadline))

        generation = candidate[1]["_generation"]
        deadline_epoch = self.clock() + PLEX_TERMINAL_RESOLUTION_WINDOW
        reservation = self.playback_mgr.reserve_plex_terminal(
            generation, media.event, media=media, deadline_epoch=deadline_epoch
        )
        if reservation != "reserved":
            return PlexTerminalProgress(media, pending=reservation == "pending")
        deadline = self.monotonic() + PLEX_TERMINAL_RESOLUTION_WINDOW
        scheduled = False
        try:
            refreshed = await self._lookup_plex_terminal_progress(media, candidate, deadline)
            if (
                refreshed is None
                or (refreshed.view_offset_ms is not None and refreshed.duration_ms)
                or refreshed._plex_corroborated_watched
                or self.monotonic() >= deadline
            ):
                return PlexTerminalProgress(refreshed)

            task = self.create_task(self._retry_plex_terminal_progress(media, generation, deadline))
            task.add_done_callback(
                lambda done_task: self.playback_mgr.release_plex_terminal(
                    generation, media.event, preserve_persisted=done_task.cancelled()
                )
            )
            scheduled = True
            return PlexTerminalProgress(media, pending=True)
        finally:
            if not scheduled:
                self.playback_mgr.release_plex_terminal(generation, media.event)

    def resume_pending_plex_terminals(self) -> int:
        """Reschedule unexpired deferred Plex terminal lookups persisted before restart."""
        pending = self.playback_mgr.get_pending_plex_terminals()
        if (
            not pending
            or not self.settings_mgr.is_server_enabled("plex")
            or not self.reverse_sync_mgr.plex.is_configured()
        ):
            return 0
        resumed = 0
        now_epoch = self.clock()
        now_mono = self.monotonic()
        for generation, event, deadline_epoch, media in pending:
            key = (generation, event)
            if key in self._resumed_plex_terminals:
                continue
            remaining = deadline_epoch - now_epoch
            if remaining <= 0:
                self.playback_mgr.release_plex_terminal(generation, event)
                continue
            monotonic_deadline = now_mono + remaining
            self._resumed_plex_terminals.add(key)
            task = self.create_task(self._retry_plex_terminal_progress(media, generation, monotonic_deadline))

            def _done(
                done_task: asyncio.Task[Any], *, k: tuple[str, str] = key, g: str = generation, ev: str = event
            ) -> None:
                self._resumed_plex_terminals.discard(k)
                self.playback_mgr.release_plex_terminal(g, ev, preserve_persisted=done_task.cancelled())

            task.add_done_callback(_done)
            resumed += 1
        return resumed

    async def _lookup_plex_terminal_progress(
        self, media: ParsedMedia, candidate: PlexPollCandidate, deadline: float
    ) -> ParsedMedia | None:
        playback, _ = await self._read_plex_playback("terminal lookup", deadline - self.monotonic())
        current = self.playback_mgr.plex_terminal_poll_candidate(media, self.config.PLEX_ALLOWED_USERS)
        if (
            not self.settings_mgr.is_server_enabled("plex")
            or not self._allows_plex_playback_poll(media)
            or self.playback_mgr.plex_receipt_is_superseded(media)
            or current is None
            or current[0] is not candidate[0]
        ):
            self.logger.debug("Plex terminal lookup discarded after the playback slot or eligibility changed.")
            return None
        if self.monotonic() >= deadline:
            return media

        # A concurrent poll can refresh the same slot while the terminal read waits for Plex.
        resolved = playback is not None and self.playback_mgr.apply_plex_poll(
            *playback, [current], self._allows_plex_playback_poll, terminal=True
        )
        if not self.playback_mgr.admits_active_observation(media):
            return None
        source = playback_source(media.server_type, media.username, media.player, media.device, media.raw_payload)
        missing = playback is None or (not playback[1] and playback[0] == source.reference.source.instance)
        concurrent_measurement = (
            missing
            and current[1].get("_progress_source") == "plex_poll"
            and current[1].get("_progress_observed_at") != candidate[1].get("_progress_observed_at")
        )
        if resolved or concurrent_measurement:
            # Resolve the Plex API offset and duration as one observation.
            terminal = media.model_copy(update={"view_offset_ms": None, "duration_ms": None, "progress": 0.0})
            self.logger.debug("Plex terminal lookup resolved a current measured playback position.")
            return self.playback_mgr.recover_progress(terminal, max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE)

        if (
            playback is not None
            and self.monotonic() < deadline
            and self._is_plex_server_owner(media)
            and media.rating_key
            and (media.event == "media.scrobble" or (media.event == "media.stop" and not playback[1]))
        ):
            item_lookup = await self._read_plex_item_state(media.rating_key, deadline - self.monotonic())
            current = self.playback_mgr.plex_terminal_poll_candidate(media, self.config.PLEX_ALLOWED_USERS)
            if (
                not self.settings_mgr.is_server_enabled("plex")
                or not self._allows_plex_playback_poll(media)
                or self.playback_mgr.plex_receipt_is_superseded(media)
                or current is None
                or current[0] is not candidate[0]
            ):
                self.logger.debug("Plex item lookup discarded after the playback slot or eligibility changed.")
                return None
            if self.monotonic() < deadline and item_lookup is not None:
                item_server_id, item_state = item_lookup
                if (
                    item_state is not None
                    and normalize_plex_uuid(item_server_id) == normalize_plex_uuid(source.reference.source.instance)
                    and normalize_plex_rating_key(item_state.rating_key) == normalize_plex_rating_key(media.rating_key)
                    and item_state.media_type == media.media_type
                ):
                    evidence = media.model_copy(
                        update={
                            "duration_ms": item_state.duration_ms or current[0].get("duration_ms") or media.duration_ms,
                            "library_section_title": item_state.library or media.library_section_title,
                            "file_path": item_state.file_path or media.file_path,
                        }
                    )
                    evidence._requires_filter_evidence = True
                    if not self._allows_plex_playback_poll(evidence):
                        self.playback_mgr.mark_plex_poll_policy_denied(current[0])
                        return None
                    if item_state.duration_ms and item_state.view_offset_ms is not None:
                        if self.playback_mgr.apply_plex_item_measurement(
                            current[0], item_state.duration_ms, item_state.view_offset_ms, evidence
                        ):
                            terminal = media.model_copy(
                                update={"view_offset_ms": None, "duration_ms": None, "progress": 0.0}
                            )
                            return self.playback_mgr.recover_progress(
                                terminal, max_offset_age=PLEX_COMPLETION_OFFSET_MAX_AGE
                            )
                    elif (
                        media.event == "media.scrobble"
                        and item_state.view_offset_ms is None
                        and item_state.view_count >= 1
                        and item_state.last_viewed_at is not None
                    ):
                        first_observed = float(
                            current[0].get("_first_observed_at") or current[0].get("updated_at") or 0.0
                        )
                        now_epoch = self.clock()
                        if item_state.last_viewed_at >= first_observed - 10.0 and (
                            abs(now_epoch - item_state.last_viewed_at) <= 300.0
                        ):
                            corroborated = media.model_copy(
                                update={
                                    "duration_ms": evidence.duration_ms,
                                    "view_offset_ms": None,
                                    "progress": 0.0,
                                }
                            )
                            corroborated._plex_corroborated_watched = True
                            self.logger.debug("Plex terminal lookup corroborated server watched state.")
                            return corroborated

        self.logger.debug("Plex terminal lookup found no eligible measured playback position.")
        return media

    async def _retry_plex_terminal_progress(self, media: ParsedMedia, generation: str, deadline: float) -> None:
        """Give delayed observations one opportunity to settle without holding the webhook request."""
        await self.sleep(max(0.0, deadline - self.monotonic() - PLEX_PLAYBACK_READ_TIMEOUT))
        if (
            self.monotonic() >= deadline
            or not self.settings_mgr.is_server_enabled("plex")
            or not self._allows_plex_playback_poll(media)
            or not self.playback_mgr.plex_terminal_generation_is_current(media, generation)
        ):
            self.logger.debug("Deferred Plex terminal event expired or was superseded.")
            return
        retry = media.model_copy()
        retry._plex_terminal_retry_deadline = deadline
        with capture_decision_trace():
            outcome = await self._media_event_processor(record_webhook_request=False).process_media_event(retry)
        if outcome.get("status") == "deferred":
            self.logger.debug("Deferred Plex completion expired without a qualifying measurement.")
        else:
            self.logger.debug("Deferred Plex terminal event finished with status %s.", outcome.get("status", "unknown"))

    def _next_heartbeat_sleep_seconds(self) -> float:
        """Use a short bounded poll interval while an active Plex viewing awaits measurement."""
        if self._plex_poll_status.get("retry_scheduled") is True and self.monotonic() >= self._plex_retry_at:
            for session, _ in self.playback_mgr.plex_poll_candidates(self.config.PLEX_ALLOWED_USERS):
                gen = session.get("_generation")
                if (
                    isinstance(gen, str)
                    and self.playback_mgr.viewing_progress_context(session["parsed_media"])[1] is None
                    and self._plex_awaiting_retry_counts.get(gen, 0) < MAX_PLEX_AWAITING_FAST_RETRIES
                ):
                    return PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS
        return 60.0

    async def scrobble_heartbeat_worker_loop(self):
        """Refresh measured Plex progress and send due Trakt keep-alives."""
        self.logger.info("Scrobble heartbeat worker started (checking active streaming sessions every 60s)...")
        while True:
            try:
                wait_seconds = self._next_heartbeat_sleep_seconds()
                await self.sleep(wait_seconds)
                self.lifecycle.worker_heartbeat("heartbeat")
                self.playback_mgr.expire_stale_sessions()
                self.refresh_diary_snapshot_if_expired()
                if wait_seconds == PLEX_AWAITING_MEASUREMENT_RETRY_SECONDS:
                    for session, _ in self.playback_mgr.plex_poll_candidates(self.config.PLEX_ALLOWED_USERS):
                        gen = session.get("_generation")
                        if (
                            isinstance(gen, str)
                            and self.playback_mgr.viewing_progress_context(session["parsed_media"])[1] is None
                        ):
                            self._plex_awaiting_retry_counts[gen] = self._plex_awaiting_retry_counts.get(gen, 0) + 1
                if self.monotonic() >= self._plex_retry_at:
                    await self._refresh_due_plex_playback()
                candidates = self.playback_mgr.get_heartbeat_candidates(interval_seconds=600)
                if not candidates:
                    continue

                for candidate in candidates:
                    try:
                        if not self.playback_mgr.heartbeat_is_current(candidate):
                            continue
                        key = candidate.get("key", "")
                        media = candidate.get("parsed_media")
                        if not media:
                            self.playback_mgr.record_heartbeat(key)
                            continue
                        snapshot = candidate.copy()
                        if media._plex_receipt_sequence is not None:
                            # A keep-alive represents the current session snapshot, not its original webhook.
                            media = media.model_copy()
                            media._plex_receipt_sequence = None

                        est_prog = candidate.get("progress", 0.0)
                        pos = self.playback_mgr.estimate_position(candidate, self.clock())
                        if pos is None and candidate.get("_native_plex"):
                            self.playback_mgr.record_heartbeat(key)
                            continue
                        if pos:
                            current_sec, dur_sec = pos
                            est_prog = min(99.0, max(0.0, (current_sec / dur_sec) * 100.0))

                        policy = self.multi_tracker.eligibility

                        def snapshot_is_current() -> bool:
                            return self.playback_mgr.heartbeat_is_current(candidate) and candidate == snapshot

                        def heartbeat_policy() -> EligibilityDecision:
                            if not snapshot_is_current():
                                return EligibilityDecision(False, "Playback snapshot is no longer current.", "stale")
                            return policy.execution(media, "trakt", "realtime_playback")

                        if not policy.media(media).eligible:
                            self.playback_mgr.record_heartbeat(key)
                            continue
                        try:
                            user_client = self.user_mgr.get_client(media.username)
                        except ValueError:
                            user_client = self.trakt
                        if user_client.is_authenticated() and heartbeat_policy().eligible:
                            payload = media.to_trakt_scrobble_payload()
                            payload["progress"] = round(est_prog, 1)
                            await send_with_eligibility(heartbeat_policy, user_client.scrobble_start(payload))

                        if snapshot_is_current():
                            self.playback_mgr.record_heartbeat(key, progress=est_prog)
                            self.logger.debug(
                                f"Heartbeat keep-alive refreshed for {candidate.get('title')} ({est_prog:.1f}%)"
                            )
                    except Exception as exc:
                        self.logger.debug(
                            self.log_mgr.sanitize_line(
                                f"Error in heartbeat keep-alive for {candidate.get('title')}: {exc}"
                            )
                        )
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in scrobble heartbeat loop: {e}"))

    async def weekly_digest_worker_loop(self) -> None:
        """Background task that dispatches a weekly viewing activity digest on the configured day & hour."""
        day_mapping = {
            "monday": 0,
            "tuesday": 1,
            "wednesday": 2,
            "thursday": 3,
            "friday": 4,
            "saturday": 5,
            "sunday": 6,
        }
        last_sent_day = -1
        while True:
            try:
                await self.sleep(60)  # Check every 60 seconds
                self.lifecycle.worker_heartbeat("digest")
                if not self.settings_mgr.is_weekly_digest_enabled():
                    continue

                cfg_notif = self.settings_mgr.get_notifications(mask=False)
                target_day_name = (
                    str(cfg_notif.get("weekly_digest_day", self.config.WEEKLY_DIGEST_DAY) or "sunday").lower().strip()
                )
                target_day = day_mapping.get(target_day_name, 6)
                target_hour = int(cfg_notif.get("weekly_digest_hour", self.config.WEEKLY_DIGEST_HOUR) or 20)

                now = self.now()
                today_day = now.weekday()
                current_hour = now.hour

                if today_day == target_day and current_hour == target_hour and last_sent_day != today_day:
                    self.logger.info(
                        (
                            "Weekly Digest: Triggering scheduled digest for "
                            f"{target_day_name.capitalize()}"
                            " at "
                            f"{target_hour}"
                            ":00..."
                        )
                    )
                    await self.digest_mgr.send_digest()
                    last_sent_day = today_day
                elif today_day != target_day:
                    last_sent_day = -1
            except asyncio.CancelledError:
                break
            except Exception as e:
                self.logger.error(self.log_mgr.sanitize_line(f"Error in weekly digest worker loop: {e}"))

    async def execute_simkl_scrobble(
        self,
        parsed: ParsedMedia,
        action_taken: str,
        event: str,
        *,
        event_id: str | None = None,
        prepared: PreparedSimklCompletion | None = None,
    ):
        """Dispatch playback scrobble event asynchronously to Simkl."""
        decision = self.multi_tracker.completion_policy.decide(
            parsed.media_type,
            None if parsed.realtime_progress_skip_reason is not None else parsed.progress,
            progress_source="runtime_event",
            corroborated_plex_watched=(parsed.event == "media.scrobble" and parsed._plex_corroborated_watched),
        )
        completion = decision.eligible and (event == "media.scrobble" or action_taken == "scrobble_stop")
        if prepared is not None and not completion:
            return {"status": "skipped", "reason": "Playback is below the current completion threshold."}
        policy = self.multi_tracker.eligibility

        def skip_reason(capability: str) -> str | None:
            decision = policy.execution(parsed, "simkl", capability)
            if not decision.eligible:
                return decision.reason
            if not (self.simkl.is_enabled() and self.simkl.is_authenticated()):
                return "Simkl is disabled or not configured."
            return None

        capability = "history" if completion else "ratings" if event == "media.rate" else "realtime_playback"
        reason = skip_reason(capability)
        if reason is None and capability == "realtime_playback":
            reason = parsed.realtime_progress_skip_reason
        if reason:
            return {"status": "skipped", "reason": reason}
        watched_at = prepared.watched_at if prepared else self.now(timezone.utc).isoformat() if completion else None
        native_stop = (
            prepared.native_stop if prepared else completion and event != "media.scrobble" and decision.uses_native_stop
        )

        retry: LiveCompletionRetry | None = None

        def report_retry(item: LiveCompletionRetry) -> None:
            if event_id is not None:
                self.record_queue_delivery(event_id, item.event_type, item.item_id, item.state, item.reason, 1)

        async def send_completion():
            nonlocal retry
            assert watched_at is not None

            def send():
                if native_stop:
                    return self.simkl.scrobble_stop(parsed, progress=parsed.progress)
                return self.simkl.sync_history(parsed, watched_at=watched_at)

            response, retry = await self.queue_mgr.send_simkl_completion(
                parsed,
                send,
                native_stop=native_stop,
                watched_at=watched_at,
                event_id=event_id,
                on_interrupted=report_retry,
                prepared=prepared,
            )
            return response

        interrupted = False
        try:
            if completion:
                request = send_completion()
            elif event in ("media.play", "media.resume"):
                request = self.simkl.scrobble_start(parsed, progress=parsed.progress)
            elif event == "media.pause":
                request = self.simkl.scrobble_pause(parsed, progress=parsed.progress)
            elif event == "media.stop" and (action_taken == "playback_stopped" or not decision.eligible):
                request = SimklDeliveryAdapter(self.simkl).stop_uncompleted(parsed, parsed.progress)
            elif event == "media.rate":
                request = self.simkl.sync_ratings(parsed, rating=int(parsed.rating or 10))
            else:
                return {"status": "skipped", "reason": "This event type is not supported by Simkl."}
            response = await policy.send(parsed, "simkl", capability, request)
        except Exception as e:
            self.logger.warning(self.log_mgr.sanitize_line(f"Simkl dispatch error for {parsed.title}: {e}"))
            response = {"status": "failed", "error": str(e)}
            interrupted = True

        if retry is not None:
            report_retry(retry)
        state = retry.state if retry is not None else self._tracker_result_state(response)
        if state == "queued":
            queued = {"status": "queued", "queued": True}
            if retry is not None:
                return {**queued, "reason": retry.reason, "queue_item_id": retry.item_id}
            return {**queued, "reason": "Simkl reported a pending write."}
        if state == "failed":
            error = retry.reason if retry is not None else self._delivery_reason("failed", response)
            if completion or interrupted:
                self.create_task(self.notifier.send_failure_alert(parsed, "Simkl", error, user=parsed.username))
            failure = {"status": "failed", "error": error}
            if retry is not None:
                return {**failure, "queue_item_id": retry.item_id}
            return failure
        return {"status": "success" if state == "success" else "skipped"}

    async def execute_multi_tracker_dispatch(
        self,
        parsed: ParsedMedia,
        action_taken: str,
        event: str,
        progress: float,
        event_id: str | None = None,
        *,
        prepared_simkl: PreparedSimklCompletion | None = None,
    ):
        """Dispatch playback scrobble and rating events asynchronously to Simkl, AniList, and MyAnimeList."""
        media_eligibility = self.multi_tracker.eligibility.media(parsed)
        if not media_eligibility.eligible:
            skipped = {
                tracker: "skipped"
                for tracker in ("simkl", "anilist", "mal")
                if self.settings_mgr.is_tracker_enabled(tracker)
            }
            reasons = {tracker: {"reason": media_eligibility.reason} for tracker in skipped}
            if event_id and skipped:
                self.update_event_tracker_delivery(event_id, skipped, reasons)
            return

        delivery: dict[str, str] = {}
        delivery_results: dict[str, Any] = {}
        if self.settings_mgr.is_tracker_enabled("simkl") and self.simkl.is_enabled() and self.simkl.is_authenticated():
            simkl_result = await self.execute_simkl_scrobble(
                parsed, action_taken, event, event_id=event_id, prepared=prepared_simkl
            )
            # Queue updates own the badge, including retries that finish while other trackers run.
            if not simkl_result.get("queue_item_id"):
                delivery["simkl"] = self._tracker_result_state(simkl_result)
                delivery_results["simkl"] = simkl_result

        ani_active = (
            self.settings_mgr.is_tracker_enabled("anilist")
            and self.anilist.is_enabled()
            and self.anilist.is_authenticated()
        )
        mal_active = (
            self.settings_mgr.is_tracker_enabled("mal") and self.mal.is_enabled() and self.mal.is_authenticated()
        )
        threshold_completion = self.multi_tracker.completion_policy.decide(
            parsed.media_type,
            None if parsed.realtime_progress_skip_reason is not None else progress,
            progress_source="runtime_event",
            corroborated_plex_watched=(event == "media.scrobble" and parsed._plex_corroborated_watched),
        ).eligible
        anime_action = (
            event == "media.rate"
            or (event == "media.scrobble" and threshold_completion)
            or (action_taken == "scrobble_stop" and threshold_completion)
        )
        if ani_active or mal_active:
            if not anime_action:
                for key, active in (("anilist", ani_active), ("mal", mal_active)):
                    if not active:
                        continue
                    delivery[key] = "skipped"
                    delivery_results[key] = {
                        "reason": self.multi_tracker.capability_skip_reason(key, "realtime_playback", parsed.media_type)
                        or "This event does not include an anime progress update."
                    }
            else:
                try:
                    capability = "ratings" if event == "media.rate" else "progress"
                    anime_viewing = (
                        None if capability == "ratings" else self.multi_tracker.eligibility.live_viewing(parsed)
                    )
                    if anime_viewing is not None and not anime_viewing.eligible:
                        for key, active in (("anilist", ani_active), ("mal", mal_active)):
                            if active:
                                delivery[key] = "skipped"
                                delivery_results[key] = {"reason": anime_viewing.reason}
                        resolved_anime = None
                    else:
                        resolved_anime = await self.anime_resolver.resolve(parsed)
                    if anime_viewing is not None and not anime_viewing.eligible:
                        pass
                    elif not (resolved_anime and resolved_anime.get("is_anime")):
                        delivery.update(
                            {key: "skipped" for key, active in (("anilist", ani_active), ("mal", mal_active)) if active}
                        )
                        for key, active in (("anilist", ani_active), ("mal", mal_active)):
                            if active:
                                delivery_results[key] = {"reason": "No matching anime title was resolved."}
                    else:
                        trackers = (
                            ("anilist", ani_active, self.anilist, "AniList", "errors"),
                            ("mal", mal_active, self.mal, "MyAnimeList", "error"),
                        )
                        for key, active, client, label, error_field in trackers:
                            if not active:
                                continue
                            decision = self.multi_tracker.eligibility.execution(parsed, key, capability)
                            if not decision.eligible or not (client.is_enabled() and client.is_authenticated()):
                                delivery[key] = "skipped"
                                delivery_results[key] = {
                                    "reason": (
                                        decision.reason
                                        if not decision.eligible
                                        else "Destination is no longer configured."
                                    ),
                                }
                                continue
                            anime_id = (
                                resolved_anime.get("anilist_id") if key == "anilist" else resolved_anime.get("mal_id")
                            )
                            if not anime_id:
                                delivery[key] = "skipped"
                                delivery_results[key] = {
                                    "reason": f"No {label} ID was available for the matched anime.",
                                }
                                continue
                            if capability == "ratings":
                                rating = float(parsed.rating or 10) if key == "anilist" else int(parsed.rating or 10)
                                response = await client.update_rating(anime_id, rating)
                            else:
                                response = await self.multi_tracker.eligibility.send_anime_progress(
                                    parsed,
                                    key,
                                    resolved_anime,
                                    lambda: client.update_progress(
                                        anime_id, resolved_anime["episode_number"], resolved_anime.get("episodes")
                                    ),
                                )
                            delivery[key] = self._tracker_result_state(response)
                            delivery_results[key] = response
                            if delivery[key] == "failed":
                                self.create_task(
                                    self.notifier.send_failure_alert(
                                        parsed, label, str(response.get(error_field, "Error")), user=parsed.username
                                    )
                                )
                except Exception as e:
                    self.logger.warning(
                        self.log_mgr.sanitize_line(f"Anime multi-tracker dispatch error for {parsed.title}: {e}")
                    )
                    delivery.update(
                        {
                            key: "failed"
                            for key, active in (("anilist", ani_active), ("mal", mal_active))
                            if active and key not in delivery
                        }
                    )
                    delivery_results.update(
                        {
                            key: {"error": str(e)}
                            for key, active in (("anilist", ani_active), ("mal", mal_active))
                            if active and key not in delivery_results
                        }
                    )

        if event_id and delivery:
            self.update_event_tracker_delivery(event_id, delivery, delivery_results)

    def reload_recent_events_in_place(self) -> None:
        """Load persistent stream history into recent_events deque."""
        self.recent_events.clear()
        if self.EVENTS_FILE.exists():
            try:
                with open(self.EVENTS_FILE, "r", encoding="utf-8") as f:
                    rows = visible_activity_rows(json.load(f))
                    for ev in reversed(rows[: self.MAX_HISTORY]):
                        sanitize_activity_delivery_fields(ev, self.log_mgr.sanitize_line)
                        self.recent_events.appendleft(ev)
            except Exception as e:
                self.logger.warning(f"Could not load events from {self.EVENTS_FILE}: {e}")

    def save_recent_events(self) -> None:
        """Persist stream history to data/events.json."""
        try:
            atomic_write_json(self.EVENTS_FILE, list(self.recent_events))
        except Exception as e:
            self.logger.warning(f"Could not save events to {self.EVENTS_FILE}: {e}")

    def log_event(
        self,
        media: ParsedMedia,
        action: str,
        result: dict[str, Any],
        cowatch_status: Optional[dict[str, Any]] = None,
        rule_evaluation: Optional[dict[str, Any]] = None,
        review_payload: Optional[dict[str, Any]] = None,
        review_evidence: ReviewEvidence | None = None,
        decision_trace: Optional[list[dict[str, Any]]] = None,
    ) -> str:
        if media.media_type == "episode":
            show = media.show_title or media.title
            if media.season is not None and media.episode is not None:
                title_str = f"{show} S{media.season:02d}E{media.episode:02d} - {media.title}"
            else:
                title_str = f"{show} - {media.title}" if show != media.title else show
        else:
            title_str = f"{media.title} ({media.year or 'N/A'})"

        action_str = f"{action} ({media.rating}/10)" if action == "rate" and media.rating else action
        progress_str = f"{media.rating}/10" if action == "rate" and media.rating else f"{media.progress:.1f}%"

        event_id = secrets.token_hex(12)
        tracker_delivery = self._tracker_delivery_from_result(result, action)
        event_status = result.get("status") or ("ok" if not result.get("error") else "error")
        if action in {"bypassed", "none"}:
            event_status = "ignored"
        elif tracker_delivery.get("trakt") == "queued":
            event_status = "queued"
        elif tracker_delivery.get("trakt") == "failed":
            event_status = "error"
        operation = observation_from_media(
            media,
            operation_id=event_id,
            event_id=event_id,
            recorded_at=self.now().strftime("%Y-%m-%d %H:%M:%S"),
            action=action_str,
        )
        series_ids = (
            {item.provider: item.value for item in operation.media[0].series_ids}
            if operation.media and operation.media[0].series_ids
            else {}
        )
        media_payload: dict[str, Any] = {
            "media_type": media.media_type,
            "title": media.title,
            "year": media.year,
            "season": media.season,
            "episode": media.episode,
            "ids": media.ids,
            "duration_ms": media.duration_ms,
        }
        if series_ids:
            media_payload["series_ids"] = series_ids
        normalized_trace = [dict(step) for step in decision_trace if isinstance(step, dict)] if decision_trace else []
        if normalized_trace and not any(step.get("gate") == "delivery" for step in normalized_trace):
            update_trace_delivery(normalized_trace, tracker_delivery)
        entry = {
            "event_id": event_id,
            "operation_id": operation.identity.operation_id,
            "timestamp": operation.timing.recorded_at,
            "user": operation.source.account,
            "server": operation.source.service,
            "event": media.event,
            "action": action_str,
            "title": title_str,
            "type": media.media_type,
            "show_title": media.show_title
            if media.media_type == "episode"
            else (media.title or media.show_title if media.media_type == "show" else None),
            "duration_ms": media.duration_ms,
            "view_offset_ms": media.view_offset_ms,
            "media_payload": media_payload,
            "progress": progress_str,
            "is_anime": self.anime_resolver.is_explicit_anime(media),
            "result_status": event_status,
            "tracker_delivery": tracker_delivery,
            "delivery_status": self._aggregate_delivery_status(tracker_delivery),
            "tracker_delivery_details": self._initial_delivery_details(result, tracker_delivery, action=action_str),
            "raw_result": result,
            "cowatch_status": cowatch_status,
            "rule_evaluation": rule_evaluation,
            "review_status": "pending" if action == "pending_review" and review_payload else None,
            "review_payload": review_payload,
        }
        if decision_trace is not None:
            entry["decision_trace"] = normalized_trace
        if review_evidence is not None:
            entry[REVIEW_EVIDENCE_KEY] = review_evidence.model_dump()
        if is_viewing_observation(media.event):
            session_key = self.incognito_mgr.activity_session_key(operation)
            if session_key is not None:
                entry[ACTIVITY_SESSION_KEY] = session_key
        sanitize_activity_delivery_fields(entry, self.log_mgr.sanitize_line)
        self.recent_events.appendleft(entry)
        self.save_recent_events()
        self.save_scrobble_stats()
        return event_id

    async def execute_cowatch_sync(
        self,
        parsed: ParsedMedia,
        action: str,
        targets: Optional[list[str]] = None,
        selected_trackers: Optional[list[str]] = None,
        outcome_details: Optional[list[str]] = None,
        event_id: Optional[str] = None,
        *,
        revalidate_targets: bool = False,
        source_service: str | None = None,
        session_override: str | None = None,
    ):
        """Deliver watched history or ratings to partner or household profiles.

        Dispatch to each target's authenticated cloud trackers.
        """
        if targets is not None:
            target_users = list(targets)
        else:
            resolved = self.household_mgr.resolve_targets(parsed, session_override=session_override)
            if resolved:
                target_users = resolved
            elif self.config.CO_WATCH_USER and session_override != "exclude":
                target_users = [self.config.CO_WATCH_USER]
            else:
                target_users = []

        if not target_users:
            return "skipped"

        media_eligibility = self.multi_tracker.eligibility.media(parsed)
        if not media_eligibility.eligible:
            if outcome_details is not None:
                outcome_details.append(media_eligibility.reason)
            return "skipped"

        tasks = []
        immediate_outcomes: list[str] = []
        is_rating = action == "rate"
        watched_at_ts = self.now(timezone.utc).isoformat()
        delivery_capability = "ratings" if is_rating else "history"
        trakt_action = "sync_ratings" if is_rating else "sync_history"

        def target_allowed(user: str) -> bool:
            if not is_valid_named_profile(user):
                if outcome_details is not None:
                    outcome_details.append("Household delivery requires a valid named destination profile.")
                return False
            if not revalidate_targets or user in self.household_mgr.resolve_targets(
                parsed, session_override=session_override
            ):
                return True
            if outcome_details is not None:
                outcome_details.append("Current household rules no longer select this destination.")
            return False

        def write_allowed(user: str, tracker: str, capability: str, client: Any) -> bool:
            if not target_allowed(user):
                return False
            decision = self.multi_tracker.eligibility.execution(parsed, tracker, capability)
            if decision.eligible and client.is_authenticated():
                return True
            if outcome_details is not None:
                reason = decision.reason if not decision.eligible else "Destination account is no longer authenticated."
                outcome_details.append(reason)
            return False

        def send_policy(user: str, tracker: str, capability: str, client: Any) -> EligibilityDecision:
            if not write_allowed(user, tracker, capability, client):
                return EligibilityDecision(False, "Household delivery is no longer eligible.", "household_ineligible")
            return EligibilityDecision(True, "Eligible for this tracker operation.", "eligible")

        def trakt_payload() -> dict[str, Any]:
            if is_rating:
                return parsed.to_trakt_rating_payload()
            return parsed.to_trakt_history_payload(watched_at=watched_at_ts)

        def enqueue_household(
            payload: dict[str, Any], reason: str, user: str, *, response=None, interrupted=False, attempted=False
        ) -> str:
            status = "pending"
            if attempted:
                outcome = delivery_outcome(response, duplicate_sensitive=not is_rating, interrupted=interrupted)
                status = outcome.queue_status
                if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                    reason = "Outcome uncertain after household delivery; retry may duplicate watch history."
            item_id = self.queue_mgr.enqueue(
                trakt_action,
                payload,
                error=reason,
                username=user,
                event_id=event_id,
                status=status,
                eligibility_media=parsed,
                source_service=source_service,
                household=True,
            )
            state = "queued" if status == "pending" else "failed"
            if event_id:
                self.activity_delivery_mgr.register_cowatch_queue(event_id, item_id, f"{user}:trakt")
                self.record_queue_delivery(event_id, trakt_action, item_id, state, reason, 1)
            return state

        async def send_household_history(
            payload: dict[str, Any], user: str, client: TraktClient
        ) -> tuple[dict[str, Any], bool, LiveCompletionRetry | None]:
            def report_retry(retry: LiveCompletionRetry) -> None:
                if event_id is not None:
                    self.record_queue_delivery(event_id, retry.event_type, retry.item_id, retry.state, retry.reason, 1)

            async def send() -> tuple[dict[str, Any], bool, LiveCompletionRetry | None]:
                if (blocked := blocked_media_send()) is not None:
                    return blocked, False, None
                with self.queue_mgr.reserve_live_completion(
                    "sync_history",
                    payload,
                    parsed,
                    username=user,
                    event_id=event_id,
                    source_service=source_service,
                    on_interrupted=report_retry,
                    household=True,
                ) as item_id:
                    try:
                        response = await client.sync_history(payload)
                        candidate = response if "added" in response else {**response, "added": {}}
                        normalized = trakt_history_result(candidate)
                    except Exception as exc:
                        retry = self.queue_mgr.finish_live_completion("sync_history", item_id, interrupted=True)
                        return {"status": "error", "error": self.log_mgr.sanitize_line(str(exc))}, False, retry
                    retry = self.queue_mgr.finish_live_completion("sync_history", item_id, normalized)
                    return normalized, normalized is not candidate, retry

            result, unmatched, retry = await send_with_eligibility(
                lambda: send_policy(user, "trakt", "history", client), send()
            )
            if retry is not None:
                report_retry(retry)
            return result, unmatched, retry

        async def sync_household_history(user: str, client: TraktClient) -> str:
            response, unmatched, retry = await send_household_history(trakt_payload(), user, client)
            if unmatched and parsed.media_type == "episode" and parsed.ids:
                # A definitive no-add result allows the show/season/episode matcher.
                fallback_media = parsed.model_copy(update={"ids": {}})
                payload = fallback_media.to_trakt_history_payload(watched_at=watched_at_ts)
                response, unmatched, retry = await send_household_history(payload, user, client)
            state = retry.state if retry is not None else normalize_result(response).state
            if state == "failed" and outcome_details is not None:
                reason = (
                    "Trakt could not match this episode by ID or show/season/episode."
                    if unmatched and parsed.media_type == "episode"
                    else str(response.get("error") or "Household Trakt history delivery failed.")
                )
                outcome_details.append(reason)
            if state in {"success", "queued", "failed"}:
                self.metrics_registry.record_cowatch(state)
            return state

        async def track_outcome(call, user: str, tracker: str):
            try:
                status = await call
            except Exception:
                if event_id:
                    self.activity_delivery_mgr.update_cowatch_destination(event_id, f"{user}:{tracker}", "failed")
                raise
            if event_id:
                self.activity_delivery_mgr.update_cowatch_destination(event_id, f"{user}:{tracker}", status)
            return status

        for target_user in target_users:
            if not target_allowed(target_user):
                continue
            # Recheck destination policy at the write boundary even when the
            # caller selected explicit trackers or this is an implicit route.
            # 1. Partner/Profile Trakt
            cw_trakt = self.user_mgr.get_client(target_user)
            trakt_eligible = self.multi_tracker.eligibility.destination(
                "trakt", delivery_capability, parsed.media_type
            ).eligible
            if (
                (selected_trackers is None or "trakt" in selected_trackers)
                and trakt_eligible
                and cw_trakt
                and cw_trakt.is_authenticated()
                and getattr(cw_trakt, "_reauth_required", False) is not True
            ):

                async def _sync_trakt(u=target_user, client=cw_trakt):
                    if not write_allowed(u, "trakt", delivery_capability, client):
                        return "skipped"
                    if not is_rating:
                        return await sync_household_history(u, client)
                    payload = trakt_payload()
                    try:
                        self.logger.info(
                            self.log_mgr.sanitize_line(
                                f"Household sync triggering for profile @{u} (Trakt): {parsed.title}"
                            )
                        )
                        request = client.sync_ratings(payload)
                        res = await send_with_eligibility(
                            lambda: send_policy(u, "trakt", delivery_capability, client),
                            request,
                        )
                        if isinstance(res, dict) and res.get("send_blocked") is True:
                            return "skipped"
                        if isinstance(res, dict):
                            res = trakt_rating_result(res)
                        if self.is_temporary_error(res):
                            state = enqueue_household(
                                payload, str(res.get("error", "")), u, response=res, attempted=True
                            )
                            self.metrics_registry.record_cowatch(state)
                            return state
                        if isinstance(res, dict) and res.get("error") == "Trakt did not match the rated item.":
                            reason = "Trakt could not match media for this rating."
                            if outcome_details is not None:
                                outcome_details.append(reason)
                            self.metrics_registry.record_cowatch("failed")
                            return "failed"
                        if isinstance(res, dict) and normalize_result(res).state == "failed":
                            err_msg = str(res.get("error") or res.get("retry_blocked") or "Trakt sync failed")
                            self.logger.warning(
                                self.log_mgr.sanitize_line(f"Household Trakt error for @{u}: {err_msg}")
                            )
                            if outcome_details is not None:
                                outcome_details.append(err_msg)
                            if res.get("retry_blocked") or res.get("status") == "error":
                                state = enqueue_household(
                                    payload,
                                    err_msg,
                                    u,
                                    response=res,
                                    attempted=True,
                                )
                                self.metrics_registry.record_cowatch(state)
                                return state
                            self.metrics_registry.record_cowatch("failed")
                            return "failed"
                        else:
                            self.logger.info(
                                self.log_mgr.sanitize_line(
                                    f"Household sync succeeded for profile @{u} (Trakt): {parsed.title}"
                                )
                            )
                            self.metrics_registry.record_cowatch("success")
                            return "success"
                    except Exception as e:
                        self.logger.error(
                            self.log_mgr.sanitize_line(f"Error during household Trakt sync for @{u}: {e}")
                        )
                        if outcome_details is not None:
                            outcome_details.append(str(e))
                        state = enqueue_household(payload, str(e), u, attempted=True, interrupted=True)
                        self.metrics_registry.record_cowatch(state)
                        return state

                tasks.append(track_outcome(_sync_trakt(), target_user, "trakt"))
            elif (selected_trackers is None or "trakt" in selected_trackers) and trakt_eligible:
                admission = self.multi_tracker.eligibility.execution(parsed, "trakt", delivery_capability)
                if admission.eligible:
                    reauth_needed = bool(cw_trakt and getattr(cw_trakt, "_reauth_required", False) is True)
                    queue_reason = (
                        "Co-Watch target Trakt profile requires reauthorization"
                        if reauth_needed
                        else "Co-Watch target Trakt profile is not authenticated"
                    )
                    self.logger.warning(
                        self.log_mgr.sanitize_line(
                            f"Household profile @{target_user} Trakt requires authorization "
                            f"({queue_reason}). Queued {delivery_capability}."
                        )
                    )
                    state = enqueue_household(trakt_payload(), queue_reason, target_user)
                    self.metrics_registry.record_cowatch(state)
                    immediate_outcomes.append(state)
                elif outcome_details is not None:
                    outcome_details.append(admission.reason)

            # 2. Partner/Profile Simkl
            cw_simkl = self.user_mgr.get_tracker_client(target_user, "simkl")
            simkl_eligible = self.multi_tracker.eligibility.destination(
                "simkl", delivery_capability, parsed.media_type
            ).eligible
            if (
                (selected_trackers is None or "simkl" in selected_trackers)
                and simkl_eligible
                and cw_simkl
                and cw_simkl.is_authenticated()
                and getattr(cw_simkl, "_reauth_required", False) is not True
            ):

                async def _sync_simkl(u=target_user, client=cw_simkl):
                    if not write_allowed(u, "simkl", delivery_capability, client):
                        return "skipped"
                    try:
                        self.logger.info(
                            self.log_mgr.sanitize_line(
                                f"Household sync triggering for profile @{u} (Simkl): {parsed.title}"
                            )
                        )
                        if is_rating:
                            response = await send_with_eligibility(
                                lambda: send_policy(u, "simkl", "ratings", client),
                                client.sync_ratings(parsed, rating=int(parsed.rating or 10)),
                            )
                            return self._tracker_result_state(response)
                        if client is self.simkl:
                            return "skipped"

                        def report_retry(retry: LiveCompletionRetry) -> None:
                            if event_id is not None:
                                self.record_queue_delivery(
                                    event_id, retry.event_type, retry.item_id, retry.state, retry.reason, 1
                                )

                        response, retry = await send_with_eligibility(
                            lambda: send_policy(u, "simkl", "history", client),
                            self.queue_mgr.send_simkl_completion(
                                parsed,
                                lambda: client.sync_history(parsed, watched_at=watched_at_ts),
                                native_stop=False,
                                watched_at=watched_at_ts,
                                event_id=event_id,
                                on_interrupted=report_retry,
                                household_profile=u,
                                source_service=source_service,
                            ),
                        )
                        if retry is not None:
                            report_retry(retry)
                            return retry.state
                        return self._tracker_result_state(response)
                    except Exception as e:
                        self.logger.warning(
                            self.log_mgr.sanitize_line(f"Error during household Simkl sync for @{u}: {e}")
                        )
                        return "failed"

                tasks.append(track_outcome(_sync_simkl(), target_user, "simkl"))
            elif (
                (selected_trackers is None or "simkl" in selected_trackers)
                and simkl_eligible
                and not is_rating
                and cw_simkl
                and cw_simkl is not self.simkl
                and cw_simkl.is_authenticated()
                and getattr(cw_simkl, "_reauth_required", False) is True
                and target_allowed(target_user)
            ):
                admission = self.multi_tracker.eligibility.execution(parsed, "simkl", "history")
                if admission.eligible:
                    simkl_reason = "Co-Watch target Simkl profile requires reauthorization"
                    self.logger.warning(
                        self.log_mgr.sanitize_line(
                            f"Household profile @{target_user} Simkl requires reauthorization. Queued history."
                        )
                    )
                    item_id = self.queue_mgr.enqueue(
                        "simkl_sync_history",
                        self.queue_mgr._simkl_completion_payload(parsed, watched_at_ts),
                        error=simkl_reason,
                        username=target_user,
                        event_id=event_id,
                        status="pending",
                        eligibility_media=parsed,
                        source_service=source_service,
                        household=True,
                    )
                    if event_id:
                        self.activity_delivery_mgr.register_cowatch_queue(event_id, item_id, f"{target_user}:simkl")
                        self.record_queue_delivery(event_id, "simkl_sync_history", item_id, "queued", simkl_reason, 1)
                    self.metrics_registry.record_cowatch("queued")
                    immediate_outcomes.append("queued")
                elif outcome_details is not None:
                    outcome_details.append(admission.reason)

            # 3. Partner/Profile Anime Trackers (AniList & MAL)
            cw_anilist = self.user_mgr.get_tracker_client(target_user, "anilist")
            cw_mal = self.user_mgr.get_tracker_client(target_user, "mal")
            anime_capability = "ratings" if action == "rate" else "progress"
            anilist_eligible = self.multi_tracker.eligibility.destination(
                "anilist", anime_capability, parsed.media_type
            ).eligible
            mal_eligible = self.multi_tracker.eligibility.destination(
                "mal", anime_capability, parsed.media_type
            ).eligible
            ani_auth = bool(
                (selected_trackers is None or "anilist" in selected_trackers)
                and anilist_eligible
                and cw_anilist
                and cw_anilist.is_authenticated()
            )
            mal_auth = bool(
                (selected_trackers is None or "mal" in selected_trackers)
                and mal_eligible
                and cw_mal
                and cw_mal.is_authenticated()
            )

            if ani_auth or mal_auth:

                async def _sync_anime(u=target_user, a_auth=ani_auth, m_auth=mal_auth, c_ani=cw_anilist, c_mal=cw_mal):
                    try:
                        if not is_rating:
                            viewing_decision = self.multi_tracker.eligibility.live_viewing(parsed)
                            if not viewing_decision.eligible:
                                if outcome_details is not None:
                                    outcome_details.append(viewing_decision.reason)
                                return "skipped"
                        resolved_anime = await self.anime_resolver.resolve(parsed)
                        if not resolved_anime or not resolved_anime.get("is_anime"):
                            return "skipped"
                        sent = False
                        if a_auth and write_allowed(u, "anilist", anime_capability, c_ani):
                            if is_rating:
                                await c_ani.update_rating(resolved_anime["anilist_id"], float(parsed.rating or 10))
                                sent = True
                            else:
                                outcome = await self.multi_tracker.eligibility.send_anime_progress(
                                    parsed,
                                    "anilist",
                                    resolved_anime,
                                    lambda: c_ani.update_progress(
                                        resolved_anime["anilist_id"],
                                        resolved_anime["episode_number"],
                                        resolved_anime.get("episodes"),
                                    ),
                                    check=lambda: send_policy(u, "anilist", anime_capability, c_ani),
                                )
                                blocked = isinstance(outcome, dict) and outcome.get("send_blocked") is True
                                if blocked and outcome_details is not None:
                                    outcome_details.append(outcome["reason"])
                                sent = not blocked
                        if m_auth and resolved_anime.get("mal_id") and write_allowed(u, "mal", anime_capability, c_mal):
                            if is_rating:
                                await c_mal.update_rating(resolved_anime["mal_id"], int(parsed.rating or 10))
                                sent = True
                            else:
                                outcome = await self.multi_tracker.eligibility.send_anime_progress(
                                    parsed,
                                    "mal",
                                    resolved_anime,
                                    lambda: c_mal.update_progress(
                                        resolved_anime["mal_id"],
                                        resolved_anime["episode_number"],
                                        resolved_anime.get("episodes"),
                                    ),
                                    check=lambda: send_policy(u, "mal", anime_capability, c_mal),
                                )
                                blocked = isinstance(outcome, dict) and outcome.get("send_blocked") is True
                                if blocked and outcome_details is not None:
                                    outcome_details.append(outcome["reason"])
                                sent = sent or not blocked
                        return "success" if sent else "skipped"
                    except Exception as e:
                        self.logger.warning(
                            self.log_mgr.sanitize_line(f"Error during household anime sync for @{u}: {e}")
                        )
                        return "failed"

                tasks.append(track_outcome(_sync_anime(), target_user, "anime"))

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            immediate_outcomes.extend("failed" if isinstance(result, BaseException) else result for result in results)

        outcomes = [outcome for outcome in immediate_outcomes if outcome in {"success", "queued", "failed"}]
        return aggregate_delivery_states(outcomes, household=True)

    async def execute_cowatch_sync_for_event(
        self,
        parsed: ParsedMedia,
        action: str,
        targets: list[str],
        event_id: str,
        selected_trackers: Optional[list[str]] = None,
        *,
        revalidate_targets: bool = False,
        source_service: str | None = None,
        session_override: str | None = None,
    ) -> None:
        """Run Co-Watch delivery and update the originating activity event."""
        try:
            outcome_details: list[str] = []
            status = await self.execute_cowatch_sync(
                parsed,
                action,
                targets=targets,
                selected_trackers=selected_trackers,
                outcome_details=outcome_details,
                event_id=event_id,
                revalidate_targets=revalidate_targets,
                source_service=source_service,
                session_override=session_override,
            )
        except Exception:
            self.logger.exception("Unexpected error while executing Co-Watch sync for event %s", event_id)
            status = "failed"
        if status not in {"success", "queued", "partial", "failed", "skipped"}:
            self.logger.error("Co-Watch sync for event %s returned an invalid status: %r", event_id, status)
            status = "failed"
        self.update_event_cowatch_status(event_id, status, "; ".join(outcome_details) or None)

    def _media_event_processor(self, *, record_webhook_request: bool = True) -> MediaEventProcessor:
        """Bind current owned dependencies for one stateless workflow invocation."""
        return MediaEventProcessor(
            config=self.config,
            settings_mgr=self.settings_mgr,
            playback_mgr=self.playback_mgr,
            queue_mgr=self.queue_mgr,
            user_mgr=self.user_mgr,
            trakt=self.trakt,
            multi_tracker=self.multi_tracker,
            automation_rules_mgr=self.automation_rules_mgr,
            cowatch_mgr=self.cowatch_mgr,
            loop_prevention=self.loop_prevention,
            reverse_sync_mgr=self.reverse_sync_mgr,
            notifier=self.notifier,
            metrics_registry=self.metrics_registry,
            scrobble_stats=self.scrobble_stats,
            logger=self.logger,
            now=self.now,
            log_event=self.log_event,
            record_watch_stat=self.record_watch_stat,
            create_task=self.create_task,
            execute_cowatch_sync_for_event=self.execute_cowatch_sync_for_event,
            execute_multi_tracker_dispatch=self.execute_multi_tracker_dispatch,
            record_mirror_delivery=self.record_mirror_delivery,
            update_event_tracker_delivery=self.update_event_tracker_delivery,
            _tracker_delivery_from_result=self._tracker_delivery_from_result,
            record_queue_delivery=self.record_queue_delivery,
            refresh_plex_terminal_progress=self._refresh_plex_terminal_progress,
            record_webhook_request=record_webhook_request,
        )

    def _ingestion_handlers(self) -> IngestionHandlers:
        return IngestionHandlers(
            config=self.config,
            settings_mgr=self.settings_mgr,
            metrics_registry=self.metrics_registry,
            webhook_debugger=self.webhook_debugger,
            logger=self.logger,
            process_media_event=self.process_media_event,
            observation_policy=self.multi_tracker.eligibility,
            next_plex_receipt=self.playback_mgr.next_plex_receipt,
        )

    def get_webhook_info(self):
        "Friendly information endpoint when /webhook is visited in a browser (HTTP GET)."
        return self._webhooks_handlers().get_webhook_info()

    def verify_webhook_token(self, request: Request, endpoint_name: str = "webhook") -> None:
        return self._ingestion_handlers().verify_webhook_token(request, endpoint_name)

    async def extract_webhook_payload(
        self, request: Request, endpoint_name: str = "webhook"
    ) -> Optional[dict[str, Any]]:
        return await self._ingestion_handlers().extract_webhook_payload(request, endpoint_name)

    def get_effective_excluded_libraries(self) -> list[str]:
        """Combines static Config.EXCLUDED_LIBRARIES with dynamic rules ignore_libraries."""
        return self._ingestion_handlers().get_effective_excluded_libraries()

    async def execute_automation_route(
        self, parsed: ParsedMedia, evaluation: dict[str, Any], endpoint_name: str
    ) -> dict[str, Any]:
        """Dispatch one matched route rule through existing tracker and household services."""
        outcome = await self._media_event_processor().execute_automation_route(parsed, evaluation, endpoint_name)
        self._schedule_plex_playback_refresh(parsed)
        return outcome

    def _schedule_plex_playback_refresh(self, media: ParsedMedia) -> None:
        """Coalesce a background session read after admitted offsetless Plex starts or pauses."""
        if (
            media.server_type != "plex"
            or media.event not in {"media.play", "media.resume", "media.pause"}
            or self.monotonic() < self._plex_retry_at
            or measured_progress(media.view_offset_ms, media.duration_ms) is not None
            or not self.reverse_sync_mgr.plex.is_configured()
            or not self._allows_plex_playback_poll(media)
        ):
            return
        candidate = self.playback_mgr.plex_terminal_poll_candidate(media, self.config.PLEX_ALLOWED_USERS)
        if candidate is None:
            return
        _, current_measurement = self.playback_mgr.viewing_progress_context(media)
        if current_measurement is not None:
            return
        task = self._plex_targeted_refresh_task
        if task is not None and not task.done():
            candidates = self._plex_targeted_candidates
            if candidates is not None and candidate not in candidates:
                self._plex_targeted_refresh_pending = True
            return
        self._plex_targeted_refresh_task = self.create_task(self._run_targeted_plex_refresh())

    async def _run_targeted_plex_refresh(self) -> None:
        try:
            while await self._refresh_due_plex_playback(kind="targeted") and self._plex_targeted_refresh_pending:
                self._plex_targeted_refresh_pending = False
                self._plex_targeted_candidates = None
        finally:
            self._plex_targeted_refresh_task = None
            self._plex_targeted_candidates = None
            self._plex_targeted_refresh_pending = False

    async def process_media_event(
        self,
        parsed: ParsedMedia,
        endpoint_name: str = "webhook",
        skip_automation_rules: bool = False,
    ) -> dict[str, Any]:
        outcome = await self._media_event_processor().process_media_event(parsed, endpoint_name, skip_automation_rules)
        self._schedule_plex_playback_refresh(parsed)
        return outcome

    async def plex_webhook(self, request: Request):
        """Receives multipart/form-data or json webhook notifications from Plex Media Server."""
        return await self._ingestion_handlers().plex_webhook(request)

    def jellyfin_info(self):
        "Information endpoint for Jellyfin Webhook plugin integration."
        return self._webhooks_handlers().jellyfin_info()

    async def jellyfin_webhook(self, request: Request):
        """Receives webhook notifications from Jellyfin Media Server."""
        return await self._ingestion_handlers().jellyfin_webhook(request)

    def emby_info(self):
        "Information endpoint for Emby Server Webhooks integration."
        return self._webhooks_handlers().emby_info()

    async def emby_webhook(self, request: Request):
        """Receives webhook notifications from Emby Media Server."""
        return await self._ingestion_handlers().emby_webhook(request)

    def standalone_scrobble_info(self):
        "Information and contract specification for the Standalone Player Scrobble REST bridge."
        return self._webhooks_handlers().standalone_scrobble_info()

    async def standalone_scrobble_endpoint(self, request: Request, payload: StandaloneScrobblePayload):
        """Direct scrobble bridge endpoint for standalone players (Infuse, Kodi, VLC, Stremio)."""
        return await self._ingestion_handlers().standalone_scrobble_endpoint(request, payload)

    def sonarr_info(self):
        "Friendly information endpoint for Sonarr webhook setup."
        return self._webhooks_handlers().sonarr_info()

    async def sonarr_webhook(self, request: Request):
        "Receives webhooks from Sonarr for instant Trakt collection sync."
        return await self._webhooks_handlers().sonarr_webhook(request)

    def radarr_info(self):
        "Friendly information endpoint for Radarr webhook setup."
        return self._webhooks_handlers().radarr_info()

    async def radarr_webhook(self, request: Request):
        "Receives webhooks from Radarr for instant Trakt collection sync."
        return await self._webhooks_handlers().radarr_webhook(request)

    def invalidate_trakt_user_profile(self) -> None:
        self.trakt_user_profile = None

    async def get_cached_trakt_profile(self) -> Optional[dict[str, Any]]:
        if self.trakt_user_profile:
            return self.trakt_user_profile
        if self.trakt.is_authenticated():
            settings = await self.trakt.get_user_settings()
            if settings and "user" in settings:
                self.trakt_user_profile = settings["user"]
        return self.trakt_user_profile

    def _recovery_diagnostics(self) -> RecoveryDiagnostics:
        return RecoveryDiagnostics(
            config=self.config,
            settings_mgr=self.settings_mgr,
            queue_mgr=self.queue_mgr,
            incognito_mgr=self.incognito_mgr,
            user_mgr=self.user_mgr,
            multi_tracker=self.multi_tracker,
            notifier=self.notifier,
            compatibility_mgr=self.compatibility_mgr,
            watch_list_mgr=self.watch_list_mgr,
            automation_rules_mgr=self.automation_rules_mgr,
            dashboard_auth_mgr=self.dashboard_auth_mgr,
            webhook_debugger=self.webhook_debugger,
            token_health_mgr=self.token_health_mgr,
            sonarr=self.sonarr,
            logger=self.logger,
            now=self.now,
            get_cached_trakt_profile=self.get_cached_trakt_profile,
            get_uptime_str=self.get_uptime_str,
            scrobble_stats=self.scrobble_stats,
            APP_VERSION=self.APP_VERSION,
            trackers=self.application_services.trackers,
            environment=os.environ,
            worker_tasks=self.application_services.worker_tasks,
            activity_events=lambda: list(self.recent_events),
            visible_activity=self.incognito_mgr.visible_activity,
            worker_states=self.application_services.worker_status,
            dispatch_state=self.application_services.dispatch_status,
            plex_poll_status=self._plex_poll_status,
            log_mgr=self.log_mgr,
            monotonic=self.monotonic,
        )

    def _recovery_handlers(self) -> RecoveryHandlers:
        return RecoveryHandlers(
            diagnostics=self._recovery_diagnostics(),
            is_admin_request=self.is_admin_request,
            get_multi_trackers_status=self.get_multi_trackers_status,
            test_sync_connection=self.test_sync_connection,
            test_arr_connection=self.test_arr_connection,
            test_notification_channel=lambda channel, request: self.test_notification_endpoint(
                NotificationTestRequest(channel=channel), request
            ),
            demo_mgr=self.demo_mgr,
        )

    async def health_check(self):
        return {"status": "healthy"}

    async def get_health_details(self, request: Request):
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to inspect health details.")
        return await self._recovery_diagnostics().health_check()

    async def get_token_health(self, request: Request):
        """Retrieve detailed expiration and health status across all configured tracker and partner tokens."""
        return await self._recovery_handlers().get_token_health(request)

    def _build_configuration_diagnostics(self, active_trackers: list[str]) -> dict[str, Any]:
        """Validate effective local settings and report safe source metadata."""
        return self._recovery_diagnostics().configuration_diagnostics(active_trackers)

    async def _get_recovery_health(self, request: Request):
        """Return a read-only, secret-free snapshot of local setup and recovery signals."""
        return await self._recovery_handlers().get_recovery_health(request)

    async def _test_recovery_connection(self, payload: RecoveryConnectionTestRequest, request: Request):
        """Explicitly test one configured integration and return a redacted result."""
        return await self._recovery_handlers().test_recovery_connection(payload, request)

    async def _get_diagnostics_bundle(self, request: Request):
        """Download a read-only, redacted, Incognito-filtered diagnostic support bundle."""
        return await self._recovery_handlers().get_diagnostics_bundle(request)

    def get_sw_js(self) -> str:
        """Returns dynamic PWA service worker script tied to APP_VERSION."""
        return f"""// Omniscrobble PWA Service Worker
const CACHE_NAME = 'omniscrobble-v{self.APP_VERSION}';
const STATIC_ASSETS = [
  '/manifest.json',
  '/static/icons/icon-192.svg',
  '/static/icons/icon-512.svg'
];

self.addEventListener('install', (event) => {{
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(STATIC_ASSETS)).catch(() => {{}})
  );
  self.skipWaiting();
}});

self.addEventListener('activate', (event) => {{
  event.waitUntil(
    caches.keys().then((keys) => {{
      return Promise.all(
        keys.map((key) => {{
          if (key !== CACHE_NAME) {{
            return caches.delete(key);
          }}
        }})
      );
    }}).then(() => {{
      // Always purge dynamic dashboard HTML '/' from any cache to prevent stale UI
      return caches.open(CACHE_NAME).then((cache) => cache.delete('/'));
    }})
  );
  self.clients.claim();
}});

self.addEventListener('fetch', (event) => {{
  if (event.request.method !== 'GET') return;
  const url = new URL(event.request.url);
  // Never intercept or cache navigation or API requests - always fetch live
  if (event.request.mode === 'navigate' || url.pathname === '/' || url.pathname.startsWith('/api/')) {{
    return;
  }}
  event.respondWith(
    caches.match(event.request).then((cached) => cached || fetch(event.request))
  );
}});
"""

    def pwa_manifest(self):
        """Serves Web App Manifest for mobile installation (PWA)."""
        manifest = {
            "name": "Omniscrobble",
            "short_name": "Omniscrobble",
            "description": "Universal Scrobbler & Webhook Bridge for Plex, Jellyfin, and Emby to Trakt",
            "start_url": "/",
            "display": "standalone",
            "background_color": "#0f172a",
            "theme_color": "#0f172a",
            "icons": [
                {
                    "src": "/static/icons/icon-192.svg",
                    "sizes": "192x192",
                    "type": "image/svg+xml",
                    "purpose": "any maskable",
                },
                {
                    "src": "/static/icons/icon-512.svg",
                    "sizes": "512x512",
                    "type": "image/svg+xml",
                    "purpose": "any maskable",
                },
            ],
        }
        return Response(content=json.dumps(manifest), media_type="application/manifest+json")

    def service_worker(self):
        """Serves PWA service worker script with explicit no-cache headers."""
        return Response(
            content=self.get_sw_js(),
            media_type="application/javascript",
            headers={
                "Cache-Control": "no-cache, no-store, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    def pwa_icon(self):
        """Serves dynamic scalable vector icon for PWA."""
        return Response(content=OMNISCROBBLE_ICON_SVG, media_type="image/svg+xml")

    def dashboard_stylesheet(self):
        """Serves dashboard styles extracted from the HTML template."""
        return Response(
            content=STYLESHEET_PATH.read_text(encoding="utf-8"),
            media_type="text/css",
            headers={"Cache-Control": "no-cache"},
        )

    def dashboard_theme_stylesheet(self):
        """Serves dashboard theme tokens, palettes, accents, and density rules."""
        return Response(
            content=THEME_STYLESHEET_PATH.read_text(encoding="utf-8"),
            media_type="text/css",
            headers={"Cache-Control": "no-cache"},
        )

    def dashboard_script(self):
        """Serves the dashboard interaction code extracted from the HTML template."""
        return Response(
            content=SCRIPT_PATH.read_text(encoding="utf-8"),
            media_type="application/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    def get_metrics(self):
        """Prometheus exposition metrics endpoint."""
        uptime_seconds = self.clock() - self.SERVER_START_TIME
        pending = 0 if self.queue_mgr._future_schema_version else self.queue_mgr.get_pending_count()
        active_streams = self.playback_mgr.get_active_count()
        metrics_text = self.metrics_registry.generate_prometheus_text(
            uptime_seconds=uptime_seconds,
            queue_pending=pending,
            active_streams=active_streams,
        )
        return Response(
            content=metrics_text,
            media_type="text/plain; version=0.0.4; charset=utf-8",
        )

    def _backup_target(self, name: str) -> Path:
        """Map a portable archive name to its configured owner."""
        if name in PRIMARY_TOKENS:
            return Path(getattr(self.config, PRIMARY_TOKENS[name]))
        configured = {
            "data/settings.json": self.settings_mgr.settings_file,
            "data/events.json": self.EVENTS_FILE,
            "data/stats.json": self.STATS_FILE,
            "data/queue.db": self.queue_mgr.db_path,
            "data/incognito.db": self.incognito_mgr.store.db_path,
            "data/cowatch_shows.json": self.cowatch_mgr.data_file,
            "data/cowatch_devices.json": self.cowatch_mgr.devices_file,
            "data/cowatch_settings.json": self.cowatch_mgr.settings_file,
            "data/household_rules.json": self.household_mgr.rules_file,
            "data/watch_lists.json": self.watch_list_mgr.file_path,
            "data/automation_rules.json": self.automation_rules_mgr.rules_file,
            "data/dashboard_accounts.json": self.dashboard_auth_mgr.accounts_file,
            "data/dashboard_accounts_audit.json": self.dashboard_auth_mgr.audit_file,
            "data/letterboxd_diary.json": self.letterboxd.data_file,
        }
        if self.cross_tracker_sync.provenance_file is not None:
            configured["data/cross_sync_provenance.json"] = self.cross_tracker_sync.provenance_file
        if name.startswith("data/tokens/"):
            return self.user_mgr.tokens_dir / name.removeprefix("data/tokens/")
        return configured.get(name, self.config.BASE_DIR / name)

    def _backup_names(self) -> set[str]:
        names = set(BACKUP_FILES)
        for directory, prefix, pattern in (
            (self.user_mgr.tokens_dir, "data/tokens/", "*.json"),
            (self.config.BASE_DIR / "data" / "logs", "data/logs/", "omniscrobble.log*"),
        ):
            if directory.is_dir() and not directory.is_symlink():
                names.update(name for path in directory.glob(pattern) if backup_category(name := prefix + path.name))
        return names

    def _decode_backup_archive(
        self, contents: bytes, passphrase: str = ""
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str]]:
        """Decrypt and validate a backup fully before any restore write is attempted."""
        if len(contents) > MAX_BACKUP_ARCHIVE_BYTES:
            raise HTTPException(status_code=400, detail="Backup exceeds the maximum upload size.")
        try:
            candidate = json.loads(contents) if contents.lstrip().startswith(b"{") else None
        except (ValueError, RecursionError):
            candidate = None

        from app.services.crypto_manager import decrypt_bytes, is_encrypted_payload

        if isinstance(candidate, dict) and is_encrypted_payload(candidate):
            if not passphrase:
                raise HTTPException(status_code=400, detail="Encrypted backup requires a passphrase to restore.")
            try:
                contents = decrypt_bytes(candidate, passphrase)
            except Exception as exc:
                raise HTTPException(
                    status_code=400, detail="Decryption failed - incorrect passphrase or corrupted backup"
                ) from exc
            if len(contents) > MAX_BACKUP_ARCHIVE_BYTES:
                raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")

        try:
            with zipfile.ZipFile(io.BytesIO(contents), "r") as archive:
                infos = archive.infolist()
                if len(infos) > MAX_BACKUP_ENTRIES:
                    raise HTTPException(status_code=400, detail="Backup contains too many entries.")
                if sum(info.file_size for info in infos) > MAX_BACKUP_UNCOMPRESSED_BYTES:
                    raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")
                files: dict[str, bytes] = {}
                manifest: dict[str, Any] | None = None
                warnings: list[str] = []
                total_decompressed_bytes = 0
                for info in infos:
                    name = info.orig_filename
                    normalized = name.removesuffix("/") if info.is_dir() else name
                    path = PurePosixPath(normalized)
                    if (
                        not normalized
                        or path.is_absolute()
                        or ".." in path.parts
                        or "\\" in name
                        or "\x00" in name
                        or normalized != path.as_posix()
                        or (path.parts and ":" in path.parts[0])
                    ):
                        raise HTTPException(status_code=400, detail="Backup contains an unsafe file path.")
                    mode = stat.S_IFMT(info.external_attr >> 16)
                    if mode not in (0, stat.S_IFDIR if info.is_dir() else stat.S_IFREG):
                        raise HTTPException(status_code=400, detail="Backup contains a symbolic link or special file.")
                    if info.is_dir():
                        if normalized not in {"data", "data/tokens", "data/logs"} or info.file_size:
                            raise HTTPException(status_code=400, detail="Backup contains an unsupported directory.")
                        continue
                    if normalized in files:
                        raise HTTPException(status_code=400, detail="Backup contains duplicate file paths.")
                    if normalized != "manifest.json" and backup_category(normalized) is None:
                        raise HTTPException(status_code=400, detail="Backup contains an unsupported file.")
                    remaining_bytes = MAX_BACKUP_UNCOMPRESSED_BYTES - total_decompressed_bytes
                    with archive.open(info, "r") as member:
                        raw = member.read(remaining_bytes + 1)
                    if len(raw) > remaining_bytes:
                        raise HTTPException(status_code=400, detail="Backup exceeds the maximum expanded size.")
                    total_decompressed_bytes += len(raw)
                    if normalized.endswith(".json"):
                        try:
                            document = json.loads(raw.decode("utf-8"))
                        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                            raise HTTPException(
                                status_code=400, detail=f"Backup contains invalid JSON: {normalized}"
                            ) from exc
                        if normalized != "manifest.json":
                            self._validate_backup_document(normalized, document)
                    files[normalized] = raw

                if "manifest.json" in files:
                    manifest = json.loads(files.pop("manifest.json").decode("utf-8"))
                    if (
                        not isinstance(manifest, dict)
                        or type(manifest.get("format_version")) is not int
                        or manifest.get("format_version") != BACKUP_FORMAT_VERSION
                    ):
                        raise HTTPException(status_code=400, detail="Backup format version is not supported.")
                    manifest_paths = manifest.get("files")
                    if (
                        not isinstance(manifest_paths, list)
                        or not all(isinstance(path, str) for path in manifest_paths)
                        or len(manifest_paths) != len(files)
                        or set(manifest_paths) != set(files)
                    ):
                        raise HTTPException(status_code=400, detail="Backup manifest does not match archive contents.")
                else:
                    warnings.append("Legacy backup has no version manifest; file structure was validated.")
                if not files:
                    raise HTTPException(status_code=400, detail="Backup contains no restorable files.")
                return files, manifest, warnings
        except HTTPException:
            raise
        except (zipfile.BadZipFile, OSError, RuntimeError, ValueError, RecursionError, NotImplementedError) as exc:
            raise HTTPException(status_code=400, detail="Backup is not a valid, readable archive.") from exc

    def _validate_backup_document(self, name: str, document: Any) -> None:
        from app.services.crypto_manager import decrypt_payload, is_encrypted_payload

        credentials = backup_category(name) == "tracker credentials"
        if isinstance(document, dict) and document.get("encrypted") is True and not is_encrypted_payload(document):
            raise HTTPException(status_code=400, detail=f"Backup contains an invalid encrypted document: {name}")
        if is_encrypted_payload(document) and (credentials or name == "data/settings.json"):
            try:
                document = decrypt_payload(document, self.settings_mgr.crypto.effective_key)
            except Exception as exc:
                raise HTTPException(
                    status_code=400, detail=f"Cannot read encrypted file {name} with the configured encryption key."
                ) from exc

        def malformed() -> HTTPException:
            return HTTPException(status_code=400, detail=f"Backup contains an invalid document: {name}")

        if name in {"data/cowatch_shows.json", "data/cowatch_devices.json"}:
            if not isinstance(document, list) or not all(isinstance(row, str) for row in document):
                raise malformed()
            return
        if name == "data/household_rules.json":
            if not isinstance(document, list) or any(
                not isinstance(rule, dict)
                or any(
                    key in rule
                    and (not isinstance(rule[key], list) or not all(isinstance(value, str) for value in rule[key]))
                    for key in ("targets", "devices", "shows", "media_types")
                )
                for rule in document
            ):
                raise malformed()
            return
        if name in {"data/events.json", "data/letterboxd_diary.json", "data/dashboard_accounts_audit.json"}:
            if not isinstance(document, list) or not all(isinstance(row, dict) for row in document):
                raise malformed()
            return
        if not isinstance(document, dict):
            raise malformed()
        if credentials and not (isinstance(document.get("access_token"), str) and document["access_token"].strip()):
            raise malformed()
        if name == "data/cowatch_settings.json" and type(document.get("co_watch_movies")) is not bool:
            raise malformed()
        versioned = {
            "data/settings.json": ("schema_version", self.settings_mgr.SCHEMA_VERSION),
            "data/watch_lists.json": ("version", self.watch_list_mgr.VERSION),
            "data/dashboard_accounts.json": ("version", 1),
            "data/automation_rules.json": ("version", 1),
            "data/cross_sync_provenance.json": ("version", 1),
        }
        if name in versioned:
            field, maximum = versioned[name]
            version = document.get(field, 0)
            if type(version) is not int or not 0 <= version <= maximum:
                raise malformed()
        collections = {
            "data/dashboard_accounts.json": "accounts",
            "data/automation_rules.json": "rules",
            "data/cross_sync_provenance.json": "records",
        }
        if name in collections:
            rows = document.get(collections[name])
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise malformed()
        try:
            if name == "data/watch_lists.json":
                self.watch_list_mgr._validate_document(document)
            elif name == "data/dashboard_accounts.json":
                self.dashboard_auth_mgr.validate_backup_accounts(document)
            elif name == "data/automation_rules.json":
                for rule in document["rules"]:
                    self.automation_rules_mgr.validate_rule(rule, existing_id=str(rule.get("id") or ""))
        except (TypeError, ValueError) as exc:
            raise malformed() from exc

    def _build_backup_restore_preview(
        self, files: dict[str, bytes], manifest: dict[str, Any] | None, warnings: list[str]
    ) -> dict[str, Any]:
        archive_names = set(files)
        if "data/incognito.db" not in archive_names:
            warnings.append(
                "Backup has no Incognito protection database. Existing protection will be retained; "
                "viewing writes will be held until protection coverage is verified."
            )
        existing = {name for name in self._backup_names() if self._backup_target(name).is_file()}
        account_snapshot = files.get("data/dashboard_accounts.json")
        accounts = (
            json.loads(account_snapshot)["accounts"] if account_snapshot else self.dashboard_auth_mgr.list_accounts()
        )
        rule_snapshot = files.get("data/household_rules.json")
        rules = json.loads(rule_snapshot) if rule_snapshot else self.household_mgr.get_rules()
        owners = [account["username"] for account in accounts]
        owners.extend(target for rule in rules for target in (rule.get("targets") or []))
        token_prefix = "data/tokens/"
        inventory = self.user_mgr.inventory_legacy_token_files(
            owners,
            filenames=(name.removeprefix(token_prefix) for name in archive_names if name.startswith(token_prefix)),
        )
        held_tokens = {token_prefix + item["filename"] for item in inventory["ambiguous"]}
        if held_tokens:
            warnings.append("Tracker token files requiring explicit reassignment: " + ", ".join(sorted(held_tokens)))
        categories: dict[str, dict[str, list[str]]] = {}
        for name in sorted(existing | archive_names):
            label = backup_category(name)
            if label is None:
                continue
            category = categories.setdefault(label, {"replace": [], "preserve": []})
            if name not in archive_names:
                category["preserve"].append(name)
            elif name == "data/incognito.db":
                category.setdefault("merge", []).append(name)
            elif name in held_tokens:
                category.setdefault("requires_reassignment", []).append(name)
            else:
                category["replace"].append(name)

        source_version = manifest.get("app_version") if manifest else None
        return {
            "valid": True,
            "format_version": manifest.get("format_version") if manifest else None,
            "source_version": source_version,
            "source_created_at": manifest.get("created_at") if manifest else None,
            "current_version": self.APP_VERSION,
            "compatibility": "supported" if manifest else "legacy",
            "files": [
                {
                    "path": name,
                    "size_bytes": len(raw),
                    "category": backup_category(name),
                }
                for name, raw in sorted(files.items())
            ],
            "categories": categories,
            "warnings": warnings,
        }

    def _write_backup_files(self, archive: zipfile.ZipFile) -> None:
        """Write only registered data, using owned snapshot and disclosure helpers."""
        permits_log_time = self.incognito_mgr.log_disclosure()
        try:
            for name in sorted(self._backup_names()):
                path = checked_backup_path(self._backup_target(name))
                if name == "data/incognito.db":
                    try:
                        archive.writestr(name, self.incognito_mgr.store.backup_snapshot())
                    except (IncognitoStoreError, OSError) as exc:
                        raise HTTPException(
                            status_code=503, detail="Incognito protection is unavailable for backup."
                        ) from exc
                elif name == "data/queue.db":
                    snapshot = self.queue_mgr.backup_snapshot()
                    if snapshot is not None:
                        archive.writestr(name, snapshot)
                elif path.is_file():
                    if path.stat().st_size > MAX_BACKUP_UNCOMPRESSED_BYTES:
                        raise HTTPException(status_code=413, detail="Backup exceeds the maximum expanded size.")
                    if name == "data/events.json":
                        events = visible_activity_json(path.read_bytes(), self.incognito_mgr.visible_activity)
                        archive.writestr(name, events)
                    elif backup_category(name) == "log archives":
                        with (
                            self.log_mgr.archive_handler.lock,
                            path.open("rb") as source,
                            archive.open(name, "w") as target,
                        ):
                            for line in visible_log_lines(source, permits_log_time):
                                target.write(line)
                    else:
                        archive.write(path, arcname=name)
                if (
                    len(archive.filelist) >= MAX_BACKUP_ENTRIES
                    or sum(info.file_size for info in archive.filelist) > MAX_BACKUP_UNCOMPRESSED_BYTES
                ):
                    raise HTTPException(status_code=413, detail="Backup exceeds its entry or expanded size limit.")
        except (OSError, ValueError) as exc:
            raise HTTPException(status_code=503, detail="A backup source is unsafe or unavailable.") from exc

    async def export_backup(
        self, request: Request, passphrase: Annotated[str | None, Header(alias="X-Backup-Passphrase")] = None
    ):
        """Download a zip archive containing server configuration, tokens, and databases.

        If the x-backup-passphrase header or CONFIG_ENCRYPTION_KEY is provided,
        encrypts the archive with AES-256-GCM.
        """
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        if "passphrase" in request.query_params:
            raise HTTPException(status_code=400, detail="Send the backup passphrase in the X-Backup-Passphrase header.")
        if self.queue_mgr.restore_blocks_claims:
            raise HTTPException(
                status_code=409, detail="Finish restoring the backup before exporting another snapshot."
            )

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
            self._write_backup_files(zf)
            manifest = json.dumps(
                {
                    "format_version": BACKUP_FORMAT_VERSION,
                    "app_version": self.APP_VERSION,
                    "created_at": self.now(timezone.utc).isoformat(),
                    "files": sorted(zf.namelist()),
                },
                indent=2,
            )
            if (
                sum(info.file_size for info in zf.filelist) + len(manifest.encode("utf-8"))
                > MAX_BACKUP_UNCOMPRESSED_BYTES
            ):
                raise HTTPException(status_code=413, detail="Backup exceeds the maximum expanded size.")
            zf.writestr("manifest.json", manifest)

        buffer.seek(0)
        zip_bytes = buffer.getvalue()
        if len(zip_bytes) > MAX_BACKUP_ARCHIVE_BYTES:
            raise HTTPException(status_code=413, detail="Backup exceeds the maximum download size.")
        key = passphrase or getattr(self.config, "CONFIG_ENCRYPTION_KEY", "")

        if key:
            from app.services.crypto_manager import encrypt_bytes

            encrypted_dict = encrypt_bytes(zip_bytes, key)
            encrypted_json = json.dumps(encrypted_dict, indent=2).encode("utf-8")
            if len(encrypted_json) > MAX_BACKUP_ARCHIVE_BYTES:
                raise HTTPException(status_code=413, detail="Encrypted backup exceeds the maximum download size.")
            filename = f"omniscrobble-backup-encrypted-{datetime.date.today().isoformat()}.json"
            return Response(
                content=encrypted_json,
                media_type="application/json",
                headers={"Content-Disposition": f'attachment; filename="{filename}"'},
            )

        filename = f"omniscrobble-backup-{datetime.date.today().isoformat()}.zip"
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    async def list_backup_snapshots(self, request: Request):
        """List locally retained backup snapshots without exposing their contents."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        directory = self.config.BASE_DIR / "data" / "backups"
        snapshots = []
        if directory.is_dir():
            for path in sorted(
                directory.glob("omniscrobble-backup-*"), key=lambda item: item.stat().st_mtime, reverse=True
            ):
                if path.is_file() and not path.is_symlink():
                    stat = path.stat()
                    snapshots.append(
                        {
                            "filename": path.name,
                            "size_bytes": stat.st_size,
                            "created_at": datetime.datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat(),
                        }
                    )
        return {"snapshots": snapshots, "retention_count": self.config.BACKUP_RETENTION_COUNT}

    async def create_backup_snapshot(self, request: Request):
        """Create a local backup and apply the configured bounded retention count."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        response = await self.export_backup(request)
        content_disposition = response.headers.get("Content-Disposition", "")
        filename = content_disposition.split('filename="')[-1].rstrip('"')
        directory = self.config.BASE_DIR / "data" / "backups"
        directory.mkdir(parents=True, exist_ok=True)
        if directory.is_symlink():
            raise HTTPException(status_code=400, detail="Backup directory must not be a symlink")
        timestamp = self.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        suffix = ".json" if filename.endswith(".json") else ".zip"
        path = directory / f"omniscrobble-backup-{timestamp}{suffix}"
        temporary = path.with_suffix(path.suffix + ".tmp")
        try:
            descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as snapshot_file:
                snapshot_file.write(response.body)
                snapshot_file.flush()
                os.fsync(snapshot_file.fileno())
            os.replace(temporary, path)
            snapshots = sorted(
                (p for p in directory.glob("omniscrobble-backup-*") if p.is_file() and not p.is_symlink()),
                key=lambda item: item.stat().st_mtime,
                reverse=True,
            )
            retention_count = self.config.BACKUP_RETENTION_COUNT
            for stale in snapshots[retention_count:]:
                stale.unlink()
        finally:
            temporary.unlink(missing_ok=True)
        return {
            "created": path.name,
            "retained": min(len(snapshots), retention_count),
            "retention_count": retention_count,
        }

    def _stage_backup_restore(
        self, contents: bytes, passphrase: str
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str], dict[str, Path]]:
        files, manifest, warnings = self._decode_backup_archive(contents, passphrase)
        try:
            targets = {name: checked_backup_path(self._backup_target(name)) for name in files}
            if len({path.resolve() for path in targets.values()}) != len(targets):
                raise ValueError("Backup entries map to the same restore target.")
            reserved = {self.queue_mgr.restore_hold_path.resolve()}
            for name in ("data/incognito.db", "data/queue.db"):
                if name in files or name == "data/incognito.db":
                    target = checked_backup_path(self._backup_target(name))
                    for suffix in ("-wal", "-shm", "-journal"):
                        sidecar = checked_backup_path(target.with_name(target.name + suffix))
                        reserved.add(sidecar.resolve())
            if any(path.resolve() in reserved for path in targets.values()):
                raise ValueError("A backup entry maps to a reserved restore or SQLite path.")
        except (OSError, RuntimeError, ValueError) as exc:
            raise HTTPException(
                status_code=400, detail="Backup contains an unsafe or overlapping restore target."
            ) from exc
        if "data/queue.db" in files:
            try:
                self.queue_mgr.validate_snapshot(files["data/queue.db"])
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="Offline queue backup failed validation.") from exc
        if "data/incognito.db" in files:
            try:
                coverage, _, _ = self.incognito_mgr.store.read_snapshot(files["data/incognito.db"])
            except (sqlite3.Error, OSError, ValueError) as exc:
                raise HTTPException(status_code=400, detail="Incognito protection backup failed validation.") from exc
            if coverage == "incomplete":
                warnings.append("The Incognito backup has incomplete protection coverage. Viewing writes will be held.")
        return files, manifest, warnings, targets

    async def _read_and_stage_backup(
        self, request: Request
    ) -> tuple[dict[str, bytes], dict[str, Any] | None, list[str], dict[str, Path]]:
        contents, form_passphrase = await read_backup_upload(request, MAX_BACKUP_ARCHIVE_BYTES)
        passphrase = form_passphrase or request.headers.get("x-backup-passphrase") or self.config.CONFIG_ENCRYPTION_KEY
        return await asyncio.to_thread(self._stage_backup_restore, contents, passphrase)

    async def preview_backup_restore(self, request: Request):
        """Validate an uploaded backup and report what would be replaced or preserved."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        files, manifest, warnings, _ = await self._read_and_stage_backup(request)
        local_status = self.incognito_mgr.global_status()
        if local_status.coverage == "incomplete":
            warnings.append("Local Incognito protection coverage is incomplete. Restoring a backup will keep the hold.")
        elif local_status.coverage == "unavailable":
            warnings.append("The local Incognito protection database must be accessible to apply a restore.")
        return self._build_backup_restore_preview(files, manifest, warnings)

    async def import_backup(self, request: Request):
        """Restore server configuration and tokens from an uploaded zip or encrypted backup."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        files, _, _, targets = await self._read_and_stage_backup(request)
        digest = await asyncio.to_thread(self._backup_content_digest, files)
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if self.cloud_sync_mgr.sync_mutex.locked() or any(
            manager._is_scanning or manager._is_syncing for manager in (self.reverse_sync_mgr, self.cross_tracker_sync)
        ):
            raise HTTPException(
                status_code=409, detail="Reconciliation is in progress. Retry restore once it finishes."
            )
        async with self.cloud_sync_mgr.sync_mutex:
            with self.queue_mgr.pause_claims_for_restore():
                try:
                    self.queue_mgr.require_matching_restore(digest)
                except QueueRestoreBusy as exc:
                    raise HTTPException(status_code=409, detail=str(exc)) from exc
                return await self._apply_backup_restore(files, targets, digest)

    @staticmethod
    def _backup_content_digest(files: dict[str, bytes]) -> str:
        digest = sha256()
        for name, payload in sorted(files.items()):
            digest.update(name.encode("utf-8") + b"\0" + sha256(payload).digest())
        return digest.hexdigest()

    def _reload_restore_settings(self) -> None:
        self.settings_mgr._load_settings()
        if self.settings_mgr._loaded_schema_version is None:
            raise RuntimeError("Restored settings could not be loaded.")

    def _reload_restore_tracker_configuration(self) -> None:
        for tracker, client in (("trakt", self.trakt), ("simkl", self.simkl), ("mal", self.mal)):
            credentials = self.settings_mgr.get_tracker_credentials(tracker, mask=False)
            client.update_credentials(client_id=credentials["client_id"], client_secret=credentials["client_secret"])

    def _reload_restore_reconciliation(self) -> None:
        reconciliation = self.settings_mgr.get_reconciliation_settings(mask_token=False)
        self.reverse_sync_mgr.update_config(
            **{
                key: reconciliation.get(key)
                for key in (
                    "plex_url",
                    "plex_token",
                    "jellyfin_url",
                    "jellyfin_token",
                    "jellyfin_user_id",
                    "emby_url",
                    "emby_token",
                    "emby_user_id",
                )
            }
        )
        self.reverse_sync_config_updated.set()

    def _reload_restore_acquisition(self) -> None:
        arr = self.settings_mgr.get_arr_settings(mask=False)
        self.arr_bridge.update_config(
            **{
                f"{service}_{key}": arr.get(f"{service}_{key}")
                for service in ("sonarr", "radarr", "overseerr")
                for key in ("url", "api_key")
            }
        )
        self.invalidate_arr_acquisition_config_cache()

    def _reload_restore_token(self, name: str) -> None:
        clients = {
            "trakt_tokens.json": self.trakt,
            "data/simkl_tokens.json": self.simkl,
            "data/anilist_tokens.json": self.anilist,
            "data/mal_tokens.json": self.mal,
        }
        client = clients[name]
        client.access_token = None
        if name == "trakt_tokens.json":
            self.trakt._tokens = None
            self.trakt.account_generation += 1
        elif name == "data/simkl_tokens.json":
            self.simkl.refresh_token = None
            self.simkl.account_generation += 1
        elif name == "data/mal_tokens.json":
            self.mal.refresh_token = None
        client.load_tokens()
        if not client.is_authenticated():
            raise RuntimeError("Restored tracker credentials could not be loaded.")

    async def _reload_restored_state(self, restored: set[str]) -> None:
        """Reload each affected service even when an independent reload fails."""
        failures: list[Exception] = []

        def reload(label: str, action: Callable[[], object]) -> bool:
            try:
                action()
            except Exception as exc:
                failures.append(exc)
                self.logger.error("Could not reload restored %s (%s).", label, type(exc).__name__)
                return False
            return True

        def reload_provenance() -> None:
            self.cross_tracker_sync._provenance = self.cross_tracker_sync._load_provenance()

        def reload_watch_lists() -> None:
            self.watch_list_mgr._document = self.watch_list_mgr._load()

        def reload_stats() -> None:
            loaded = self.load_scrobble_stats()
            self.scrobble_stats.clear()
            self.scrobble_stats.update(loaded)

        settings_changed = "data/settings.json" in restored
        accounts_changed = "data/dashboard_accounts.json" in restored
        household_rules_changed = "data/household_rules.json" in restored
        credentials_changed = any(backup_category(name) == "tracker credentials" for name in restored)
        connections_changed = settings_changed or credentials_changed or accounts_changed or household_rules_changed
        if connections_changed:
            self.cross_tracker_sync._clear_scan()
            self.reverse_sync_mgr._scan_generation += 1
            self.reverse_sync_mgr._last_diff = []

        affected_state = {
            "data/dashboard_accounts.json": self.dashboard_auth_mgr.reload_accounts,
            "data/cowatch_shows.json": self.cowatch_mgr._load_shows,
            "data/cowatch_devices.json": self.cowatch_mgr._load_devices,
            "data/cowatch_settings.json": self.cowatch_mgr._load_settings,
            "data/household_rules.json": self.household_mgr._load_rules,
            "data/automation_rules.json": self.automation_rules_mgr._load,
            "data/cross_sync_provenance.json": reload_provenance,
            "data/watch_lists.json": reload_watch_lists,
            "data/stats.json": reload_stats,
            "data/events.json": self.reload_recent_events_in_place,
        }
        for name, callback in affected_state.items():
            if name in restored:
                reload(name, callback)
        if settings_changed and reload("settings", self._reload_restore_settings):
            reload("tracker configuration", self._reload_restore_tracker_configuration)
            reload("server reconciliation", self._reload_restore_reconciliation)
            reload("acquisition", self._reload_restore_acquisition)
            reload("logging", lambda: self.log_mgr.reconfigure_archive(**self.settings_mgr.get_log_archive_settings()))
        for name in PRIMARY_TOKENS.keys() & restored:
            reload(name, lambda: self._reload_restore_token(name))

        if connections_changed:

            def refresh_token_inventory() -> None:
                known_usernames = [account["username"] for account in self.dashboard_auth_mgr.list_accounts()]
                known_usernames.extend(target for rule in self.household_mgr.get_rules() for target in rule["targets"])
                self.user_mgr.migrate_legacy_token_files(known_usernames, evict_cached=False)

            reload("named tracker token inventory", refresh_token_inventory)
            try:
                await self.user_mgr.close_all(exclude=(self.trakt, self.simkl, self.anilist, self.mal), invalidate=True)
            except Exception as exc:
                failures.append(exc)
        if failures:
            raise RuntimeError("One or more restored services could not reload.") from failures[0]

    async def _apply_backup_restore(
        self, files: dict[str, bytes], targets: dict[str, Path], digest: str
    ) -> dict[str, Any]:
        if self.incognito_mgr.global_status().coverage == "unavailable":
            raise HTTPException(status_code=503, detail="Incognito protection is unavailable for restore.")

        restored: list[str] = []
        includes_logs = any(backup_category(name) == "log archives" for name in files)
        changes_destinations = any(
            backup_category(name) == "tracker credentials"
            or name in {"data/settings.json", "data/dashboard_accounts.json", "data/household_rules.json"}
            for name in files
        )
        try:
            # Merge protection first. A newer local hold must survive an older backup or a later write failure.
            if "data/incognito.db" in files:
                session_keys = self.incognito_mgr.store.restore_snapshot(files["data/incognito.db"])
                restored.append("data/incognito.db")
            else:
                self.incognito_mgr.mark_restore_incomplete()
                session_keys = {}
            try:
                invalidated_snapshot = self.cloud_sync_mgr.invalidate_diary_snapshot(mark_pending=True)
            except OSError as exc:
                raise HTTPException(
                    status_code=503,
                    detail="Incognito protection was updated. The app-managed Letterboxd CSV could not be removed.",
                ) from exc
            if invalidated_snapshot:
                self._set_diary_snapshot_expiry(None)
            if "data/queue.db" in files or changes_destinations:
                self.queue_mgr.require_idle_for_restore()
            if changes_destinations:
                self.queue_mgr.hold_claims_until_restored(digest)
            with self.log_mgr.archive_handler.lock if includes_logs else nullcontext():
                if includes_logs and self.log_mgr.archive_handler.stream:
                    self.log_mgr.archive_handler.flush()
                    self.log_mgr.archive_handler.stream.close()
                    self.log_mgr.archive_handler.stream = None
                for name, payload in files.items():
                    if name in {"data/queue.db", "data/incognito.db"}:
                        continue
                    if name == "data/letterboxd_diary.json":
                        self.letterboxd.restore_entries(json.loads(payload))
                    else:
                        if name == "data/events.json":
                            payload = visible_activity_json(payload, session_keys=session_keys)
                        elif backup_category(name) == "log archives":
                            payload = b"".join(visible_log_lines(io.BytesIO(payload)))
                        write_restored_file(targets[name], payload)
                    restored.append(name)
        except HTTPException:
            raise
        except QueueRestoreBusy as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except Exception as exc:
            self.logger.error("Backup restore did not complete (%s).", type(exc).__name__)
            raise HTTPException(
                status_code=503,
                detail="Restore did not complete. Earlier changes and Incognito protection may be active.",
            ) from exc
        finally:
            try:
                await self._reload_restored_state(set(restored))
            except Exception as exc:
                self.logger.error("Could not refresh restored state (%s).", type(exc).__name__)
                raise HTTPException(
                    status_code=503, detail="Some restored state could not be reloaded. Restart before resuming sync."
                ) from exc
        if "data/queue.db" in files:
            try:
                self.queue_mgr.restore_snapshot(files["data/queue.db"])
                restored.append("data/queue.db")
            except QueueRestoreBusy as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except (OSError, sqlite3.Error, ValueError, RuntimeError) as exc:
                raise HTTPException(
                    status_code=503, detail="Could not finish restoring the queue. Retry the same backup."
                ) from exc
        if changes_destinations:
            try:
                self.queue_mgr.finish_restore_hold()
            except OSError as exc:
                raise HTTPException(
                    status_code=503, detail="Could not release the queue restore hold. Retry the same backup."
                ) from exc
        try:
            self.refresh_diary_snapshot(existing_only=not invalidated_snapshot, invalidate_existing=True)
        except OSError as exc:
            raise HTTPException(
                status_code=503,
                detail="Backup was restored. The app-managed Letterboxd CSV could not be refreshed.",
            ) from exc
        return {"status": "success", "restored": restored}

    def get_events(self, request: Request, limit: Optional[int] = None, offset: int = 0):
        return self._activity_handlers().get_events(request, limit, offset)

    def clear_events(self, request: Request):
        return self._activity_handlers().clear_events(request)

    async def retry_event_delivery(self, event_id: str, request: Request):
        "Retry one failed queued destination operation linked to an activity event."
        return await self._queue_handlers().retry_event_delivery(event_id, request)

    def list_queue_items(
        self,
        request: Request,
        status: QueueInspectorStatus = "all",
        limit: int = Query(50, ge=1, le=100),
        offset: int = Query(0, ge=0),
    ):
        return self._queue_handlers().list_queue_items(request, status, limit, offset)

    def retry_queue_item(self, item_id: int, request: Request, payload: QueueItemRetryRequest):
        return self._queue_handlers().retry_queue_item(item_id, request, payload)

    def discard_queue_item(self, item_id: int, request: Request):
        return self._queue_handlers().discard_queue_item(item_id, request)

    def reset_stats_endpoint(self, request: Request):
        "Reset scrobble statistics counters."
        return self._activity_handlers().reset_stats_endpoint(request)

    async def trigger_queue_retry(self, request: Request):
        return await self._queue_handlers().trigger_queue_retry(request)

    def trigger_queue_clear(self, request: Request):
        return self._queue_handlers().trigger_queue_clear(request)

    def trigger_queue_prune(self, request: Request, payload: Optional[QueuePruneRequest] = None):
        "Prune completed and old failed records from the offline retry queue."
        return self._queue_handlers().trigger_queue_prune(request, payload)

    def get_playback_status(self, request: Request):
        return self._activity_handlers().get_playback_status(request)

    async def get_system_logs(
        self,
        request: Request,
        lines: int = 150,
        source: str = "auto",
    ):
        "Return sanitized server logs from journalctl or in-memory ring buffer."
        return await self._activity_handlers().get_system_logs(request, lines, source)

    def get_settings_endpoint(self, request: Request):
        "Retrieve current runtime enablement settings for servers and trackers."
        return self._settings_handlers().get_settings_endpoint(request)

    def update_settings_endpoint(self, payload: SettingsUpdateRequest, request: Request):
        "Update runtime settings, tracker credentials, reconciliation, or arr settings."
        result = self._settings_handlers().update_settings_endpoint(payload, request)
        if request.query_params.get("demo") != "true":
            self.refresh_diary_snapshot()
        return result

    async def test_notification_endpoint(self, payload: NotificationTestRequest, request: Request):
        "Send an immediate test alert to verify notification channel setup."
        return await self._settings_handlers().test_notification_endpoint(payload, request)

    async def preview_notification_route_endpoint(self, payload: NotificationRoutePreviewRequest, request: Request):
        "Send a sample alert through one saved event route without creating a media event."
        return await self._settings_handlers().preview_notification_route_endpoint(payload, request)

    async def trigger_weekly_digest_endpoint(self, request: Request):
        "Trigger an immediate dispatch of the weekly activity digest."
        return await self._settings_handlers().trigger_weekly_digest_endpoint(request)

    def get_automation_rules(self, request: Request):
        return self._automation_handlers().get_automation_rules(request)

    def replace_automation_rules(self, payload: list[dict[str, Any]], request: Request):
        return self._automation_handlers().replace_automation_rules(payload, request)

    def evaluate_automation_rules(self, payload: AutomationEvaluationRequest, request: Request):
        return self._automation_handlers().evaluate_automation_rules(payload, request)

    def preview_automation_rules(self, payload: AutomationRulesPreviewRequest, request: Request):
        return self._automation_handlers().preview_automation_rules(payload, request)

    def list_automation_review_events(self, request: Request):
        return self._automation_handlers().list_automation_review_events(request)

    async def decide_automation_review(self, event_id: str, payload: AutomationReviewDecision, request: Request):
        return await self._automation_handlers().decide_automation_review(event_id, payload, request)

    def save_all_settings_alias(self, payload: SettingsUpdateRequest, request: Request):
        "Atomically save all Settings Hub configurations to data/settings.json."
        result = self._settings_handlers().save_all_settings_alias(payload, request)
        if request.query_params.get("demo") != "true":
            self.refresh_diary_snapshot()
        return result

    def get_rules_endpoint(self, request: Request):
        "Retrieve current dynamic scrobble rules and filters configuration."
        return self._settings_handlers().get_rules_endpoint(request)

    def update_rules_endpoint(self, payload: dict[str, Any], request: Request):
        "Update dynamic scrobble rules and filters configuration."
        result = self._settings_handlers().update_rules_endpoint(payload, request)
        if request.query_params.get("demo") != "true":
            self.refresh_diary_snapshot()
        return result

    def toggle_setting_endpoint(self, payload: SettingsToggleRequest, request: Request):
        "Toggle enablement state for a media server or tracker dynamically."
        result = self._settings_handlers().toggle_setting_endpoint(payload, request)
        if request.query_params.get("demo") != "true":
            self.refresh_diary_snapshot()
        return result

    async def search_media_endpoint(self, query: str, type: Optional[str] = None, request: Request = None):
        if request and request.query_params.get("demo") == "true":
            results = [
                {
                    "type": "show",
                    "show": {
                        "title": s["title"],
                        "year": s.get("year", 2024),
                        "overview": f"A critically acclaimed show about {s['title']}.",
                        "ids": {"trakt": 1000},
                    },
                }
                for s in self.demo_mgr.get_demo_sonarr_shows(query)
            ]
            return {"results": results}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not query.strip():
            return {"results": []}
        results = await self.trakt.search_media(query.strip(), media_type=type)
        return {"results": results}

    def _manual_scrobble_handlers(self) -> ManualScrobbleHandlers:
        workflow = ManualScrobbleWorkflow(
            config=self.config,
            trakt=self.trakt,
            user_mgr=self.user_mgr,
            multi_tracker=self.multi_tracker,
            playback_mgr=self.playback_mgr,
            queue_mgr=self.queue_mgr,
            notifier=self.notifier,
            metrics_registry=self.metrics_registry,
            logger=self.logger,
            now=self.now,
            create_task=self.create_task,
            log_event=self.log_event,
            record_watch_stat=self.record_watch_stat,
            record_queue_delivery=self.record_queue_delivery,
            _aggregate_delivery_status=self._aggregate_delivery_status,
            _tracker_delivery_from_result=self._tracker_delivery_from_result,
        )
        return ManualScrobbleHandlers(
            workflow=workflow,
            is_admin_request=self.is_admin_request,
            get_cached_trakt_profile=self.get_cached_trakt_profile,
            record_audit=self.dashboard_auth_mgr.record_audit,
            get_dashboard_principal=self.get_dashboard_principal,
        )

    async def manual_scrobble(self, payload: ManualScrobbleRequest, request: Request):
        """Manually scrobble or start playback for a movie or episode across selected/all trackers."""
        return await self._manual_scrobble_handlers().manual_scrobble(payload, request)

    async def remove_history_endpoint(self, payload: RemoveHistoryRequest, request: Request):
        """Remove a movie or episode from watched history across selected/all trackers with optional co-watch."""
        return await self._manual_scrobble_handlers().remove_history_endpoint(payload, request)

    def _watch_list_operation(self, operation):
        try:
            return operation()
        except WatchListError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _watch_list_actor(self, request: Request, *, mutate: bool = False):
        permission = "manage_shared_watch_lists" if mutate else "view_shared_watch_lists"
        return self.require_dashboard_permission(request, permission)

    def _require_watch_list_access(self, list_id: str, principal, *, edit: bool = False, manage: bool = False) -> str:
        try:
            role = self.watch_list_mgr.access_role(list_id, principal.username, is_admin=principal.role == "admin")
        except WatchListError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        allowed = (
            {"admin", "owner"}
            if manage
            else {"admin", "owner", "editor"}
            if edit
            else {"admin", "owner", "editor", "viewer"}
        )
        if role not in allowed:
            raise HTTPException(status_code=404, detail="Watch list not found")
        return role

    def get_watch_lists(self, request: Request):
        principal = self._watch_list_actor(request)
        return {
            **self.watch_list_mgr.get_all_for(principal.username, is_admin=principal.role == "admin"),
            "can_create": True,
            "can_transfer": principal.role == "admin",
            "can_request": bool(
                principal.role == "admin"
                and self.settings_mgr.is_overseerr_enabled()
                and self.arr_bridge.overseerr.is_configured
            ),
            "request_service_name": "Jellyseerr"
            if "jellyseerr" in self.arr_bridge.overseerr.base_url.lower()
            else "Overseerr",
            "automation_options": ["manual"]
            + (
                ["request"]
                if self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured
                else []
            )
            + (["acquire"] if self.arr_bridge.sonarr.is_configured or self.arr_bridge.radarr.is_configured else []),
            "cowatch_available": bool(self.config.CO_WATCH_USER),
        }

    async def search_watch_list_anime(self, title: str, request: Request, year: Optional[int] = None):
        self._watch_list_actor(request)
        clean_title = title.strip()
        if not clean_title or len(clean_title) > 200:
            raise HTTPException(status_code=400, detail="A title of 1 to 200 characters is required")
        match = await self.anilist.search_anime(clean_title, year=year)
        if not match:
            return {"match": None}
        return {
            "match": {
                "title": match.get("title_preferred") or clean_title,
                "media_type": "anime",
                "year": match.get("year"),
                "ids": {"anilist": match.get("id"), "mal": match.get("idMal")},
                "poster_url": match.get("cover_image"),
            }
        }

    def create_watch_list(self, payload: WatchListCreateRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        return self._watch_list_operation(
            lambda: self.watch_list_mgr.create_list(payload.name, owner=principal.username)
        )

    def rename_watch_list(self, list_id: str, payload: WatchListCreateRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, manage=True)
        return self._watch_list_operation(lambda: self.watch_list_mgr.rename_list(list_id, payload.name))

    def delete_watch_list(self, list_id: str, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, manage=True)
        self._watch_list_operation(lambda: self.watch_list_mgr.delete_list(list_id))
        return {"status": "ok"}

    async def add_watch_list_item(self, list_id: str, payload: WatchListItemRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, edit=True)
        item = self._watch_list_operation(lambda: self.watch_list_mgr.add_item(list_id, payload.model_dump()))
        watch_list = self.watch_list_mgr._find(list_id)
        if watch_list.get("auto_action", "manual") != "manual":
            automation = await self._run_watch_list_auto_action(watch_list["auto_action"], item)
            item = self._watch_list_operation(
                lambda: self.watch_list_mgr.set_item_automation(
                    list_id, item["id"], {**automation, "checked_at": self.now(timezone.utc).isoformat()}
                )
            )
        return item

    def reorder_watch_list_items(self, list_id: str, payload: WatchListOrderRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, edit=True)
        return self._watch_list_operation(lambda: self.watch_list_mgr.reorder(list_id, payload.item_ids))

    def delete_watch_list_item(self, list_id: str, item_id: str, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, edit=True)
        self._watch_list_operation(lambda: self.watch_list_mgr.remove_item(list_id, item_id))
        return {"status": "ok"}

    def update_watch_list_item(self, list_id: str, item_id: str, payload: WatchListItemUpdateRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, edit=True)
        return self._watch_list_operation(
            lambda: self.watch_list_mgr.update_item(list_id, item_id, payload.model_dump(exclude_unset=True))
        )

    def set_watch_list_access(self, list_id: str, payload: WatchListAccessRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, manage=True)
        for username in payload.members:
            account = self.dashboard_auth_mgr.get_account(username)
            if not account or not account.get("enabled") or account.get("role") != "member":
                raise HTTPException(status_code=400, detail=f"'{username}' is not an enabled member account")
        return self._watch_list_operation(lambda: self.watch_list_mgr.set_members(list_id, payload.members))

    def set_watch_list_automation(self, list_id: str, payload: WatchListAutomationRequest, request: Request):
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal, manage=True)
        if payload.action == "request" and not (
            self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured
        ):
            raise HTTPException(
                status_code=409, detail="Enable and configure Overseerr/Jellyseerr before selecting automatic requests"
            )
        if payload.action == "acquire" and not (
            self.arr_bridge.sonarr.is_configured or self.arr_bridge.radarr.is_configured
        ):
            raise HTTPException(
                status_code=409, detail="Configure Sonarr or Radarr before selecting automatic acquisition"
            )
        return self._watch_list_operation(lambda: self.watch_list_mgr.set_auto_action(list_id, payload.action))

    async def _run_watch_list_auto_action(self, action: str, item: dict[str, Any]) -> dict[str, str]:
        """Run an explicitly owner-enabled action without undoing a successful list addition."""
        ids = item.get("ids") or {}
        if action == "request":
            try:
                tmdb_id = int(ids.get("tmdb"))
                if tmdb_id <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return {"status": "skipped", "reason": "A TMDb ID is required"}
            if not (self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured):
                return {"status": "skipped", "reason": "Overseerr/Jellyseerr is not enabled and configured"}
            media_type = "movie" if item["media_type"] == "movie" else "tv"
            try:
                if await self.arr_bridge.overseerr.has_media(media_type, tmdb_id):
                    return {"status": "skipped", "reason": "Already requested or available"}
                result = await self.arr_bridge.overseerr.request_media(
                    media_type, tmdb_id, seasons="all" if media_type == "tv" else None
                )
                if result.get("skipped"):
                    return {"status": "skipped", "reason": "Already requested or available"}
                if result.get("success"):
                    return {"status": "requested", "reason": "Approval is managed by Overseerr/Jellyseerr"}
                return {"status": "failed", "reason": "The request service did not accept this item"}
            except Exception:
                self.logger.warning("Automatic watch-list request failed")
                return {"status": "failed", "reason": "The request service could not be reached"}

        if action == "acquire":
            is_movie = item["media_type"] == "movie"
            media_type = "movie" if is_movie else "series"
            client = self.arr_bridge.radarr if is_movie else self.arr_bridge.sonarr
            provider_key = "tmdb" if is_movie else "tvdb"
            native_key = "tmdbId" if is_movie else "tvdbId"
            try:
                target_id = ids.get(provider_key)
                if target_id is None and ids.get("imdb") is None:
                    return {"status": "skipped", "reason": "A matching provider ID is required"}
                if not client.is_configured:
                    return {"status": "skipped", "reason": f"{'Radarr' if is_movie else 'Sonarr'} is not configured"}
                candidates = await self.arr_bridge.lookup_media(media_type, item["title"])
                match = next(
                    (
                        candidate
                        for candidate in candidates
                        if (target_id is not None and self._id_matches(target_id, candidate.get(native_key)))
                        or self._id_matches(ids.get("imdb"), candidate.get("imdbId"))
                    ),
                    None,
                )
                if not match:
                    return {"status": "skipped", "reason": "No exact catalog match was found"}
                already_added = await (
                    self.arr_bridge.radarr.has_movie(tmdb_id=ids.get("tmdb"), imdb_id=ids.get("imdb"))
                    if is_movie
                    else self.arr_bridge.sonarr.has_series(tvdb_id=ids.get("tvdb"), imdb_id=ids.get("imdb"))
                )
                if already_added:
                    return {"status": "skipped", "reason": "Already in the library"}
                settings = self.settings_mgr.get_arr_settings(mask=False)
                service = "radarr" if is_movie else "sonarr"
                root = settings.get(f"{service}_root_folder")
                profile = settings.get(f"{service}_quality_profile_id")
                if not root or not profile:
                    return {
                        "status": "skipped",
                        "reason": f"Set the {service.title()} root folder and quality profile first",
                    }
                result = await self.arr_bridge.acquire_media(
                    media_type,
                    match,
                    root_folder_path=root,
                    quality_profile_id=profile,
                    monitored=True,
                    search_now=bool(settings.get("search_on_add", True)),
                    monitor_option="all",
                )
                if result.get("success"):
                    return {"status": "acquired", "reason": f"Added to {service.title()} using its configured defaults"}
                return {"status": "failed", "reason": f"{service.title()} could not add the item"}
            except Exception:
                self.logger.warning(
                    "Automatic watch-list acquisition failed (service=%s)", "Radarr" if is_movie else "Sonarr"
                )
                return {"status": "failed", "reason": "The library service could not complete the acquisition"}
        return {"status": "skipped", "reason": "Automatic actions are disabled"}

    def _id_matches(self, item_id: Any, library_id: Any) -> bool:
        return bool(
            item_id is not None
            and library_id is not None
            and str(item_id).strip().casefold() == str(library_id).strip().casefold()
        )

    async def refresh_watch_list_availability(self, list_id: str, request: Request):
        """Refresh per-item status from configured Sonarr, Radarr, and Overseerr services."""
        principal = self._watch_list_actor(request, mutate=True)
        self._require_watch_list_access(list_id, principal)
        watch_list = self.watch_list_mgr._find(list_id)
        items = watch_list.get("items", [])
        sonarr_items: list[dict[str, Any]] = []
        radarr_items: list[dict[str, Any]] = []
        sonarr_state = "not_configured"
        radarr_state = "not_configured"
        if self.arr_bridge.sonarr.is_configured:
            sonarr_state = "unavailable"
            try:
                if (await self.arr_bridge.sonarr.check_connection()).get("status") == "connected":
                    sonarr_items = await self.arr_bridge.sonarr.get_series()
                    sonarr_state = "connected"
            except Exception:
                self.logger.warning("Sonarr availability check failed")
        if self.arr_bridge.radarr.is_configured:
            radarr_state = "unavailable"
            try:
                if (await self.arr_bridge.radarr.check_connection()).get("status") == "connected":
                    radarr_items = await self.arr_bridge.radarr.get_movies()
                    radarr_state = "connected"
            except Exception:
                self.logger.warning("Radarr availability check failed")

        request_enabled = bool(self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured)
        overseerr_state = "not_configured"
        if request_enabled:
            overseerr_state = "unavailable"
            try:
                if (await self.arr_bridge.overseerr.check_connection()).get("status") == "connected":
                    overseerr_state = "connected"
            except Exception:
                self.logger.warning("Overseerr availability check failed")

        async def lookup_request_status(item: dict[str, Any], semaphore: asyncio.Semaphore) -> tuple[str, str]:
            ids = item.get("ids") or {}
            try:
                tmdb_id = int(ids.get("tmdb"))
                if tmdb_id <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                return item["id"], "unknown"
            async with semaphore:
                try:
                    details = await self.arr_bridge.overseerr.get_media_details(
                        "movie" if item.get("media_type") == "movie" else "tv", tmdb_id
                    )
                    media_info = (details or {}).get("mediaInfo") or {}
                    status = media_info.get("status")
                    return item["id"], {2: "requested", 3: "requested", 4: "partially_available", 5: "available"}.get(
                        status, "missing"
                    )
                except Exception:
                    self.logger.warning("Overseerr availability lookup failed for a watch-list item")
                    return item["id"], "unavailable"

        request_results: dict[str, str] = {}
        if request_enabled and overseerr_state == "connected":
            request_semaphore = asyncio.Semaphore(5)
            # Keep both the number of live requests and each gather batch bounded for large lists.
            for batch_start in range(0, len(items), 100):
                batch = [item for item in items[batch_start : batch_start + 100] if (item.get("ids") or {}).get("tmdb")]
                results = await asyncio.gather(*(lookup_request_status(item, request_semaphore) for item in batch))
                request_results.update(results)

        checked_at = self.now(timezone.utc).isoformat()
        snapshots: dict[str, dict[str, Any]] = {}
        for item in items:
            ids = item.get("ids") or {}
            media_type = item.get("media_type")
            is_movie = media_type == "movie"
            service_name = "radarr" if is_movie else "sonarr"
            service_state = radarr_state if is_movie else sonarr_state
            catalog = radarr_items if is_movie else sonarr_items
            provider_id = "tmdb" if is_movie else "tvdb"
            native_key = "tmdbId" if is_movie else "tvdbId"
            matching = next(
                (
                    entry
                    for entry in catalog
                    if (
                        self._id_matches(ids.get(provider_id), entry.get(native_key))
                        or self._id_matches(ids.get("imdb"), entry.get("imdbId"))
                    )
                ),
                None,
            )
            if service_state == "not_configured":
                service_result = "not_configured"
            elif service_state == "unavailable":
                service_result = "unavailable"
            elif matching:
                stats = matching.get("statistics") or {}
                has_files = bool(matching.get("hasFile") or stats.get("episodeFileCount", 0))
                service_result = "available" if has_files else "in_library"
            else:
                has_matching_id = bool(ids.get(provider_id) or ids.get("imdb"))
                service_result = "missing" if has_matching_id else "unknown"

            if not request_enabled:
                request_result = "not_configured"
            elif overseerr_state != "connected":
                request_result = "unavailable"
            else:
                request_result = request_results.get(item["id"], "unknown")

            candidates = [service_result, request_result]
            status = next(
                (
                    state
                    for state in ("available", "partially_available", "requested", "in_library")
                    if state in candidates
                ),
                None,
            )
            if status is None:
                status = "missing" if "missing" in candidates else "unknown"
            snapshots[item["id"]] = {
                "status": status,
                "checked_at": checked_at,
                "services": {service_name: service_result, "overseerr": request_result},
            }

        saved = self._watch_list_operation(lambda: self.watch_list_mgr.set_availability(list_id, snapshots))
        return {
            "status": "ok",
            "checked_count": len(snapshots),
            "checked_at": checked_at,
            "availability": {item["id"]: item.get("availability") for item in saved["items"]},
        }

    async def request_watch_list_item(self, list_id: str, item_id: str, request: Request):
        """Submit one selected movie/show to the configured Overseerr/Jellyseerr instance."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        csrf_cookie = request.cookies.get("csrf_token", "")
        csrf_header = request.headers.get("x-csrf-token", "")
        if not csrf_cookie or not csrf_header or not secrets.compare_digest(csrf_cookie, csrf_header):
            raise HTTPException(status_code=403, detail="CSRF token missing or invalid")
        try:
            item = next(item for item in self.watch_list_mgr._find(list_id)["items"] if item["id"] == item_id)
        except (WatchListError, StopIteration) as exc:
            raise HTTPException(status_code=404, detail="Watch-list item not found") from exc
        if not (self.settings_mgr.is_overseerr_enabled() and self.arr_bridge.overseerr.is_configured):
            raise HTTPException(status_code=409, detail="Overseerr/Jellyseerr requests are not enabled and configured")
        tmdb_id = (item.get("ids") or {}).get("tmdb")
        try:
            tmdb_id = int(tmdb_id)
            if tmdb_id <= 0:
                raise ValueError
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail="This item needs a TMDb ID before it can be requested")
        media_type = "movie" if item["media_type"] == "movie" else "tv"
        if await self.arr_bridge.overseerr.has_media(media_type, tmdb_id):
            return {"status": "skipped", "reason": "Already requested, processing, or available"}
        result = await self.arr_bridge.overseerr.request_media(
            media_type, tmdb_id, seasons="all" if media_type == "tv" else None
        )
        if not result.get("success"):
            raise HTTPException(
                status_code=400,
                detail="The request service could not accept this item. Check its status and request permissions.",
            )
        if result.get("skipped"):
            return {"status": "skipped", "reason": "Already requested or available"}
        return {
            "status": "requested",
            "service": "Jellyseerr" if "jellyseerr" in self.arr_bridge.overseerr.base_url.lower() else "Overseerr",
            "approval_flow": "managed_by_request_service",
        }

    def preview_watch_list_import(self, payload: WatchListImportRequest, request: Request):
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return self._watch_list_operation(lambda: self.watch_list_mgr.preview_import(payload.data, payload.replace))

    def import_watch_lists(self, payload: WatchListImportRequest, request: Request):
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        return self._watch_list_operation(lambda: self.watch_list_mgr.apply_import(payload.data, payload.replace))

    def export_watch_lists(self, request: Request, format: str = "json"):
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if format == "json":
            content, media_type, filename = (
                json.dumps(self.watch_list_mgr.get_all(), indent=2, ensure_ascii=False),
                "application/json",
                "watch-lists.json",
            )
        elif format == "txt":
            content, media_type, filename = (
                self.watch_list_mgr.export_text(),
                "text/plain; charset=utf-8",
                "watch-lists.txt",
            )
        else:
            raise HTTPException(status_code=400, detail="format must be json or txt")
        return Response(
            content, media_type=media_type, headers={"Content-Disposition": f'attachment; filename="{filename}"'}
        )

    async def add_to_watchlist(self, payload: WatchlistRequest, request: Request):
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "success",
                "result": {
                    "added": {
                        "movies": 1 if payload.media_type == "movie" else 0,
                        "shows": 1 if payload.media_type != "movie" else 0,
                    }
                },
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not self.trakt.is_authenticated():
            raise HTTPException(status_code=400, detail="Trakt is not authenticated")

        item: dict[str, Any] = {"title": payload.title}
        if payload.year:
            item["year"] = payload.year
        if payload.ids:
            item["ids"] = payload.ids

        if payload.media_type == "movie":
            watchlist_payload = {"movies": [item]}
        else:
            watchlist_payload = {"shows": [item]}

        media = ParsedMedia(
            event="watchlist.retry",
            username="default",
            media_type=payload.media_type,
            title=payload.title,
        )
        res = await self.multi_tracker.eligibility.send(
            media, "trakt", "watchlist", self.trakt.sync_watchlist(watchlist_payload)
        )
        if self.is_temporary_error(res):
            self.queue_mgr.enqueue(
                "sync_watchlist",
                watchlist_payload,
                error=str(res.get("error", "")),
                eligibility_media=media,
                source_service="dashboard",
            )
        return {"status": "success", "result": res}

    def get_cowatch_details(self, request: Request):
        is_admin = self.is_admin_request(request)
        status = self.cowatch_mgr.get_status()
        if not is_admin:
            return {
                "status": {
                    "co_watch_user": "●●●●●●●●" if status.get("co_watch_user") else None,
                    "enabled": bool(status.get("enabled")),
                    "shows_count": len(status.get("shows", [])),
                    "shows": [],
                    "co_watch_players": [],
                },
                "configured_users": [],
            }
        return {
            "status": status,
            "configured_users": self.user_mgr.list_configured_users(),
        }

    def add_cowatch_show(self, payload: AddShowRequest, request: Request):
        if request and request.query_params.get("demo") == "true":
            current = self.demo_mgr.get_demo_cowatch_shows()
            if payload.show and payload.show not in current:
                current.append(payload.show)
            return {"status": "ok", "shows": sorted(current, key=lambda x: x.lower())}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not payload.show.strip():
            raise HTTPException(status_code=400, detail="Show name cannot be empty")
        shows = self.cowatch_mgr.add_show(payload.show)
        return {"status": "ok", "shows": shows}

    def delete_cowatch_show(self, show: str, request: Request):
        if request and request.query_params.get("demo") == "true":
            current = [s for s in self.demo_mgr.get_demo_cowatch_shows() if s.lower() != show.lower()]
            return {"status": "ok", "shows": sorted(current, key=lambda x: x.lower())}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        shows = self.cowatch_mgr.remove_show(show)
        return {"status": "ok", "shows": shows}

    def add_cowatch_device(self, payload: AddDeviceRequest, request: Request):
        if request and request.query_params.get("demo") == "true":
            devices = self.demo_mgr.add_demo_cowatch_device(payload.device)
            return {"status": "ok", "devices": devices}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not payload.device.strip():
            raise HTTPException(status_code=400, detail="Device name cannot be empty")
        devices = self.cowatch_mgr.add_device(payload.device)
        return {"status": "ok", "devices": devices}

    def delete_cowatch_device(self, device: str, request: Request):
        if request and request.query_params.get("demo") == "true":
            devices = self.demo_mgr.remove_demo_cowatch_device(device)
            return {"status": "ok", "devices": devices}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        devices = self.cowatch_mgr.remove_device(device)
        return {"status": "ok", "devices": devices}

    async def get_sonarr_shows(self, request: Request, q: str = "", limit: int = 15, exclude_shared: bool = True):
        """Search series from Sonarr for Co-Watch autocomplete, excluding already whitelisted shows."""
        if request and request.query_params.get("demo") == "true":
            return {"configured": True, "shows": self.demo_mgr.get_demo_sonarr_shows(q)}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if not self.sonarr.is_configured:
            return {"configured": False, "shows": []}
        exclude = self.cowatch_mgr.get_shows() if exclude_shared else None
        shows = await self.sonarr.search_series(query=q, limit=limit, exclude=exclude)
        return {"configured": True, "shows": shows}

    async def cowatch_manual_sync(self, payload: CowatchSyncRequest, request: Request):
        if request and request.query_params.get("demo") == "true":
            return {"status": "success", "result": {"synced": True}}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        target_user = payload.target_user or self.config.CO_WATCH_USER
        if not target_user:
            raise HTTPException(status_code=400, detail="No co-watch target user configured")
        if not is_valid_named_profile(target_user):
            raise HTTPException(status_code=400, detail="Co-watch target must be a valid named profile.")
        target_user = named_profile_key(target_user)
        media = ParsedMedia(
            event="manual.cowatch",
            username=target_user,
            media_type=payload.media_type,
            title=payload.title,
            year=payload.year,
            ids=payload.ids or {},
        )
        media._explicit_viewing = True
        eligibility = self.multi_tracker.eligibility.execution(media, "trakt", "history")
        if not eligibility.eligible:
            return {
                "status": "success",
                "target_user": target_user,
                "result": {"status": "skipped", "reason": eligibility.reason},
            }
        cw_client = self.user_mgr.get_client(target_user)
        if not cw_client.is_authenticated():
            raise HTTPException(status_code=400, detail=f"User '{target_user}' Trakt account is not authenticated")

        if payload.media_type == "episode":
            history_payload: dict[str, Any] = {
                "shows": [
                    {
                        "title": payload.title,
                        "seasons": [
                            {
                                "number": payload.season if payload.season is not None else 1,
                                "episodes": [{"number": payload.episode if payload.episode is not None else 1}],
                            }
                        ],
                    }
                ]
            }
            if payload.year:
                history_payload["shows"][0]["year"] = payload.year
            if payload.ids:
                history_payload["shows"][0]["ids"] = payload.ids
        else:
            movie_item: dict[str, Any] = {"title": payload.title}
            if payload.year:
                movie_item["year"] = payload.year
            if payload.ids:
                movie_item["ids"] = payload.ids
            history_payload = {"movies": [movie_item]}

        res = await self.multi_tracker.eligibility.send(
            media, "trakt", "history", cw_client.sync_history(history_payload)
        )
        if self.is_temporary_error(res):
            outcome = delivery_outcome(res, duplicate_sensitive=True)
            reason = str(res.get("error", ""))
            if outcome.retry == RetryDisposition.CONFIRM_HISTORY:
                reason = "Outcome uncertain after manual household delivery; retry may duplicate watch history."
            self.queue_mgr.enqueue(
                "sync_history",
                history_payload,
                error=reason,
                username=target_user,
                status=outcome.queue_status,
                eligibility_media=media,
                source_service="dashboard",
                household=True,
            )
        return {"status": "success", "target_user": target_user, "result": res}

    def update_cowatch_settings(self, payload: CowatchSettingsRequest, request: Request):
        if request and request.query_params.get("demo") == "true":
            return {
                "status": "ok",
                "co_watch_movies": payload.co_watch_movies if payload.co_watch_movies is not None else False,
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        if payload.co_watch_movies is not None:
            self.cowatch_mgr.set_cowatch_movies(payload.co_watch_movies)
        return {"status": "ok", "co_watch_movies": self.cowatch_mgr.config.CO_WATCH_MOVIES}

    def set_cowatch_session_override(self, payload: CowatchSessionOverrideRequest, request: Request):
        """Set or clear a live per-session Co-Watch override for an active movie playback."""
        if request and request.query_params.get("demo") == "true":
            override_val = None if payload.mode == "default" else payload.mode
            return {
                "status": "ok",
                "session_key": payload.session_key,
                "mode": payload.mode,
                "cowatch_override": override_val,
                "cowatch_effective": payload.mode == "include",
            }
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        override_val = None if payload.mode == "default" else payload.mode
        try:
            session = self.playback_mgr.set_cowatch_override(payload.session_key, override_val)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if session is None:
            raise HTTPException(status_code=404, detail="Active playback session not found.")
        parsed = session.get("parsed_media")
        effective = False
        reason = ""
        if parsed is not None:
            eligible, reason = self.cowatch_mgr.check_cowatch_eligibility(parsed, session_override=override_val)
            targets = self.cowatch_mgr.resolve_targets(parsed, session_override=override_val)
            effective = bool(targets or eligible)
        return {
            "status": "ok",
            "session_key": payload.session_key,
            "mode": payload.mode,
            "cowatch_override": override_val,
            "cowatch_effective": effective,
            "cowatch_reason": reason,
        }

    def get_cowatch_trackers_status(self, request: Request):
        """Return configured and authenticated trackers matrix for the co-watch partner."""
        is_demo = request.query_params.get("demo") == "true"
        if is_demo:
            return self.demo_mgr.get_demo_cowatch_trackers()
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Admin access is required to inspect household tracker status.")
        target_user = request.query_params.get("user") or self.config.CO_WATCH_USER
        if not target_user:
            return {"configured": False, "user": None, "trackers": {}}
        if not is_valid_named_profile(target_user):
            raise HTTPException(status_code=400, detail="Household target must be a valid named profile.")
        target_user = named_profile_key(target_user)
        trackers = self.user_mgr.get_user_trackers_status(target_user)
        is_admin = self.is_admin_request(request)
        display_user = target_user if is_admin else self.mask_username(target_user)
        return {
            "configured": True,
            "user": display_user,
            "raw_user": target_user if is_admin else None,
            "trackers": trackers,
        }

    def get_household_rules(self, request: Request):
        """Return configured household multi-tenant routing rules."""
        is_demo = request.query_params.get("demo") == "true"
        if is_demo:
            return {"status": "ok", "rules": self.demo_mgr.get_demo_household_rules()}
        is_admin = self.is_admin_request(request)
        rules = self.household_mgr.get_rules()
        if not is_admin:
            rules = [{"enabled": bool(rule.get("enabled")), "targets": []} for rule in rules]
        return {"status": "ok", "rules": rules}

    def save_household_rule(self, payload: HouseholdRuleRequest, request: Request):
        """Create or update a household multi-tenant routing rule."""
        if request.query_params.get("demo") == "true":
            demo_rule = self.demo_mgr.add_demo_household_rule(payload.model_dump())
            return {"status": "ok", "rule": demo_rule}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")

        clean_targets = [t.strip() for t in payload.targets if t and t.strip()]
        if not clean_targets:
            raise HTTPException(status_code=400, detail="Rule must have at least one target username")
        if any(not is_valid_named_profile(t) for t in clean_targets):
            raise HTTPException(status_code=400, detail="Rule targets must be valid named profiles.")
        clean_targets = [named_profile_key(t) for t in clean_targets]

        if payload.id:
            existing = self.household_mgr.update_rule(payload.id, payload.model_dump(exclude_unset=True))
            if existing:
                return {"status": "ok", "rule": existing}

        rule = self.household_mgr.add_rule(
            name=payload.name,
            targets=clean_targets,
            devices=payload.devices,
            shows=payload.shows,
            media_types=payload.media_types,
            enabled=True if payload.enabled is None else payload.enabled,
            rule_id=payload.id,
        )
        return {"status": "ok", "rule": rule}

    def delete_household_rule(self, rule_id: str, request: Request):
        """Delete a household routing rule by ID."""
        if request.query_params.get("demo") == "true":
            self.demo_mgr.delete_demo_household_rule(rule_id)
            return {"status": "ok", "deleted": True}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        deleted = self.household_mgr.delete_rule(rule_id)
        if not deleted:
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"status": "ok", "deleted": True}

    def toggle_household_rule(self, rule_id: str, request: Request):
        """Toggle enabled status of a household routing rule."""
        if request.query_params.get("demo") == "true":
            new_state = self.demo_mgr.toggle_demo_household_rule(rule_id)
            return {"status": "ok", "enabled": new_state}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        new_state = self.household_mgr.toggle_rule(rule_id)
        if new_state is None:
            raise HTTPException(status_code=404, detail="Rule not found")
        return {"status": "ok", "enabled": new_state}

    async def get_sync_settings(self, request: Request):
        return await self.reconciliation_settings_handlers.get_settings(request)

    async def save_sync_settings(self, payload: ReconcileSettingsRequest, request: Request):
        result = await self.reconciliation_settings_handlers.save_settings(payload, request)
        if request.query_params.get("demo") != "true":
            self.arr_bridge.invalidate_public_status()
        return result

    async def test_sync_connection(self, payload: MediaServerTestConnectionRequest, request: Request):
        return await self.reconciliation_settings_handlers.test_connection(payload, request)

    async def get_sync_status(self, request: Request, server: Optional[str] = None):
        """Return status of two-way sync and media server direct connection."""
        is_demo = request.query_params.get("demo") == "true"
        if not is_demo and not self.is_admin_request(request):
            return self.reverse_sync_mgr.get_public_status(server)
        return await self.reverse_sync_mgr.get_status(demo=is_demo, server=server)

    async def get_sync_diff(
        self,
        request: Request,
        force: bool = False,
        server: Optional[str] = None,
        cursor: Optional[int] = None,
        limit: Optional[int] = None,
    ):
        """Scan and return discrepancies between media server and Trakt with optional chunked cursor pagination."""
        is_demo = request.query_params.get("demo") == "true"
        if is_demo:
            demo_diff = self.demo_mgr.get_demo_reconciliation()
            total_cnt = len(demo_diff)
            if cursor is not None or limit is not None:
                c = max(0, cursor or 0)
                lim = max(1, limit or 50)
                chunk = demo_diff[c : c + lim]
                next_cursor = (c + lim) if (c + lim) < total_cnt else None
                return {
                    "status": "ok",
                    "diff": chunk,
                    "count": len(chunk),
                    "total": total_cnt,
                    "cursor": next_cursor,
                    "has_more": next_cursor is not None,
                }
            return {"status": "ok", "diff": demo_diff, "count": total_cnt}
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required")
        diff = await self.reverse_sync_mgr.scan_discrepancies(force=force, server=server)
        diff = [item for item in diff if self.reverse_sync_mgr.reconciliation_eligibility(item, server).eligible]
        total_cnt = len(diff)
        if cursor is not None or limit is not None:
            c = max(0, cursor or 0)
            lim = max(1, limit or 50)
            chunk = diff[c : c + lim]
            next_cursor = (c + lim) if (c + lim) < total_cnt else None
            return {
                "status": "ok",
                "diff": chunk,
                "count": len(chunk),
                "total": total_cnt,
                "cursor": next_cursor,
                "has_more": next_cursor is not None,
            }
        return {"status": "ok", "diff": diff, "count": total_cnt}

    async def preview_reconciliation(self, payload: ReconcileRequest, request: Request):
        return await self.reconciliation_workflow_handlers.preview(payload, request)

    async def trigger_reconciliation(self, payload: ReconcileRequest, request: Request):
        return await self.reconciliation_workflow_handlers.execute(payload, request)

    async def get_sync_progress(self, request: Request):
        return await self.reconciliation_workflow_handlers.get_progress(request)

    async def get_background_sync_status(self, request: Request):
        return await self.reconciliation_workflow_handlers.get_background_status(request)

    async def trigger_background_sync(self, request: Request):
        return await self.reconciliation_workflow_handlers.trigger_background_sync(request)

    async def register_server_webhook(self, payload: RegisterWebhookRequest, request: Request):
        return await self.media_server_webhook_handlers.register(payload, request)

    async def lookup_arr_media(self, request: Request, type: str, term: str):
        return await self.acquisition_handlers.lookup_media(request, type, term)

    async def get_arr_acquisition_config(self, request: Request):
        return await self.acquisition_handlers.get_config(request)

    async def add_arr_media(self, payload: ArrAddRequest, request: Request):
        return await self.acquisition_handlers.add_media(payload, request)

    async def test_arr_connection(self, payload: ArrTestConnectionRequest, request: Request):
        return await self.acquisition_handlers.test_connection(payload, request)

    async def get_arr_status(self, request: Request):
        return await self.acquisition_handlers.get_status(request)

    async def trigger_arr_sync(self, request: Request):
        return await self.acquisition_handlers.trigger_sync(request)

    async def get_ecosystem_status(self, request: Request):
        return await self.acquisition_handlers.get_ecosystem_status(request)

    def invalidate_arr_acquisition_config_cache(self) -> None:
        self.acquisition_handlers.invalidate_config_cache()

    async def get_cross_sync_status(self, request: Request):
        return await self.cross_tracker_sync_handlers.get_status(request)

    async def get_cross_sync_diff(self, request: Request, force: bool = False):
        return await self.cross_tracker_sync_handlers.get_diff(request, force=force)

    async def scan_cross_sync_discrepancies(self, request: Request):
        return await self.cross_tracker_sync_handlers.scan(request)

    async def execute_cross_sync(self, payload: CrossSyncExecuteRequest, request: Request):
        return await self.cross_tracker_sync_handlers.execute(payload, request)

    async def get_cross_sync_progress(self, request: Request):
        return await self.cross_tracker_sync_handlers.get_progress(request)

    async def get_cross_sync_provenance(self, request: Request, limit: int = 100):
        return await self.cross_tracker_sync_handlers.get_provenance(request, limit=limit)

    async def trigger_test_webhook(self, payload: TestWebhookRequest, request: Request):
        return await self._webhooks_handlers().trigger_test_webhook(payload, request)

    def check_unlock_rate_limit(self, client_ip: str) -> None:
        now = self.clock()
        # Prune all stale entries across all IPs to prevent unbounded growth
        for ip in list(self._failed_unlock_attempts):
            self._failed_unlock_attempts[ip] = [
                t for t in self._failed_unlock_attempts[ip] if now - t < UNLOCK_LOCKOUT_SECONDS
            ]
            if not self._failed_unlock_attempts[ip]:
                del self._failed_unlock_attempts[ip]
        # Safety valve: if still oversized (e.g. legitimate traffic spike), evict oldest half
        if len(self._failed_unlock_attempts) > 10_000:
            evict = sorted(self._failed_unlock_attempts, key=lambda ip: min(self._failed_unlock_attempts[ip]))[:5_000]
            for ip in evict:
                del self._failed_unlock_attempts[ip]
        recent_attempts = self._failed_unlock_attempts.get(client_ip, [])
        if len(recent_attempts) >= MAX_FAILED_UNLOCK_ATTEMPTS:
            retry_after = int(UNLOCK_LOCKOUT_SECONDS - (now - recent_attempts[0]))
            self.logger.warning(
                "Admin unlock rate limit exceeded for client %s (%d attempts). Locked out for %ds.",
                self.log_mgr.sanitize_line(client_ip),
                len(recent_attempts),
                max(1, retry_after),
            )
            raise HTTPException(
                status_code=429,
                detail=(
                    f"Too many failed unlock attempts. Please wait {max(1, retry_after)} seconds before trying again."
                ),
                headers={"Retry-After": str(max(1, retry_after))},
            )

    def record_failed_unlock(self, client_ip: str) -> None:
        now = self.clock()
        if client_ip not in self._failed_unlock_attempts:
            self._failed_unlock_attempts[client_ip] = []
        self._failed_unlock_attempts[client_ip].append(now)
        self.logger.warning("Failed admin unlock attempt from %s", self.log_mgr.sanitize_line(client_ip))

    def record_successful_unlock(self, client_ip: str) -> None:
        self._failed_unlock_attempts.pop(client_ip, None)

    def admin_unlock(self, payload: AdminUnlockRequest, request: Request, response: Response):
        if not self.config.WEBHOOK_SECRET:
            if not getattr(self.config, "ALLOW_OPEN_ADMIN", False):
                raise HTTPException(status_code=403, detail="Configure WEBHOOK_SECRET before enabling admin access.")
            return {"status": "ok", "message": "Admin authentication not required"}

        client_ip = request.client.host if request.client else "unknown"
        self.check_unlock_rate_limit(client_ip)

        if not secrets.compare_digest(payload.token, self.config.WEBHOOK_SECRET):
            self.record_failed_unlock(client_ip)
            raise HTTPException(status_code=401, detail="Invalid admin secret")

        self.record_successful_unlock(client_ip)
        self.dashboard_auth_mgr.revoke_session(request.cookies.get("dashboard_session", ""))
        response.delete_cookie(key="dashboard_session", path="/")
        samesite_policy = getattr(self.config, "COOKIE_SAMESITE", "lax") or "lax"
        csrf_token = secrets.token_hex(16)
        response.set_cookie(
            key="admin_token",
            value=self.config.WEBHOOK_SECRET,
            httponly=True,
            secure=is_https_request(request),
            samesite=samesite_policy,
            path="/",
            max_age=86400 * 30,
        )
        response.set_cookie(
            key="csrf_token",
            value=csrf_token,
            httponly=False,
            secure=is_https_request(request),
            samesite=samesite_policy,
            path="/",
            max_age=86400 * 30,
        )
        return {"status": "ok", "message": "Admin mode unlocked", "csrf_token": csrf_token}

    def admin_lock(self, request: Request, response: Response):
        if request.headers.get("sec-fetch-site") == "cross-site":
            raise HTTPException(status_code=403, detail="Cross-site lock request blocked.")
        self.dashboard_auth_mgr.revoke_session(request.cookies.get("dashboard_session", ""))
        response.delete_cookie(key="admin_token", path="/")
        response.delete_cookie(key="dashboard_session", path="/")
        response.delete_cookie(key="csrf_token", path="/")
        return {"status": "ok", "message": "Admin mode locked"}

    async def auth_start(self, request: Request, user: Optional[str] = None):
        return await self.tracker_account_handlers.auth_start(request, user)

    async def auth_poll(self, payload: DevicePollRequest, request: Request):
        return await self.tracker_account_handlers.auth_poll(payload, request)

    async def get_trakt_status(self, request: Request, user: Optional[str] = None):
        return await self.tracker_account_handlers.get_trakt_status(request, user)

    async def disconnect_trakt(self, request: Request, user: Optional[str] = None):
        return await self.tracker_account_handlers.disconnect_trakt(request, user)

    async def get_simkl_status(self, request: Request):
        return await self.tracker_account_handlers.get_simkl_status(request)

    async def get_simkl_pin(self, request: Request):
        return await self.tracker_account_handlers.get_simkl_pin(request)

    async def poll_simkl_pin(self, payload: SimklPollRequest, request: Request):
        return await self.tracker_account_handlers.poll_simkl_pin(payload, request)

    async def disconnect_simkl(self, request: Request):
        return await self.tracker_account_handlers.disconnect_simkl(request)

    async def auth_simkl_page(self, request: Request):
        return await self.tracker_account_handlers.auth_simkl_page(request)

    async def get_anilist_status(self, request: Request):
        return await self.tracker_account_handlers.get_anilist_status(request)

    async def save_anilist_token(self, payload: TokenSubmitRequest, request: Request):
        return await self.tracker_account_handlers.save_anilist_token(payload, request)

    async def disconnect_anilist(self, request: Request):
        return await self.tracker_account_handlers.disconnect_anilist(request)

    async def auth_anilist_page(self, request: Request):
        return await self.tracker_account_handlers.auth_anilist_page(request)

    async def get_mal_status(self, request: Request):
        return await self.tracker_account_handlers.get_mal_status(request)

    async def save_mal_token(self, payload: TokenSubmitRequest, request: Request):
        return await self.tracker_account_handlers.save_mal_token(payload, request)

    async def disconnect_mal(self, request: Request):
        return await self.tracker_account_handlers.disconnect_mal(request)

    async def auth_mal_page(self, request: Request):
        return await self.tracker_account_handlers.auth_mal_page(request)

    async def resolve_anime_api(self, request: Request, title: str, year: Optional[int] = None):
        return await self.tracker_diagnostics_handlers.resolve_anime_api(request, title, year)

    async def get_multi_trackers_status(self, request: Request):
        return await self.tracker_diagnostics_handlers.get_multi_trackers_status(request)

    async def get_tmdb_status(self, request: Request):
        return await self.tracker_diagnostics_handlers.get_tmdb_status(request)

    async def get_letterboxd_status(self, request: Request):
        return await self.tracker_diagnostics_handlers.get_letterboxd_status(request)

    async def export_letterboxd_csv(self, request: Request):
        return await self.tracker_diagnostics_handlers.export_letterboxd_csv(request)

    async def get_letterboxd_diary(self, request: Request):
        return await self.tracker_diagnostics_handlers.get_letterboxd_diary(request)

    def get_listen_status(self, request: Request, since: float | None = None, after: int | None = None):
        return self._webhooks_handlers().get_listen_status(request, since, after)

    async def get_debug_webhooks(self, request: Request, limit: int = 15, demo: bool = False):
        "Retrieve recent captured raw webhook payloads for in-browser inspection."
        return await self._webhooks_handlers().get_debug_webhooks(request, limit, demo)

    async def clear_debug_webhooks(self, request: Request):
        "Purge the in-memory raw webhook ring buffer."
        return await self._webhooks_handlers().clear_debug_webhooks(request)

    async def replay_debug_webhook(self, request: Request, body: ReplayWebhookRequest):
        "Replay or simulate a captured webhook payload through parser and pipeline."
        return await self._webhooks_handlers().replay_debug_webhook(request, body)

    async def get_analytics_summary(
        self,
        request: Request,
        period: str = "all",
        demo: bool = False,
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ):
        """Retrieve viewing analytics metrics across a given time window (all, year, month, week)."""
        is_demo = demo or request.query_params.get("demo") == "true"
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        profile_username = principal.username if principal and principal.role == "member" else None
        if is_admin and profile:
            configured = {name.casefold(): name for name in self.config.PLEX_ALLOWED_USERS}
            if configured and profile.casefold() not in configured:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            profile_username = configured.get(profile.casefold(), profile) if configured else profile

        def parse_summary_date(value: Optional[str], field: str) -> Optional[datetime.date]:
            if not value:
                return None
            try:
                return datetime.date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"{field} must use YYYY-MM-DD.") from exc

        summary_start = parse_summary_date(start_date, "start_date")
        summary_end = parse_summary_date(end_date, "end_date")
        if summary_start and summary_end and summary_start > summary_end:
            raise HTTPException(status_code=400, detail="start_date must not be after end_date.")
        summary = self.analytics_mgr.get_summary(
            period=period,
            demo=is_demo,
            is_admin=is_admin,
            profile_username=profile_username,
            start_date=summary_start,
            end_date=summary_end,
            media_type_filter=media_type,
            server_filter=server,
            tracker_filter=tracker,
            viewing_filter=viewing,
        )
        return summary

    async def get_analytics_wrapped(self, request: Request, year: Optional[int] = None, demo: bool = False):
        """Retrieve the OmniWrapped annual viewing retrospective and archetype summary."""
        is_demo = demo or request.query_params.get("demo") == "true"
        principal = self.get_dashboard_principal(request)
        is_admin = bool(principal and principal.role == "admin")
        profile_username = principal.username if principal and principal.role == "member" else None
        wrapped = self.analytics_mgr.get_omniwrapped(
            year=year, demo=is_demo, is_admin=is_admin, profile_username=profile_username
        )
        return wrapped

    async def export_analytics(
        self,
        request: Request,
        format: str = "json",
        kind: str = "activity",
        start_date: Optional[str] = None,
        end_date: Optional[str] = None,
        profile: Optional[str] = None,
        media_type: Optional[str] = None,
        server: Optional[str] = None,
        tracker: Optional[str] = None,
        viewing: Optional[str] = None,
    ):
        """Export filtered activity or dashboard-consistent analytics as CSV or versioned JSON."""
        if not self.is_admin_request(request):
            raise HTTPException(status_code=401, detail="Unauthorized: Admin access required to export analytics")
        export_format = str(format).strip().lower()
        export_kind = str(kind).strip().lower()
        if export_format not in {"csv", "json"} or export_kind not in {"activity", "summary"}:
            raise HTTPException(status_code=400, detail="Choose format csv/json and kind activity/summary.")

        def parse_filter_date(value: Optional[str], field: str) -> Optional[datetime.date]:
            if not value:
                return None
            try:
                return datetime.date.fromisoformat(value)
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=f"{field} must use YYYY-MM-DD.") from exc

        start = parse_filter_date(start_date, "start_date")
        end = parse_filter_date(end_date, "end_date")
        if start and end and start > end:
            raise HTTPException(status_code=400, detail="start_date must not be after end_date.")
        clean_profile = str(profile or "").strip()
        if clean_profile and self.config.PLEX_ALLOWED_USERS:
            canonical_profiles = {name.casefold(): name for name in self.config.PLEX_ALLOWED_USERS}
            if clean_profile.casefold() not in canonical_profiles:
                raise HTTPException(status_code=400, detail="profile must be one of the configured media profiles.")
            clean_profile = canonical_profiles[clean_profile.casefold()]
        clean_media_type = str(media_type or "").strip().lower() or None
        if clean_media_type and clean_media_type not in {"movie", "episode", "show", "tv", "anime"}:
            raise HTTPException(status_code=400, detail="Unsupported media_type filter.")
        clean_viewing = str(viewing or "").strip().lower() or None
        if clean_viewing and clean_viewing not in {"solo", "shared"}:
            raise HTTPException(status_code=400, detail="viewing must be solo or shared.")
        clean_server = str(server or "").strip() or None
        clean_tracker = str(tracker or "").strip().lower() or None
        filter_values = {
            "start_date": start.isoformat() if start else None,
            "end_date": end.isoformat() if end else None,
            "profile": clean_profile or None,
            "media_type": clean_media_type,
            "server": clean_server,
            "tracker": clean_tracker,
            "viewing": clean_viewing,
        }
        local_zone = self.now().astimezone().tzname() or "server local time"
        timestamp_semantics = (
            "Original event timestamp text is preserved. Naiv"
            "e event timestamps use server local time; date f"
            "ilters compare offset-aware timestamps in server"
            " local time while retaining their original offse"
            "t in the export."
        )
        generated_at = self.now(timezone.utc).isoformat()
        if export_kind == "activity":
            rows = self.analytics_mgr.get_activity_export_rows(
                start_date=start,
                end_date=end,
                profile=clean_profile,
                media_type=clean_media_type,
                server=clean_server,
                tracker=clean_tracker,
                viewing=clean_viewing,
            )
            payload: dict[str, Any] = {
                "schema_version": 1,
                "generated_at": generated_at,
                "timezone": local_zone,
                "timestamp_semantics": timestamp_semantics,
                "filters": filter_values,
                "records": rows,
            }
        else:
            summary = self.analytics_mgr.get_summary(
                period="all",
                is_admin=True,
                profile_username=clean_profile,
                start_date=start,
                end_date=end,
                media_type_filter=clean_media_type,
                server_filter=clean_server,
                tracker_filter=clean_tracker,
                viewing_filter=clean_viewing,
            )
            payload = {
                "schema_version": 1,
                "generated_at": generated_at,
                "timezone": local_zone,
                "timestamp_semantics": timestamp_semantics,
                "filters": filter_values,
                "summary": summary,
            }

        filename = f"omniscrobble_{export_kind}_{self.now().strftime('%Y%m%d')}.{export_format}"
        if export_format == "json":
            return Response(
                content=json.dumps(payload, ensure_ascii=False, indent=2),
                media_type="application/json; charset=utf-8",
                headers={"Content-Disposition": f"attachment; filename={filename}"},
            )

        buffer = io.StringIO(newline="")
        if export_kind == "activity":
            fields = [
                "operation_id",
                "timestamp",
                "profile",
                "server",
                "action",
                "title",
                "media_type",
                "progress",
                "delivery_status",
                "tracker_delivery",
                "viewing",
                "player",
            ]
            writer = csv.DictWriter(buffer, fieldnames=fields, extrasaction="ignore", lineterminator="\r\n")
            writer.writeheader()
            for row in payload["records"]:
                safe_row = {}
                for field in fields:
                    raw_value = row.get(field, "")
                    value = (
                        json.dumps(raw_value, ensure_ascii=False, sort_keys=True)
                        if isinstance(raw_value, (dict, list))
                        else str(raw_value)
                    )
                    safe_row[field] = f"'{value}" if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value
                writer.writerow(safe_row)
        else:
            writer = csv.writer(buffer, lineterminator="\r\n")
            writer.writerow(["metric", "value"])
            for name, value in payload["summary"].items():
                serialized = (
                    json.dumps(value, ensure_ascii=False, sort_keys=True)
                    if isinstance(value, (dict, list))
                    else str(value)
                )
                safe_name = f"'{name}" if name.startswith(("=", "+", "-", "@", "\t", "\r")) else name
                safe_value = f"'{serialized}" if serialized.startswith(("=", "+", "-", "@", "\t", "\r")) else serialized
                writer.writerow([safe_name, safe_value])
        return Response(
            content=buffer.getvalue(),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename={filename}"},
        )

    async def auth_page(self, request: Request, user: Optional[str] = None):
        principal = self.get_dashboard_principal(request)
        if not principal:
            return HTMLResponse(content=AUTH_LOCKED_HTML, status_code=401)
        try:
            target_uname = self.profile_for_request(request, user)
        except HTTPException as exc:
            return HTMLResponse(content=AUTH_LOCKED_HTML, status_code=exc.status_code)
        target_client = self.user_mgr.get_client(target_uname)
        already_connected = target_client.is_authenticated()

        if target_uname:
            safe_target_uname = html.escape(target_uname)
            page_title = f"Link Trakt • @{safe_target_uname}"
            h1_text = f"Link Trakt for @{safe_target_uname}"
            p_desc = (
                "Authorize this scrobbler to record playback and "
                "sync history with Trakt for Plex user <strong>@"
                f"{safe_target_uname}"
                "</strong>."
            )
            banner_user_str = f"Account for <strong>@{safe_target_uname}</strong> is currently linked"
        else:
            profile = await self.get_cached_trakt_profile()
            default_username = html.escape(str(profile.get("username") or "")) if profile else ""
            page_title = "Link Trakt Account"
            h1_text = "Link Trakt Account"
            p_desc = "Authorize this scrobbler to record playback and sync history with your Trakt profile."
            banner_user_str = (
                f"Currently linked to <strong>@{default_username}</strong>" if default_username else "Currently linked"
            )

        already_connected_banner = (
            (
                '<div style="background:#064e3b;border:1px solid '
                "#059669;color:#6ee7b7;padding:12px;border-radius"
                ':8px;margin-bottom:20px;font-size:14px;">'
                f"{banner_user_str}"
                ". You can authorize again below to reconnect or "
                "switch accounts.</div>"
            )
            if already_connected
            else ""
        )

        target_uname_js = (
            json.dumps(target_uname or "").replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
        )
        rendered = (
            AUTH_HTML.replace("{{PAGE_TITLE}}", page_title)
            .replace("{{H1_TEXT}}", h1_text)
            .replace("{{P_DESC}}", p_desc)
            .replace("{{ALREADY_CONNECTED_BANNER}}", already_connected_banner)
            .replace('"{{TARGET_UNAME}}"', target_uname_js)
        )
        return HTMLResponse(content=rendered)

    async def dashboard_login_page(self, request: Request):
        principal = self.get_dashboard_principal(request)
        if principal:
            return RedirectResponse(url="/", status_code=303)
        return HTMLResponse(
            content=(
                '<!doctype html>\n<html lang="en"><head><meta char'
                'set="utf-8"><meta name="viewport" content="width'
                '=device-width, initial-scale=1"><title>Sign in •'
                " Omniscrobble</title>\n<style>body{margin:0;min-h"
                "eight:100vh;display:grid;place-items:center;back"
                "ground:#0b1220;color:#e2e8f0;font:16px system-ui"
                ",sans-serif}.card{width:min(420px,calc(100% - 40"
                "px));box-sizing:border-box;padding:28px;border:1"
                "px solid #263449;border-radius:14px;background:#"
                "111c2e}h1{margin:0 0 8px;font-size:24px}p{color:"
                "#94a3b8;line-height:1.5}label{display:block;marg"
                "in:16px 0 6px}input,button{width:100%;box-sizing"
                ":border-box;padding:12px;border:1px solid #33415"
                "5;border-radius:7px;font:inherit}input{backgroun"
                "d:#0b1220;color:#f8fafc}button{margin-top:20px;b"
                "ackground:#2563eb;color:white;border:0;font-weig"
                "ht:650;cursor:pointer}#error{color:#fca5a5;min-h"
                "eight:1.4em}.back{color:#93c5fd;text-decoration:"
                'none}</style></head>\n<body><main class="card"><h'
                "1>Sign in</h1><p>Use the household account creat"
                'ed for you by the administrator.</p><form id="lo'
                'gin"><label for="username">Username</label><inpu'
                't id="username" name="username" autocomplete="us'
                'ername" required><label for="password">Password<'
                '/label><input id="password" name="password" type'
                '="password" autocomplete="current-password" requ'
                'ired><div id="error" role="alert"></div><button '
                'type="submit">Sign in</button></form><a class="b'
                'ack" href="/">Back to dashboard</a></main>\n<scri'
                "pt>document.getElementById('login').addEventList"
                "ener('submit',async e=>{e.preventDefault();const"
                " error=document.getElementById('error');error.te"
                "xtContent='';const form=new FormData(e.currentTa"
                "rget);try{const response=await fetch('/api/accou"
                "nt/login',{method:'POST',headers:{'Content-Type'"
                ":'application/json'},body:JSON.stringify({userna"
                "me:form.get('username'),password:form.get('passw"
                "ord')})});const data=await response.json().catch"
                "(()=>({}));if(!response.ok){error.textContent=da"
                "ta.detail||'Sign in failed.';return}location.ass"
                "ign('/') }catch(_){error.textContent='Unable to "
                "sign in right now.'}});</script></body></html>"
            )
        )

    async def demo_dashboard(self, request: Request, response: Response):
        return await self.render_dashboard_response(request, response, is_demo=True)

    async def dashboard(self, request: Request, response: Response):
        is_demo = request.query_params.get("demo") == "true"
        return await self.render_dashboard_response(request, response, is_demo=is_demo)

    def _activity_handlers(self) -> ActivityHandlers:
        return ActivityHandlers(
            recent_events=self.recent_events,
            scrobble_stats=self.scrobble_stats,
            demo_mgr=self.demo_mgr,
            playback_mgr=self.playback_mgr,
            cowatch_mgr=self.cowatch_mgr,
            log_mgr=self.log_mgr,
            get_dashboard_principal=self.get_dashboard_principal,
            is_admin_request=self.is_admin_request,
            mask_username=self.mask_username,
            save_recent_events=self.save_recent_events,
            save_scrobble_stats=self.save_scrobble_stats,
            project_activity=self.incognito_mgr.visible_activity,
        )

    def _queue_handlers(self) -> QueueHandlers:
        return QueueHandlers(
            queue_mgr=self.queue_mgr,
            trakt=self.trakt,
            simkl=self.simkl,
            user_mgr=self.user_mgr,
            is_admin_request=self.is_admin_request,
            process_queue=self.process_queue,
            record_queue_delivery=self.record_queue_delivery,
            eligibility_policy=self.multi_tracker.eligibility,
            item_allowed=self._recovery_diagnostics().queue_item_allowed,
            settings_manager=self.settings_mgr,
            collection_enabled=self.config.SYNC_COLLECTION,
        )

    def _settings_handlers(self) -> SettingsHandlers:
        return SettingsHandlers(
            config=self.config,
            settings_mgr=self.settings_mgr,
            trakt=self.trakt,
            simkl=self.simkl,
            mal=self.mal,
            user_mgr=self.user_mgr,
            log_mgr=self.log_mgr,
            reverse_sync_mgr=self.reverse_sync_mgr,
            reverse_sync_config_updated=self.reverse_sync_config_updated,
            arr_bridge=self.arr_bridge,
            notifier=self.notifier,
            digest_mgr=self.digest_mgr,
            is_admin_request=self.is_admin_request,
            invalidate_arr_acquisition_config_cache=self.invalidate_arr_acquisition_config_cache,
        )

    def _automation_handlers(self) -> AutomationHandlers:
        return AutomationHandlers(
            automation_rules_mgr=self.automation_rules_mgr,
            recent_events=self.recent_events,
            EVENTS_FILE=self.EVENTS_FILE,
            now=self.now,
            save_recent_events=self.save_recent_events,
            is_admin_request=self.is_admin_request,
            process_media_event=self.process_media_event,
            check_review_media=self.settings_mgr.is_media_allowed,
            project_activity=self.incognito_mgr.visible_activity,
            observation_policy=self.multi_tracker.eligibility,
        )

    def _webhooks_handlers(self) -> WebhookHandlers:
        return WebhookHandlers(
            config=self.config,
            settings_mgr=self.settings_mgr,
            queue_mgr=self.queue_mgr,
            user_mgr=self.user_mgr,
            trakt=self.trakt,
            notifier=self.notifier,
            cowatch_mgr=self.cowatch_mgr,
            demo_mgr=self.demo_mgr,
            webhook_debugger=self.webhook_debugger,
            metrics_registry=self.metrics_registry,
            scrobble_stats=self.scrobble_stats,
            logger=self.logger,
            is_admin_request=self.is_admin_request,
            verify_webhook_token=self.verify_webhook_token,
            get_effective_excluded_libraries=self.get_effective_excluded_libraries,
            is_temporary_error=self.is_temporary_error,
            create_task=self.create_task,
            log_event=self.log_event,
            process_media_event=self.process_media_event,
            execute_cowatch_sync=self.execute_cowatch_sync,
            observation_policy=self.multi_tracker.eligibility,
        )

    def _dashboard_handlers(self) -> DashboardHandlers:
        builder = DashboardViewBuilder(
            config=self.config,
            sonarr=self.sonarr,
            settings_mgr=self.settings_mgr,
            user_mgr=self.user_mgr,
            queue_mgr=self.queue_mgr,
            notifier=self.notifier,
            playback_mgr=self.playback_mgr,
            cowatch_mgr=self.cowatch_mgr,
            household_mgr=self.household_mgr,
            reverse_sync_mgr=self.reverse_sync_mgr,
            cloud_sync_mgr=self.cloud_sync_mgr,
            analytics_mgr=self.analytics_mgr,
            arr_bridge=self.arr_bridge,
            multi_tracker=self.multi_tracker,
            dashboard_renderer=self.dashboard_renderer,
            demo_mgr=self.demo_mgr,
            recent_events=self.recent_events,
            scrobble_stats=self.scrobble_stats,
            get_cached_trakt_profile=self.get_cached_trakt_profile,
            get_uptime_str=self.get_uptime_str,
            mask_username=self.mask_username,
            APP_VERSION=self.APP_VERSION,
            trackers=TrackerClients(
                trakt=self.trakt,
                simkl=self.simkl,
                anilist=self.anilist,
                mal=self.mal,
                tmdb=self.tmdb,
                letterboxd=self.letterboxd,
            ),
            repo_url=REPO_URL,
            project_activity=self.incognito_mgr.visible_activity,
        )
        return DashboardHandlers(
            builder=builder,
            template=DASHBOARD_HTML,
            get_dashboard_principal=self.get_dashboard_principal,
            is_admin_request=self.is_admin_request,
        )

    async def render_dashboard_response(
        self, request: Request, response: Response, is_demo: bool = False
    ) -> HTMLResponse:
        return await self._dashboard_handlers().render_dashboard_response(request, response, is_demo)


def create_production_app(
    config: type[Config],
    services: ProductionServices | None = None,
    *,
    version: str,
    clock: Callable[[], float] | None = None,
    monotonic: Callable[[], float] | None = None,
    transport_factory: TransportFactory | None = None,
    sleep: Sleep | None = None,
) -> FastAPI:
    return ProductionRuntime(
        config,
        services,
        version=version,
        clock=clock,
        monotonic=monotonic,
        transport_factory=transport_factory,
        sleep=sleep,
    ).app


class RuntimeContextMiddleware:
    """Keep logging context active through streaming responses and spawned tasks."""

    def __init__(self, app, runtime):
        self.app = app
        self.runtime = runtime

    async def __call__(self, scope, receive, send):
        with self.runtime.log_mgr.capture_context():
            await self.app(scope, receive, send)
