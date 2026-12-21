"""Shared rendering helpers for standalone tracker authorization and sign-in pages."""

from __future__ import annotations

import html
import json
import re
from collections.abc import Mapping
from pathlib import Path

TEMPLATES_DIR = Path(__file__).resolve().parent.parent / "templates"

AUTH_BASE_HTML = (TEMPLATES_DIR / "auth_base.html").read_text(encoding="utf-8")
AUTH_LOCKED_HTML = (TEMPLATES_DIR / "auth_locked.html").read_text(encoding="utf-8")
_TRAKT_BODY_HTML = (TEMPLATES_DIR / "auth.html").read_text(encoding="utf-8")

_TRAKT_ICON_SVG = (
    '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="#ed1c24" stroke-width="2">'
    '<circle cx="12" cy="12" r="10"/>'
    '<polygon points="10 8 16 12 10 16 10 8" fill="#ed1c24"/></svg>'
)

_SIMKL_ICON_SVG = (
    '<svg class="icon" viewBox="0 0 24 24" fill="none" stroke="#00e59b" stroke-width="2">'
    '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 '
    '12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2" fill="#00e59b"/></svg>'
)

_ANILIST_ICON_SVG = (
    '<svg class="icon" viewBox="0 0 100 100" fill="none">'
    '<rect width="100" height="100" rx="20" fill="#02a9ff"/>'
    '<path d="M42 28L60 72H46L41 58H25L20 72H6L24 28H42ZM33 39L28 50H38L33 39Z" fill="white"/>'
    '<rect x="68" y="28" width="14" height="44" rx="4" fill="white"/></svg>'
)

_MAL_ICON_SVG = (
    '<svg class="icon" viewBox="0 0 100 100" fill="none">'
    '<rect width="100" height="100" rx="20" fill="#2e51a2"/>'
    '<text x="50" y="65" font-family="\'Inter\', sans-serif" font-weight="900" '
    'font-size="34" fill="white" text-anchor="middle">MAL</text></svg>'
)

_SIMKL_BODY_HTML = """        <div id="loading-view">
            <div class="status-row"><div class="spinner"></div> Requesting device PIN from Simkl...</div>
        </div>
        <div id="auth-view" style="display:none;">
            <div class="code-box">
                <div class="code-label">Your Simkl Activation PIN</div>
                <div class="code-val" id="code-display">--------</div>
            </div>
            <a id="activate-link" class="btn" href="https://simkl.com/pin" target="_blank" rel="noopener">
                1. Open simkl.com/pin &rarr;
            </a>
            <div class="status-row" id="status-text">
                <div class="spinner"></div> Waiting for authorization on Simkl...
            </div>
        </div>"""

_ANILIST_BODY_HTML = """        <div class="instructions">
            <strong>How to get your AniList Token:</strong>
            <ol>
                <li>Log in to <a href="https://anilist.co" target="_blank" rel="noopener">AniList.co</a></li>
                <li>
                    Go to
                    <a href="https://anilist.co/settings/developer" target="_blank" rel="noopener">
                        AniList Developer Settings &rarr;
                    </a>
                </li>
                <li>
                    Create an API client or authorize token generator with redirect to
                    <code>https://anilist.co/api/v2/oauth/pin</code>
                </li>
                <li>
                    Or visit
                    <a href="https://anilist.co/api/v2/oauth/authorize?client_id=27495&response_type=token"
                       target="_blank" rel="noopener">
                        Instant Authorization Portal &rarr;
                    </a>
                </li>
                <li>Copy the Access Token and paste it below:</li>
            </ol>
        </div>
        <form id="token-form">
            <div class="form-group">
                <label class="form-label" for="token-input">AniList Access Token</label>
                <input type="password" id="token-input" class="form-input"
                       placeholder="Paste your Bearer token here..." required autocomplete="off">
            </div>
            <button type="submit" id="save-btn" class="btn">⚡ Verify &amp; Save Token</button>
        </form>
        <div id="status-msg" class="status-msg"></div>"""

