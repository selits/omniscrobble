"""Regression tests for application log selection and credential redaction."""

import io
import json
import logging
import os
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from uvicorn.logging import AccessFormatter

from app.config import Config
from app.services import log_manager as log_manager_module
from app.services.log_manager import LogManager, RingBufferLogHandler, SecretRedactionFilter


def make_log_manager() -> LogManager:
    """Build a manager without attaching another handler to the process root logger."""
    manager = LogManager.__new__(LogManager)
    manager.handler = RingBufferLogHandler(capacity=20)
    manager.handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
    return manager


def test_archive_pruning_waits_for_saved_limits_on_startup(tmp_path, monkeypatch):
    """Do not prune archives using environment defaults before saved settings load."""
    monkeypatch.setattr(Config, "BASE_DIR", tmp_path)
    monkeypatch.setattr(Config, "LOG_ARCHIVE_MAX_BYTES", 1_048_576)
    monkeypatch.setattr(Config, "LOG_ARCHIVE_BACKUP_COUNT", 1)
    log_dir = tmp_path / "data" / "logs"
    log_dir.mkdir(parents=True)
    for index in range(1, 4):
        archive = log_dir / f"omniscrobble.log.{index}"
        archive.write_text(f"archive {index}", encoding="utf-8")
        os.utime(archive, (index, index))

    manager = LogManager()
    root = logging.getLogger()
    try:
        assert len(list(log_dir.glob("omniscrobble.log.*"))) == 3

        manager.reconfigure_archive(max_bytes=1_048_576, backup_count=2)

        archives = sorted(path.name for path in log_dir.glob("omniscrobble.log.*"))
        assert archives == ["omniscrobble.log.2", "omniscrobble.log.3"]
    finally:
        root.removeHandler(manager.handler)
        root.removeHandler(manager.archive_handler)
        manager.handler.close()
        manager.archive_handler.close()


