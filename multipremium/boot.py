"""Punto de entrada del .exe. Deja el trabajo al Python del panel."""

from __future__ import annotations

import ctypes
import subprocess
import sys
from pathlib import Path

NO_WINDOW = 0x08000000


def here() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def tell(text: str) -> None:
    if sys.platform == "win32":
        ctypes.windll.user32.MessageBoxW(None, text, "MultiPremium", 0x10)
    else:
        print(text, file=sys.stderr)


def main() -> int:
    root = here()
    project = root.parent
    python = project / "panel" / ".venv" / "Scripts" / "python.exe"
    launcher = root / "launcher.py"
    if not launcher.is_file():
        tell("Falta launcher.py junto al ejecutable.")
        return 1
    if not python.is_file():
        tell("No está el Python del panel en panel\\.venv.\nCrea el entorno del panel antes de abrir MultiPremium.")
        return 1
    subprocess.Popen(
        [str(python), str(launcher)],
        cwd=str(project),
        creationflags=NO_WINDOW if sys.platform == "win32" else 0,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
