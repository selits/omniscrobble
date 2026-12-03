"""Isolate legacy import-time state before any test module imports the app."""

from __future__ import annotations

import ast
import importlib
import ipaddress
import random
import socket
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import dotenv
import pytest
import pytest_asyncio


@dataclass
class TestRuntime:
    directory: tempfile.TemporaryDirectory[str]
    patch: pytest.MonkeyPatch
    blocked_connections: int = 0
    version: str = ""


_RUNTIME = pytest.StashKey[TestRuntime]()


def _check_address(address: Any) -> None:
    host = address[0] if isinstance(address, tuple) else address
    if host is None:
        return
    if isinstance(host, bytes):
        host = host.decode("ascii")
    if host == "localhost":
        return
    try:
        if ipaddress.ip_address(host).is_loopback:
            return
    except ValueError:
        pass
    raise RuntimeError("External networking is disabled in tests; inject a mock transport")


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--test-order-seed", type=int, default=None, help="Shuffle all collected cases reproducibly")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    seed = config.getoption("--test-order-seed")
    if seed is not None:
        random.Random(seed).shuffle(items)


def pytest_configure(config: pytest.Config) -> None:
    if "app.config" in sys.modules or "app.main" in sys.modules:
        raise pytest.UsageError("Application imported before test isolation; run pytest in a fresh process")
    runtime = TestRuntime(tempfile.TemporaryDirectory(prefix="omniscrobble-pytest-"), pytest.MonkeyPatch())
    config.stash[_RUNTIME] = runtime
    patch = runtime.patch
    source_root = Path(__file__).resolve().parents[1]
    tree = ast.parse((source_root / "app" / "config.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "getenv"
            and node.args
            and isinstance(node.args[0], ast.Constant)
            and isinstance(node.args[0].value, str)
        ):
            patch.delenv(node.args[0].value, raising=False)
    patch.setenv("PYTHON_DOTENV_DISABLED", "1")
    patch.setattr(dotenv, "load_dotenv", lambda *args, **kwargs: False)
    configuration = importlib.import_module("app.config").Config
    isolated_root = Path(runtime.directory.name)
    for name, value in tuple(vars(configuration).items()):
        if isinstance(value, Path) and value.is_relative_to(source_root):
            patch.setattr(configuration, name, isolated_root / value.relative_to(source_root))

    entrypoint = ast.parse((source_root / "app" / "main.py").read_text(encoding="utf-8"))
    runtime.version = next(
        ast.literal_eval(node.value)
        for node in entrypoint.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "APP_VERSION" for target in node.targets)
    )

    connect, connect_ex, getaddrinfo = socket.socket.connect, socket.socket.connect_ex, socket.getaddrinfo

    def checked(address: Any) -> None:
        try:
            _check_address(address)
        except RuntimeError:
            runtime.blocked_connections += 1
            raise

    def guarded_connect(client: socket.socket, address: Any) -> None:
        if client.family in (socket.AF_INET, socket.AF_INET6):
            checked(address)
        return connect(client, address)

    def guarded_connect_ex(client: socket.socket, address: Any) -> int:
        if client.family in (socket.AF_INET, socket.AF_INET6):
            checked(address)
        return connect_ex(client, address)

    def guarded_getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        checked(host)
        return getaddrinfo(host, *args, **kwargs)

    patch.setattr(socket.socket, "connect", guarded_connect)
    patch.setattr(socket.socket, "connect_ex", guarded_connect_ex)
    patch.setattr(socket, "getaddrinfo", guarded_getaddrinfo)


@pytest.fixture(autouse=True)
def _no_unmocked_network(request: pytest.FixtureRequest):
    runtime = request.config.stash[_RUNTIME]
    count = runtime.blocked_connections
    yield
    assert runtime.blocked_connections == count, "An outbound call was attempted without a mock transport"


@pytest_asyncio.fixture
async def runtime(tmp_path: Path, request: pytest.FixtureRequest):
    """Own a complete app, its configuration, storage, clients and tasks per test."""
    from copy import deepcopy

    from app.application import create_production_app
    from app.config import Config

    values = {name: deepcopy(value) for name, value in vars(Config).items() if name.isupper()}
    for name, value in values.items():
        if isinstance(value, Path) and value.is_relative_to(Config.BASE_DIR):
            values[name] = tmp_path / "runtime" / value.relative_to(Config.BASE_DIR)
    configuration = type("TestConfig", (Config,), values)
    # Existing endpoint tests exercise local legacy behavior; production defaults
    # remain fail-closed unless this compatibility switch is explicitly enabled.
    configuration.ALLOW_OPEN_ADMIN = True
    configuration.ALLOW_QUERY_ADMIN_TOKEN = True
    owner = create_production_app(configuration, version=request.config.stash[_RUNTIME].version).state.runtime
    try:
        yield owner
    finally:
        await owner.aclose()


@pytest.fixture
def isolated_settings(runtime):
    """Expose this test's owned settings without patching consumers or globals."""
    return runtime.settings_mgr


@pytest.fixture
def offline_anime_resolution(monkeypatch: pytest.MonkeyPatch, runtime):
    """Mock incidental metadata lookup in tests whose subject is another workflow."""
    from app.services.anime_resolver import AnimeResolver

    resolver = AsyncMock(return_value=None)
    monkeypatch.setattr(AnimeResolver, "resolve", resolver)
    monkeypatch.setattr(runtime.anime_resolver, "resolve", resolver)
    return resolver


@pytest.fixture
def offline_tracker_profile(monkeypatch: pytest.MonkeyPatch, runtime):
    """Avoid incidental profile requests in manual-scrobble workflow tests."""
    profile = AsyncMock(return_value=None)
    monkeypatch.setattr(runtime.trakt, "get_user_settings", profile)
    return profile


def pytest_unconfigure(config: pytest.Config) -> None:
    runtime = config.stash.get(_RUNTIME, None)
    if runtime is None:
        return
    main = getattr(sys.modules.get("app.main"), "runtime", None)
    if main is not None:
        main.log_mgr.close()
    runtime.patch.undo()
    runtime.directory.cleanup()
