"""Format and deliver notifications through the configured provider clients."""

from __future__ import annotations

import asyncio
import datetime
import html
import logging
import urllib.parse
from collections.abc import Awaitable, Callable
from functools import partial
from typing import Any, Optional, Union

import httpx

from app.config import Config
from app.plex_parser import ParsedMedia
from app.services.connection_target import ConnectionTargetError, connection_target
from app.services.eligibility import blocked_media_send
from app.services.notification_preferences import NotificationPreferences, Severity
from app.services.url_resolver import is_safe_external_action_url
from app.transports import TransportFactory, create_http_client

logger = logging.getLogger("notifier")

NTFY_PRIORITIES = {"low": "2", "normal": "3", "high": "4", "critical": "5"}
PUSHOVER_PRIORITIES = {"low": -1, "normal": 0, "high": 1, "critical": 2}
GOTIFY_PRIORITIES = {"low": 2, "normal": 5, "high": 7, "critical": 10}

DISCORD_COLOR_SCROBBLE = 0xED1C24  # Trakt Red / Primary
DISCORD_COLOR_RATE = 0xF5A623  # Gold
DISCORD_COLOR_COLLECTION = 0x00A8E8  # Cyan / Collection Blue
DISCORD_COLOR_ARR = 0x2ECC71  # Emerald Green / Acquisition
DISCORD_COLOR_COWATCH = 0x6366F1  # Indigo / Co-Watch Purple
DISCORD_COLOR_FAILURE = 0xE74C3C  # Crimson Red / Failure Alert


def format_media_title(media: ParsedMedia) -> str:
    """Format a clean, descriptive title for notifications."""
    if media.media_type == "episode":
        season_num = media.season if media.season is not None else 1
        ep_num = media.episode if media.episode is not None else 1
        show = media.show_title or media.title
        ep_code = f"S{season_num:02d}E{ep_num:02d}"
        if media.title and media.title != show:
            return f"{show} {ep_code} - {media.title}"
        return f"{show} {ep_code}"
    else:
        year_str = f" ({media.year})" if media.year else ""
        return f"{media.title}{year_str}"


def get_trakt_url(media: ParsedMedia) -> str:
    """Resolve direct Trakt search web URL based on media title or show title."""
    if media.media_type == "episode":
        query = media.show_title or media.title
    else:
        query = media.title

    if query:
        return f"https://trakt.tv/search?q={urllib.parse.quote_plus(query)}"
    return "https://trakt.tv"