_MAL_BODY_HTML = """        <div class="instructions">
            <strong>How to connect MyAnimeList:</strong>
            <ol>
                <li>
                    Register an API Client at
                    <a href="https://myanimelist.net/apiconfig" target="_blank" rel="noopener">
                        MyAnimeList API Config &rarr;
                    </a>
                </li>
                <li>
                    Set App Type to <strong>Web</strong> and Redirect URI to
                    <code>http://localhost:8080/auth/mal/callback</code>
                </li>
                <li>Obtain your <strong>Client ID</strong> and <strong>OAuth Access Token</strong></li>
                <li>Paste your MAL Bearer Access Token below:</li>
            </ol>
        </div>
        <form id="token-form">
            <div class="form-group">
                <label class="form-label" for="token-input">MyAnimeList Access Token</label>
                <input type="password" id="token-input" class="form-input"
                       placeholder="Paste your MAL access token here..." required autocomplete="off">
            </div>
            <button type="submit" id="save-btn" class="btn">⚡ Verify &amp; Save Token</button>
        </form>
        <div id="status-msg" class="status-msg"></div>"""

_TRAKT_PAGE_SCRIPT = """        const targetUser = "{{TARGET_UNAME}}";
        const rootPath = document.querySelector('meta[name="root-path"]')?.getAttribute('content') || '';
        const traktStart = targetUser ? ('/api/auth/start?user=' + encodeURIComponent(targetUser)) : '/api/auth/start';
        window.onload = () => initDeviceAuthFlow({
            startUrl: rootPath + traktStart,
            pollUrl: rootPath + '/api/auth/poll',
            startErrorFallback:
                'Failed to generate device code from Trakt. Check client credentials in Settings Hub or .env.',
            buildVerifyUrl: () => 'https://trakt.tv/activate',
            buildPollBody: (data) => ({ device_code: data.device_code, user: targetUser || null }),
            isSuccess: (pollData) => pollData.status === 'success',
            successHtml: () =>
                '<span style="color:#10b981;font-weight:600;">&#10003; Successfully Authorized! Redirecting...</span>',
        });"""

_SIMKL_PAGE_SCRIPT = """        const targetUser = "{{TARGET_UNAME}}";
        const rootPath = document.querySelector('meta[name="root-path"]')?.getAttribute('content') || '';
        const simklStart = targetUser ? ('/api/simkl/pin?user=' + encodeURIComponent(targetUser)) : '/api/simkl/pin';
        window.onload = () => initDeviceAuthFlow({
            startUrl: rootPath + simklStart,
            pollUrl: rootPath + '/api/simkl/poll',
            startErrorFallback: 'Failed to generate PIN from Simkl. Check SIMKL_CLIENT_ID in .env or Settings Hub.',
            buildVerifyUrl: (data) => 'https://simkl.com/pin?user_code=' + encodeURIComponent(data.user_code),
            buildPollBody: (data) => ({
                user_code: data.user_code,
                device_code: data.device_code || '',
                user: targetUser || null,
            }),
            isSuccess: (pollData) => pollData.status === 'success' || pollData.result === 'OK',
            successHtml: (pollData) =>
                '<span style="color:#10b981;font-weight:600;">&#10003; Simkl Connected as @' +
                escapeHtml(pollData.user_name || 'user') + '! Redirecting...</span>',
        });"""


def _render_placeholders(template: str, replacements: Mapping[str, str]) -> str:
    """Substitute placeholders in a single pass so substituted values are never re-expanded."""
    if not replacements:
        return template
    pattern = re.compile("|".join(re.escape(key) for key in sorted(replacements, key=len, reverse=True)))
    return pattern.sub(lambda match: replacements[match.group(0)], template)


def _escape_js_string(value: str | None) -> str:
    return json.dumps(value or "").replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def render_auth_locked_page(template: str, *, root_path: str = "") -> str:
    """Render the admin-locked authorization page with optional reverse-proxy prefix."""
    return template.replace("{{ROOT_PATH}}", html.escape(root_path.rstrip("/")))


def _compose_auth_shell(
    *,
    accent_color: str,
    accent_hover: str,
    accent_text: str,
    accent_ring: str,
    spinner_color: str,
    card_max_width: str,
    icon_svg: str,
    auth_body: str,
    page_script: str,
    root_path: str = "",
) -> str:
    safe_root = html.escape(root_path.rstrip("/"))
    return _render_placeholders(
        AUTH_BASE_HTML,
        {
            "{{ROOT_PATH}}": safe_root,
            "{{ACCENT_COLOR}}": accent_color,
            "{{ACCENT_HOVER}}": accent_hover,
            "{{ACCENT_TEXT}}": accent_text,
            "{{ACCENT_RING}}": accent_ring,
            "{{SPINNER_COLOR}}": spinner_color,
            "{{CARD_MAX_WIDTH}}": card_max_width,
            "{{ICON_SVG}}": icon_svg,
            "{{AUTH_BODY}}": auth_body,
            "{{PAGE_SCRIPT}}": page_script,
        },
    )


