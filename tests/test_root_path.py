"""Tests for first-class ROOT_PATH reverse-proxy subpath support."""

from __future__ import annotations

import json

import pytest
from starlette.testclient import TestClient

from app.application import create_production_app
from app.config import Config, normalize_root_path


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, ""),
        ("", ""),
        ("   ", ""),
        ("/", ""),
        ("///", ""),
        ("subpath", "/subpath"),
        ("/subpath", "/subpath"),
        ("/subpath/", "/subpath"),
        ("  subpath/nested/ ", "/subpath/nested"),
    ],
)
def test_normalize_root_path(raw: str | None, expected: str):
    assert normalize_root_path(raw) == expected


def _build_subpath_config(root_path: str):
    return type(
        "SubpathConfig",
        (Config,),
        {
            "ROOT_PATH": normalize_root_path(root_path),
            "WEBHOOK_SECRET": "test-admin-secret",
            "ALLOW_OPEN_ADMIN": False,
        },
    )


def test_root_path_prefixes_dashboard_manifest_sw_auth_and_cookies(tmp_path):
    cfg = _build_subpath_config("/subpath/")
    cfg.SETTINGS_FILE = tmp_path / "settings.json"
    cfg.TRAKT_TOKENS_FILE = tmp_path / "tokens.json"
    cfg.QUEUE_DB_FILE = tmp_path / "queue.db"
    app = create_production_app(cfg, version="test")

    assert app.root_path == "/subpath"

    with TestClient(app) as client:
        client.cookies.set("admin_token", "test-admin-secret")
        page = client.get("/")
        assert page.status_code == 200
        html_body = page.text
        assert '<meta name="root-path" content="/subpath">' in html_body
        assert 'href="/subpath/manifest.json"' in html_body
        assert 'href="/subpath/static/dashboard.css"' in html_body
        assert 'src="/subpath/static/dashboard.js"' in html_body
        assert 'href="/subpath/auth"' in html_body
        assert 'href="/subpath/api/letterboxd/export"' in html_body
        assert 'href="/subpath/login"' in html_body
        assert 'href="/subpath/demo"' in html_body
        assert "{{ROOT_PATH}}" not in html_body

        from app.services.dashboard_cards.reconciliation_backup import render_backup_card

        backup_html = render_backup_card(is_admin=True).replace("{{ROOT_PATH}}", "/subpath")
        assert 'href="/subpath/metrics"' in backup_html
        assert 'onclick="downloadBackup()"' in backup_html
        assert 'id="backup-passphrase-input"' in backup_html

        client.cookies.clear()
        locked_res = client.get("/auth")
        assert locked_res.status_code == 401
        assert 'href="/subpath/"' in locked_res.text
        assert "fetch('/subpath/api/admin/unlock'" in locked_res.text
        assert "{{ROOT_PATH}}" not in locked_res.text

        manifest_res = client.get("/manifest.json")
        assert manifest_res.status_code == 200
        manifest = json.loads(manifest_res.text)
        assert manifest["start_url"] == "/subpath/"
        assert manifest["scope"] == "/subpath/"
        assert all(icon["src"].startswith("/subpath/static/icons/") for icon in manifest["icons"])

        sw_res = client.get("/sw.js")
        assert sw_res.status_code == 200
        assert "'/subpath/manifest.json'" in sw_res.text
        assert "'/subpath/static/icons/icon-192.svg'" in sw_res.text
        assert "url.pathname === '/subpath'" in sw_res.text
        assert "url.pathname.startsWith('/subpath/api/')" in sw_res.text

        login_res = client.get("/login")
        assert login_res.status_code == 200
        assert 'href="/subpath/"' in login_res.text
        assert '"/subpath/api/account/login"' in login_res.text

        unlock_res = client.post("/api/admin/unlock", json={"token": "test-admin-secret"})
        assert unlock_res.status_code == 200
        set_cookie_headers = unlock_res.headers.get_list("set-cookie")
        assert any("admin_token=" in h and "Path=/subpath" in h for h in set_cookie_headers)
        assert any("csrf_token=" in h and "Path=/subpath" in h for h in set_cookie_headers)

        csrf_token = unlock_res.json()["csrf_token"]
        client.cookies.set("admin_token", "test-admin-secret")
        client.cookies.set("csrf_token", csrf_token)
        logout_res = client.post(
            "/api/account/logout",
            headers={"x-csrf-token": csrf_token},
        )
        assert logout_res.status_code == 200
        logout_cookies = logout_res.headers.get_list("set-cookie")
        assert any("dashboard_session=" in h and "Path=/subpath" in h for h in logout_cookies)
        assert any("admin_token=" in h and "Path=/subpath" in h for h in logout_cookies)
        assert any("csrf_token=" in h and "Path=/subpath" in h for h in logout_cookies)


def test_default_empty_root_path_preserves_root_urls(tmp_path):
    cfg = _build_subpath_config("")
    cfg.SETTINGS_FILE = tmp_path / "settings.json"
    cfg.TRAKT_TOKENS_FILE = tmp_path / "tokens.json"
    cfg.QUEUE_DB_FILE = tmp_path / "queue.db"
    app = create_production_app(cfg, version="test")

    assert app.root_path == ""

    with TestClient(app) as client:
        page = client.get("/")
        assert page.status_code == 200
        assert '<meta name="root-path" content="">' in page.text
        assert 'href="/manifest.json"' in page.text
        assert 'src="/static/dashboard.js"' in page.text
        assert "{{ROOT_PATH}}" not in page.text

        manifest = json.loads(client.get("/manifest.json").text)
        assert manifest["start_url"] == "/"
        assert manifest["scope"] == "/"