@pytest.mark.asyncio
async def test_auto_log_source_prefers_in_process_application_logs(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = make_log_manager()
    manager.handler.emit(logging.LogRecord("sync", logging.INFO, __file__, 1, "Partner sync delivered", (), None))
    journal = AsyncMock()
    monkeypatch.setattr(log_manager_module.shutil, "which", lambda _name: "/usr/bin/journalctl")
    monkeypatch.setattr(log_manager_module.asyncio, "create_subprocess_exec", journal)

    result = await manager.get_logs(source="auto")

    assert result["source"] == "app_buffer"
    assert "Partner sync delivered" in result["lines"][0]
    journal.assert_not_awaited()


@pytest.mark.asyncio
async def test_journal_fallback_checks_current_systemd_unit(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = make_log_manager()
    process = MagicMock(returncode=0)
    payload = {
        "MESSAGE": "service log",
        "PRIORITY": "3",
        "SYSLOG_IDENTIFIER": "omniscrobble",
        "__REALTIME_TIMESTAMP": "1791680400000000",
    }
    excluded = {
        **payload,
        "MESSAGE": (
            "2026-10-10 09:00:00,001 [INFO] plex_trakt_scrobbler: "
            "Rules filter: bypassing event 'media.scrobble' for 'Excluded journal title' (minimum duration)"
        ),
    }
    protected = {**payload, "MESSAGE": "Protected journal record", "__REALTIME_TIMESTAMP": "1791680401000000"}
    monkeypatch.setattr(
        manager, "_log_disclosure", lambda: lambda timestamp: timestamp == "2026-10-11T01:00:00+00:00", raising=False
    )
    stdout = "\n".join(json.dumps(record) for record in (excluded, protected, payload)).encode()
    process.communicate = AsyncMock(return_value=(stdout, b""))
    create_process = AsyncMock(return_value=process)
    monkeypatch.setattr(log_manager_module.shutil, "which", lambda _name: "/usr/bin/journalctl")
    monkeypatch.setattr(log_manager_module.asyncio, "create_subprocess_exec", create_process)

    result = await manager.get_logs(source="journalctl")

    assert result["source"] == "journalctl"
    assert len(result["entries"]) == 1
    assert result["entries"][0]["level"] == "ERROR"
    assert result["entries"][0]["name"] == "omniscrobble"
    assert result["entries"][0]["message"] == "service log"
    assert result["lines"] == [result["entries"][0]["line"]]
    assert create_process.await_args.args[:4] == ("journalctl", "--user", "-u", "omniscrobble.service")
    assert "--output=json" in create_process.await_args.args


def test_outbound_http_log_keeps_status_and_hides_provider_url() -> None:
    line = 'HTTP Request: POST https://discord.example.invalid/hooks/sample "HTTP/1.1 204 No Content"'
    manager = make_log_manager()
    assert manager.sanitize_line(line) == 'HTTP Request: POST [redacted URL] "HTTP/1.1 204 No Content"'


def test_uvicorn_access_log_filter_redacts_query_credentials(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Config, "WEBHOOK_SECRET", "private-secret")
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        "request: %s",
        ("GET /api/backup?token=private-secret&passphrase=fixture%20archive&source=dashboard HTTP/1.1",),
        None,
    )

    assert SecretRedactionFilter().filter(record)
    assert "private-secret" not in record.getMessage()
    assert "token=●●●●●●●●" in record.getMessage()
    assert "passphrase=●●●●●●●●&source=dashboard" in record.getMessage()
    assert "fixture%20archive" not in record.getMessage()


@pytest.mark.parametrize("logger_name", ["omniscrobble.log-test", "uvicorn.error"])
def test_scoped_output_redacts_messages_and_tracebacks(tmp_path, logger_name):
    class ScopedConfig(Config):
        BASE_DIR = tmp_path
        WEBHOOK_SECRET = "scoped-webhook-secret"

    manager = LogManager(config=ScopedConfig, attach=False)
    logger = logging.getLogger(logger_name)
    console = io.StringIO()
    handler = logging.StreamHandler(console)
    output_logger = logger if logger_name == "uvicorn.error" else logging.getLogger()
    output_logger.addHandler(handler)
    try:
        with manager.capture_context():
            try:
                raise ValueError(
                    "failed at /webhook?token=query-credential&source=plex "
                    "{'refresh_token': 'OAuth fixture', 'X-Api-Key': 'fixture-arr-key'} "
                    "https://api.telegram.org/botfixture-bot-secret/sendMessage "
                    "https://discord.com/api/webhooks/000/fixture-hook-secret"
                )
            except ValueError:
                logger.exception("Delivery failed for %s with Bearer %s", "scoped-webhook-secret", "api-credential")

        outputs = [console.getvalue()]
        if logger_name != "uvicorn.error":
            outputs.append((tmp_path / "data" / "logs" / "omniscrobble.log").read_text(encoding="utf-8"))
            outputs.append("\n".join(manager.get_buffer_logs()))
        credentials = (
            "scoped-webhook-secret",
            "api-credential",
            "query-credential",
            "OAuth fixture",
            "fixture-arr-key",
            "fixture-bot-secret",
            "fixture-hook-secret",
        )
        for output in outputs:
            assert "Delivery failed" in output
            assert "ValueError: failed at /webhook?token=●●●●●●●●&source=plex" in output
            assert all(secret not in output for secret in credentials)
    finally:
        output_logger.removeHandler(handler)
        handler.close()
        manager.close()


@pytest.mark.parametrize("level", [logging.INFO, logging.DEBUG])
@pytest.mark.asyncio
async def test_scoped_http_logging_keeps_failures_and_debug_access(tmp_path, caplog, level):
    class ScopedConfig(Config):
        BASE_DIR = tmp_path
        WEBHOOK_SECRET = "fixture-webhook-secret"

    manager = LogManager(config=ScopedConfig, attach=False)
    access_logger = logging.getLogger("uvicorn.access")
    stream = io.StringIO()
    access_handler = logging.StreamHandler(stream)
    access_handler.setFormatter(
        AccessFormatter('%(levelname)s %(client_addr)s - "%(request_line)s" %(status_code)s', use_colors=False)
    )
    access_logger.addHandler(access_handler)
    caplog.set_level(level, logger="httpx")
    caplog.set_level(level, logger="uvicorn.access")
    status_codes = iter((200, 302, 429, 503, 200))
    transport = httpx.MockTransport(lambda _: httpx.Response(next(status_codes)))

    def access(status):
        access_logger.info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1:1234",
            "POST",
            "/webhook?token=fixture-webhook-secret&source=plex",
            "1.1",
            status,
        )

    try:
        async with httpx.AsyncClient(transport=transport) as client:
            with manager.capture_context():
                for _ in range(4):
                    await client.get("https://fixture-provider.invalid/resource?key=upstream-private-value")
                for status in (204, 307, 401, 500):
                    access(status)
            await client.get("https://fixture-unscoped.invalid/ordinary")
            access(201)

        expected = [
            ("httpx", "WARNING", "Outbound HTTP GET returned 429"),
            ("httpx", "ERROR", "Outbound HTTP GET returned 503"),
            ("uvicorn.access", "WARNING", '127.0.0.1:1234 - "POST /webhook?token=●●●●●●●●&source=plex HTTP/1.1" 401'),
            ("uvicorn.access", "ERROR", '127.0.0.1:1234 - "POST /webhook?token=●●●●●●●●&source=plex HTTP/1.1" 500'),
        ]
        if level == logging.DEBUG:
            expected[0:0] = [
                ("httpx", "DEBUG", "Outbound HTTP GET returned 200"),
                ("httpx", "DEBUG", "Outbound HTTP GET returned 302"),
            ]
            expected[4:4] = [
                ("uvicorn.access", "DEBUG", '127.0.0.1:1234 - "POST /webhook?token=●●●●●●●●&source=plex HTTP/1.1" 204'),
                ("uvicorn.access", "DEBUG", '127.0.0.1:1234 - "POST /webhook?token=●●●●●●●●&source=plex HTTP/1.1" 307'),
            ]
        entries = manager.get_buffer_entries(30)
        assert [(entry["name"], entry["level"], entry["message"]) for entry in entries] == expected
        archive = (tmp_path / "data" / "logs" / "omniscrobble.log").read_text(encoding="utf-8")
        for output in (archive, caplog.text, stream.getvalue()):
            for private in ("fixture-webhook-secret", "fixture-provider.invalid", "upstream-private-value"):
                assert private not in output
        assert "INFO" in stream.getvalue() and "201 Created" in stream.getvalue()
        assert "WARNING" in stream.getvalue() and "401 Unauthorized" in stream.getvalue()
        assert "ERROR" in stream.getvalue() and "500 Internal Server Error" in stream.getvalue()
        assert any(r.name == "httpx" and r.levelno == logging.INFO and "200 OK" in r.message for r in caplog.records)
        assert ("DEBUG" in stream.getvalue()) is (level == logging.DEBUG)
    finally:
        access_logger.removeHandler(access_handler)
        access_handler.close()
        manager.close()


