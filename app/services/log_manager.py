import asyncio
import datetime
import io
import json
import logging
import logging.handlers
import os
import re
import shutil
import time
from collections import deque
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any, Callable

from app.config import Config
from app.resources import construction_scope
from app.services.log_context import ApplicationLogFilter, current_log_scope, install_http_request_policy
from app.services.retained_activity import LogTimeFilter, is_excluded_activity_log

_OUTBOUND_REQUEST_URL_RE = re.compile(r'(\bHTTP Request: [A-Z]+ )https?://[^\s"]+')
_CREDENTIAL_URL_PATH_RE = re.compile(
    r"""(https?://(?:api\.telegram\.org/bot|(?:[a-z0-9-]+\.)?discord(?:app)?\.com/api/"""
    r"""(?:v\d+/)?webhooks/[^/\s"'?#]+/))[^/\s"'?#]+""",
    re.IGNORECASE,
)
_URL_CREDENTIAL_RE = re.compile(
    r"([?&](?:token|access_?token|refresh_?token|api[-_]?key|apikey|client_secret|session_id|"
    r"password|passphrase|x-plex-token|x-emby-token|x-auth-token|device_code|user_code|code)=)[^&#\s\"']+",
    re.IGNORECASE,
)
_STRUCTURED_CREDENTIAL_RE = re.compile(
    r"""(\b(?:x-webhook-secret|x-backup-passphrase|x-plex-token|x-emby-token|x-mediabrowser-token|"""
    r"""x-api-key|api[-_]?key|access_token|refresh_token|client_secret|session_id|passphrase|password|"""
    r"""token|device_code|user_code|admin_token|dashboard_session|csrf_token)["']?\s*[:=]\s*)"""
    r"""(?:"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|[^\s,;&}\]]+)""",
    re.IGNORECASE,
)
_BEARER_TOKEN_PATTERN = r"[a-zA-Z0-9._~+/\-]+=*"
_BEARER_TOKEN_RE = re.compile(r"(Bearer\s+)" + _BEARER_TOKEN_PATTERN, flags=re.IGNORECASE)
_AUTHORIZATION_BEARER_RE = re.compile(
    r"(\bAuthorization\s*[:=]\s*Bearer\s+)" + _BEARER_TOKEN_PATTERN, flags=re.IGNORECASE
)
_JOURNAL_LEVELS = {
    "0": "EMERGENCY",
    "1": "ALERT",
    "2": "CRITICAL",
    "3": "ERROR",
    "4": "WARNING",
    "5": "NOTICE",
    "6": "INFO",
    "7": "DEBUG",
}


def sanitize_credentials(line: str, *, redact_bare_bearer: bool = True) -> str:
    """Redact credential patterns and the default app's webhook secret."""
    if not line:
        return ""
    sanitized = _OUTBOUND_REQUEST_URL_RE.sub(r"\1[redacted URL]", line)
    sanitized = _CREDENTIAL_URL_PATH_RE.sub(r"\1●●●●●●●●", sanitized)
    sanitized = _URL_CREDENTIAL_RE.sub(r"\1●●●●●●●●", sanitized)
    sanitized = _STRUCTURED_CREDENTIAL_RE.sub(r"\1●●●●●●●●", sanitized)
    bearer_pattern = _BEARER_TOKEN_RE if redact_bare_bearer else _AUTHORIZATION_BEARER_RE
    sanitized = bearer_pattern.sub(r"\1●●●●●●●●", sanitized)
    if Config.WEBHOOK_SECRET and Config.WEBHOOK_SECRET in sanitized:
        sanitized = sanitized.replace(Config.WEBHOOK_SECRET, "●●●●●●●●")
    return sanitized


def is_sensitive_key(key: Any) -> bool:
    """Identify field names used to carry credentials in diagnostic data."""
    normalized = str(key).lower().replace("-", "").replace("_", "")
    markers = (
        "token",
        "secret",
        "password",
        "passwd",
        "apikey",
        "credential",
        "cookie",
        "authorization",
        "authenticate",
        "oauth",
    )
    return normalized in {"auth", "authenticator"} or any(marker in normalized for marker in markers)


