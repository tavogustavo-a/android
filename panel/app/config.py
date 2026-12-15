"""Configuración del panel. En producción exige secretos propios."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent
PANEL_DIR = APP_DIR.parent
PROJECT_DIR = PANEL_DIR.parent

DEV_SESSION_SECRET = "dev-only-session-secret-change-me"
EXAMPLE_SESSION_SECRET = "reemplaza-con-una-cadena-aleatoria-de-48-caracteres-o-mas"
DEV_ADMIN_PASSWORD = "admin-local-dev"
EXAMPLE_ADMIN_PASSWORD = "cambia-esta-clave"
USER_RE_SOURCE = r"^[a-z][a-z0-9_-]{2,31}$"


def is_sqlite_url(database_url: str) -> bool:
    return (database_url or "").startswith("sqlite")


def running_in_docker() -> bool:
    return Path("/.dockerenv").is_file() or os.environ.get("DATA_DIR", "") == "/app/data"


def normalize_database_url(database_url: str) -> str:
    url = (database_url or "").strip()
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://") :]
    if url.startswith("postgresql://") and "+psycopg" not in url.split("://", 1)[0]:
        url = "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


def rewrite_db_host_for_docker(database_url: str, *, in_docker: bool | None = None) -> str:
    """Desde el contenedor, localhost es el panel, no PostgreSQL del VPS."""
    url = (database_url or "").strip()
    if not url or is_sqlite_url(url):
        return url
    if in_docker is None:
        in_docker = running_in_docker()
    if not in_docker:
        return url
    from urllib.parse import quote, urlsplit, urlunsplit

    parsed = urlsplit(url)
    host = (parsed.hostname or "").lower()
    if host not in {"localhost", "127.0.0.1", "::1"}:
        return url
    userinfo = ""
    if parsed.username:
        password = parsed.password or ""
        userinfo = f"{quote(parsed.username, safe='')}:{quote(password, safe='')}@"
    netloc = f"{userinfo}host.docker.internal"
    if parsed.port:
        netloc += f":{parsed.port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def load_dotenv(path: Path) -> None:
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key:
            os.environ.setdefault(key, value)


@dataclass(frozen=True)
class Settings:
    env: str
    session_secret: str
    session_secure: bool
    trust_proxy: bool
    database_url: str
    data_dir: Path
    admin_username: str
    admin_password: str
    using_default_password: bool
    max_instances: int
    backup_interval_hours: int
    backup_keep: int
    salud_token: str
    metrics_token: str = ""
    alert_webhook_url: str = ""
    multipremium_token: str = ""


def load_settings() -> Settings:
    load_dotenv(PROJECT_DIR / ".env")
    environment = os.environ.get("APP_ENV", "development").strip().lower()
    secret = os.environ.get("SESSION_SECRET", "").strip()
    admin_password = os.environ.get("ADMIN_PASSWORD", "")
    admin_username = os.environ.get("ADMIN_USERNAME", "admin").strip().lower()
    using_default = False

    if environment == "production":
        if len(secret) < 32 or secret in {DEV_SESSION_SECRET, EXAMPLE_SESSION_SECRET}:
            raise RuntimeError(
                "Define SESSION_SECRET con un valor aleatorio de al menos 32 caracteres."
            )
        if len(admin_password) < 10 or admin_password in {DEV_ADMIN_PASSWORD, EXAMPLE_ADMIN_PASSWORD}:
            raise RuntimeError(
                "Define ADMIN_PASSWORD con una clave propia de al menos 10 caracteres."
            )
    else:
        if not secret:
            secret = DEV_SESSION_SECRET
        if not admin_password:
            admin_password = DEV_ADMIN_PASSWORD
            using_default = True

    import re

    if not re.fullmatch(USER_RE_SOURCE, admin_username):
        raise RuntimeError("ADMIN_USERNAME usa minúsculas, números, guion o guion bajo, de 3 a 32 caracteres.")

    try:
        max_instances = int(os.environ.get("MAX_INSTANCES", "50"))
    except ValueError as exc:
        raise RuntimeError("MAX_INSTANCES debe ser un número.") from exc
    if not 1 <= max_instances <= 100:
        raise RuntimeError("MAX_INSTANCES debe estar entre 1 y 100.")

    try:
        backup_interval_hours = int(os.environ.get("BACKUP_INTERVAL_HOURS", "24"))
    except ValueError as exc:
        raise RuntimeError("BACKUP_INTERVAL_HOURS debe ser un número.") from exc
    if backup_interval_hours < 0 or backup_interval_hours > 168:
        raise RuntimeError("BACKUP_INTERVAL_HOURS va de 0 (apagado) a 168.")

    try:
        backup_keep = int(os.environ.get("BACKUP_KEEP", "14"))
    except ValueError as exc:
        raise RuntimeError("BACKUP_KEEP debe ser un número.") from exc
    if not 1 <= backup_keep <= 90:
        raise RuntimeError("BACKUP_KEEP debe estar entre 1 y 90.")

    salud_token = os.environ.get("SALUD_TOKEN", "").strip()
    metrics_token = os.environ.get("METRICS_TOKEN", "").strip()
    alert_webhook_url = os.environ.get("ALERT_WEBHOOK_URL", "").strip()
    multipremium_token = os.environ.get("MULTIPREMIUM_TOKEN", "").strip()

    data_dir = Path(os.environ.get("DATA_DIR", str(PROJECT_DIR / "data"))).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    database_url = normalize_database_url(
        (os.environ.get("DATABASE_URL") or os.environ.get("DATABASE_URI") or "").strip()
    )
    database_url = rewrite_db_host_for_docker(database_url)
    if not database_url:
        database_url = f"sqlite:///{(data_dir / 'panel.db').as_posix()}"

    secure = os.environ.get("SESSION_SECURE", "0").strip() == "1"
    trust_proxy = os.environ.get("TRUST_PROXY", "0").strip() == "1"
    return Settings(
        env=environment,
        session_secret=secret,
        session_secure=secure,
        trust_proxy=trust_proxy,
        database_url=database_url,
        data_dir=data_dir,
        admin_username=admin_username,
        admin_password=admin_password,
        using_default_password=using_default,
        max_instances=max_instances,
        backup_interval_hours=backup_interval_hours,
        backup_keep=backup_keep,
        salud_token=salud_token,
        metrics_token=metrics_token,
        alert_webhook_url=alert_webhook_url,
        multipremium_token=multipremium_token,
    )
