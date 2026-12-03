"""Context identity for routing process logging to its owning application."""

from contextvars import ContextVar
from logging import Filter, LogRecord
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