class NotificationDelivery:
    """Owns provider payloads and the reusable HTTP client."""

    def __init__(
        self,
        config: type[Config],
        preferences: NotificationPreferences,
        clock: Callable[[], float],
        transport_factory: TransportFactory | None,
    ) -> None:
        self.config = config
        self._preferences = preferences
        self._clock = clock
        self._transport_factory = transport_factory
        self._http_client: httpx.AsyncClient | None = None

    def get_client(self) -> httpx.AsyncClient:
        """Returns or instantiates a reusable httpx.AsyncClient."""
        if self._http_client is None or self._http_client.is_closed:
            self._http_client = create_http_client(timeout=10.0, transport_factory=self._transport_factory)
        return self._http_client

    async def close(self) -> None:
        """Closes the underlying HTTP client session cleanly."""
        if self._http_client and not self._http_client.is_closed:
            await self._http_client.aclose()

    @staticmethod
    def _is_masked(val: Any) -> bool:
        if not val:
            return False
        s = str(val).strip()
        return s.startswith("••••") or s.startswith("●●●●") or "••••" in s

    def _get_discord_url(self) -> str:
        return self._preferences.get_setting("discord_webhook_url", "DISCORD_WEBHOOK_URL", "")

    def _get_telegram_token(self) -> str:
        return self._preferences.get_setting("telegram_bot_token", "TELEGRAM_BOT_TOKEN", "")

    def _get_telegram_chat_id(self) -> str:
        return self._preferences.get_setting("telegram_chat_id", "TELEGRAM_CHAT_ID", "")

    def _get_ntfy_url(self) -> str:
        return self._preferences.get_setting("ntfy_url", "NTFY_URL", "", allow_empty_override=True)

    def _get_ntfy_auth_token(self) -> str:
        return self._preferences.get_setting("ntfy_auth_token", "NTFY_AUTH_TOKEN", "", allow_empty_override=True)

    def _get_pushover_user_key(self) -> str:
        return self._preferences.get_setting("pushover_user_key", "PUSHOVER_USER_KEY", "")

    def _get_pushover_api_token(self) -> str:
        return self._preferences.get_setting("pushover_api_token", "PUSHOVER_API_TOKEN", "")

    def _get_gotify_url(self) -> str:
        return self._preferences.get_setting("gotify_url", "GOTIFY_URL", "", allow_empty_override=True).rstrip("/")

    def _get_gotify_token(self) -> str:
        return self._preferences.get_setting("gotify_token", "GOTIFY_TOKEN", "", allow_empty_override=True)

    def _get_gotify_priority(self) -> int:
        try:
            return int(self._preferences.get_setting("gotify_priority", "GOTIFY_PRIORITY", 5))
        except (ValueError, TypeError):
            return 5

    def _get_matrix_homeserver_url(self) -> str:
        return self._preferences.get_setting(
            "matrix_homeserver_url", "MATRIX_HOMESERVER_URL", "", allow_empty_override=True
        ).rstrip("/")

    def _get_matrix_access_token(self) -> str:
        return self._preferences.get_setting(
            "matrix_access_token", "MATRIX_ACCESS_TOKEN", "", allow_empty_override=True
        )

    def _get_matrix_room_id(self) -> str:
        return self._preferences.get_setting("matrix_room_id", "MATRIX_ROOM_ID", "")

    def build_discord_payload(
        self,
        media: ParsedMedia,
        action: str,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Constructs a Discord rich embed notification payload."""
        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)
        type_str = media.media_type.capitalize()

        if action == "rate":
            rating_val = media.rating or 10
            color = DISCORD_COLOR_RATE
            description = f"Rated **{rating_val}/10** on Trackers"
            fields = [
                {"name": "Rating", "value": f"⭐ {rating_val}/10", "inline": True},
                {"name": "User", "value": media.username, "inline": True},
                {"name": "Type", "value": type_str, "inline": True},
            ]
        elif action == "collection":
            color = DISCORD_COLOR_COLLECTION
            description = "Added to Media Collection"
            fields = [
                {"name": "Status", "value": "Collected", "inline": True},
                {"name": "User", "value": media.username or "Media Server", "inline": True},
                {"name": "Type", "value": type_str, "inline": True},
            ]
            if media.video_resolution or media.audio_codec:
                specs = " • ".join(filter(None, [media.video_resolution, media.audio_codec]))
                fields.append({"name": "Specs", "value": specs.upper(), "inline": True})
        elif action == "arr_add":
            color = DISCORD_COLOR_ARR
            description = f"Added to **{media.username or 'Media Downloader'}** from Trakt Watchlist"
            fields = [
                {"name": "Status", "value": "📥 Monitored & Added", "inline": True},
                {"name": "App", "value": media.username or "Arr", "inline": True},
                {"name": "Type", "value": type_str, "inline": True},
            ]
        else:
            color = DISCORD_COLOR_COWATCH if cowatch_partner else DISCORD_COLOR_SCROBBLE
            progress_val = f"{media.progress:.1f}%" if media.progress is not None else "100.0%"
            scrobble_label = "Co-Watch Dual Scrobble" if cowatch_partner else "Scrobbled"
            description = f"{scrobble_label} ({progress_val} watched)"
            fields = [
                {"name": "Status", "value": "Watched", "inline": True},
                {"name": "Progress", "value": progress_val, "inline": True},
                {"name": "User", "value": media.username, "inline": True},
                {"name": "Type", "value": type_str, "inline": True},
            ]

        if cowatch_partner:
            fields.append({"name": "👥 Co-Watched With", "value": f"Watching with @{cowatch_partner}", "inline": True})

        if trackers:
            formatted_trackers = ", ".join(t.capitalize() for t in trackers)
            fields.append({"name": "📡 Synced Trackers", "value": formatted_trackers, "inline": True})

        footer_text = f"Omniscrobble • {media.username or 'Server'}"
        if cowatch_partner:
            footer_text += f" & @{cowatch_partner}"

        embed = {
            "title": title_str,
            "url": trakt_url,
            "color": color,
            "description": description,
            "fields": fields,
            "footer": {
                "text": footer_text,
            },
            "timestamp": datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat(),
        }

        buttons = []
        if trakt_url:
            buttons.append(
                {
                    "type": 2,
                    "style": 5,
                    "label": "View on Trakt",
                    "url": trakt_url,
                }
            )

        clean_title = media.title or media.show_title or ""
        if clean_title:
            letterboxd_url = f"https://letterboxd.com/search/{urllib.parse.quote_plus(clean_title)}/"
            buttons.append(
                {
                    "type": 2,
                    "style": 5,
                    "label": "Letterboxd",
                    "url": letterboxd_url,
                }
            )

        imdb_id = (media.ids or {}).get("imdb") if hasattr(media, "ids") and media.ids else None
        if imdb_id:
            imdb_url = f"https://www.imdb.com/title/{imdb_id}/"
        elif clean_title:
            imdb_url = f"https://www.imdb.com/find?q={urllib.parse.quote_plus(clean_title)}"
        else:
            imdb_url = ""

        if imdb_url:
            buttons.append(
                {
                    "type": 2,
                    "style": 5,
                    "label": "IMDb",
                    "url": imdb_url,
                }
            )

        components = []
        if buttons:
            components.append(
                {
                    "type": 1,
                    "components": buttons,
                }
            )

        payload = {
            "username": "Omniscrobble",
            "avatar_url": "https://walter-2.trakt.tv/assets/logos/logomark.square.gradient-c38a2e5d93e1a7428800244cf5308630dbda3a03bf5bf7c858b9fdf5bacc3710.png",
            "embeds": [embed],
        }
        if components:
            payload["components"] = components
        return payload

    def build_telegram_payload(
        self,
        media: ParsedMedia,
        action: str,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Constructs a Telegram HTML formatted message payload."""
        title_str = html.escape(format_media_title(media))
        user_str = html.escape(media.username or "Server")
        trakt_url = get_trakt_url(media)

        cw_str = ""
        if cowatch_partner:
            cw_str = f"👥 <b>Co-Watched With:</b> <code>@{html.escape(cowatch_partner)}</code>\n"

        trackers_str = ""
        if trackers:
            trackers_str = (
                f"📡 <b>Trackers:</b> <code>{html.escape(', '.join(t.capitalize() for t in trackers))}</code>\n"
            )

        if action == "rate":
            rating_val = media.rating or 10
            text = (
                f"⭐ <b>Rated Media</b>\n\n"
                f"🎬 <b>{title_str}</b>\n"
                f"👤 <b>User:</b> <code>{user_str}</code>\n"
                f"{cw_str}"
                f"{trackers_str}"
                f"⭐ <b>Rating:</b> <b>{rating_val}/10</b>\n"
                f'🔗 <a href="{trakt_url}">View on Trakt</a>'
            )
        elif action == "collection":
            specs_str = ""
            if media.video_resolution or media.audio_codec:
                resolution = html.escape((media.video_resolution or "").upper())
                audio = html.escape((media.audio_codec or "").upper())
                specs_str = f"💿 <b>Specs:</b> <code>{resolution} • {audio}</code>\n"
            text = (
                f"📥 <b>Added to Media Collection</b>\n\n"
                f"🎬 <b>{title_str}</b>\n"
                f"👤 <b>User:</b> <code>{user_str}</code>\n"
                f"{specs_str}"
                f'🔗 <a href="{trakt_url}">View on Trakt</a>'
            )
        elif action == "arr_add":
            app_str = html.escape(media.username or "Arr")
            text = (
                f"📥 <b>Added to {app_str}</b>\n\n"
                f"🎬 <b>{title_str}</b>\n"
                f"👤 <b>Source:</b> <code>Trakt Watchlist</code>\n"
                f'🔗 <a href="{trakt_url}">View on Trakt</a>'
            )
        else:
            progress_val = f"{media.progress:.1f}%" if media.progress is not None else "100.0%"
            scrobble_head = "👥 <b>Co-Watch Scrobbled</b>" if cowatch_partner else "🎬 <b>Scrobbled to Trakt</b>"
            text = (
                f"{scrobble_head}\n\n"
                f"🍿 <b>{title_str}</b>\n"
                f"👤 <b>User:</b> <code>{user_str}</code>\n"
                f"{cw_str}"
                f"{trackers_str}"
                f"📊 <b>Progress:</b> <code>{progress_val}</code>\n"
                f'🔗 <a href="{trakt_url}">View on Trakt</a>'
            )

        return {
            "chat_id": self._get_telegram_chat_id(),
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": False,
        }

    async def send_discord(
        self,
        media: ParsedMedia,
        action: str,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
        webhook_url_override: Optional[str] = None,
    ) -> bool:
        """Sends a rich embed notification to the configured Discord webhook URL."""
        webhook_url = webhook_url_override or self._get_discord_url()
        if not webhook_url:
            return False

        payload = self.build_discord_payload(media, action, cowatch_partner=cowatch_partner, trackers=trackers)
        http = client or self.get_client()

        try:
            if blocked_media_send() is not None:
                return False
            res = await http.post(webhook_url, json=payload)
            if 200 <= res.status_code < 300:
                logger.debug("Discord notification sent successfully")
                return True
            else:
                logger.warning(f"Discord webhook failed with status {res.status_code}")
                return False
        except Exception:
            logger.warning("Failed to deliver Discord notification")
            return False

    async def send_telegram(
        self,
        media: ParsedMedia,
        action: str,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
        bot_token_override: Optional[str] = None,
        chat_id_override: Optional[str] = None,
    ) -> bool:
        """Sends a formatted HTML notification message via Telegram Bot API."""
        bot_token = bot_token_override or self._get_telegram_token()
        chat_id = chat_id_override or self._get_telegram_chat_id()
        if not bot_token or not chat_id:
            return False

        url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
        payload = self.build_telegram_payload(media, action, cowatch_partner=cowatch_partner, trackers=trackers)
        payload["chat_id"] = chat_id
        http = client or self.get_client()

        try:
            if blocked_media_send() is not None:
                return False
            res = await http.post(url, json=payload)
            if 200 <= res.status_code < 300:
                logger.debug("Telegram notification sent successfully")
                return True
            else:
                logger.warning(f"Telegram notification failed with status {res.status_code}")
                return False
        except Exception:
            logger.warning("Failed to deliver Telegram notification")
            return False

    async def send_ntfy(
        self,
        media: ParsedMedia,
        action: str,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
        url_override: Optional[str] = None,
        severity: str = "normal",
    ) -> bool:
        """Sends a push notification via Ntfy."""
        url = url_override or self._get_ntfy_url()
        if not url:
            return False

        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)
        headers: dict[str, str] = {
            "Title": f"Trakt: {title_str}",
            "Click": trakt_url,
            "Priority": NTFY_PRIORITIES.get(severity, self.config.NTFY_PRIORITY or "default"),
        }
        ntfy_token = self._get_ntfy_auth_token()
        if ntfy_token:
            headers["Authorization"] = f"Bearer {ntfy_token}"

        cw_tag = f" with @{cowatch_partner}" if cowatch_partner else ""
        if action == "rate":
            msg = f"Rated {media.rating or 10}/10 on Trackers by {media.username}{cw_tag}"
            headers["Tags"] = "star,omniscrobble"
        elif action == "collection":
            msg = f"Added {title_str} to Media Collection"
            headers["Tags"] = "cd,package,omniscrobble"
        elif action == "arr_add":
            msg = f"Added {title_str} to {media.username or 'Arr'} from Watchlist"
            headers["Tags"] = "inbox_tray,movie_camera"
        else:
            msg = f"Scrobbled {title_str} ({media.progress:.1f}% watched) by {media.username}{cw_tag}"
            headers["Tags"] = "movie_camera,popcorn,omniscrobble"

        http = client or self.get_client()
        try:
            if blocked_media_send() is not None:
                return False
            res = await http.post(url, content=msg.encode("utf-8"), headers=headers)
            return 200 <= res.status_code < 300
        except Exception:
            logger.warning("Failed to deliver Ntfy notification")
            return False

    async def send_pushover(
        self,
        media: ParsedMedia,
        action: str,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
        user_key_override: Optional[str] = None,
        api_token_override: Optional[str] = None,
        priority_override: Optional[int] = None,
    ) -> bool:
        """Sends a push notification via Pushover API."""
        user_key = user_key_override or self._get_pushover_user_key()
        api_token = api_token_override or self._get_pushover_api_token()
        if not user_key or not api_token:
            return False

        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)
        cw_tag = f" & @{cowatch_partner}" if cowatch_partner else ""

        if action == "rate":
            msg = f"⭐ Rated {media.rating or 10}/10 by {media.username}{cw_tag}"
        elif action == "collection":
            msg = f"📥 Added to Media Collection by {media.username or 'Server'}"
        elif action == "arr_add":
            msg = f"📥 Added {title_str} to {media.username or 'Arr'} from Watchlist"
        else:
            msg = f"🍿 Scrobbled ({media.progress:.1f}% watched) by {media.username}{cw_tag}"

        payload = {
            "token": api_token,
            "user": user_key,
            "title": f"Omniscrobble: {title_str}",
            "message": msg,
            "url": trakt_url,
            "url_title": "View on Trakt",
            "priority": min(1, self.config.PUSHOVER_PRIORITY if priority_override is None else priority_override),
        }

        http = client or self.get_client()
        try:
            if blocked_media_send() is not None:
                return False
            res = await http.post("https://api.pushover.net/1/messages.json", data=payload)
            return 200 <= res.status_code < 300
        except Exception:
            logger.warning("Failed to deliver Pushover notification")
            return False

    def build_gotify_payload(
        self,
        media: ParsedMedia,
        action: str,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Constructs a Gotify push notification payload."""
        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)

        cw_tag = f"\n👥 **Co-Watched With:** @{cowatch_partner}" if cowatch_partner else ""
        trk_tag = f"\n📡 **Trackers:** {', '.join(t.capitalize() for t in trackers)}" if trackers else ""

        if action == "rate":
            msg = f"⭐ Rated **{media.rating or 10}/10** by **{media.username}**{cw_tag}{trk_tag}"
        elif action == "collection":
            specs = f" ({media.video_resolution.upper()})" if media.video_resolution else ""
            msg = f"📥 Collected{specs} by **{media.username or 'Media Server'}**{trk_tag}"
        elif action == "arr_add":
            msg = f"📥 Added to **{media.username or 'Media Downloader'}** from Trakt Watchlist"
        else:
            progress_val = f"{media.progress:.1f}%" if media.progress is not None else "100.0%"
            scrobble_label = "Co-Watch Dual Scrobble" if cowatch_partner else "Scrobbled"
            msg = f"🍿 {scrobble_label} ({progress_val} watched) by **{media.username}**{cw_tag}{trk_tag}"

        return {
            "title": f"Omniscrobble: {title_str}",
            "message": f"{msg}\n🔗 [View on Trakt]({trakt_url})",
            "priority": self._get_gotify_priority(),
            "extras": {
                "client::display": {
                    "contentType": "text/markdown",
                },
            },
        }

    async def send_gotify(
        self,
        media: Union[ParsedMedia, dict[str, Any]],
        action: Optional[str] = None,
        token_override: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
        priority: Optional[int] = None,
    ) -> bool:
        """Dispatches a Gotify push alert for media scrobbling events."""
        if isinstance(media, dict):
            payload = dict(media)
            base_url = (action if action and action.startswith("http") else None) or self._get_gotify_url()
            token = token_override or self._get_gotify_token()
            if priority is not None:
                payload["priority"] = priority
        else:
            base_url = (action if action and action.startswith("http") else None) or self._get_gotify_url()
            token = token_override or self._get_gotify_token()
            act = action if action and not action.startswith("http") else "scrobble"
            payload = self.build_gotify_payload(
                media=media, action=act, cowatch_partner=cowatch_partner, trackers=trackers
            )
            if priority is not None:
                payload["priority"] = priority

        if not base_url or not token:
            return False

        base_url = base_url.rstrip("/")
        http = client or self.get_client()
        try:
            url = f"{base_url}/message"
            headers = {"X-Gotify-Key": token}
            if blocked_media_send() is not None:
                return False
            res = await http.post(url, json=payload, headers=headers)
            return 200 <= res.status_code < 300
        except Exception:
            logger.warning("Failed to deliver Gotify notification")
            return False

    def build_matrix_payload(
        self,
        media: ParsedMedia,
        action: str,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> dict[str, Any]:
        """Constructs a Matrix formatted room message payload."""
        title_str = format_media_title(media)
        trakt_url = get_trakt_url(media)
        clean_user = html.escape(media.username or "Server")
        clean_title = html.escape(title_str)

        cw_tag = f" &amp; @{html.escape(cowatch_partner)}" if cowatch_partner else ""
        trk_tag = (
            f"<br>📡 <b>Trackers:</b> <code>{html.escape(', '.join(t.capitalize() for t in trackers))}</code>"
            if trackers
            else ""
        )

        if action == "rate":
            rating_val = media.rating or 10
            plain = f"Omniscrobble: Rated {title_str} ({rating_val}/10) by {media.username}"
            formatted = (
                f"⭐ <b>Rated Media</b><br>🎬 <b>{clean_title}</b><br>⭐ <b>Rating:</b> {rating_val}/10"
                f"<br>👤 <b>User:</b> <code>{clean_user}</code>{cw_tag}{trk_tag}"
            )
        elif action == "collection":
            specs = f" • {html.escape((media.video_resolution or '').upper())}" if media.video_resolution else ""
            plain = f"Omniscrobble: Added {title_str} to Media Collection"
            formatted = (
                f"📥 <b>Added to Media Collection</b><br>🎬 <b>{clean_title}</b>{specs}"
                f"<br>👤 <b>User:</b> <code>{clean_user}</code>{trk_tag}"
            )
        elif action == "arr_add":
            plain = f"Omniscrobble: Added {title_str} to {media.username or 'Downloader'}"
            formatted = (
                f"📥 <b>Acquisition Added</b><br>🎬 <b>{clean_title}</b>"
                f"<br>🤖 <b>App:</b> {html.escape(media.username or 'Arr')}"
            )
        else:
            progress_val = f"{media.progress:.1f}%" if media.progress is not None else "100.0%"
            scrobble_label = "Co-Watch Dual Scrobble" if cowatch_partner else "Scrobbled"
            plain = f"Omniscrobble: {scrobble_label} {title_str} ({progress_val}) by {media.username}"
            formatted = (
                f"🍿 <b>{scrobble_label}</b><br>🎬 <b>{clean_title}</b><br>📊 <b>Progress:</b> {progress_val}"
                f"<br>👤 <b>User:</b> <code>{clean_user}</code>{cw_tag}{trk_tag}"
            )

        return {
            "msgtype": "m.text",
            "body": plain,
            "format": "org.matrix.custom.html",
            "formatted_body": f'{formatted}<br>🔗 <a href="{trakt_url}">View on Trakt</a>',
        }

    async def send_matrix(
        self,
        media: Union[ParsedMedia, dict[str, Any]],
        action: Optional[str] = None,
        token_override: Optional[str] = None,
        room_id_override: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
        cowatch_partner: Optional[str] = None,
        trackers: Optional[list[str]] = None,
    ) -> bool:
        """Dispatches an encrypted/unencrypted room message to a self-hosted Matrix homeserver."""
        if isinstance(media, dict):
            payload = dict(media)
            homeserver = (action if action and action.startswith("http") else None) or self._get_matrix_homeserver_url()
            token = token_override or self._get_matrix_access_token()
            room_id = room_id_override or self._get_matrix_room_id()
        else:
            homeserver = (action if action and action.startswith("http") else None) or self._get_matrix_homeserver_url()
            token = token_override or self._get_matrix_access_token()
            room_id = room_id_override or self._get_matrix_room_id()
            act = action if action and not action.startswith("http") else "scrobble"
            payload = self.build_matrix_payload(
                media=media, action=act, cowatch_partner=cowatch_partner, trackers=trackers
            )

        if not homeserver or not token or not room_id:
            return False

        homeserver = homeserver.rstrip("/")
        http = client or self.get_client()
        txn_id = f"omni_{int(self._clock() * 1000)}"
        encoded_room = urllib.parse.quote(room_id, safe="")
        url = f"{homeserver}/_matrix/client/v3/rooms/{encoded_room}/send/m.room.message/{txn_id}"
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }
        try:
            if blocked_media_send() is not None:
                return False
            res = await http.put(url, json=payload, headers=headers)
            return 200 <= res.status_code < 300
        except Exception:
            logger.warning("Failed to deliver Matrix notification")
            return False

    def _configured_operational_channels(self, destinations: frozenset[str]) -> frozenset[str]:
        configured: list[str] = []
        if "discord" in destinations and self._get_discord_url():
            configured.append("discord")
        if "telegram" in destinations and self._get_telegram_token() and self._get_telegram_chat_id():
            configured.append("telegram")
        if "ntfy" in destinations and self._get_ntfy_url():
            configured.append("ntfy")
        if "pushover" in destinations and self._get_pushover_user_key() and self._get_pushover_api_token():
            configured.append("pushover")
        if "gotify" in destinations and self._get_gotify_url() and self._get_gotify_token():
            configured.append("gotify")
        if (
            "matrix" in destinations
            and self._get_matrix_homeserver_url()
            and self._get_matrix_access_token()
            and self._get_matrix_room_id()
        ):
            configured.append("matrix")
        return frozenset(configured)

    async def _deliver_operational_notification_per_channel(
        self,
        destinations: frozenset[str],
        severity: Severity,
        title: str,
        message: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> dict[str, bool]:
        """Send a concise system event and return per-channel delivery outcomes."""
        http = client or self.get_client()
        color = DISCORD_COLOR_FAILURE if severity in {"high", "critical"} else 0xF59E0B
        priority = PUSHOVER_PRIORITIES[severity]
        gotify_priority = GOTIFY_PRIORITIES[severity]
        tasks: list[tuple[str, Callable[[], Awaitable[httpx.Response]]]] = []
        if "discord" in destinations and self._get_discord_url():
            tasks.append(
                (
                    "discord",
                    partial(
                        http.post,
                        self._get_discord_url(),
                        json={
                            "username": "Omniscrobble",
                            "embeds": [{"title": title, "description": message, "color": color}],
                        },
                    ),
                )
            )
        if "telegram" in destinations and self._get_telegram_token() and self._get_telegram_chat_id():
            url = f"https://api.telegram.org/bot{self._get_telegram_token()}/sendMessage"
            tasks.append(
                (
                    "telegram",
                    partial(
                        http.post,
                        url,
                        json={
                            "chat_id": self._get_telegram_chat_id(),
                            "text": f"<b>{html.escape(title)}</b>\n{html.escape(message)}",
                            "parse_mode": "HTML",
                        },
                    ),
                )
            )
        if "ntfy" in destinations and self._get_ntfy_url():
            headers = {"Title": title[:120], "Priority": NTFY_PRIORITIES[severity]}
            if self._get_ntfy_auth_token():
                headers["Authorization"] = f"Bearer {self._get_ntfy_auth_token()}"
            tasks.append(("ntfy", partial(http.post, self._get_ntfy_url(), content=message.encode(), headers=headers)))
        if "pushover" in destinations and self._get_pushover_user_key() and self._get_pushover_api_token():
            tasks.append(
                (
                    "pushover",
                    partial(
                        http.post,
                        "https://api.pushover.net/1/messages.json",
                        data={
                            "token": self._get_pushover_api_token(),
                            "user": self._get_pushover_user_key(),
                            "title": title,
                            "message": message,
                            "priority": min(priority, 1),
                        },
                    ),
                )
            )
        if "gotify" in destinations and self._get_gotify_url() and self._get_gotify_token():
            tasks.append(
                (
                    "gotify",
                    partial(
                        http.post,
                        f"{self._get_gotify_url()}/message",
                        json={"title": title, "message": message, "priority": gotify_priority},
                        headers={"X-Gotify-Key": self._get_gotify_token()},
                    ),
                )
            )
        if (
            "matrix" in destinations
            and self._get_matrix_homeserver_url()
            and self._get_matrix_access_token()
            and self._get_matrix_room_id()
        ):
            room = urllib.parse.quote(self._get_matrix_room_id(), safe="")
            txn = f"event_{int(self._clock() * 1000)}"
            tasks.append(
                (
                    "matrix",
                    partial(
                        http.put,
                        f"{self._get_matrix_homeserver_url()}/_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}",
                        json={"msgtype": "m.text", "body": f"{title}\n{message}"},
                        headers={"Authorization": f"Bearer {self._get_matrix_access_token()}"},
                    ),
                )
            )
        if not tasks:
            return {}

        async def send(request: Callable[[], Awaitable[httpx.Response]]) -> httpx.Response | None:
            if blocked_media_send() is not None:
                return None
            return await request()

        results = await asyncio.gather(*(send(task) for _ch, task in tasks), return_exceptions=True)
        outcomes: dict[str, bool] = {}
        for (channel, _task), result in zip(tasks, results, strict=True):
            outcomes[channel] = (
                result is not None and not isinstance(result, BaseException) and 200 <= result.status_code < 300
            )
        return outcomes

    async def _deliver_operational_notification(
        self,
        destinations: frozenset[str],
        severity: Severity,
        title: str,
        message: str,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Send a concise system event through its configured notification route."""
        outcomes = await self._deliver_operational_notification_per_channel(
            destinations, severity, title, message, client=client
        )
        return any(outcomes.values())

    async def send_test_notification(
        self,
        channel: str,
        discord_webhook_url: Optional[str] = None,
        telegram_bot_token: Optional[str] = None,
        telegram_chat_id: Optional[str] = None,
        ntfy_url: Optional[str] = None,
        ntfy_auth_token: Optional[str] = None,
        pushover_user_key: Optional[str] = None,
        pushover_api_token: Optional[str] = None,
        gotify_url: Optional[str] = None,
        gotify_token: Optional[str] = None,
        gotify_priority: Optional[int] = None,
        matrix_homeserver_url: Optional[str] = None,
        matrix_access_token: Optional[str] = None,
        matrix_room_id: Optional[str] = None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> tuple[bool, str]:
        """Sends an immediate test alert to verify channel connectivity."""
        ch = str(channel).strip().lower()
        http = client or self.get_client()

        if ch == "discord":
            url = (
                discord_webhook_url
                if (discord_webhook_url and not self._is_masked(discord_webhook_url))
                else self._get_discord_url()
            )
            if not url:
                return False, "Discord Webhook URL is not configured."
            payload: dict[str, Any] = {
                "username": "Omniscrobble",
                "embeds": [
                    {
                        "title": "🔔 Omniscrobble Test Notification",
                        "description": "Your Discord webhook notification channel is connected successfully!",
                        "color": DISCORD_COLOR_SCROBBLE,
                        "fields": [
                            {"name": "Status", "value": "✅ Online", "inline": True},
                            {"name": "Service", "value": "Omniscrobble", "inline": True},
                            {"name": "Mode", "value": "Live Webhook", "inline": True},
                        ],
                        "footer": {"text": "Omniscrobble • Universal Scrobbler"},
                        "timestamp": datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat(),
                    }
                ],
            }
            try:
                res = await http.post(url, json=payload)
                if 200 <= res.status_code < 300:
                    return True, "Discord test alert delivered successfully!"
                return False, f"Discord returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Discord."

        elif ch == "telegram":
            bot_token = (
                telegram_bot_token
                if (telegram_bot_token and not self._is_masked(telegram_bot_token))
                else self._get_telegram_token()
            )
            chat_id = (
                telegram_chat_id
                if (telegram_chat_id and not self._is_masked(telegram_chat_id))
                else self._get_telegram_chat_id()
            )
            if not bot_token or not chat_id:
                return False, "Telegram Bot Token or Chat ID is not configured."
            url = f"https://api.telegram.org/bot{bot_token}/sendMessage"
            payload = {
                "chat_id": chat_id,
                "text": (
                    "🔔 <b>Omniscrobble Test Notification</b>\n\n"
                    "Your Telegram bot notification channel is connected successfully!\n\n"
                    "✅ <b>Status:</b> <code>Connected</code>\n"
                    "🚀 <b>Service:</b> <code>Omniscrobble</code>"
                ),
                "parse_mode": "HTML",
            }
            try:
                res = await http.post(url, json=payload)
                if 200 <= res.status_code < 300:
                    return True, "Telegram test message delivered successfully!"
                return False, f"Telegram returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Telegram."

        elif ch == "ntfy":
            try:
                url, auth_token = connection_target(
                    None if self._is_masked(ntfy_url) else ntfy_url,
                    ntfy_auth_token,
                    saved_url=self._get_ntfy_url(),
                    saved_credential=self._get_ntfy_auth_token(),
                    allow_query=True,
                )
            except ConnectionTargetError as exc:
                return False, str(exc)
            if not url:
                return False, "Ntfy Server URL is not configured."
            headers: dict[str, str] = {
                "Title": "Omniscrobble Test Notification",
                "Tags": "white_check_mark,bell,omniscrobble",
                "Priority": self.config.NTFY_PRIORITY or "default",
            }
            if auth_token:
                headers["Authorization"] = f"Bearer {auth_token}"
            msg = "Your Ntfy notification channel is connected and working successfully!"
            try:
                res = await http.post(url, content=msg.encode("utf-8"), headers=headers)
                if 200 <= res.status_code < 300:
                    return True, "Ntfy test notification delivered successfully!"
                return False, f"Ntfy returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Ntfy."

        elif ch == "pushover":
            user_key = (
                pushover_user_key
                if (pushover_user_key and not self._is_masked(pushover_user_key))
                else self._get_pushover_user_key()
            )
            api_token = (
                pushover_api_token
                if (pushover_api_token and not self._is_masked(pushover_api_token))
                else self._get_pushover_api_token()
            )
            if not user_key or not api_token:
                return False, "Pushover User Key or API Token is not configured."
            url = "https://api.pushover.net/1/messages.json"
            data = {
                "token": api_token,
                "user": user_key,
                "title": "Omniscrobble Test Notification",
                "message": "Your Pushover notification channel is connected and working successfully!",
                "priority": self.config.PUSHOVER_PRIORITY,
            }
            try:
                res = await http.post(url, data=data)
                if 200 <= res.status_code < 300:
                    return True, "Pushover test notification delivered successfully!"
                return False, f"Pushover returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Pushover."

        elif ch == "gotify":
            try:
                url, token = connection_target(
                    None if self._is_masked(gotify_url) else gotify_url,
                    gotify_token,
                    saved_url=self._get_gotify_url(),
                    saved_credential=self._get_gotify_token(),
                )
            except ConnectionTargetError as exc:
                return False, str(exc)
            url = url.rstrip("/")
            if not url or not token:
                return False, "Gotify Server URL or Application Token is not configured."
            priority_val = gotify_priority if gotify_priority is not None else self._get_gotify_priority()
            headers = {"X-Gotify-Key": token, "Content-Type": "application/json"}
            payload = {
                "title": "🔔 Omniscrobble Test Notification",
                "message": (
                    "**Omniscrobble**\nYour Gotify push notification channel is connected and working successfully!"
                ),
                "priority": priority_val,
                "extras": {"client::display": {"contentType": "text/markdown"}},
            }
            try:
                res = await http.post(f"{url}/message", json=payload, headers=headers)
                if 200 <= res.status_code < 300:
                    return True, "Gotify test notification delivered successfully!"
                return False, f"Gotify returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Gotify."

        elif ch == "matrix":
            try:
                homeserver, token = connection_target(
                    None if self._is_masked(matrix_homeserver_url) else matrix_homeserver_url,
                    matrix_access_token,
                    saved_url=self._get_matrix_homeserver_url(),
                    saved_credential=self._get_matrix_access_token(),
                )
            except ConnectionTargetError as exc:
                return False, str(exc)
            homeserver = homeserver.rstrip("/")
            room_id = (
                matrix_room_id
                if (matrix_room_id and not self._is_masked(matrix_room_id))
                else self._get_matrix_room_id()
            )
            if not homeserver or not token or not room_id:
                return False, "Matrix Homeserver URL, Access Token, or Room ID is not configured."
            txn_id = f"test_{int(self._clock() * 1000)}"
            encoded_room = urllib.parse.quote(room_id, safe="")
            url = f"{homeserver}/_matrix/client/v3/rooms/{encoded_room}/send/m.room.message/{txn_id}"
            headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
            payload = {
                "msgtype": "m.text",
                "body": "Omniscrobble: Your Matrix notification channel is connected successfully!",
                "format": "org.matrix.custom.html",
                "formatted_body": (
                    "🔔 <b>Omniscrobble Test Notification</b><br>"
                    "Your Matrix room notification channel is connected and working successfully!"
                ),
            }
            try:
                res = await http.put(url, json=payload, headers=headers)
                if 200 <= res.status_code < 300:
                    return True, "Matrix test message delivered successfully!"
                return False, f"Matrix returned HTTP {res.status_code}"
            except Exception:
                return False, "Failed to connect to Matrix."

        return False, f"Unknown notification channel '{channel}'."

    async def _deliver_token_expiry_alert(
        self,
        destinations: frozenset[str],
        severity: Severity,
        service_name: str,
        message: str,
        reauth_url: str | None,
        client: Optional[httpx.AsyncClient] = None,
    ) -> bool:
        """Deliver a token expiry alert to its selected providers."""
        http = client or self.get_client()
        delivered = False
        reauth_url = reauth_url if is_safe_external_action_url(reauth_url) else None
        if not reauth_url:
            message = (
                f"{message} External server URL is not configured; open Omniscrobble and re-authorize "
                "this tracker in Settings → Trackers."
            )

        # 1. Discord
        discord_url = self._get_discord_url()
        if "discord" in destinations and discord_url:
            payload: dict[str, Any] = {
                "username": "Omniscrobble",
                "embeds": [
                    {
                        "title": f"⚠️ Token Expiration Alert: {service_name}",
                        "description": message,
                        "color": 0xF59E0B,  # Amber/Orange warning
                        "fields": [
                            {"name": "Service", "value": service_name, "inline": True},
                            {
                                "name": "Action Required",
                                "value": f"[Click here to re-authorize]({reauth_url})"
                                if reauth_url and reauth_url.startswith(("http://", "https://"))
                                else "Open Omniscrobble and re-authorize this tracker in Settings → Trackers.",
                                "inline": False,
                            },
                        ],
                        "footer": {"text": "Omniscrobble • Security & Token Health"},
                        "timestamp": datetime.datetime.fromtimestamp(self._clock(), datetime.timezone.utc).isoformat(),
                    }
                ],
            }
            try:
                r = await http.post(discord_url, json=payload)
                if 200 <= r.status_code < 300:
                    delivered = True
            except Exception:
                logger.error("Failed to deliver Discord token alert")

        # 2. Telegram
        t_token = self._get_telegram_token()
        t_chat = self._get_telegram_chat_id()
        if "telegram" in destinations and t_token and t_chat:
            tg_url = f"https://api.telegram.org/bot{t_token}/sendMessage"
            payload = {
                "chat_id": t_chat,
                "text": (
                    "⚠️ <b>Omniscrobble Token Expiration Warning</b>\n\n"
                    f"<b>Service:</b> {html.escape(service_name)}\n<b>Details:</b> {html.escape(message)}"
                    + (f"\n\n👉 <b>Re-authorize:</b> {html.escape(reauth_url)}" if reauth_url else "")
                ),
                "parse_mode": "HTML",
            }
            try:
                r = await http.post(tg_url, json=payload)
                if 200 <= r.status_code < 300:
                    delivered = True
            except Exception:
                logger.error("Failed to deliver Telegram token alert")

        # 3. Ntfy
        ntfy_url = self._get_ntfy_url()
        if "ntfy" in destinations and ntfy_url:
            headers = {
                "Title": f"Token Expiry Alert: {service_name}",
                "Priority": NTFY_PRIORITIES[severity],
                "Tags": "warning,key,omniscrobble",
                "Click": reauth_url if reauth_url and reauth_url.startswith(("http://", "https://")) else "",
            }
            auth_token = self._get_ntfy_auth_token()
            if auth_token:
                headers["Authorization"] = f"Bearer {auth_token}"
            try:
                r = await http.post(
                    ntfy_url,
                    content=(f"{message}\nAction: {reauth_url}" if reauth_url else message).encode("utf-8"),
                    headers=headers,
                )
                if 200 <= r.status_code < 300:
                    delivered = True
            except Exception:
                logger.error("Failed to deliver Ntfy token alert")

        # 4. Pushover
        p_user = self._get_pushover_user_key()
        p_token = self._get_pushover_api_token()
        if "pushover" in destinations and p_user and p_token:
            data = {
                "token": p_token,
                "user": p_user,
                "title": f"Omniscrobble Token Alert: {service_name}",
                "message": message,
                **({"url": reauth_url, "url_title": f"Re-authorize {service_name}"} if reauth_url else {}),
                "priority": min(1, PUSHOVER_PRIORITIES[severity]),
            }
            try:
                r = await http.post("https://api.pushover.net/1/messages.json", data=data)
                if 200 <= r.status_code < 300:
                    delivered = True
            except Exception:
                logger.error("Failed to deliver Pushover token alert")

        if "gotify" in destinations and self._get_gotify_url() and self._get_gotify_token():
            try:
                r = await http.post(
                    f"{self._get_gotify_url()}/message",
                    json={
                        "title": f"Token Expiry Alert: {service_name}",
                        "message": message,
                        "priority": GOTIFY_PRIORITIES[severity],
                    },
                    headers={"X-Gotify-Key": self._get_gotify_token()},
                )
                delivered = delivered or 200 <= r.status_code < 300
            except Exception:
                logger.error("Failed to deliver Gotify token alert")

        if (
            "matrix" in destinations
            and self._get_matrix_homeserver_url()
            and self._get_matrix_access_token()
            and self._get_matrix_room_id()
        ):
            try:
                room = urllib.parse.quote(self._get_matrix_room_id(), safe="")
                txn = f"token_{int(self._clock() * 1000)}"
                r = await http.put(
                    f"{self._get_matrix_homeserver_url()}/_matrix/client/v3/rooms/{room}/send/m.room.message/{txn}",
                    json={
                        "msgtype": "m.text",
                        "body": f"Token Expiry Alert: {service_name}\n{message}"
                        + (f"\n{reauth_url}" if reauth_url else ""),
                    },
                    headers={"Authorization": f"Bearer {self._get_matrix_access_token()}"},
                )
                delivered = delivered or 200 <= r.status_code < 300
            except Exception:
                logger.error("Failed to deliver Matrix token alert")

        return delivered
