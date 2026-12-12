"""Comprueba que el panel responda en la URL de la app."""

from __future__ import annotations

import json
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def server_url() -> str:
    props = ROOT / ".branding.properties"
    if not props.is_file():
        raise SystemExit("Falta .branding.properties. Ejecuta prepare-branding.py")
    for line in props.read_text(encoding="utf-8").splitlines():
        if line.startswith("serverUrl="):
            return line.split("=", 1)[1].strip()
    raise SystemExit("serverUrl no está en .branding.properties")


def main() -> int:
    base = server_url().rstrip("/")
    url = base + "/salud"
    with urllib.request.urlopen(url, timeout=8) as response:
        body = response.read().decode("utf-8")
        code = response.status
    data = json.loads(body)
    if code != 200 or data.get("ok") is not True:
        print(f"RESPUESTA MALA {code} {body}")
        return 1
    print(f"RESPUESTA BIEN {url} -> {body.strip()}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
