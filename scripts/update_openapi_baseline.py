#!/usr/bin/env python3
"""Deterministically generate or verify docs/baselines/cq0-2026-11-30/openapi.json."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

BASELINE_PATH = ROOT / "docs" / "baselines" / "cq0-2026-11-30" / "openapi.json"
BASELINE_VERSION = "3.5.0"


def _isolated_config(directory: Path) -> type:
    from app.config import Config

    class BaselineConfig(Config):
        pass

    for name, value in vars(Config).items():
        if isinstance(value, Path) and value.is_relative_to(Config.BASE_DIR):
            setattr(BaselineConfig, name, directory / value.relative_to(Config.BASE_DIR))
    BaselineConfig.SETTINGS_FILE = directory / "data" / "settings.json"
    BaselineConfig.WEBHOOK_SECRET = "baseline-webhook-fixture"
    BaselineConfig.TRAKT_CLIENT_ID = "baseline-client-fixture"
    BaselineConfig.PLEX_ENABLED = True
    BaselineConfig.SCROBBLE_MODE = "watched_only"
    BaselineConfig.ANIME_AUTO_DETECT = False
    BaselineConfig.AUTO_ADD_FROM_WATCHLIST = False
    BaselineConfig.BACKGROUND_CLOUD_SYNC_INTERVAL_HOURS = 0
    return BaselineConfig


def generate_openapi_schema() -> str:
    """Build an isolated production app and return its sorted OpenAPI JSON text."""
    from app.application import create_production_app

    with tempfile.TemporaryDirectory(prefix="omniscrobble-openapi-") as tmp_dir:
        config = _isolated_config(Path(tmp_dir))
        app = create_production_app(config, version=BASELINE_VERSION)
        try:
            schema = app.openapi()
        finally:
            asyncio.run(app.state.runtime.aclose())
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="Fail if the committed OpenAPI baseline differs from the generated schema",
    )
    args = parser.parse_args()

    rendered = generate_openapi_schema()
    if args.check:
        if not BASELINE_PATH.is_file() or BASELINE_PATH.read_text(encoding="utf-8") != rendered:
            print(
                f"OpenAPI baseline is out of date ({BASELINE_PATH.relative_to(ROOT)}); "
                "run scripts/update_openapi_baseline.py"
            )
            return 1
        print("OpenAPI baseline is up to date.")
        return 0

    BASELINE_PATH.parent.mkdir(parents=True, exist_ok=True)
    BASELINE_PATH.write_text(rendered, encoding="utf-8")
    print(f"Wrote OpenAPI baseline to {BASELINE_PATH.relative_to(ROOT)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
