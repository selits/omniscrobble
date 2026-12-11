"""Context identity for routing process logging to its owning application."""

from contextvars import ContextVar
from logging import DEBUG, ERROR, INFO, WARNING, Filter, LogRecord, getLevelName, getLogger
from typing import Protocol


class LogOwner(Protocol):
    def sanitize_line(self, line: str) -> str: ...


current_log_scope: ContextVar[LogOwner | None] = ContextVar("omniscrobble_log_scope", default=None)


class ApplicationLogFilter(Filter):
    def __init__(self, owner: LogOwner):
        super().__init__()
        self.owner = owner

    def filter(self, record: LogRecord) -> bool:
        return current_log_scope.get() is self.owner


_OUTBOUND_REQUEST_TEMPLATE = 'HTTP Request: %s %s "%s %d %s"'
_ACCESS_REQUEST_TEMPLATE = '%s - "%s %s HTTP/%s" %d'
_HTTP_METHODS = frozenset({"CONNECT", "DELETE", "GET", "HEAD", "OPTIONS", "PATCH", "POST", "PUT", "TRACE"})


class ScopedHttpRequestPolicy(Filter):
    """Classify library request records only while an Omniscrobble app owns the logging scope."""

    def filter(self, record: LogRecord) -> bool:
        if current_log_scope.get() is None or record.levelno != INFO:
            return True
        args = record.args
        if not isinstance(args, tuple) or len(args) != 5:
            return True
        outbound = record.name == "httpx" and record.msg == _OUTBOUND_REQUEST_TEMPLATE
        if outbound:
            status = args[3]
        elif record.name == "uvicorn.access" and record.msg == _ACCESS_REQUEST_TEMPLATE:
            status = args[4]
        else:
            return True
        if type(status) is not int or not 100 <= status <= 599:
            return True

        if status < 400:
            if not getLogger(record.name).isEnabledFor(DEBUG):
                return False
            level = DEBUG
        else:
            level = ERROR if status >= 500 else WARNING
        record.levelno = level
        record.levelname = getLevelName(level)

        if outbound:
            method = args[0]
            record.msg = "Outbound HTTP %s returned %d"
            record.args = (method if isinstance(method, str) and method in _HTTP_METHODS else "request", status)
        return True


_HTTP_REQUEST_POLICY = ScopedHttpRequestPolicy()


def install_http_request_policy() -> None:
    """Reuse the process filters across independent application scopes."""
    install_access_redaction()
    for name in ("httpx", "uvicorn.access"):
        getLogger(name).addFilter(_HTTP_REQUEST_POLICY)


def install_access_redaction() -> None:
    """Install one stateless filter, using the request's owner when available."""
    import logging

    from app.services.log_manager import SecretRedactionFilter

    class ScopedAccessRedaction(SecretRedactionFilter):
        _omniscrobble_access_redaction = True

        def filter(self, record: LogRecord) -> bool:
            owner = current_log_scope.get()
            if owner is not None:
                return SecretRedactionFilter(owner.sanitize_line).filter(record)
            return super().filter(record)

    logger = logging.getLogger("uvicorn.access")
    if not any(getattr(item, "_omniscrobble_access_redaction", False) for item in logger.filters):
        redaction = ScopedAccessRedaction()
        logger.addFilter(redaction)
