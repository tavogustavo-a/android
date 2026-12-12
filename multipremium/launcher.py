"""Arranca el panel si hace falta y abre la ventana de MultiPremium."""

from __future__ import annotations

import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent
PANEL_PYTHON = PROJECT / "panel" / ".venv" / "Scripts" / "python.exe"
LOCAL = "http://127.0.0.1:8080"
NO_WINDOW = 0x08000000


def read_target() -> tuple[str, str, bool]:
    """Devuelve la base, la clave de entrada y si sigue en este equipo."""
    lines: list[str] = []
    path = HERE / "URL.txt"
    if path.is_file():
        for raw in path.read_text(encoding="utf-8").splitlines():
            line = raw.strip()
            if line and not line.startswith("#"):
                lines.append(line)
    target = lines[0] if lines else "local"
    token = lines[1] if len(lines) > 1 else ""
    if target.lower() in {"local", "localhost"}:
        return LOCAL, "", True
    return target.rstrip("/"), token, False


def escritorio_url(base: str, token: str, is_local: bool) -> str:
    if is_local or not token:
        return base + "/escritorio"
    from urllib.parse import quote

    return base + "/escritorio?entrada=" + quote(token, safe="")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _open(url: str, timeout: float = 2):
    opener = urllib.request.build_opener(_NoRedirect)
    return opener.open(url, timeout=timeout)


def player_ready() -> bool:
    try:
        with _open(LOCAL + "/escritorio/ping") as response:
            return response.status == 200 and b"multipremium" in response.read()
    except urllib.error.HTTPError:
        return False
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def panel_up() -> bool:
    try:
        with _open(LOCAL + "/salud") as response:
            return response.status == 200
    except urllib.error.HTTPError as exc:
        return exc.code < 500
    except (urllib.error.URLError, TimeoutError, OSError):
        return False


def _listeners() -> list[int]:
    try:
        output = subprocess.check_output(["netstat", "-ano"], text=True, errors="replace")
    except (OSError, subprocess.CalledProcessError):
        return []
    found: list[int] = []
    for line in output.splitlines():
        if ":8080" not in line or "LISTENING" not in line.upper():
            continue
        parts = line.split()
        if not parts:
            continue
        try:
            pid = int(parts[-1])
        except ValueError:
            continue
        if pid > 0:
            found.append(pid)
    return found


def stop_panel() -> None:
    for pid in _listeners():
        subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, text=True)


def start_panel() -> None:
    python = str(PANEL_PYTHON if PANEL_PYTHON.is_file() else Path(sys.executable))
    subprocess.Popen(
        [python, str(PROJECT / "run.py")],
        cwd=str(PROJECT),
        creationflags=NO_WINDOW,
    )


def wait_ready(seconds: float = 25) -> bool:
    deadline = time.time() + seconds
    while time.time() < deadline:
        if player_ready():
            return True
        time.sleep(0.4)
    return False


def browser_command(home: str) -> list[str] | None:
    candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ]
    for path in candidates:
        if path.is_file():
            return [str(path), f"--app={home}", "--new-window", "--window-size=1280,860"]
    return None


def open_window(home: str) -> None:
    command = browser_command(home)
    if command:
        subprocess.Popen(command)
        return
    import webbrowser

    webbrowser.open(home)


def main() -> int:
    base, token, is_local = read_target()
    home = escritorio_url(base, token, is_local)
    if not is_local:
        open_window(home)
        return 0
    if not player_ready():
        if panel_up():
            stop_panel()
            time.sleep(0.6)
        start_panel()
        if not wait_ready():
            print("No arrancó MultiPremium. Revisa que el panel pueda usar el puerto 8080.", file=sys.stderr)
            return 1
    open_window(home)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