def build_trakt_auth_template(*, root_path: str = "") -> str:
    """Return the shared Trakt auth shell preserving runtime placeholders."""
    return _compose_auth_shell(
        accent_color="#ed1c24",
        accent_hover="#c81017",
        accent_text="#ffffff",
        accent_ring="rgba(237, 28, 36, 0.2)",
        spinner_color="#38bdf8",
        card_max_width="480px",
        icon_svg=_TRAKT_ICON_SVG,
        auth_body=_TRAKT_BODY_HTML,
        page_script=_TRAKT_PAGE_SCRIPT,
        root_path=root_path,
    )


def render_trakt_auth_page(
    *,
    target_uname: str | None,
    already_connected: bool,
    default_username: str = "",
    root_path: str = "",
) -> str:
    """Render the Trakt device authorization page with strict HTML/JS escaping."""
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
        safe_default = html.escape(default_username) if default_username else ""
        page_title = "Link Trakt Account"
        h1_text = "Link Trakt Account"
        p_desc = "Authorize this scrobbler to record playback and sync history with your Trakt profile."
        banner_user_str = (
            f"Currently linked to <strong>@{safe_default}</strong>" if safe_default else "Currently linked"
        )

    already_connected_banner = (
        f'<div class="banner">{banner_user_str}. You can authorize again below to reconnect or switch accounts.</div>'
        if already_connected
        else ""
    )
    clean_root = root_path.rstrip("/")
    return _render_placeholders(
        build_trakt_auth_template(root_path=clean_root),
        {
            "{{PAGE_TITLE}}": page_title,
            "{{H1_TEXT}}": h1_text,
            "{{P_DESC}}": p_desc,
            "{{ALREADY_CONNECTED_BANNER}}": already_connected_banner,
            '"{{TARGET_UNAME}}"': _escape_js_string(target_uname),
            '"{{ROOT_PATH}}"': _escape_js_string(clean_root),
        },
    )


def render_simkl_auth_page(
    *,
    already_connected: bool = False,
    user_name: str | None = None,
    target_uname: str | None = None,
    root_path: str = "",
) -> str:
    """Render the Simkl OAuth device PIN page using the shared auth shell."""
    if target_uname:
        safe_target = html.escape(target_uname)
        page_title = f"Connect Simkl &bull; @{safe_target}"
        h1_text = f"Simkl Device PIN Authorization for @{safe_target}"
        p_desc = (
            "Authorize Omniscrobble to sync playback history and watch states with Simkl for user "
            f"<strong>@{safe_target}</strong>."
        )
    else:
        page_title = "Connect Simkl &bull; Omniscrobble"
        h1_text = "Simkl Device PIN Authorization"
        p_desc = "Authorize Omniscrobble to sync playback history and watch states with your Simkl account."

    banner = ""
    if already_connected:
        safe_user = html.escape(user_name or target_uname or "Linked User")
        banner = (
            f'<div class="banner">&#10003; Currently linked to Simkl as <strong>@{safe_user}</strong>. '
            "Authorize again below to reconnect or switch accounts.</div>"
        )
    clean_root = root_path.rstrip("/")
    template = _compose_auth_shell(
        accent_color="#00e59b",
        accent_hover="#05f2a5",
        accent_text="#022c22",
        accent_ring="rgba(0, 229, 155, 0.2)",
        spinner_color="#00e59b",
        card_max_width="480px",
        icon_svg=_SIMKL_ICON_SVG,
        auth_body=_SIMKL_BODY_HTML,
        page_script=_SIMKL_PAGE_SCRIPT,
        root_path=clean_root,
    )
    return _render_placeholders(
        template,
        {
            "{{PAGE_TITLE}}": page_title,
            "{{H1_TEXT}}": h1_text,
            "{{P_DESC}}": p_desc,
            "{{ALREADY_CONNECTED_BANNER}}": banner,
            '"{{TARGET_UNAME}}"': _escape_js_string(target_uname),
            '"{{ROOT_PATH}}"': _escape_js_string(clean_root),
        },
    )