@pytest.mark.parametrize("path", ["/health", "/webhook?token=private-secret&source=plex"])
def test_redacted_access_record_remains_compatible_with_uvicorn(monkeypatch, path):
    monkeypatch.setattr(Config, "WEBHOOK_SECRET", "private-secret")
    record = logging.LogRecord(
        "uvicorn.access",
        logging.INFO,
        __file__,
        1,
        '%s - "%s %s HTTP/%s" %d',
        ("127.0.0.1:1234", "POST", path, "1.1", 200),
        None,
    )
    formatter = AccessFormatter(
        '%(client_addr)s - "%(request_line)s" %(status_code)s',
        use_colors=False,
    )
    assert SecretRedactionFilter().filter(record)
    rendered = formatter.format(record)
    assert "POST " in rendered and "200 OK" in rendered
    assert "private-secret" not in rendered
    assert "private-secret" not in record.getMessage()
    if "token=" in path:
        assert "token=●●●●●●●●&source=plex" in rendered


@pytest.mark.parametrize(
    "line",
    [
        "Provider error at https://example.invalid/account?session_id=fixture-session&source=tmdb",
        'TMDb detail: {"session_id": "fixture-session"}',
    ],
)
def test_tmdb_session_id_is_redacted(line: str) -> None:
    cleaned = make_log_manager().sanitize_line(line)
    assert "session_id" in cleaned
    assert "fixture-session" not in cleaned
