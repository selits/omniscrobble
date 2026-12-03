"""Fresh-process proofs for import safety and deliberate default startup."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


def copy_application(tmp_path):
    project = tmp_path / "project"
    source = Path(__file__).resolve().parents[1]
    shutil.copytree(source / "app", project / "app", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(source / "auth.py", project / "auth.py")
    data = project / "data"
    data.mkdir()
    (project / ".env").write_text("WEBHOOK_SECRET=dotenv-sentinel\nTRAKT_CLIENT_ID=dotenv-sentinel\n")
    (project / "trakt_tokens.json").write_text('{"access_token":"source-token-sentinel"}')
    (data / "settings.json").write_text('{"servers":{"plex":true}}')
    (data / "cowatch_shows.json").write_text('["Source-only show"]')
    return project


def run_program(project, program):
    environment = os.environ.copy()
    # Clear inherited app values without consulting dotenv or application imports.
    import ast

    tree = ast.parse((project / "app/config.py").read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "getenv":
            if node.args and isinstance(node.args[0], ast.Constant):
                environment.pop(node.args[0].value, None)
    environment.pop("PYTHON_DOTENV_DISABLED", None)
    environment.update(TRAKT_CLIENT_ID="ambient-sentinel", WEBHOOK_SECRET="ambient-sentinel")
    result = subprocess.run(
        [sys.executable, "-c", program], cwd=project, env=environment, capture_output=True, text=True, timeout=30
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_all_library_imports_are_free_of_private_state_and_resource_construction(tmp_path):
    project = copy_application(tmp_path)
    before = {
        p.relative_to(project): p.read_bytes() for p in project.rglob("*") if p.is_file() and "app" not in p.parts
    }
    run_program(
        project,
        """
import sys, os, pkgutil, sqlite3, logging
from pathlib import Path
import httpx
import dotenv
root = Path.cwd()
private = [root / '.env', root / 'trakt_tokens.json', root / 'data']
def check_path(value):
    if not isinstance(value, (str, bytes, os.PathLike)):
        return
    p = Path(os.fsdecode(value)).absolute()
    if any(p == target or p.is_relative_to(target) for target in private):
        raise AssertionError('Import accessed private source state')
def audit(event, args):
    if event in {'open', 'os.mkdir', 'os.listdir', 'os.scandir', 'sqlite3.connect'}:
        check_path(args[0])
sys.addaudithook(audit)
def no_resource(*args, **kwargs):
    raise AssertionError('Import constructed a runtime resource or loaded dotenv')
httpx.AsyncClient.__init__ = no_resource
dotenv.load_dotenv = no_resource
before_env = dict(os.environ)
before_handlers = list(logging.getLogger().handlers)
import app
for entry in pkgutil.walk_packages(app.__path__, 'app.'):
    if entry.name != 'app.main':
        __import__(entry.name)
import auth
from app.config import Config
assert Config.TRAKT_CLIENT_ID == 'ambient-sentinel'
assert not Config._dotenv_initialized
assert 'app.main' not in sys.modules
assert dict(os.environ) == before_env
assert logging.getLogger().handlers == before_handlers
for name, module in list(sys.modules.items()):
    if name.startswith('app.') and '_legacy_default' in vars(module):
        assert module._legacy_default.cache_info().currsize == 0, name
""",
    )
    for relative, content in before.items():
        assert (project / relative).read_bytes() == content
    assert {p.name for p in (project / "data").iterdir()} == {"settings.json", "cowatch_shows.json"}


def test_complete_explicit_app_never_loads_default_environment_or_source_storage(tmp_path):
    project = copy_application(tmp_path)
    run_program(
        project,
        """
import asyncio, os, sys, socket
from pathlib import Path
root = Path.cwd()
private = [root / '.env', root / 'trakt_tokens.json', root / 'data']
def audit(event, args):
    if event in {'open', 'os.mkdir', 'os.listdir', 'os.scandir', 'sqlite3.connect'}:
        value = args[0]
        if isinstance(value, (str, bytes, os.PathLike)):
            p = Path(os.fsdecode(value)).absolute()
            assert not any(p == target or p.is_relative_to(target) for target in private), 'Default state accessed'
sys.addaudithook(audit)
def no_network(*args, **kwargs):
    raise AssertionError('Unexpected external networking')
socket.socket.connect = no_network
socket.getaddrinfo = no_network
from app.application import create_production_app
from app.config import Config
class OwnedConfig(Config):
    TRAKT_CLIENT_ID = ''
    WEBHOOK_SECRET = ''
for name, value in vars(Config).items():
    if isinstance(value, Path) and value.is_relative_to(root):
        setattr(OwnedConfig, name, root / 'owned' / value.relative_to(root))
before_env = dict(os.environ)
app = create_production_app(OwnedConfig, version='3.5.0')
assert app.state.runtime.queue_mgr.get_pending_count() == 0
assert not app.state.runtime.trakt.is_authenticated()
assert not app.state.runtime.settings_mgr.is_server_enabled('plex')
assert app.state.runtime.household_mgr.get_shows() == []
assert not Config._dotenv_initialized
assert 'app.main' not in sys.modules
assert dict(os.environ) == before_env
for name, module in list(sys.modules.items()):
    if name.startswith('app.') and '_legacy_default' in vars(module):
        assert module._legacy_default.cache_info().currsize == 0, name
asyncio.run(app.state.runtime.aclose())
""",
    )
    assert json.loads((project / "trakt_tokens.json").read_text())["access_token"] == "source-token-sentinel"
    assert {p.name for p in (project / "data").iterdir()} == {"settings.json", "cowatch_shows.json"}


def test_default_loading_is_explicit_preserves_environment_precedence_and_legacy_identity(tmp_path):
    project = copy_application(tmp_path)
    run_program(
        project,
        """
import os, asyncio
from pathlib import Path
from app.config import Config
assert not Config._dotenv_initialized
assert Config.TRAKT_CLIENT_ID == 'ambient-sentinel'
os.environ.pop('TRAKT_CLIENT_ID')
os.environ.pop('WEBHOOK_SECRET')
Config.load_environment()
assert Config.TRAKT_CLIENT_ID == Config.WEBHOOK_SECRET == 'dotenv-sentinel'
assert Config._dotenv_initialized
Config.WEBHOOK_SECRET = 'live-value'
Config.ensure_environment()
assert Config.WEBHOOK_SECRET == 'live-value'
from app.services.settings_manager import settings_mgr
assert Config.WEBHOOK_SECRET == 'live-value'
from app.main import runtime
from app.services import settings_manager, cowatch_manager, household_manager, notifier, log_manager, user_manager
assert settings_manager.settings_mgr is runtime.settings_mgr
assert cowatch_manager.cowatch_mgr is household_manager.household_mgr is runtime.household_mgr
assert notifier.notifier is runtime.notifier
assert log_manager.log_mgr is runtime.log_mgr
from app.composition import build_services
class OtherConfig(Config):
    pass
for name, value in vars(Config).items():
    if isinstance(value, Path) and value.is_relative_to(Path.cwd()):
        setattr(OtherConfig, name, Path.cwd() / 'other' / value.relative_to(Path.cwd()))
other = build_services(OtherConfig)
assert user_manager.user_mgr is runtime.user_mgr
assert settings_manager.settings_mgr is runtime.settings_mgr
assert other.users is not runtime.user_mgr
asyncio.run(other.aclose())
asyncio.run(runtime.aclose())
""",
    )