def _render_token_auth_page(
    *,
    page_title: str,
    h1_text: str,
    p_desc: str,
    tracker_label: str,
    endpoint: str,
    connecting_msg: str,
    invalid_fallback: str,
    accent_color: str,
    accent_hover: str,
    accent_ring: str,
    icon_svg: str,
    body_html: str,
    already_connected: bool,
    user_name: str | None,
    root_path: str = "",
) -> str:
    clean_root = root_path.rstrip("/")
    banner = ""
    if already_connected:
        safe_user = html.escape(user_name or "Linked User")
        banner = (
            f'<div class="banner">&#10003; Currently linked to {tracker_label} as '
            f"<strong>@{safe_user}</strong>. Entering a new token will update credentials.</div>"
        )
    page_script = (
        "        initTokenAuthFlow({"
        f" endpoint: {json.dumps(f'{clean_root}{endpoint}')},"
        f" connectingMsg: {json.dumps(connecting_msg)},"
        f" invalidFallback: {json.dumps(invalid_fallback)}"
        " });"
    )
    template = _compose_auth_shell(
        accent_color=accent_color,
        accent_hover=accent_hover,
        accent_text="#ffffff",
        accent_ring=accent_ring,
        spinner_color=accent_color,
        card_max_width="500px",
        icon_svg=icon_svg,
        auth_body=body_html,
        page_script=page_script,
        root_path=clean_root,
    )
    return _render_placeholders(
        template,
        {
            "{{PAGE_TITLE}}": page_title,
            "{{H1_TEXT}}": h1_text,
            "{{P_DESC}}": p_desc,
            "{{ALREADY_CONNECTED_BANNER}}": banner,
        },
    )


def render_anilist_auth_page(
    *, already_connected: bool = False, user_name: str | None = None, root_path: str = ""
) -> str:
    """Render the AniList access-token authorization page using the shared auth shell."""
    return _render_token_auth_page(
        page_title="Connect AniList &bull; Omniscrobble",
        h1_text="AniList Anime Tracker",
        p_desc=(
            "Link your AniList account to enable real-time anime scrobbling "
            "and ratings sync via the official GraphQL API."
        ),
        tracker_label="AniList",
        endpoint="/api/anilist/token",
        connecting_msg="Connecting to AniList GraphQL API...",
        invalid_fallback="Invalid AniList token",
        accent_color="#02a9ff",
        accent_hover="#0098e6",
        accent_ring="rgba(2, 169, 255, 0.2)",
        icon_svg=_ANILIST_ICON_SVG,
        body_html=_ANILIST_BODY_HTML,
        already_connected=already_connected,
        user_name=user_name,
        root_path=root_path,
    )


def render_mal_auth_page(*, already_connected: bool = False, user_name: str | None = None, root_path: str = "") -> str:
    """Render the MyAnimeList access-token authorization page using the shared auth shell."""
    return _render_token_auth_page(
        page_title="Connect MyAnimeList &bull; Omniscrobble",
        h1_text="MyAnimeList (MAL) Integration",
        p_desc=(
            "Link your MyAnimeList account to scrobble anime episode progress and sync ratings via the MAL v2 API."
        ),
        tracker_label="MyAnimeList",
        endpoint="/api/mal/token",
        connecting_msg="Connecting to MyAnimeList API v2...",
        invalid_fallback="Invalid MAL token",
        accent_color="#2e51a2",
        accent_hover="#3b66c4",
        accent_ring="rgba(46, 81, 162, 0.3)",
        icon_svg=_MAL_ICON_SVG,
        body_html=_MAL_BODY_HTML,
        already_connected=already_connected,
        user_name=user_name,
        root_path=root_path,
    )


def render_dashboard_login_page(*, root_path: str = "") -> str:
    """Render the standalone local-account sign-in page."""
    clean_root = root_path.rstrip("/")
    safe_home = html.escape(f"{clean_root}/")
    login_url = _escape_js_string(f"{clean_root}/api/account/login")
    home_js = _escape_js_string(f"{clean_root}/")
    return (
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
        f'type="submit">Sign in</button></form><a class="back" href="{safe_home}">'
        "Back to dashboard</a></main>\n<script>"
        "document.getElementById('login').addEventListener('submit',async e=>{e.preventDefault();"
        "const error=document.getElementById('error');error.textContent='';"
        "const form=new FormData(e.currentTarget);"
        f"try{{const response=await fetch({login_url},"
        "{method:'POST',headers:{'Content-Type':'application/json'},"
        "body:JSON.stringify({username:form.get('username'),password:form.get('password')})});"
        "const data=await response.json().catch(()=>({}));"
        "if(!response.ok){error.textContent=data.detail||'Sign in failed.';return}"
        f"location.assign({home_js})}}catch(_){{error.textContent='Unable to sign in right now.'}}}});"
        "</script></body></html>"
    )