def sanitize_diagnostic_data(value: Any, sanitize_text: Callable[[str], str]) -> Any:
    """Copy JSON data, masking credential fields and redacting string values."""
    if isinstance(value, dict):
        return {
            key: "[REDACTED]" if is_sensitive_key(key) else sanitize_diagnostic_data(item, sanitize_text)
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [sanitize_diagnostic_data(item, sanitize_text) for item in value]
    if isinstance(value, str):
        return sanitize_text(value)
    return value


class RingBufferLogHandler(logging.Handler):
    """Logging handler that retains the latest N log records in an in-memory ring buffer."""

    def __init__(self, capacity: int = 1000, *, sanitize: Callable[[str], str] | None = None) -> None:
        super().__init__()
        self.sanitize = sanitize or sanitize_credentials
        self.buffer: deque[dict[str, Any]] = deque(maxlen=capacity)

    def emit(self, record: logging.LogRecord) -> None:
        try:
            msg = self.format(record)
            timestamp = datetime.datetime.fromtimestamp(record.created, datetime.timezone.utc).isoformat()
            message = self.sanitize(record.getMessage())
            self.buffer.append(
                {
                    "timestamp": timestamp,
                    "level": record.levelname,
                    "name": record.name,
                    "message": message,
                    "line": self.sanitize(msg),
                    "raw": self.sanitize(msg),
                }
            )
        except Exception:
            self.handleError(record)


class SecretRedactionFilter(logging.Filter):
    """Redact credentials in log messages and tracebacks before output."""

    def __init__(self, sanitize: Callable[[str], str] | None = None) -> None:
        super().__init__()
        self.sanitize = sanitize or sanitize_credentials

    def filter(self, record: logging.LogRecord) -> bool:
        # AccessFormatter unpacks these five values itself. Keep their types and
        # positions intact instead of replacing them with a formatted message.
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            record.args = tuple(self.sanitize(value) if isinstance(value, str) else value for value in record.args)
        else:
            record.msg = self.sanitize(record.getMessage())
            record.args = ()
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = self.sanitize(record.exc_text)
            # Keep the sanitized traceback and prevent a handler from rendering
            # the original exception a second time.
            record.exc_info = None
        if record.stack_info:
            record.stack_info = self.sanitize(record.stack_info)
        return True


def _sanitize_scoped_output(line: str) -> str:
    owner = current_log_scope.get()
    return owner.sanitize_line(line) if owner is not None else sanitize_credentials(line)


_OUTPUT_REDACTION = SecretRedactionFilter(_sanitize_scoped_output)


def _install_output_redaction() -> None:
    """Protect existing process outputs without retaining an app on shared handlers."""
    handlers = set(logging.getLogger().handlers)
    server_logger: logging.Logger | None = logging.getLogger("uvicorn.error")
    while server_logger is not None:
        handlers.update(server_logger.handlers)
        if not server_logger.propagate:
            break
        server_logger = server_logger.parent
    for handler in handlers:
        if not isinstance(handler, (RingBufferLogHandler, PrivateRotatingFileHandler)):
            handler.addFilter(_OUTPUT_REDACTION)


class PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """Rotating log output created with owner-only file permissions."""

    def _open(self) -> Any:
        with construction_scope() as resources:
            descriptor = os.open(
                self.baseFilename,
                os.O_APPEND | os.O_CREAT | os.O_WRONLY,
                0o600,
            )
            resources.callback(os.close, descriptor)
            return io.open(descriptor, mode=self.mode, encoding=self.encoding, errors=self.errors)


class LogManager:
    """Manages application log capture, systemd journalctl integration, and secret redaction."""

    def __init__(
        self,
        capacity: int = 1000,
        *,
        config: type[Config] = Config,
        attach: bool = True,
        log_disclosure: Callable[[], LogTimeFilter] | None = None,
    ):
        with construction_scope() as resources:
            self.config = config
            self.allow_journal = attach
            self._log_disclosure = log_disclosure
            self.handler = RingBufferLogHandler(capacity=capacity, sanitize=self.sanitize_line)
            resources.callback(self.handler.close)
            formatter = logging.Formatter(
                "%(asctime)sZ [%(levelname)s] %(name)s: %(message)s", datefmt="%Y-%m-%dT%H:%M:%S"
            )
            formatter.converter = time.gmtime
            self.handler.setFormatter(formatter)
            log_directory = self.config.BASE_DIR / "data" / "logs"
            log_directory.mkdir(parents=True, exist_ok=True, mode=0o700)
            try:
                os.chmod(log_directory, 0o700)
            except OSError:
                logging.getLogger(__name__).warning("Could not restrict permissions on log archive directory")
            archive_defaults = self.config.normalize_log_archive_settings(
                self.config.LOG_ARCHIVE_MAX_BYTES,
                self.config.LOG_ARCHIVE_BACKUP_COUNT,
            )
            archive_handler = PrivateRotatingFileHandler(
                log_directory / "omniscrobble.log",
                maxBytes=archive_defaults["max_bytes"],
                backupCount=archive_defaults["backup_count"],
                encoding="utf-8",
            )
            resources.callback(archive_handler.close)
            archive_handler.setFormatter(formatter)
            archive_handler.addFilter(SecretRedactionFilter(self.sanitize_line))
            self.archive_handler = archive_handler
            self._access_filter: SecretRedactionFilter | None = None
            # Attach to the root logger to capture all application & framework logs
            root_logger = logging.getLogger()
            if attach:
                root_logger.addHandler(self.handler)
                resources.callback(root_logger.removeHandler, self.handler)
                root_logger.addHandler(archive_handler)
                resources.callback(root_logger.removeHandler, archive_handler)
                if root_logger.level > logging.INFO:
                    resources.callback(root_logger.setLevel, root_logger.level)
                    root_logger.setLevel(logging.INFO)
                access_logger = logging.getLogger("uvicorn.access")
                access_filter = SecretRedactionFilter()
                access_logger.addFilter(access_filter)
                resources.callback(access_logger.removeFilter, access_filter)
                self._access_filter = access_filter
                _install_output_redaction()

    @contextmanager
    def capture_context(self) -> Iterator[None]:
        # Scoped handlers may coexist on the root logger; only their owner can
        # supply records. ContextVar propagation also covers child worker tasks.
        if not getattr(self, "_scoped", False):
            self._scoped = True
            install_http_request_policy()
            scope_filter = ApplicationLogFilter(self)
            self.handler.addFilter(scope_filter)
            # Reject records from other apps before applying this app's redaction.
            self.archive_handler.filters.insert(0, scope_filter)
        root = logging.getLogger()
        _install_output_redaction()
        root.addHandler(self.handler)
        root.addHandler(self.archive_handler)
        if root.level > logging.INFO:
            root.setLevel(logging.INFO)
        token = current_log_scope.set(self)
        try:
            yield
        finally:
            current_log_scope.reset(token)

    def close(self) -> None:
        with ExitStack() as resources:
            if self._access_filter is not None:
                resources.callback(logging.getLogger("uvicorn.access").removeFilter, self._access_filter)
            for handler in (self.handler, self.archive_handler):
                resources.callback(handler.close)
                resources.callback(logging.getLogger().removeHandler, handler)

    def sanitize_line(self, line: str, *, redact_bare_bearer: bool = True) -> str:
        """Mask secrets, tokens, and authorization headers from a log line."""
        sanitized = sanitize_credentials(line, redact_bare_bearer=redact_bare_bearer)
        secret = getattr(self, "config", Config).WEBHOOK_SECRET
        return sanitized.replace(secret, "●●●●●●●●") if secret else sanitized

    async def get_logs(self, lines: int = 150, source: str = "auto") -> dict[str, Any]:
        """Fetch sanitized logs from journalctl (if available) or fallback to in-memory buffer."""
        lines = max(10, min(lines, 500))
        if not getattr(self, "allow_journal", True) and source in ("auto", "journalctl"):
            # The process journal may contain another app's private records.
            return self._buffer_result(self.get_buffer_entries(lines))

        # Auto mode should show this process's application records first. Journald may
        # contain only Uvicorn access lines, which hides the sync diagnostics we need.
        if source == "auto":
            buffered = self.get_buffer_entries(lines)
            if buffered:
                return self._buffer_result(buffered)

        # Attempt journalctl read if requested or in auto mode
        if source in ("auto", "journalctl") and shutil.which("journalctl"):
            try:
                for unit in ("omniscrobble.service", "plex-trakt.service", "plex-trakt"):
                    proc = await asyncio.create_subprocess_exec(
                        "journalctl",
                        "--user",
                        "-u",
                        unit,
                        "-n",
                        str(lines),
                        "--no-pager",
                        "--utc",
                        "--output=json",
                        stdout=asyncio.subprocess.PIPE,
                        stderr=asyncio.subprocess.PIPE,
                    )
                    stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.5)
                    if proc.returncode == 0 and stdout:
                        raw_lines = stdout.decode("utf-8", errors="replace").splitlines()
                        if raw_lines:
                            permits_time = self._log_time_filter()
                            entries = []
                            for raw_line in raw_lines:
                                try:
                                    record = json.loads(raw_line)
                                except (TypeError, ValueError):
                                    record = {"MESSAGE": raw_line}
                                raw_timestamp = str(record.get("__REALTIME_TIMESTAMP", ""))
                                try:
                                    timestamp = datetime.datetime.fromtimestamp(
                                        int(raw_timestamp) / 1_000_000, datetime.timezone.utc
                                    ).isoformat()
                                except (TypeError, ValueError, OverflowError, OSError):
                                    timestamp = ""
                                level = _JOURNAL_LEVELS.get(str(record.get("PRIORITY", "")), "UNKNOWN")
                                name = str(
                                    record.get("SYSLOG_IDENTIFIER")
                                    or record.get("_SYSTEMD_UNIT")
                                    or record.get("_COMM")
                                    or ""
                                )
                                message = str(record.get("MESSAGE", ""))
                                if permits_time is not None and not permits_time(timestamp):
                                    continue
                                if is_excluded_activity_log(message):
                                    continue
                                message = self.sanitize_line(message)
                                prefix = f"{timestamp} " if timestamp else ""
                                rendered = self.sanitize_line(f"{prefix}[{level}] {name}: {message}")
                                entries.append(
                                    {
                                        "timestamp": timestamp,
                                        "level": level,
                                        "name": self.sanitize_line(name),
                                        "message": message,
                                        "line": self.sanitize_line(rendered),
                                    }
                                )
                            return {
                                "source": "journalctl",
                                "lines": [entry["line"] for entry in entries],
                                "entries": entries,
                            }
            except Exception:
                pass

        # In-memory buffer fallback
        return self._buffer_result(self.get_buffer_entries(lines))

    @staticmethod
    def _buffer_result(entries: list[dict[str, str]]) -> dict[str, Any]:
        return {"source": "app_buffer", "lines": [entry["line"] for entry in entries], "entries": entries}

    def _log_time_filter(self) -> LogTimeFilter | None:
        factory = getattr(self, "_log_disclosure", None)
        return factory() if factory is not None else None

    def get_buffer_logs(self, lines: int = 150) -> list[str]:
        """Return sanitized lines directly from the in-memory ring buffer."""
        return [entry["line"] for entry in self.get_buffer_entries(lines)]

    def get_buffer_entries(self, lines: int = 150) -> list[dict[str, str]]:
        """Return structured, sanitized log entries from the in-process buffer."""
        lines = max(10, min(lines, 500))
        permits_time = self._log_time_filter()
        buffer_list = [
            entry
            for entry in self.handler.buffer.copy()
            if (permits_time is None or permits_time(entry.get("timestamp")))
            and not is_excluded_activity_log(entry.get("message", ""))
        ][-lines:]
        return [
            {
                "timestamp": str(entry.get("timestamp", "")),
                "level": str(entry.get("level", "UNKNOWN")),
                "name": str(entry.get("name", "")),
                "message": self.sanitize_line(str(entry.get("message", ""))),
                "line": self.sanitize_line(str(entry.get("line", entry.get("raw", "")))),
            }
            for entry in buffer_list
        ]

    def get_archive_settings(self) -> dict[str, int]:
        handler = self.archive_handler
        max_bytes = int(handler.maxBytes)
        backup_count = int(handler.backupCount)
        return {
            "max_bytes": max_bytes,
            "backup_count": backup_count,
            "max_total_bytes": max_bytes * (backup_count + 1),
        }

    def _prune_archive_files(self) -> None:
        """Enforce both the configured rotation count and the aggregate disk cap."""
        handler = self.archive_handler
        directory = Path(os.path.dirname(handler.baseFilename))
        active_file = Path(handler.baseFilename)
        archives = sorted(
            (path for path in directory.glob("omniscrobble.log.*") if path.is_file() and not path.is_symlink()),
            key=lambda path: path.stat().st_mtime,
            reverse=True,
        )
        for stale_archive in archives[handler.backupCount :]:
            try:
                stale_archive.unlink()
            except OSError:
                logging.getLogger(__name__).warning("Could not remove an expired log archive")
        kept = archives[: handler.backupCount]
        try:
            total_bytes = active_file.stat().st_size if active_file.is_file() and not active_file.is_symlink() else 0
        except OSError:
            total_bytes = 0
        for archive in kept:
            try:
                total_bytes += archive.stat().st_size
            except OSError:
                continue
        max_total_bytes = handler.maxBytes * (handler.backupCount + 1)
        for stale_archive in reversed(kept):
            if total_bytes <= max_total_bytes:
                break
            try:
                size = stale_archive.stat().st_size
                stale_archive.unlink()
                total_bytes -= size
            except OSError:
                logging.getLogger(__name__).warning("Could not remove an oversized log archive")

    def reconfigure_archive(self, max_bytes: int, backup_count: int) -> dict[str, int]:
        """Apply validated archive limits and immediately prune excess rotations."""
        normalized = self.config.normalize_log_archive_settings(max_bytes, backup_count)
        max_bytes = normalized["max_bytes"]
        backup_count = normalized["backup_count"]
        handler = self.archive_handler
        if handler.lock is not None:
            with handler.lock:
                handler.maxBytes = max_bytes
                handler.backupCount = backup_count
                self._prune_archive_files()
        else:
            handler.maxBytes = max_bytes
            handler.backupCount = backup_count
            self._prune_archive_files()
        return self.get_archive_settings()


def __getattr__(name: str) -> Any:
    if name == "log_mgr":
        from app.main import runtime

        return runtime.log_mgr
    raise AttributeError(name)
