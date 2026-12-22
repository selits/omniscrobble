"""Shared archive names and staging helpers for backup and restore."""

import os
import re
import stat
from collections.abc import AsyncGenerator
from pathlib import Path
from tempfile import NamedTemporaryFile

from fastapi import HTTPException, Request
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import ClientDisconnect

from app.services.user_manager import parse_token_filename

PRIMARY_TOKENS = {
    "trakt_tokens.json": "TRAKT_TOKENS_FILE",
    "data/simkl_tokens.json": "SIMKL_TOKENS_FILE",
    "data/anilist_tokens.json": "ANILIST_TOKENS_FILE",
    "data/mal_tokens.json": "MAL_TOKENS_FILE",
}
BACKUP_FILES = {
    **dict.fromkeys(PRIMARY_TOKENS, "tracker credentials"),
    "data/settings.json": "settings",
    "data/events.json": "activity history",
    "data/stats.json": "activity history",
    "data/queue.db": "offline queue",
    "data/incognito.db": "Incognito protection",
    "data/watch_lists.json": "watch lists",
    "data/automation_rules.json": "automation rules",
    "data/cowatch_shows.json": "household data",
    "data/cowatch_devices.json": "household data",
    "data/cowatch_settings.json": "household data",
    "data/household_rules.json": "household data",
    "data/dashboard_accounts.json": "household data",
    "data/dashboard_accounts_audit.json": "household data",
    "data/letterboxd_diary.json": "diary data",
    "data/cross_sync_provenance.json": "reconciliation history",
    "data/match_overrides.json": "match overrides",
}
_LOG_NAME = re.compile(r"data/logs/omniscrobble\.log(?:\.[0-9]{1,3})?\Z")
_TOKEN_NAME = re.compile(r"[a-z0-9_.-]{1,96}\.json\Z")


def backup_category(name: str) -> str | None:
    if name in BACKUP_FILES:
        return BACKUP_FILES[name]
    if _LOG_NAME.fullmatch(name):
        return "log archives"
    if name.startswith("data/tokens/"):
        filename = name.removeprefix("data/tokens/")
        if _TOKEN_NAME.fullmatch(filename) and parse_token_filename(filename):
            return "tracker credentials"
    return None


def checked_backup_path(path: Path) -> Path:
    """Accept regular files and absent destinations without following links."""
    if path.resolve() != Path(os.path.abspath(path)):
        raise ValueError("Backup paths must not cross a symbolic link.")
    for parent in path.parents:
        if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
            raise ValueError("Backup paths must have regular parent directories.")
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return path
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        raise ValueError("Backup paths must point to regular files without links.")
    return path


async def read_backup_upload(request: Request, limit: int) -> tuple[bytes, str]:
    """Bound multipart input before it can be buffered or spooled in full."""
    body_limit = limit + 64 * 1024
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise HTTPException(status_code=400, detail="Use a multipart form with a backup_file field.")
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            size = int(declared)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail="Invalid backup upload length.") from exc
        if size < 0:
            raise HTTPException(status_code=400, detail="Invalid backup upload length.")
        if size > body_limit:
            raise HTTPException(status_code=413, detail="Backup exceeds the maximum upload size.")

    async def bounded_stream() -> AsyncGenerator[bytes, None]:
        received = 0
        async for chunk in request.stream():
            received += len(chunk)
            if received > body_limit:
                raise HTTPException(status_code=413, detail="Backup exceeds the maximum upload size.")
            yield chunk

    parser = MultiPartParser(request.headers, bounded_stream(), max_files=1, max_fields=1, max_part_size=8192)
    try:
        form = await parser.parse()
    except (MultiPartException, ClientDisconnect) as exc:
        raise HTTPException(status_code=400, detail="Invalid backup upload form.") from exc
    try:
        file = form.get("backup_file")
        if not isinstance(file, UploadFile):
            raise HTTPException(status_code=400, detail="Missing backup_file in form")
        if file.size is not None and file.size > limit:
            raise HTTPException(status_code=413, detail="Backup exceeds the maximum upload size.")
        contents = await file.read(limit + 1)
        if len(contents) > limit:
            raise HTTPException(status_code=413, detail="Backup exceeds the maximum upload size.")
        passphrase = form.get("passphrase", "")
        return contents, passphrase if isinstance(passphrase, str) else ""
    finally:
        await form.close()


def write_restored_file(path: Path, contents: bytes) -> None:
    """Replace a file atomically using an owner-only temporary file."""
    checked_backup_path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as target:
            temporary = Path(target.name)
            target.write(contents)
            target.flush()
            os.fsync(target.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
