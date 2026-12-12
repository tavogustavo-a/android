"""Lee DOMINIO.txt y escribe .branding.properties para Gradle."""

from __future__ import annotations

import re
from pathlib import Path
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
LOCAL_FALLBACK = "http://127.0.0.1:8080"


def read_dominio() -> tuple[str, dict[str, str]]:
    path = ROOT / "DOMINIO.txt"
    url = ""
    extras: dict[str, str] = {}
    if not path.is_file():
        return url, extras
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        lower = line.lower()
        if "=" in line and not lower.startswith(("http://", "https://")):
            key, value = line.split("=", 1)
            key = key.strip().lower().replace("-", "_")
            value = value.strip()
            if key and value:
                extras[key] = value
            continue
        if not url:
            url = line
    return url, extras


def normalize_url(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        return ""
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urlparse(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}"


def main() -> int:
    url_raw, extras = read_dominio()
    public_url = normalize_url(url_raw)
    pending = not public_url
    server_url = public_url or LOCAL_FALLBACK
    app_name = extras.get("appname") or extras.get("app_name") or "tupremium androids"
    application_id = extras.get("applicationid") or extras.get("package") or "com.tupremium.androids"
    text = "\n".join(
        [
            "# Generado por scripts/prepare-branding.py — no editar a mano",
            f"serverUrl={server_url}",
            f"appName={app_name}",
            f"applicationId={application_id}",
            f"urlPendiente={'si' if pending else 'no'}",
            "",
        ]
    )
    (ROOT / ".branding.properties").write_text(text, encoding="utf-8")
    print(f"[branding] appName={app_name}")
    print(f"[branding] serverUrl={server_url}")
    print(f"[branding] applicationId={application_id}")
    if pending:
        print("[branding] URL publica PENDIENTE. Se usa el panel local para probar.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
