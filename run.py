"""Arranca el panel. Desde esta carpeta: python run.py"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PANEL = ROOT / "panel"
VENV_PYTHON = PANEL / ".venv" / "Scripts" / "python.exe"


def _deps_ready() -> bool:
    try:
        import fastapi  # noqa: F401
        import uvicorn  # noqa: F401
    except ImportError:
        return False
    return True


def _reexec_venv() -> None:
    if not VENV_PYTHON.is_file():
        return
    if Path(sys.executable).resolve() == VENV_PYTHON.resolve():
        return
    if _deps_ready():
        return
    # subprocess conserva las rutas con espacios; os.execv en Windows las parte.
    raise SystemExit(subprocess.call([str(VENV_PYTHON), str(ROOT / "run.py"), *sys.argv[1:]]))


def main() -> None:
    _reexec_venv()
    if not _deps_ready():
        print(
            "Faltan dependencias. En la carpeta panel ejecuta:\n"
            "  py -3 -m venv .venv\n"
            "  .\\.venv\\Scripts\\python -m pip install -r requirements.txt",
            file=sys.stderr,
        )
        raise SystemExit(1)

    sys.path.insert(0, str(PANEL))
    import uvicorn

    host = os.environ.get("PANEL_HOST", "127.0.0.1")
    port = int(os.environ.get("PANEL_PORT", "8080"))
    print(f"Panel en http://{host}:{port}", flush=True)
    uvicorn.run("app.main:app", host=host, port=port, reload=False)


if __name__ == "__main__":
    main()
