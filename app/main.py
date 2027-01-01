"""Default ASGI entrypoint and read-only compatibility exports."""

import logging
from typing import Any

from app import metrics as _metrics_module
from app import runtime as _implementation
from app.config import Config
from app.services import (
    analytics_manager as _analytics_module,
)
from app.services import (
    arr_bridge as _acquisition_module,
)
from app.services import (
    cloud_sync_manager as _cloud_module,
)
from app.services import (
    cowatch_manager as _cowatch_module,
)
from app.services import crypto_manager as _crypto_module
from app.services import dashboard_renderer as _renderer_module
from app.services import demo_manager as _demo_module
from app.services import (
    digest_manager as _digest_module,
)
from app.services import (
    household_manager as _household_module,
)
from app.services import (
    loop_prevention as _loop_module,
)
from app.services import (
    notifier as _notifier_module,
)
from app.services import (
    playback_manager as _playback_module,
)
from app.services import (
    reverse_sync_manager as _reconciliation_module,
)
from app.services import settings_manager as _settings_module
from app.services import token_health_monitor as _token_health_module
from app.services import (
    user_manager as _users_module,
)
from app.services import (
    webhook_debugger as _debugger_module,
)

APP_VERSION = "4.10.0"
REPO_URL = _implementation.REPO_URL
Config.load_environment()
_log_level = int(getattr(logging, Config.LOG_LEVEL, logging.INFO))
logging.basicConfig(level=_log_level, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")
logging.getLogger().setLevel(_log_level)
runtime: Any = _implementation.ProductionRuntime(Config, version=APP_VERSION)
app: Any = runtime.app


def __getattr__(name: str) -> Any:
    """Keep legacy reads bound to the default app; new handlers never consult this module."""
    try:
        return getattr(runtime, name)
    except AttributeError:
        return getattr(_implementation, name)


setattr(_analytics_module, "analytics_mgr", runtime.analytics_mgr)
setattr(_cloud_module, "cloud_sync_mgr", runtime.cloud_sync_mgr)
setattr(_cowatch_module, "cowatch_mgr", runtime.cowatch_mgr)
setattr(_household_module, "household_mgr", runtime.household_mgr)
setattr(_digest_module, "digest_mgr", runtime.digest_mgr)
setattr(_loop_module, "loop_prevention", runtime.loop_prevention)
setattr(_notifier_module, "notifier", runtime.notifier)
setattr(_playback_module, "playback_mgr", runtime.playback_mgr)
setattr(_reconciliation_module, "reverse_sync_mgr", runtime.reverse_sync_mgr)
setattr(_users_module, "user_mgr", runtime.user_mgr)
setattr(_debugger_module, "webhook_debugger", runtime.webhook_debugger)
setattr(_acquisition_module, "arr_bridge", runtime.arr_bridge)

setattr(_token_health_module, "token_health_mgr", runtime.token_health_mgr)

setattr(_settings_module, "settings_mgr", runtime.settings_mgr)

setattr(_metrics_module, "metrics_registry", runtime.metrics_registry)
setattr(_crypto_module, "crypto_mgr", getattr(runtime.application_services.settings, "crypto"))
setattr(_demo_module, "demo_mgr", runtime.demo_mgr)
setattr(_renderer_module, "dashboard_renderer", runtime.dashboard_renderer)
