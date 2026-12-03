"""Prove pytest isolates credentials and import-time writes in a separate process."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from tests.conftest import _check_address


@pytest.mark.parametrize("address", ["localhost", ("127.0.0.1", 443), ("::1", 443, 0, 0), None])
def test_network_guard_accepts_local_addresses(address):
    _check_address(address)


@pytest.mark.parametrize("address", ["external.invalid", "/external.invalid", "192.0.2.1", "localhost.other.invalid"])
def test_network_guard_rejects_nonlocal_and_path_shaped_dns_hosts(address):
    with pytest.raises(RuntimeError, match="External networking is disabled"):
        _check_address(address)


def test_pytest_bootstrap_ignores_existing_state_and_inherited_credentials(tmp_path):
    project = tmp_path / "project"
    source = Path(__file__).resolve().parents[1]
    shutil.copytree(source / "app", project / "app", ignore=shutil.ignore_patterns("__pycache__"))
    tests = project / "tests"
    tests.mkdir()
    shutil.copy2(source / "tests" / "conftest.py", tests / "conftest.py")
    (tests / "__init__.py").write_text("")
    (project / ".env").write_text("TRAKT_CLIENT_ID=dotenv-sentinel\nWEBHOOK_SECRET=dotenv-sentinel\n")
    (project / "trakt_tokens.json").write_text('{"access_token":"token-sentinel"}')
    data = project / "data"
    data.mkdir()
    (data / "settings.json").write_text('{"servers":{"plex":true}}')
    (data / "dashboard_accounts.json").write_text('{"version":1,"accounts":[]}')
    before = {
        p.relative_to(project): p.read_bytes()
        for p in [project / ".env", project / "trakt_tokens.json", *data.iterdir()]
    }
    with (tests / "conftest.py").open("a") as fixture_source:
        fixture_source.write("""

@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_teardown(item):
    owner = item.funcargs.get("runtime")
    if owner is not None:
        session = owner.simkl._client
        tasks = list(owner.pending_tasks)
    yield
    if owner is not None:
        assert session.is_closed
        assert tasks and all(task.cancelled() for task in tasks)
        assert owner.log_mgr.archive_handler.stream is None
""")
    (tests / "test_probe.py").write_text("""
import asyncio
import sys
from pathlib import Path
import pytest
from app.config import Config

@pytest.mark.asyncio
@pytest.mark.parametrize("case", [0, 1])
async def test_probe(runtime, tmp_path, case):
    assert "app.main" not in sys.modules
    assert runtime.Config.BASE_DIR.is_relative_to(tmp_path)
    assert runtime.Config.BASE_DIR != Config.BASE_DIR
    assert runtime.Config.TRAKT_CLIENT_ID == runtime.Config.PLEX_URL == runtime.Config.WEBHOOK_SECRET == ""
    assert not runtime.trakt.is_authenticated()
    assert not runtime.settings_mgr.is_server_enabled("plex")
    assert runtime.dashboard_auth_mgr.accounts_file.is_relative_to(runtime.Config.BASE_DIR)
    assert runtime.queue_mgr.get_pending_count() == 0
    assert runtime.recent_events == __import__('collections').deque()
    assert runtime.scrobble_stats["total"] == 0
    assert runtime.Config.PLEX_ALLOWED_USERS == Config.PLEX_ALLOWED_USERS == []
    runtime.Config.PLEX_ALLOWED_USERS.append("fixture-only")
    assert Config.PLEX_ALLOWED_USERS == []
    runtime.queue_mgr.enqueue("sync_history", {"movies": []})
    runtime.scrobble_stats["total"] = 7
    runtime.recent_events.append({"title": "Fixture-only"})
    runtime.settings_mgr.set_server_enabled("plex", True)
    runtime.trakt.save_tokens({"access_token": "fixture-only"})
    assert runtime.queue_mgr.get_pending_count() == 1
    runtime.simkl.get_client()
    runtime.create_task(asyncio.Event().wait())
    await asyncio.sleep(0)
""")
    environment = os.environ.copy()
    environment.update(TRAKT_CLIENT_ID="inherited-sentinel", PLEX_URL="https://unused.invalid")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "tests/test_probe.py", "-q", "-o", "pythonpath=."],
        cwd=project,
        env=environment,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert {p.name for p in data.iterdir()} == {"settings.json", "dashboard_accounts.json"}
    for relative, content in before.items():
        assert (project / relative).read_bytes() == content
