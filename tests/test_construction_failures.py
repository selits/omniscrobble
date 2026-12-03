"""Failed assembly must release its resources and preserve another app's owner."""

import asyncio
import logging
import os
from unittest.mock import Mock

import httpx
import pytest

from app.application import create_production_app
from app.composition import build_services
from app.resources import construction_scope
from tests.test_composition import owned_config


@pytest.mark.parametrize("client_name", ["simkl", "anilist", "mal"])
@pytest.mark.asyncio
async def test_tracker_sessions_are_lazy_reused_and_respect_external_ownership(tmp_path, client_name):
    services = build_services(owned_config(tmp_path))
    try:
        tracker = getattr(services.trackers, client_name)
        assert tracker._client is None
        await tracker.close()
        assert tracker._client is None
        session = tracker.get_client()
        assert tracker.get_client() is session
        await tracker.close()
        assert session.is_closed
        # Injected sessions belong to their caller, including when the graph closes.
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(200))) as external:
            tracker._client = external
            tracker._external_client = True
            await services.aclose()
            assert tracker.get_client() is external
            assert not external.is_closed
        replacement = tracker.get_client()
        assert replacement is not external
        await tracker.close()
        assert replacement.is_closed
    finally:
        await services.aclose()


@pytest.mark.parametrize("complete_app", [False, True])
@pytest.mark.asyncio
async def test_synchronous_construction_and_unused_shutdown_never_create_http_sessions(
    tmp_path, monkeypatch, complete_app
):
    forbidden = Mock(side_effect=AssertionError("Construction created an HTTP session"))
    monkeypatch.setattr(httpx, "AsyncClient", forbidden)
    config = owned_config(tmp_path)
    if complete_app:
        runtime = create_production_app(config, version="3.5.0").state.runtime
        await runtime.aclose()
    else:
        await build_services(config).aclose()
    forbidden.assert_not_called()


def capture_logs(monkeypatch):
    from app.services import log_manager

    created = []
    original = log_manager.LogManager

    def construct(*args, **kwargs):
        instance = original(*args, **kwargs)
        created.append(instance)
        return instance

    monkeypatch.setattr(log_manager, "LogManager", construct)
    return created


@pytest.mark.parametrize("phase", ["late_service", "graph", "runtime_clock", "routes"])
def test_failed_owned_construction_closes_archive_and_preserves_original_error(tmp_path, monkeypatch, phase):
    import app.composition as composition
    import app.runtime as runtime_module
    from app.services import analytics_manager

    created = capture_logs(monkeypatch)
    original = RuntimeError("original construction failure")
    failure = Mock(side_effect=original)
    handlers = list(logging.getLogger().handlers)
    access_filters = list(logging.getLogger("uvicorn.access").filters)
    monkeypatch.setattr(httpx, "AsyncClient", Mock(side_effect=AssertionError("Eager HTTP session")))
    config = owned_config(tmp_path)
    if phase == "late_service":
        monkeypatch.setattr(analytics_manager, "AnalyticsManager", failure)
    elif phase == "graph":
        monkeypatch.setattr(composition, "ProductionServices", failure)
    elif phase == "routes":
        monkeypatch.setattr(runtime_module, "create_integrations_router", failure)
    with pytest.raises(RuntimeError) as caught:
        if phase in {"late_service", "graph"}:
            build_services(config)
        else:
            create_production_app(config, version="3.5.0", clock=failure if phase == "runtime_clock" else None)
    assert caught.value is original
    assert len(created) == 1
    assert created[0].archive_handler.stream is None
    assert created[0].handler._closed
    assert logging.getLogger().handlers == handlers
    assert logging.getLogger("uvicorn.access").filters == access_filters


