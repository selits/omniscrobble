"""Keep rejected persisted mutations out of live runtime state."""

from collections.abc import Callable
from copy import deepcopy
from functools import wraps
from typing import Any, ParamSpec, TypeVar

_P = ParamSpec("_P")
_R = TypeVar("_R")


def persisted_mutation(
    state_attribute: str | tuple[str, ...],
    error_type: type[Exception] = RuntimeError,
) -> Callable[[Callable[_P, _R]], Callable[_P, _R]]:
    """Serialize changes, refuse future schemas, and roll back failed mutations."""

    def decorate(method: Callable[_P, _R]) -> Callable[_P, _R]:
        @wraps(method)
        def mutate(*args: _P.args, **kwargs: _P.kwargs) -> _R:
            self: Any = args[0]
            with self._lock:
                if self._future_schema_version is not None:
                    raise error_type("Data uses a newer schema; refusing to modify it with this version.")
                attributes = (state_attribute,) if isinstance(state_attribute, str) else state_attribute
                previous = {name: deepcopy(getattr(self, name)) for name in attributes}
                self._mutation_depth = getattr(self, "_mutation_depth", 0) + 1
                try:
                    return method(*args, **kwargs)
                except BaseException:
                    for name, value in previous.items():
                        setattr(self, name, value)
                    raise
                finally:
                    self._mutation_depth -= 1

        return mutate

    return decorate
