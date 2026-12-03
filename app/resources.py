"""Rollback synchronous resources until construction transfers their ownership."""

import logging
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager


@contextmanager
def construction_scope() -> Iterator[ExitStack]:
    """Release registered resources on failure, preserving the original error.

    Successful construction transfers cleanup to the completed object's lifecycle.
    Async clients and tasks must be started only after synchronous construction.
    """
    resources = ExitStack()
    try:
        yield resources
    except BaseException:
        try:
            resources.close()
        except BaseException:
            # Cleanup must not replace the construction error or disclose private
            # configuration embedded in an exception message.
            logging.getLogger(__name__).error("Resource cleanup failed during construction rollback")
        raise
    else:
        resources.pop_all()