@pytest.mark.parametrize("phase", ["routes", "archive"])
@pytest.mark.asyncio
async def test_failed_controller_preserves_injected_graph_and_running_app(tmp_path, monkeypatch, phase):
    import app.runtime as runtime_module

    healthy = create_production_app(owned_config(tmp_path / "healthy"), version="3.5.0").state.runtime
    supplied = build_services(owned_config(tmp_path / "supplied"))
    healthy_session = healthy.simkl.get_client()
    supplied_session = supplied.trackers.simkl.get_client()
    worker = healthy.create_task(asyncio.Event().wait())
    supplied_worker = asyncio.create_task(asyncio.Event().wait())
    supplied.worker_tasks["caller"] = supplied_worker
    activity = supplied.activity
    cross_factory = supplied.cross_sync.task_factory
    tracker_factory = supplied.multi_tracker.task_factory
    archive_limits = supplied.logs.get_archive_settings()
    original = RuntimeError("controller assembly failed")

    def archive_failure(**kwargs):
        supplied.logs.archive_handler.maxBytes = 1
        supplied.logs.archive_handler.backupCount = 0
        raise original

    try:
        with monkeypatch.context() as patch:
            if phase == "routes":
                patch.setattr(runtime_module, "create_integrations_router", Mock(side_effect=original))
            else:
                patch.setattr(supplied.logs, "reconfigure_archive", archive_failure)
            with pytest.raises(RuntimeError) as caught:
                create_production_app(supplied.settings.config, supplied, version="3.5.0")
            assert caught.value is original
        assert supplied.logs.get_archive_settings() == archive_limits
        assert supplied.logs.archive_handler.stream is not None
        assert supplied.activity is activity
        assert supplied.cross_sync.task_factory is cross_factory
        assert supplied.multi_tracker.task_factory is tracker_factory
        assert not supplied_worker.done()
        assert not worker.done()
        assert not healthy_session.is_closed
        assert not supplied_session.is_closed
        with healthy.log_mgr.capture_context():
            logging.getLogger("construction-test").warning("Healthy app remains available")
        assert "Healthy app remains available" in "\n".join(healthy.log_mgr.get_buffer_logs())
        # The same supplied graph can be assembled and serve HTTP after the failure.
        recovered = create_production_app(supplied.settings.config, supplied, version="3.5.0")
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=recovered), base_url="http://testserver"
        ) as client:
            assert (await client.get("/health")).status_code == 200
        await recovered.state.runtime.aclose()
        assert supplied_session.is_closed
        assert supplied_worker.cancelled()
        assert not healthy_session.is_closed
    finally:
        await healthy.aclose()
        await supplied.aclose()


@pytest.mark.parametrize("attach", [False, True])
def test_partial_log_construction_closes_both_handlers_and_restores_logger_state(tmp_path, monkeypatch, attach):
    from app.services import log_manager

    handlers = []
    for name in ["RingBufferLogHandler", "PrivateRotatingFileHandler"]:
        original = getattr(log_manager, name)

        def capture(*args, factory=original, **kwargs):
            handler = factory(*args, **kwargs)
            handlers.append(handler)
            return handler

        monkeypatch.setattr(log_manager, name, capture)
    error = RuntimeError("redaction initialization failed")
    root = logging.getLogger()
    old_handlers, old_level = list(root.handlers), root.level
    access = logging.getLogger("uvicorn.access")
    old_filters = list(access.filters)
    original_filter = log_manager.SecretRedactionFilter

    def fail_filter(*args, **kwargs):
        # For attach=True, fail after both root handlers have been installed.
        if not args or not attach:
            raise error
        return original_filter(*args, **kwargs)

    monkeypatch.setattr(log_manager, "SecretRedactionFilter", fail_filter)
    with pytest.raises(RuntimeError) as caught:
        log_manager.LogManager(config=owned_config(tmp_path), attach=attach)
    assert caught.value is error
    assert len(handlers) == 2
    assert all(handler._closed for handler in handlers)
    assert handlers[1].stream is None
    assert root.handlers == old_handlers
    assert root.level == old_level
    assert access.filters == old_filters


def test_rollback_attempts_all_closes_and_keeps_primary_error_when_cleanup_fails(caplog):
    error = ValueError("construction failed")
    closed = []

    def close():
        raise RuntimeError("private cleanup details must not be logged")

    with pytest.raises(ValueError) as caught:
        with construction_scope() as resources:
            resources.callback(closed.append, "first")
            resources.callback(close)
            resources.callback(closed.append, "last")
            raise error
    assert caught.value is error
    assert closed == ["last", "first"]
    assert "Resource cleanup failed during construction rollback" in caplog.text
    assert "private cleanup details" not in caplog.text


def test_log_stream_initialization_failure_releases_raw_descriptor(tmp_path, monkeypatch):
    from app.services import log_manager

    original_open = log_manager.io.open
    descriptors = []
    error = OSError("stream initialization failed")

    def fail_descriptor_open(file, *args, **kwargs):
        if isinstance(file, int):
            descriptors.append(file)
            raise error
        return original_open(file, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(log_manager.io, "open", fail_descriptor_open)
        with pytest.raises(OSError) as caught:
            log_manager.PrivateRotatingFileHandler(tmp_path / "test.log", encoding="utf-8")
    assert caught.value is error
    assert len(descriptors) == 1
    with pytest.raises(OSError):
        os.fstat(descriptors[0])


def test_log_cleanup_attempts_archive_close_even_if_buffer_close_fails(tmp_path, monkeypatch):
    from app.services.log_manager import LogManager

    manager = LogManager(config=owned_config(tmp_path), attach=False)
    close = manager.handler.close

    def fail_buffer_close():
        close()
        raise RuntimeError("buffer close failed")

    try:
        with monkeypatch.context() as patch:
            patch.setattr(manager.handler, "close", fail_buffer_close)
            with pytest.raises(RuntimeError, match="buffer close failed"):
                manager.close()
        assert manager.archive_handler.stream is None
        assert manager.handler not in logging.getLogger().handlers
        assert manager.archive_handler not in logging.getLogger().handlers
    finally:
        manager.close()
