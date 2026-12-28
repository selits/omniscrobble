import sys
import app.main

# Expose app.main as the 'main' module for backwards compatibility
sys.modules["main"] = app.main

from app.config import Config
from app.main import (
    app,
    cowatch_mgr,
    get_uptime_str,
    is_admin_request,
    is_temporary_error,
    lifespan,
    log_event,
    mask_username,
    notifier,
    playback_mgr,
    queue_mgr,
    recent_events,
    scrobble_stats,
    sonarr,
    trakt,
    user_mgr,
)

__all__ = [
    "app",
    "Config",
    "cowatch_mgr",
    "get_uptime_str",
    "is_admin_request",
    "is_temporary_error",
    "lifespan",
    "log_event",
    "mask_username",
    "notifier",
    "playback_mgr",
    "queue_mgr",
    "recent_events",
    "scrobble_stats",
    "sonarr",
    "trakt",
    "user_mgr",
]

if __name__ == "__main__":
    import uvicorn

    # The application applies its configured proxy policy to the original peer.
    server_kwargs = {"proxy_headers": False}
    if Config.ROOT_PATH:
        server_kwargs["root_path"] = Config.ROOT_PATH
    if Config.SSL_CERTFILE and Config.SSL_KEYFILE:
        server_kwargs["ssl_certfile"] = Config.SSL_CERTFILE
        server_kwargs["ssl_keyfile"] = Config.SSL_KEYFILE
    if Config.DEBUG:
        uvicorn.run(
            "app.main:app",
            host=Config.SERVER_HOST,
            port=Config.SERVER_PORT,
            reload=True,
            reload_excludes=["*.json", "data/*"],
            **server_kwargs,
        )
    else:
        uvicorn.run("app.main:app", host=Config.SERVER_HOST, port=Config.SERVER_PORT, reload=False, **server_kwargs)
