"""Copias de seguridad de SQLite del panel."""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse

logger = logging.getLogger("panel.backup")

_BACKUP_LOCK = threading.Lock()
_NAME_SAFE = re.compile(r"^\d{8}-\d{6}\.db$")


def sqlite_path_from_url(database_url: str) -> Path | None:
    parsed = urlparse(database_url)
    if parsed.scheme != "sqlite":
        return None
    if database_url.startswith("sqlite:///"):
        raw = unquote(database_url[len("sqlite:///") :])
    else:
        raw = unquote(parsed.path or "").lstrip("/")
    if not raw:
        return None
    if len(raw) >= 3 and raw[0] == "/" and raw[2] == ":":
        raw = raw[1:]
    return Path(raw)


def backup_dir_for(data_dir: Path) -> Path:
    path = data_dir / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def backup_filename(when: datetime | None = None) -> str:
    moment = when or datetime.now(timezone.utc)
    return moment.strftime("%Y%m%d-%H%M%S.db")


def run_sqlite_backup(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.exists():
        destination.unlink()
    source_conn = sqlite3.connect(f"file:{source.as_posix()}?mode=ro", uri=True, timeout=30)
    dest_conn = sqlite3.connect(destination.as_posix(), timeout=30)
    try:
        with _BACKUP_LOCK:
            source_conn.backup(dest_conn)
    finally:
        dest_conn.close()
        source_conn.close()


def prune_backups(directory: Path, keep: int) -> list[Path]:
    if keep < 1:
        return []
    files = sorted(
        (item for item in directory.iterdir() if item.is_file() and _NAME_SAFE.match(item.name)),
        key=lambda item: item.name,
        reverse=True,
    )
    removed: list[Path] = []
    for stale in files[keep:]:
        stale.unlink(missing_ok=True)
        removed.append(stale)
    return removed


def create_backup(settings) -> dict:
    source = sqlite_path_from_url(settings.database_url)
    if source is None:
        return {
            "ok": False,
            "message": "PostgreSQL no usa el respaldo de archivo del panel. Usa pg_dump de la base android_panel.",
        }
    if not source.is_file():
        return {"ok": False, "message": "No está el archivo de SQLite para copiar."}
    directory = backup_dir_for(settings.data_dir)
    destination = directory / backup_filename()
    try:
        run_sqlite_backup(source, destination)
        removed = prune_backups(directory, settings.backup_keep)
        size_mb = max(int(destination.stat().st_size / (1024 * 1024)), 1) if destination.exists() else 0
        return {
            "ok": True,
            "message": "",
            "path": str(destination),
            "name": destination.name,
            "size_mb": size_mb,
            "removed": [item.name for item in removed],
        }
    except OSError as exc:
        logger.warning("Copia de la base de datos fallida: %s", exc)
        return {"ok": False, "message": str(exc)}


def list_backups(data_dir: Path, *, limit: int = 5) -> list[dict]:
    directory = backup_dir_for(data_dir)
    rows: list[dict] = []
    for item in sorted(directory.glob("*.db"), key=lambda path: path.name, reverse=True):
        if not _NAME_SAFE.match(item.name):
            continue
        rows.append(
            {
                "name": item.name,
                "size_mb": max(int(item.stat().st_size / (1024 * 1024)), 1),
            }
        )
        if len(rows) >= limit:
            break
    return rows


def backup_worker(app, stop_event: threading.Event) -> None:
    settings = app.state.settings
    if settings.backup_interval_hours <= 0:
        return
    wait_seconds = max(settings.backup_interval_hours, 1) * 3600
    if stop_event.wait(90):
        return
    while not stop_event.is_set():
        result = create_backup(settings)
        app.state.last_backup = result
        if result.get("ok"):
            logger.info("Copia de SQLite creada: %s", result.get("name"))
        else:
            logger.warning("Copia de SQLite no creada: %s", result.get("message"))
        if stop_event.wait(wait_seconds):
            break