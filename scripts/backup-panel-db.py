#!/usr/bin/env python3
"""Copia manual de panel.db (cron o SSH). Desde la raíz del proyecto."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PANEL = ROOT / "panel"
sys.path.insert(0, str(PANEL))

from app.backup import create_backup  # noqa: E402
from app.config import load_settings  # noqa: E402


def main() -> int:
    result = create_backup(load_settings())
    if result.get("ok"):
        print(f"OK {result.get('name')} ({result.get('size_mb')} MB)")
        removed = result.get("removed") or []
        if removed:
            print("Eliminadas copias antiguas:", ", ".join(removed))
        return 0
    print("ERROR", result.get("message") or "sin detalle", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())