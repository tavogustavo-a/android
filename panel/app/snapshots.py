"""Rutas y nombres de las copias de un dispositivo."""

from __future__ import annotations

import re
import shutil
from pathlib import Path

NAME_RE = re.compile(r"^[0-9]{8}-[0-9]{6}\.tar\.gz$")
MAX_PER_DEVICE = 5


def snapshot_root(data_dir: Path, instance_id: int) -> Path:
    path = data_dir / "snapshots" / str(int(instance_id))
    path.mkdir(parents=True, exist_ok=True)
    return path


def wipe_instance_store(data_dir: Path, instance_id: int, container_name: str) -> None:
    """Borra capturas y copias en disco de un entorno."""
    shots = Path(data_dir) / "screens"
    for filename in (f"{container_name}.png", f"{container_name}.tmp"):
        try:
            (shots / filename).unlink(missing_ok=True)
        except OSError:
            pass
    shutil.rmtree(Path(data_dir) / "snapshots" / str(int(instance_id)), ignore_errors=True)


def archive_path(data_dir: Path, instance_id: int, filename: str) -> Path | None:
    if not NAME_RE.fullmatch(filename or ""):
        return None
    root = snapshot_root(data_dir, instance_id).resolve()
    target = (root / filename).resolve()
    if root not in target.parents:
        return None
    return target
