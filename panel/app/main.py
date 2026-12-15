"""Rutas del panel de entornos Android."""

from __future__ import annotations

import html
import inspect
import json
import logging
import os
import re
import secrets
import sys
import threading
import time
import urllib.request
from types import SimpleNamespace
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, FastAPI, File, Form, Request, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from starlette.datastructures import MutableHeaders
from starlette.middleware.sessions import SessionMiddleware

from app.backup import backup_worker, create_backup, list_backups
from app.config import is_sqlite_url, load_settings
from app.host_stats import capacity_warnings, host_snapshot
from app.database import create_session_factory, ensure_admin, sync_users, utcnow
from app.mailer import send_reset_email, smtp_ready
from app.totp import new_secret, provisioning_uri, qr_svg, verify_code
from app.device_identity import (
    DEVICE_PRESETS,
    apply_identity_to_instance,
    identity_summary,
    parse_identity_form,
)
from app.docker_manager import DockerOpError, DockerService, expected_container_name, expected_volume_name
from app.metrics_export import current_metrics
from app.models import AuditLog, Board, DeviceProfile, DeviceSnapshot, Folder, Instance, Proxy, Setting, User, UserDevice, UserFolder
from app.profiles import apply_profile, dumps_profile, export_profile, loads_profile
from app.snapshots import MAX_PER_DEVICE, archive_path, snapshot_root, wipe_instance_store
from app.proxy_util import (
    country_flag,
    error_text,
    parse_proxy_lines,
    place_for_country,
    proxy_display,
    test_proxy,
)
from app.present import (
    ACTION_LABELS,
    DB_STATUS_LABELS,
    JOB_LABELS,
    ROLE_LABELS,
    STAGES,
    STATUS_LABELS,
    apply_runtime,
    bar_bucket,
    format_cpu,
    format_dt,
    human_mb,
    memory_warning,
    next_stage,
)
from app.security import LoginLimiter, hash_password, tokens_match, verify_password
from app.validators import (
    ALLOWED_IMAGES,
    IMAGE_CHOICES,
    IMAGE_LABELS,
    default_form,
    form_from_instance,
    parse_edit_user,
    parse_instance_form,
    parse_new_user,
    password_error,
    submitted_form,
)

logger = logging.getLogger("panel")
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
STATIC_DIR = Path(__file__).resolve().parent / "static"
DUMMY_HASH = hash_password("panel-dummy-password")

from jinja2 import select_autoescape
from starlette.templating import Jinja2Templates

templates = Jinja2Templates(directory=str(TEMPLATES_DIR))
templates.env.auto_reload = True
templates.env.autoescape = select_autoescape(["html", "xml"])
templates.env.filters["hora"] = format_dt
templates.env.filters["mb"] = human_mb
templates.env.filters["cpu"] = format_cpu
templates.env.globals["action_label"] = lambda value: ACTION_LABELS.get(value, value)
templates.env.globals["role_label"] = lambda value: ROLE_LABELS.get(value, value)
templates.env.globals["image_labels"] = IMAGE_LABELS


class NeedLogin(Exception):
    pass


class Forbidden(Exception):
    pass


class FormExpired(Exception):
    pass


class Missing(Exception):
    pass


class SecurityHeadersMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(raw=message["headers"])
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "same-origin"
                headers["Permissions-Policy"] = "camera=(self), microphone=(self), geolocation=(self), display-capture=(self)"
                headers["Content-Security-Policy"] = (
                    "default-src 'self'; style-src 'self'; script-src 'self'; "
                    "img-src 'self' blob: data:; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
                )
                if not scope.get("path", "").startswith("/static"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        await self.app(scope, receive, send_with_headers)


def template_response(request: Request, name: str, context: dict, status_code: int = 200):
    payload = dict(context)
    payload["request"] = request
    first = next(iter(inspect.signature(templates.TemplateResponse).parameters))
    if first == "request":
        return templates.TemplateResponse(request, name, payload, status_code=status_code)
    return templates.TemplateResponse(name, payload, status_code=status_code)


def simple_page(title: str, message: str, status: int) -> HTMLResponse:
    body = f"""<!DOCTYPE html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow"><title>{html.escape(title)}</title>
<link rel="stylesheet" href="/static/style.css"></head>
<body class="login-body"><main class="card"><h1>{html.escape(title)}</h1>
<p>{html.escape(message)}</p><p><a href="/instancias">Volver</a></p></main></body></html>"""
    return HTMLResponse(body, status_code=status)


def client_ip(request: Request) -> str:
    if request.app.state.settings.trust_proxy:
        forwarded = request.headers.get("x-forwarded-for", "")
        if forwarded:
            return forwarded.split(",")[0].strip()[:64] or "desconocido"
    if request.client and request.client.host:
        return request.client.host
    return "desconocido"


def safe_next(value: str) -> str:
    if not value or not value.startswith("/") or value.startswith("//") or "\\" in value:
        return "/"
    return value


def ensure_csrf(request: Request) -> str:
    token = request.session.get("csrf")
    if not token:
        token = secrets.token_urlsafe(32)
        request.session["csrf"] = token
    return token


def require_csrf(request: Request, csrf: str = Form("")) -> str:
    if not tokens_match(request.session.get("csrf") or "", csrf):
        raise FormExpired()
    return csrf


def flash(request: Request, message: str, category: str = "ok") -> None:
    request.session["flash"] = {"message": message, "category": category}


def redirect(path: str) -> RedirectResponse:
    return RedirectResponse(path, status_code=303)


def render(request: Request, name: str, user: User | None = None, *, status_code: int = 200, **extra):
    settings = request.app.state.settings
    context = {
        "user": user,
        "csrf": ensure_csrf(request),
        "flash": request.session.pop("flash", None),
        "settings": settings,
        "nav": extra.pop("nav", ""),
        "platform": sys.platform,
        "dev_hint": "",
        "db_warning": getattr(request.app.state, "db_warning", "") or "",
    }
    context.update(extra)
    return template_response(request, name, context, status_code=status_code)


def get_db(request: Request):
    db = request.app.state.SessionLocal()
    try:
        yield db
    finally:
        db.close()


def get_devices_db(request: Request):
    """Dispositivos de la pantalla principal. No usa la base interna del panel."""
    factory = getattr(request.app.state, "PlayerSession", None) or request.app.state.SessionLocal
    db = factory()
    try:
        yield db
    finally:
        db.close()


def optional_user(request: Request, db: Session) -> User | None:
    uid = request.session.get("uid")
    if not uid:
        return None
    user = db.get(User, uid)
    if not user or not user.active:
        return None
    return user


def require_user(request: Request, db: Session = Depends(get_db)) -> User:
    user = optional_user(request, db)
    if not user:
        raise NeedLogin()
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != "admin":
        raise Forbidden()
    return user


def allow_default_password(request: Request) -> bool:
    return request.app.state.settings.env != "production"


def audit_keep_days(db: Session) -> int:
    row = db.get(Setting, "audit_days")
    if row is None:
        return 15
    try:
        days = int(row.value)
    except ValueError:
        return 15
    return min(max(days, 1), 3650)


def purge_audit(db: Session) -> None:
    cutoff = utcnow() - timedelta(days=audit_keep_days(db))
    db.execute(delete(AuditLog).where(AuditLog.created_at < cutoff))


def add_audit(db: Session, user: User | None, action: str, target: str = "", detail: str = "") -> None:
    user_id = user.id if user else None
    if user_id is not None and db.get(User, user_id) is None:
        user_id = None
    db.add(
        AuditLog(
            user_id=user_id,
            username=user.username if user else "",
            action=action,
            target=(target or "")[:64],
            detail=(detail or "")[:400],
            created_at=utcnow(),
        )
    )


def get_instance(db: Session, instance_id: int) -> Instance:
    instance = db.get(Instance, instance_id)
    if instance is None:
        raise Missing()
    return instance


def granted_folder_ids(db: Session, user: User) -> set[int] | None:
    if user.role == "admin":
        return None
    return set(db.scalars(select(UserFolder.folder_id).where(UserFolder.user_id == user.id)).all())


def allowed_instance_ids(db: Session, user: User) -> set[int] | None:
    if user.role == "admin":
        return None
    allowed = set(db.scalars(select(UserDevice.instance_id).where(UserDevice.user_id == user.id)).all())
    folders = granted_folder_ids(db, user) or set()
    if folders:
        allowed.update(
            db.scalars(select(Instance.id).where(Instance.folder_id.in_(folders))).all()
        )
    return allowed


def get_allowed_instance(db: Session, user: User, instance_id: int) -> Instance:
    instance = get_instance(db, instance_id)
    allowed = allowed_instance_ids(db, user)
    if allowed is not None and instance.id not in allowed:
        raise Forbidden()
    return instance


def load_instances(db: Session, snap: dict, user: User) -> tuple[list[Instance], int]:
    instances = list(db.scalars(select(Instance).order_by(Instance.name)).all())
    allowed = allowed_instance_ids(db, user)
    if allowed is not None:
        instances = [item for item in instances if item.id in allowed]
    names = {row.id: row.username for row in db.scalars(select(User)).all()}
    proxy_names = {row.id: row.label for row in db.scalars(select(Proxy)).all()}
    for instance in instances:
        instance.creator_name = names.get(instance.created_by_id, "—")
        instance.proxy_label = proxy_names.get(instance.proxy_id, "") if instance.proxy_id else ""
    running = apply_runtime(instances, snap)
    return instances, running


def replace_devices(db: Session, user_id: int, device_ids: list[int]) -> None:
    known = set(db.scalars(select(Instance.id)).all())
    db.execute(delete(UserDevice).where(UserDevice.user_id == user_id))
    for instance_id in dict.fromkeys(device_ids):
        if instance_id in known:
            db.add(UserDevice(user_id=user_id, instance_id=instance_id))


def replace_folders(db: Session, user_id: int, folder_ids: list[int]) -> None:
    known = set(db.scalars(select(Folder.id)).all())
    db.execute(delete(UserFolder).where(UserFolder.user_id == user_id))
    for folder_id in dict.fromkeys(folder_ids):
        if folder_id in known:
            db.add(UserFolder(user_id=user_id, folder_id=folder_id))


def users_context(db: Session) -> tuple[list[User], list[Instance], list[Folder]]:
    rows = list(db.scalars(select(User).order_by(User.username)).all())
    instances = list(db.scalars(select(Instance).order_by(Instance.name)).all())
    folders = load_folders(db)
    names = {item.id: item.name for item in instances}
    folder_names = {item.id: item.name for item in folders}
    links = list(db.scalars(select(UserDevice)).all())
    folder_links = list(db.scalars(select(UserFolder)).all())
    by_user: dict[int, list[int]] = {}
    by_folder: dict[int, list[int]] = {}
    for link in links:
        by_user.setdefault(link.user_id, []).append(link.instance_id)
    for link in folder_links:
        by_folder.setdefault(link.user_id, []).append(link.folder_id)
    for row in rows:
        ids = sorted(by_user.get(row.id, []))
        fids = sorted(by_folder.get(row.id, []))
        row.device_ids = ids
        row.device_ids_csv = ",".join(str(item) for item in ids)
        row.device_names = ", ".join(names[item] for item in ids if item in names)
        row.folder_ids = fids
        row.folder_ids_csv = ",".join(str(item) for item in fids)
        row.folder_names = ", ".join(folder_names[item] for item in fids if item in folder_names)
        access = [part for part in (row.folder_names, row.device_names) if part]
        row.access_label = ", ".join(access) if access else "Sin acceso"
    return rows, instances, folders


def build_scale(instances, running: int, snap: dict) -> dict:
    allocated = sum(item.memory_mb for item in instances)
    host = snap.get("memory_total_mb")
    bucket, pct, hot = bar_bucket(allocated, host)
    return {
        "stages": STAGES,
        "running": running,
        "next": next_stage(running),
        "allocated_mb": allocated,
        "host_mb": host,
        "host_label": human_mb(host) if host else "—",
        "warning": memory_warning(allocated, host),
        "bucket": bucket,
        "pct": pct,
        "hot": hot,
    }


def render_instance_form(
    request: Request,
    user: User,
    db: Session,
    form: dict,
    errors: list[str],
    *,
    mode: str,
    action: str,
    editing: bool,
    instance: Instance | None = None,
):
    snap = request.app.state.docker.snapshot()
    if instance is not None:
        apply_runtime([instance], snap)
    instances = list(db.scalars(select(Instance)).all())
    allocated = sum(item.memory_mb for item in instances)
    extra = 0 if editing else 1536
    warning = memory_warning(allocated + extra, snap.get("memory_total_mb"))
    return render(
        request,
        "instance_form.html",
        user,
        status_code=400 if errors else 200,
        nav="entornos",
        mode=mode,
        form=form,
        errors=errors,
        action=action,
        editing=editing,
        instance=instance,
        capacity_warning=warning,
        images=IMAGE_CHOICES,
        boards=load_boards(db),
        folders=load_folders(db),
        identity_presets=DEVICE_PRESETS,
        profiles=list(db.scalars(select(DeviceProfile).order_by(DeviceProfile.name)).all()),
    )


def bind_guest_proxy(db: Session, instance: Instance) -> None:
    instance.guest_proxy = db.get(Proxy, instance.proxy_id) if instance.proxy_id else None
    proxy = instance.guest_proxy
    country = getattr(proxy, "country_code", "") if proxy else ""
    zone, locale = place_for_country(country)
    instance.place_country = (country or "").strip().upper()
    instance.place_zone = zone
    instance.place_locale = locale


async def posted_instance_form(request: Request, *, name: str = "") -> dict[str, str]:
    body = await request.form()
    form = submitted_form(body)
    if name:
        form["name"] = name
    for key in ("folder_id", "board_id", "board_name", "board_memory_mb", "board_cpu", "restart"):
        raw = body.get(key)
        if raw is None or hasattr(raw, "filename"):
            continue
        form[key] = str(raw).strip()
    return form


def run_power_job(factory, docker, user_id: int | None, instance_id: int, action: str) -> None:
    db = factory()
    try:
        instance = db.get(Instance, instance_id)
        if instance is None or instance.status == "eliminando":
            return
        user = db.get(User, user_id) if user_id else None
        bind_guest_proxy(db, instance)
        if "16.0.0" in (instance.image or ""):
            instance.image = "redroid/redroid:15.0.0_64only-latest"
            db.commit()
        verbs = {
            "start": (docker.start, "en_ejecucion", "instancia_iniciar"),
            "stop": (docker.stop, "detenida", "instancia_detener"),
            "restart": (docker.restart, "en_ejecucion", "instancia_reiniciar"),
            "rebuild": (docker.rebuild, "en_ejecucion", "instancia_reconstruir"),
        }
        function, status, audit_action = verbs[action]
        try:
            function(instance)
        except DockerOpError as exc:
            live = db.get(Instance, instance_id)
            if live is None or live.status == "eliminando":
                return
            message = str(exc)
            if "no está disponible" in message and not live.container_created:
                live.status = "detenida"
                live.last_error = ""
            else:
                live.status = "error"
                live.last_error = message[:500]
            live.power_job = ""
            live.container_created = bool(live.container_created or docker.owns_container(live))
            live.updated_at = utcnow()
            add_audit(db, user, "instancia_error", live.name, message)
            db.commit()
            return
        live = db.get(Instance, instance_id)
        if live is None or live.status == "eliminando":
            try:
                docker.remove(instance, True)
            except Exception:
                logger.exception("no se pudo limpiar Docker tras borrar %s", instance_id)
            return
        live.status = status
        live.power_job = ""
        live.last_error = ""
        if action != "stop":
            live.container_created = True
        live.updated_at = utcnow()
        add_audit(db, user, audit_action, live.name, "")
        db.commit()
    finally:
        db.close()


def purge_instance_runtime(docker, data_dir: Path, *, instance_id: int, name: str, container_name: str, volume_name: str, image: str) -> str:
    ghost = SimpleNamespace(
        name=name,
        container_name=container_name,
        volume_name=volume_name,
        image=image,
        container_created=True,
    )
    outcome = "ok"
    try:
        outcome = docker.remove(ghost, True)
    except Exception:
        logger.exception("no se pudo borrar Docker de %s", name)
        outcome = "error"
    wipe_instance_store(data_dir, instance_id, container_name)
    return outcome


def _wants_json(request: Request) -> bool:
    accept = (request.headers.get("accept") or "").lower()
    return "application/json" in accept


def _power_reply(request: Request, instance: Instance, *, message: str, already: bool = False):
    job = getattr(instance, "power_job", "") or ""
    payload = {
        "ok": True,
        "already": already,
        "status": instance.status,
        "job": job,
        "status_label": JOB_LABELS.get(job) if job else DB_STATUS_LABELS.get(instance.status, instance.status),
        "message": message,
    }
    if _wants_json(request):
        return JSONResponse(payload)
    return redirect(f"/instancias/{instance.id}")


def change_power(request: Request, db: Session, user: User, instance: Instance, action: str):
    bind_guest_proxy(db, instance)
    docker = request.app.state.docker
    verbs = {
        "start": (docker.start, "en_ejecucion", "instancia_iniciar", "Entorno iniciado."),
        "stop": (docker.stop, "detenida", "instancia_detener", "Entorno detenido."),
        "restart": (docker.restart, "en_ejecucion", "instancia_reiniciar", "Entorno reiniciado."),
        "rebuild": (
            docker.rebuild,
            "en_ejecucion",
            "instancia_reconstruir",
            "Reconstruyendo. Las apps y los datos se conservan.",
        ),
    }
    if action not in verbs:
        raise DockerOpError("Acción no permitida.")
    job = getattr(instance, "power_job", "") or ""
    if instance.status == "iniciando" and job and action != "stop":
        return _power_reply(
            request,
            instance,
            message="Ese teléfono ya se está iniciando.",
            already=True,
        )
    if action in ("start", "restart", "rebuild"):
        blocked = host_power_error(docker, db, instance)
        if blocked:
            if _wants_json(request):
                return JSONResponse({"ok": False, "message": blocked}, status_code=409)
            flash(request, blocked, "warn")
            return redirect(f"/instancias/{instance.id}")
    instance.status = "iniciando"
    instance.power_job = action
    instance.last_error = ""
    instance.updated_at = utcnow()
    db.commit()
    job_args = (request.app.state.PlayerSession, docker, user.id if user else None, instance.id, action)
    if request.app.state.settings.env == "test":
        run_power_job(*job_args)
        db.refresh(instance)
    else:
        threading.Thread(
            target=run_power_job,
            args=job_args,
            name=f"power-{instance.id}",
            daemon=True,
        ).start()
    return _power_reply(
        request,
        instance,
        message="Listo.",
    )


router = APIRouter()


def _salud_token_ok(request: Request, token: str) -> bool:
    settings = request.app.state.settings
    if not settings.salud_token:
        return False
    return secrets.compare_digest(token, settings.salud_token)


@router.get("/salud")
def salud(request: Request, token: str = ""):
    query_token = token or request.headers.get("x-salud-token", "")
    if _salud_token_ok(request, query_token.strip()):
        host = host_snapshot()
        snap = request.app.state.docker.snapshot()
        ok = bool(host.get("healthy", True))
        if not snap.get("ok") and request.app.state.settings.env == "production":
            ok = False
        payload = {
            "ok": ok,
            "host": host,
            "docker_ok": bool(snap.get("ok")),
            "backup": getattr(request.app.state, "last_backup", None),
        }
        return payload
    return {"ok": True}


@router.get("/favicon.ico")
def favicon():
    return FileResponse(STATIC_DIR / "favicon.ico", media_type="image/x-icon")


@router.get("/login")
def login_form(request: Request, db: Session = Depends(get_db)):
    if optional_user(request, db):
        return redirect("/")
    settings = request.app.state.settings
    hint = ""
    if settings.using_default_password:
        hint = (
            f"Entorno de desarrollo. Usuario {settings.admin_username}. "
            "Clave inicial: admin-local-dev."
        )
    return render(
        request,
        "login.html",
        form={"username": ""},
        next_url=safe_next(request.query_params.get("next", "/")),
        dev_hint=hint,
        error="",
    )


@router.post("/login")
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    next_url: str = Form("/"),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    settings = request.app.state.settings
    ip = client_ip(request)
    limiter = request.app.state.limiter
    form = {"username": username[:32]}
    hint = ""
    if settings.using_default_password:
        hint = (
            f"Entorno de desarrollo. Usuario {settings.admin_username}. "
            "Clave inicial: admin-local-dev."
        )
    if limiter.too_many(ip):
        return render(
            request,
            "login.html",
            status_code=429,
            form=form,
            next_url=safe_next(next_url),
            dev_hint=hint,
            error="Demasiados intentos. Espera quince minutos.",
        )

    username_clean = username.strip().lower()
    valid = False
    user = None
    if len(username_clean) > 32 or len(password) > 200:
        verify_password("x", DUMMY_HASH)
    else:
        user = db.scalar(select(User).where(User.username == username_clean))
        if user and user.active:
            valid = verify_password(password, user.password_hash)
        else:
            verify_password(password or "x", DUMMY_HASH)

    if not valid or user is None:
        limiter.add(ip)
        add_audit(db, None, "login_fallido", username_clean[:32], "credenciales rechazadas")
        db.commit()
        return render(
            request,
            "login.html",
            status_code=401,
            form=form,
            next_url=safe_next(next_url),
            dev_hint=hint,
            error="Usuario o clave incorrectos.",
        )

    limiter.clear(ip)
    if user.twofa_enabled and user.twofa_secret:
        request.session.clear()
        request.session["pending_uid"] = user.id
        request.session["pending_next"] = safe_next(next_url)
        request.session["csrf"] = secrets.token_urlsafe(32)
        db.commit()
        return redirect("/login/codigo")
    return _complete_login(request, db, user, next_url)


def _complete_login(request: Request, db: Session, user: User, next_url: str):
    request.session.clear()
    request.session["uid"] = user.id
    request.session["csrf"] = secrets.token_urlsafe(32)
    add_audit(db, user, "login_ok", user.username, "")
    db.commit()
    return redirect(safe_next(next_url))


@router.get("/login/codigo")
def login_code_form(request: Request, db: Session = Depends(get_db)):
    if not request.session.get("pending_uid"):
        return redirect("/login")
    return render(request, "login_codigo.html", error="")


@router.post("/login/codigo")
def login_code_submit(
    request: Request,
    code: str = Form(""),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    user_id = request.session.get("pending_uid")
    if not user_id:
        return redirect("/login")
    user = db.get(User, user_id)
    if not user or not user.active or not verify_code(user.twofa_secret or "", code):
        add_audit(db, user, "login_fallido", user.username if user else "", "código 2FA rechazado")
        db.commit()
        return render(request, "login_codigo.html", status_code=401, error="El código no es válido.")
    next_url = request.session.get("pending_next") or "/"
    return _complete_login(request, db, user, next_url)


def _clean_email(value: str) -> tuple[str, str | None]:
    email = (value or "").strip().lower()
    if not email:
        return "", None
    if not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) or len(email) > 120:
        return email, "El correo no es válido."
    return email, None


def _apply_twofa(row: User, enabled: bool) -> dict | None:
    if not enabled:
        row.twofa_enabled = False
        return None
    created = False
    if not row.twofa_secret:
        row.twofa_secret = new_secret()
        created = True
    row.twofa_enabled = True
    if not created:
        return None
    return {
        "username": row.username,
        "secret": row.twofa_secret,
        "uri": provisioning_uri(row.twofa_secret, row.username),
        "qr_svg": qr_svg(provisioning_uri(row.twofa_secret, row.username)),
    }


@router.get("/recuperar")
def forgot_form(request: Request):
    return render(request, "forgot_password.html", form={"user_input": ""}, error="", message="")


@router.post("/recuperar")
def forgot_submit(
    request: Request,
    user_input: str = Form(""),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    raw = user_input.strip()
    form = {"user_input": raw[:120]}
    if not raw:
        return render(request, "forgot_password.html", status_code=400, form=form, error="Escribe el usuario o el correo.", message="")
    lowered = raw.lower()
    account = db.scalar(select(User).where((User.username == lowered) | (User.email == lowered)))
    if account is None:
        return render(
            request,
            "forgot_password.html",
            form={"user_input": ""},
            error="",
            message="Si la cuenta existe y tiene correo, enviaremos el enlace.",
        )
    if not (account.email or "").strip():
        return render(
            request,
            "forgot_password.html",
            status_code=400,
            form=form,
            error="Esa cuenta no tiene correo. La recuperación solo se envía cuando hay un correo puesto.",
            message="",
        )
    now = utcnow()
    window = now - timedelta(minutes=10)
    if account.reset_token_at is None or account.reset_token_at < window:
        account.reset_count = 0
        account.reset_token_at = now
    if (account.reset_count or 0) >= 3:
        return render(
            request,
            "forgot_password.html",
            status_code=429,
            form=form,
            error="Hay demasiadas solicitudes. Espera unos minutos.",
            message="",
        )
    account.reset_count = (account.reset_count or 0) + 1
    account.reset_token = secrets.token_urlsafe(32)
    account.reset_token_at = now
    db.commit()
    public = os.environ.get("PANEL_PUBLIC_URL", "http://127.0.0.1:8080").rstrip("/")
    link = f"{public}/recuperar/{account.reset_token}"
    html_body = templates.env.get_template("email_reset_password_template.html").render(reset_link=link)
    if not smtp_ready():
        return render(
            request,
            "forgot_password.html",
            status_code=400,
            form=form,
            error="El correo está puesto, pero falta SMTP_HOST y SMTP_FROM en .env para enviar el enlace.",
            message="",
        )
    try:
        send_reset_email(account.email, link, html_body)
    except Exception:
        logger.exception("No se pudo enviar la recuperación")
        return render(
            request,
            "forgot_password.html",
            status_code=400,
            form=form,
            error="No se pudo enviar el correo. Revisa los datos SMTP.",
            message="",
        )
    add_audit(db, account, "recuperar_clave", account.username, "")
    db.commit()
    return render(
        request,
        "forgot_password.html",
        form={"user_input": ""},
        error="",
        message="Si la cuenta existe y tiene correo, enviaremos el enlace.",
    )


@router.get("/recuperar/{token}")
def reset_form(token: str, request: Request, db: Session = Depends(get_db)):
    account = _account_for_reset(db, token)
    if account is None:
        return render(request, "forgot_password.html", form={"user_input": ""}, error="El enlace no es válido o ya venció.", message="")
    return render(request, "reset_password.html", token=token, error="")


@router.post("/recuperar/{token}")
def reset_submit(
    token: str,
    request: Request,
    new_password: str = Form(""),
    confirm_password: str = Form(""),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    account = _account_for_reset(db, token)
    if account is None:
        return render(request, "forgot_password.html", form={"user_input": ""}, error="El enlace no es válido o ya venció.", message="")
    if new_password != confirm_password:
        return render(request, "reset_password.html", status_code=400, token=token, error="Las contraseñas no coinciden.")
    message = password_error(new_password, allow_default=allow_default_password(request))
    if message:
        return render(request, "reset_password.html", status_code=400, token=token, error=message)
    account.password_hash = hash_password(new_password)
    account.reset_token = ""
    account.reset_count = 0
    add_audit(db, account, "recuperar_clave", account.username, "clave actualizada")
    db.commit()
    flash(request, "La contraseña quedó restablecida. Ya puedes entrar.", "ok")
    return redirect("/login")


def _account_for_reset(db: Session, token: str) -> User | None:
    if not token:
        return None
    account = db.scalar(select(User).where(User.reset_token == token))
    if account is None or account.reset_token_at is None:
        return None
    if account.reset_token_at < utcnow() - timedelta(minutes=30):
        return None
    return account


@router.post("/salir")
def logout(
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    add_audit(db, user, "logout", user.username, "")
    db.commit()
    request.session.clear()
    return redirect("/login")


@router.get("/")
def dashboard(user: User = Depends(require_user)):
    return redirect("/instancias")


def clean_folder_name(raw: str) -> str:
    return " ".join((raw or "").split())[:40]


def load_boards(db: Session) -> list[Board]:
    boards = list(db.scalars(select(Board).order_by(Board.name)).all())
    instances = list(db.scalars(select(Instance)).all())
    for board in boards:
        own = [item for item in instances if item.board_id == board.id]
        board.used_mb = sum(item.memory_mb for item in own)
        board.used_cpu = sum(float(item.cpu) for item in own)
        board.instance_count = len(own)
        board.free_mb = max(int(board.memory_mb) - board.used_mb, 0)
    return boards


def chosen_board(db: Session, raw: str) -> Board | None:
    text = (raw or "").strip()
    if not text.isdigit():
        return None
    return db.get(Board, int(text))


def host_power_error(docker, db: Session, instance: Instance) -> str | None:
    live = host_snapshot()
    if live.get("ram_pressure"):
        return (
            "El servidor ya está usando demasiada RAM. "
            "Espera a que baje la carga antes de encender otro dispositivo."
        )
    if live.get("cpu_pressure"):
        return (
            "El servidor ya está con la CPU muy cargada. "
            "Espera antes de encender otro dispositivo."
        )
    snap = docker.snapshot()
    total_mb = snap.get("memory_total_mb") or live.get("total_mb")
    cpus = snap.get("cpus") or live.get("cpus")
    if not total_mb and not cpus:
        return None
    runtime = snap.get("runtime") or {}
    running = []
    for other in db.scalars(select(Instance)).all():
        if other.id == instance.id:
            continue
        info = runtime.get(other.container_name) or {}
        if info.get("status") == "running":
            running.append(other)
    if total_mb:
        used = sum(item.memory_mb for item in running) + int(instance.memory_mb)
        if used > int(total_mb * 0.85):
            return (
                "El servidor no da para encender otro dispositivo. "
                "Se pasaría la memoria y puede calentarse o fallar."
            )
    if cpus:
        used_cpu = sum(float(item.cpu) for item in running) + float(instance.cpu)
        if used_cpu > float(cpus) + 0.001:
            return (
                "El servidor no da para encender otro dispositivo. "
                "Se pasaría la CPU y puede calentarse o fallar."
            )
    return None


def apply_board_choice(
    db: Session,
    user: User,
    board_id: str,
    board_name: str,
    board_memory: str,
    board_cpu: str,
) -> tuple[Board | None, str, str | None]:
    if (board_id or "").strip() == "nueva":
        board, error = create_board_from_form(db, user, board_name, board_memory, board_cpu)
        if error or board is None:
            return None, "", error or "No se pudo crear el límite."
        return board, str(board.id), None
    board = chosen_board(db, board_id)
    return board, (str(board.id) if board else ""), None


def create_board_from_form(db: Session, user: User, name: str, memory_raw: str, cpu_raw: str) -> tuple[Board | None, str | None]:
    board_name = clean_folder_name(name)
    try:
        memory = int(memory_raw)
        cores = float(str(cpu_raw).replace(",", "."))
    except (TypeError, ValueError):
        memory, cores = 0, 0.0
    if len(board_name) < 2:
        return None, "El límite necesita un nombre."
    if memory < 1024 or memory > 262144 or cores < 1 or cores > 128:
        return None, "La memoria del límite va de 1024 a 262144 MB y la CPU de 1 a 128."
    if db.scalar(select(Board).where(func.lower(Board.name) == board_name.lower())):
        return None, "Ya existe un límite con ese nombre."
    board = Board(name=board_name, memory_mb=memory, cpu=cores, created_at=utcnow())
    db.add(board)
    db.flush()
    add_audit(db, user, "placa_crear", board_name, f"{memory} MB")
    return board, None


def board_fit_error(db: Session, board: Board, memory_mb: int, cpu: float, skip_id: int | None = None) -> str | None:
    rows = [
        item
        for item in db.scalars(select(Instance).where(Instance.board_id == board.id)).all()
        if item.id != skip_id
    ]
    used_mb = sum(item.memory_mb for item in rows)
    used_cpu = sum(float(item.cpu) for item in rows)
    if used_mb + int(memory_mb) > int(board.memory_mb):
        return "Esa placa no tiene memoria libre para este dispositivo."
    if used_cpu + float(cpu) > float(board.cpu) + 0.001:
        return "Esa placa no tiene CPU libre para este dispositivo."
    return None


def load_folders(db: Session) -> list[Folder]:
    return list(db.scalars(select(Folder).order_by(Folder.name)).all())


def ensure_otros(db: Session) -> Folder:
    folder = db.scalar(select(Folder).where(func.lower(Folder.name) == "otros"))
    if folder is None:
        folder = Folder(name="otros", created_at=utcnow())
        db.add(folder)
        db.flush()
    for instance in db.scalars(select(Instance).where(Instance.folder_id.is_(None))).all():
        instance.folder_id = folder.id
    return folder


@router.post("/carpetas")
def create_folder(
    request: Request,
    name: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    folder_name = clean_folder_name(name)
    if len(folder_name) < 2:
        flash(request, "La carpeta necesita un nombre.", "warn")
        return redirect("/instancias")
    taken = db.scalar(select(Folder).where(func.lower(Folder.name) == folder_name.lower()))
    if taken:
        flash(request, "Ya existe una carpeta con ese nombre.", "warn")
        return redirect("/instancias")
    folder = Folder(name=folder_name, created_at=utcnow())
    db.add(folder)
    add_audit(db, user, "carpeta_crear", folder_name, "")
    db.commit()
    flash(request, "Carpeta creada.", "ok")
    return redirect(f"/instancias?carpeta={folder.id}")


@router.post("/carpetas/{folder_id}/eliminar")
def delete_folder(
    folder_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise Missing()
    if folder.name.lower() == "otros":
        flash(request, "La carpeta otros no se elimina. Ahí quedan los dispositivos sin otra carpeta.", "warn")
        return redirect("/instancias?carpeta=" + str(folder.id))
    otros = ensure_otros(db)
    for instance in db.scalars(select(Instance).where(Instance.folder_id == folder.id)).all():
        instance.folder_id = otros.id
    db.execute(delete(UserFolder).where(UserFolder.folder_id == folder.id))
    add_audit(db, user, "carpeta_eliminar", folder.name, "")
    db.delete(folder)
    db.commit()
    flash(request, "Carpeta eliminada. Los dispositivos quedaron en otros.", "ok")
    return redirect("/instancias")


@router.post("/carpetas/{folder_id}/nombre")
def rename_folder(
    folder_id: int,
    request: Request,
    name: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    folder = db.get(Folder, folder_id)
    if folder is None:
        raise Missing()
    if folder.name.lower() == "otros":
        flash(request, "La carpeta otros conserva ese nombre.", "warn")
        return redirect(f"/instancias?carpeta={folder.id}")
    folder_name = clean_folder_name(name)
    if len(folder_name) < 2:
        flash(request, "La carpeta necesita un nombre.", "warn")
        return redirect(f"/instancias?carpeta={folder.id}")
    taken = db.scalar(select(Folder).where(func.lower(Folder.name) == folder_name.lower(), Folder.id != folder.id))
    if taken:
        flash(request, "Ya existe una carpeta con ese nombre.", "warn")
        return redirect(f"/instancias?carpeta={folder.id}")
    folder.name = folder_name
    add_audit(db, user, "carpeta_renombrar", folder_name, "")
    db.commit()
    flash(request, "Nombre de la carpeta actualizado.", "ok")
    return redirect(f"/instancias?carpeta={folder.id}")


@router.post("/instancias/{instance_id}/carpeta")
def move_instance_folder(
    instance_id: int,
    request: Request,
    folder_id: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    target = None
    if folder_id.strip():
        if not folder_id.strip().isdigit():
            raise Missing()
        target = db.get(Folder, int(folder_id))
        if target is None:
            raise Missing()
    if target is None:
        target = ensure_otros(db)
    instance.folder_id = target.id
    instance.updated_at = utcnow()
    add_audit(db, user, "instancia_mover", instance.name, target.name)
    db.commit()
    flash(request, "Dispositivo movido.", "ok")
    if target:
        return redirect(f"/instancias?carpeta={target.id}")
    return redirect("/instancias")


@router.get("/instancias")
def instance_list(request: Request, user: User = Depends(require_user), db: Session = Depends(get_devices_db)):
    ensure_otros(db)
    db.commit()
    snap = request.app.state.docker.snapshot()
    instances, running = load_instances(db, snap, user)
    folders = load_folders(db)
    current = None
    raw_folder = request.query_params.get("carpeta", "").strip()
    if raw_folder:
        if not raw_folder.isdigit():
            return redirect("/instancias")
        current = db.get(Folder, int(raw_folder))
        if current is None:
            return redirect("/instancias")
        granted = granted_folder_ids(db, user)
        if granted is not None and current.id not in granted and not any(item.folder_id == current.id for item in instances):
            return redirect("/instancias")
        shown = [item for item in instances if item.folder_id == current.id]
        folders = []
        listed = shown
        view_total = len(shown)
        view_running = sum(1 for item in shown if item.is_running)
    else:
        visible_ids = {item.folder_id for item in instances if item.folder_id}
        granted = granted_folder_ids(db, user)
        if granted is not None:
            folders = [item for item in folders if item.id in granted or item.id in visible_ids]
        for folder in folders:
            folder.device_count = sum(1 for item in instances if item.folder_id == folder.id)
        shown = instances
        folders = []
        listed = instances
        view_total = len(instances)
        view_running = running
    return render(
        request,
        "instances.html",
        user,
        nav="entornos",
        snap=snap,
        instances=shown,
        listed=listed,
        running=view_running,
        total=view_total,
        folders=folders,
        every=instances,
        current_folder=current,
        all_folders=load_folders(db),
        proxies=load_proxy_rows(db),
    )


@router.get("/instancias/nueva")
def new_instance_form(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_devices_db)):
    count = db.scalar(select(func.count()).select_from(Instance)) or 0
    if count >= request.app.state.settings.max_instances:
        flash(request, "Llegaste al máximo de entornos configurado.", "warn")
        return redirect("/instancias")
    form = default_form()
    otros = ensure_otros(db)
    db.commit()
    raw_folder = request.query_params.get("carpeta", "").strip()
    form["folder_id"] = raw_folder if raw_folder.isdigit() and db.get(Folder, int(raw_folder)) else str(otros.id)
    return render_instance_form(
        request,
        user,
        db,
        form,
        [],
        mode="nuevo",
        action="/instancias",
        editing=False,
    )


@router.post("/instancias")
async def create_instance(
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    form = await posted_instance_form(request)
    folder_id = form.get("folder_id") or ""
    form["folder_id"] = folder_id if folder_id.strip().isdigit() and db.get(Folder, int(folder_id)) else ""
    board, chosen_id, board_error = apply_board_choice(
        db, user, form.get("board_id") or "", form.get("board_name") or "", form.get("board_memory_mb") or "", form.get("board_cpu") or ""
    )
    form["board_id"] = chosen_id
    spec, errors = parse_instance_form(form)
    identity, id_errors = parse_identity_form(form)
    errors.extend(id_errors)
    if board_error:
        errors.append(board_error)
        spec = None
    if spec and board:
        fit = board_fit_error(db, board, spec.memory_mb, spec.cpu)
        if fit:
            errors.append(fit)
            spec = None
    if spec and db.scalar(select(Instance).where(func.lower(Instance.name) == spec.name.lower())):
        errors.append("Ya existe un entorno con ese nombre.")
        spec = None
    if spec and db.scalar(select(Instance).where(Instance.container_name == expected_container_name(spec.name))):
        errors.append("Ya existe un entorno con ese nombre.")
        spec = None
    count = db.scalar(select(func.count()).select_from(Instance)) or 0
    if spec and count >= request.app.state.settings.max_instances:
        errors.append("Llegaste al máximo de entornos configurado.")
        spec = None
    if spec is None or identity is None:
        return render_instance_form(
            request, user, db, form, errors, mode="nuevo", action="/instancias", editing=False
        )
    instance = Instance(
        name=spec.name,
        container_name=expected_container_name(spec.name),
        volume_name=expected_volume_name(spec.name),
        image=spec.image,
        description=spec.description,
        memory_mb=spec.memory_mb,
        cpu=spec.cpu,
        width=spec.width,
        height=spec.height,
        dpi=spec.dpi,
        fps=spec.fps,
        use_memfd=spec.use_memfd,
        status="detenida",
        power_job="",
        last_error="",
        container_created=False,
        created_by_id=user.id if db.get(User, user.id) else None,
        created_at=utcnow(),
        updated_at=utcnow(),
        folder_id=int(form["folder_id"]) if form.get("folder_id") and db.get(Folder, int(form["folder_id"])) else ensure_otros(db).id,
        board_id=int(form["board_id"]) if form.get("board_id") else None,
    )
    apply_identity_to_instance(instance, identity)
    db.add(instance)
    try:
        db.flush()
        add_audit(db, user, "instancia_crear", instance.name, instance.image)
        db.commit()
    except IntegrityError:
        db.rollback()
        errors.append("No se pudo guardar el entorno. Prueba otro nombre o recarga la página.")
        return render_instance_form(
            request, user, db, form, errors, mode="nuevo", action="/instancias", editing=False
        )
    return redirect(f"/instancias/{instance.id}")


@router.get("/instancias/{instance_id}")
def instance_detail(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)
    snap = request.app.state.docker.snapshot()
    names = {row.id: row.username for row in db.scalars(select(User)).all()}
    instance.creator_name = names.get(instance.created_by_id, "—")
    board = db.get(Board, instance.board_id) if instance.board_id else None
    instance.board_name = board.name if board else ""
    proxy = db.get(Proxy, instance.proxy_id) if instance.proxy_id else None
    instance.proxy_label = proxy.label if proxy else ""
    apply_runtime([instance], snap)
    docker = request.app.state.docker
    live = docker.stats(instance)
    live["status_label"] = STATUS_LABELS.get(live.get("status"), instance.runtime_label)
    docker.screencap(instance)
    hint_fn = getattr(docker, "boot_hint", None)
    live["boot_hint"] = hint_fn(instance) if hint_fn else ""
    try:
        logs = docker.logs(instance)
    except DockerOpError:
        logs = ""
    volume_mb = (snap.get("volume_sizes_mb") or {}).get(instance.volume_name)
    return render(
        request,
        "instance_detail.html",
        user,
        nav="entornos",
        instance=instance,
        snap=snap,
        live=live,
        logs=logs,
        volume_mb=volume_mb,
        all_folders=load_folders(db),
        proxies=load_proxy_rows(db),
        identity_rows=identity_summary(instance),
        snapshots=list(
            db.scalars(
                select(DeviceSnapshot)
                .where(DeviceSnapshot.instance_id == instance.id)
                .order_by(DeviceSnapshot.created_at.desc())
            ).all()
        ),
        profiles=list(db.scalars(select(DeviceProfile).order_by(DeviceProfile.name)).all()),
    )


@router.get("/instancias/{instance_id}/editar")
def edit_instance_form(
    instance_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)
    form = form_from_instance(instance)
    form["board_id"] = str(instance.board_id or "")
    return render_instance_form(
        request,
        user,
        db,
        form,
        [],
        mode="editar",
        action=f"/instancias/{instance.id}/editar",
        editing=True,
        instance=instance,
    )


@router.post("/instancias/{instance_id}/editar")
async def edit_instance(
    instance_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    form = await posted_instance_form(request, name=instance.name)
    restart = form.get("restart") or ""
    board, chosen_id, board_error = apply_board_choice(
        db, user, form.get("board_id") or "", form.get("board_name") or "", form.get("board_memory_mb") or "", form.get("board_cpu") or ""
    )
    form["board_id"] = chosen_id
    spec, errors = parse_instance_form(form, fixed_name=instance.name)
    identity, id_errors = parse_identity_form(form)
    errors.extend(id_errors)
    if board_error:
        errors.append(board_error)
        spec = None
    if spec and board:
        fit = board_fit_error(db, board, spec.memory_mb, spec.cpu, skip_id=instance.id)
        if fit:
            errors.append(fit)
            spec = None
    if spec is None or identity is None:
        return render_instance_form(
            request,
            user,
            db,
            form,
            errors,
            mode="editar",
            action=f"/instancias/{instance.id}/editar",
            editing=True,
            instance=instance,
        )
    instance.image = spec.image
    instance.description = spec.description
    instance.memory_mb = spec.memory_mb
    instance.cpu = spec.cpu
    instance.width = spec.width
    instance.height = spec.height
    instance.dpi = spec.dpi
    instance.fps = spec.fps
    instance.use_memfd = spec.use_memfd
    instance.board_id = int(form["board_id"]) if form.get("board_id") else None
    apply_identity_to_instance(instance, identity)
    instance.updated_at = utcnow()
    add_audit(db, user, "instancia_editar", instance.name, spec.image)
    if restart == "si":
        return change_power(request, db, user, instance, "restart")
    snap = request.app.state.docker.snapshot()
    apply_runtime([instance], snap)
    db.commit()
    if instance.is_running:
        flash(request, "Cambios guardados. El entorno los toma al reiniciarlo.", "ok")
    elif instance.container_created:
        flash(request, "Cambios guardados. Se aplican al iniciar.", "ok")
    else:
        flash(request, "Cambios guardados.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.post("/instancias/{instance_id}/recursos")
def update_resources(
    instance_id: int,
    request: Request,
    memory_mb: str = Form(""),
    cpu: str = Form(""),
    width: str = Form(""),
    height: str = Form(""),
    dpi: str = Form(""),
    fps: str = Form(""),
    use_memfd: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_allowed_instance(db, user, instance_id)
    form = submitted_form(
        {
            "name": instance.name,
            "image": instance.image,
            "description": instance.description or "",
            "memory_mb": memory_mb,
            "cpu": cpu,
            "width": width,
            "height": height,
            "dpi": dpi,
            "fps": fps,
            "use_memfd": use_memfd,
        }
    )
    spec, errors = parse_instance_form(form, fixed_name=instance.name)
    if spec and instance.board_id:
        board = db.get(Board, instance.board_id)
        if board:
            fit = board_fit_error(db, board, spec.memory_mb, spec.cpu, skip_id=instance.id)
            if fit:
                errors.append(fit)
                spec = None
    if spec is None:
        flash(request, " ".join(errors) or "Revisa RAM, CPU o pantalla.", "error")
        return redirect(f"/instancias/{instance.id}#recursos")
    instance.memory_mb = spec.memory_mb
    instance.cpu = spec.cpu
    instance.width = spec.width
    instance.height = spec.height
    instance.dpi = spec.dpi
    instance.fps = spec.fps
    instance.use_memfd = spec.use_memfd
    instance.updated_at = utcnow()
    add_audit(
        db,
        user,
        "instancia_recursos",
        instance.name,
        f"{spec.memory_mb} MB · {spec.cpu:g} CPU · {spec.width}x{spec.height}",
    )
    db.commit()
    db.refresh(instance)
    return change_power(request, db, user, instance, "rebuild")


@router.post("/instancias/{instance_id}/imagen")
def switch_image(
    instance_id: int,
    request: Request,
    image: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    chosen = (image or "").strip()
    if chosen not in ALLOWED_IMAGES:
        flash(request, "Esa imagen no está permitida.", "error")
        return redirect(f"/instancias/{instance.id}")
    instance.image = chosen
    instance.updated_at = utcnow()
    add_audit(db, user, "instancia_editar", instance.name, chosen)
    db.commit()
    db.refresh(instance)
    return change_power(request, db, user, instance, "rebuild")


@router.post("/instancias/{instance_id}/reconstruir")
def rebuild_instance(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    return change_power(request, db, user, get_allowed_instance(db, user, instance_id), "rebuild")


@router.post("/instancias/{instance_id}/iniciar")
def start_instance(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    return change_power(request, db, user, get_allowed_instance(db, user, instance_id), "start")


@router.post("/instancias/{instance_id}/detener")
def stop_instance(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    return change_power(request, db, user, get_allowed_instance(db, user, instance_id), "stop")


@router.post("/instancias/{instance_id}/reiniciar")
def restart_instance(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    return change_power(request, db, user, get_allowed_instance(db, user, instance_id), "restart")


@router.post("/instancias/{instance_id}/eliminar")
def delete_instance(
    instance_id: int,
    request: Request,
    confirm: str = Form(""),
    wipe: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    if confirm != "si":
        flash(request, "Marca la confirmación para eliminar el entorno.", "error")
        return redirect(f"/instancias/{instance.id}")
    instance.status = "eliminando"
    instance.power_job = ""
    instance.updated_at = utcnow()
    db.commit()
    name = instance.name
    container_name = instance.container_name
    volume_name = instance.volume_name
    image = instance.image
    instance_pk = instance.id
    data_dir = request.app.state.settings.data_dir
    wipe_instance_store(data_dir, instance_pk, container_name)
    db.execute(delete(DeviceSnapshot).where(DeviceSnapshot.instance_id == instance_pk))
    db.execute(delete(UserDevice).where(UserDevice.instance_id == instance_pk))
    row = db.get(Instance, instance_pk)
    if row is not None:
        db.delete(row)
    add_audit(db, user, "instancia_eliminar", name, "")
    db.commit()
    job_args = (
        request.app.state.docker,
        data_dir,
        instance_pk,
        name,
        container_name,
        volume_name,
        image,
    )
    if request.app.state.settings.env == "test":
        purge_instance_runtime(
            job_args[0],
            job_args[1],
            instance_id=job_args[2],
            name=job_args[3],
            container_name=job_args[4],
            volume_name=job_args[5],
            image=job_args[6],
        )
    else:
        threading.Thread(
            target=purge_instance_runtime,
            kwargs={
                "docker": job_args[0],
                "data_dir": job_args[1],
                "instance_id": job_args[2],
                "name": job_args[3],
                "container_name": job_args[4],
                "volume_name": job_args[5],
                "image": job_args[6],
            },
            name=f"delete-{instance_pk}",
            daemon=True,
        ).start()
    if _wants_json(request):
        return JSONResponse({"ok": True, "redirect": "/instancias"})
    return redirect("/instancias")


def _guard_last_admin(db: Session, row: User, *, will_be_active_admin: bool) -> str | None:
    was_active_admin = row.role == "admin" and row.active
    if was_active_admin and not will_be_active_admin:
        others = db.scalar(
            select(func.count())
            .select_from(User)
            .where(User.role == "admin", User.active.is_(True), User.id != row.id)
        ) or 0
        if others < 1:
            return "Tiene que quedar al menos un administrador activo."
    return None


def _render_users(
    request: Request,
    user: User,
    db: Session,
    *,
    errors: list[str] | None = None,
    open_modal: str = "",
    form: dict | None = None,
    status_code: int = 200,
):
    rows, instances, folders = users_context(db)
    hidden = request.app.state.settings.admin_username
    rows = [row for row in rows if row.username != hidden]
    return render(
        request,
        "users.html",
        user,
        status_code=status_code,
        nav="usuarios",
        rows=rows,
        instances=instances,
        folders=folders,
        errors=errors or [],
        open_modal=open_modal,
        form=form
        or {
            "username": "",
            "role": "operator",
            "active": "si",
            "password": "",
            "email": "",
            "twofa": "",
            "device_ids": [],
            "folder_ids": [],
        },
        twofa_setup=request.session.pop("twofa_setup", None),
    )


@router.get("/usuarios")
def user_list(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    return _render_users(request, user, db)


@router.get("/usuarios/nuevo")
def new_user_form(request: Request, user: User = Depends(require_admin)):
    return redirect("/usuarios")


@router.post("/usuarios")
def create_user(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    role: str = Form(""),
    email: str = Form(""),
    twofa: str = Form(""),
    device_ids: list[int] = Form(default_factory=list),
    folder_ids: list[int] = Form(default_factory=list),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    clean_email, email_error = _clean_email(email)
    form = {
        "username": username,
        "password": password,
        "role": role,
        "active": "si",
        "email": clean_email,
        "twofa": twofa,
        "device_ids": device_ids,
        "folder_ids": folder_ids,
    }
    parsed, errors = parse_new_user(form, allow_default=allow_default_password(request))
    if email_error:
        errors.append(email_error)
        parsed = None
    if parsed and db.scalar(select(User).where(User.username == parsed["username"])):
        errors.append("Ese usuario ya existe.")
        parsed = None
    if parsed is None:
        return _render_users(request, user, db, errors=errors, open_modal="crear", form=form, status_code=400)
    created = User(
        username=parsed["username"],
        password_hash=hash_password(parsed["password"]),
        role=parsed["role"],
        active=True,
        email=clean_email,
        twofa_enabled=False,
        twofa_secret="",
        created_at=utcnow(),
    )
    db.add(created)
    db.flush()
    setup = _apply_twofa(created, twofa == "si")
    if setup:
        request.session["twofa_setup"] = setup
    replace_devices(db, created.id, [] if parsed["role"] == "admin" else device_ids)
    replace_folders(db, created.id, [] if parsed["role"] == "admin" else folder_ids)
    add_audit(db, user, "usuario_crear", parsed["username"], parsed["role"])
    db.commit()
    flash(request, "Usuario creado.", "ok")
    return redirect("/usuarios")


@router.post("/usuarios/{user_id}/editar")
def edit_user(
    user_id: int,
    request: Request,
    role: str = Form(""),
    active: str = Form(""),
    password: str = Form(""),
    email: str = Form(""),
    twofa: str = Form(""),
    devices_sent: str = Form(""),
    device_ids: list[int] = Form(default_factory=list),
    folder_ids: list[int] = Form(default_factory=list),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(User, user_id)
    if row is None or row.username == request.app.state.settings.admin_username:
        raise Missing()
    clean_email, email_error = _clean_email(email)
    form = {
        "username": row.username,
        "role": role,
        "active": active,
        "password": password,
        "email": clean_email,
        "twofa": twofa,
        "device_ids": device_ids,
        "folder_ids": folder_ids,
        "user_id": row.id,
    }
    parsed, errors = parse_edit_user(form, allow_default=allow_default_password(request))
    if email_error:
        errors.append(email_error)
    if parsed:
        if row.id == user.id and not parsed["active"]:
            errors.append("No puedes desactivar tu propio usuario.")
        guard = _guard_last_admin(db, row, will_be_active_admin=parsed["role"] == "admin" and parsed["active"])
        if guard:
            errors.append(guard)
    if parsed is None or errors:
        return _render_users(request, user, db, errors=errors, open_modal="editar", form=form, status_code=400)
    row.role = parsed["role"]
    row.active = parsed["active"]
    row.email = clean_email
    if parsed["password"]:
        row.password_hash = hash_password(parsed["password"])
    setup = _apply_twofa(row, twofa == "si")
    if setup:
        request.session["twofa_setup"] = setup
    if devices_sent == "si":
        replace_devices(db, row.id, [] if parsed["role"] == "admin" else device_ids)
        replace_folders(db, row.id, [] if parsed["role"] == "admin" else folder_ids)
    add_audit(db, user, "usuario_editar", row.username, parsed["role"])
    db.commit()
    flash(request, "Usuario actualizado.", "ok")
    return redirect("/usuarios")


@router.post("/usuarios/{user_id}/activo")
def toggle_user(
    user_id: int,
    request: Request,
    active: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(User, user_id)
    if row is None or row.username == request.app.state.settings.admin_username:
        raise Missing()
    will_active = active == "si"
    if row.id == user.id and not will_active:
        flash(request, "No puedes desactivar tu propio usuario.", "error")
        return redirect("/usuarios")
    guard = _guard_last_admin(db, row, will_be_active_admin=row.role == "admin" and will_active)
    if guard:
        flash(request, guard, "error")
        return redirect("/usuarios")
    row.active = will_active
    add_audit(db, user, "usuario_editar", row.username, "activo" if will_active else "inactivo")
    db.commit()
    return redirect("/usuarios")


@router.post("/usuarios/{user_id}/eliminar")
def delete_user(
    user_id: int,
    request: Request,
    confirm: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(User, user_id)
    if row is None or row.username == request.app.state.settings.admin_username:
        raise Missing()
    if confirm != "si":
        flash(request, "Confirma la eliminación del usuario.", "error")
        return redirect("/usuarios")
    if row.id == user.id:
        flash(request, "No puedes eliminar tu propio usuario.", "error")
        return redirect("/usuarios")
    guard = _guard_last_admin(db, row, will_be_active_admin=False)
    if guard:
        flash(request, guard, "error")
        return redirect("/usuarios")
    name = row.username
    db.execute(delete(UserDevice).where(UserDevice.user_id == row.id))
    db.execute(delete(UserFolder).where(UserFolder.user_id == row.id))
    db.delete(row)
    add_audit(db, user, "usuario_eliminar", name, "")
    db.commit()
    flash(request, "Usuario eliminado.", "ok")
    return redirect("/usuarios")


@router.get("/placas")
def board_list(request: Request, user: User = Depends(require_admin)):
    return redirect("/instancias")


@router.post("/placas")
def board_create(
    request: Request,
    name: str = Form(""),
    memory_mb: str = Form(""),
    cpu: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    board_name = clean_folder_name(name)
    try:
        memory = int(memory_mb)
        cores = float(cpu)
    except ValueError:
        memory, cores = 0, 0
    if len(board_name) < 2:
        flash(request, "La placa necesita un nombre.", "warn")
        return redirect("/placas")
    if memory < 1024 or memory > 262144 or cores < 1 or cores > 128:
        flash(request, "La memoria va de 1024 a 262144 MB y la CPU de 1 a 128.", "warn")
        return redirect("/placas")
    if db.scalar(select(Board).where(func.lower(Board.name) == board_name.lower())):
        flash(request, "Ya existe una placa con ese nombre.", "warn")
        return redirect("/placas")
    db.add(Board(name=board_name, memory_mb=memory, cpu=cores, created_at=utcnow()))
    add_audit(db, user, "placa_crear", board_name, f"{memory} MB")
    db.commit()
    flash(request, "Placa creada.", "ok")
    return redirect("/placas")


@router.post("/placas/{board_id}/eliminar")
def board_delete(
    board_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    board = db.get(Board, board_id)
    if board is None:
        raise Missing()
    if db.scalar(select(func.count()).select_from(Instance).where(Instance.board_id == board.id)):
        flash(request, "Quita los dispositivos de la placa antes de eliminarla.", "warn")
        return redirect("/placas")
    add_audit(db, user, "placa_eliminar", board.name, "")
    db.delete(board)
    db.commit()
    flash(request, "Placa eliminada.", "ok")
    return redirect("/placas")


def load_proxy_rows(db: Session) -> list[Proxy]:
    rows = list(db.scalars(select(Proxy).order_by(Proxy.label, Proxy.host, Proxy.port)).all())
    for row in rows:
        data = {
            "protocol": row.protocol,
            "host": row.host,
            "port": row.port,
            "username": row.username,
            "password": row.password,
        }
        row.display = proxy_display(data, mask_password=True)
        row.line = proxy_display(data, mask_password=False)
        row.flag = country_flag(row.country_code)
    return rows


def _save_proxy(db: Session, parsed: dict, label: str) -> Proxy:
    row = Proxy(
        label=(label or "").strip()[:80] or f"{parsed['host']}:{parsed['port']}",
        protocol=str(parsed["protocol"]),
        host=str(parsed["host"])[:180],
        port=int(parsed["port"]),
        username=str(parsed["username"])[:180],
        password=str(parsed["password"])[:180],
        country_code="",
        country_name="",
        last_ip="",
        last_ok=False,
        last_message="",
        created_at=utcnow(),
    )
    db.add(row)
    return row


@router.get("/proxys")
def proxy_list(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    return render(request, "proxys.html", user, nav="proxys", proxies=load_proxy_rows(db))


@router.post("/proxys")
def proxy_create(
    request: Request,
    proxy: str = Form(""),
    label: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    try:
        parsed_rows = parse_proxy_lines(proxy)
    except ValueError as exc:
        flash(request, error_text(str(exc)), "warn")
        return redirect("/proxys")
    for index, parsed in enumerate(parsed_rows):
        name = label if index == 0 else ""
        _save_proxy(db, parsed, name)
    add_audit(db, user, "proxy_crear", f"{len(parsed_rows)}", "")
    db.commit()
    flash(request, "Proxy guardado." if len(parsed_rows) == 1 else f"{len(parsed_rows)} proxies guardados.", "ok")
    return redirect("/proxys")


@router.post("/proxys/{proxy_id}/editar")
def proxy_edit(
    proxy_id: int,
    request: Request,
    proxy: str = Form(""),
    label: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(Proxy, proxy_id)
    if row is None:
        raise Missing()
    try:
        parsed = parse_proxy_lines(proxy)[0]
    except ValueError as exc:
        flash(request, error_text(str(exc)), "warn")
        return redirect("/proxys")
    row.label = (label or "").strip()[:80] or f"{parsed['host']}:{parsed['port']}"
    row.protocol = str(parsed["protocol"])
    row.host = str(parsed["host"])[:180]
    row.port = int(parsed["port"])
    row.username = str(parsed["username"])[:180]
    row.password = str(parsed["password"])[:180]
    row.country_code = ""
    row.country_name = ""
    row.last_ip = ""
    row.last_ok = False
    row.last_message = ""
    add_audit(db, user, "proxy_editar", row.label, "")
    db.commit()
    flash(request, "Proxy actualizado.", "ok")
    return redirect("/proxys")


@router.post("/proxys/{proxy_id}/eliminar")
def proxy_delete(
    proxy_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(Proxy, proxy_id)
    if row is None:
        raise Missing()
    for instance in db.scalars(select(Instance).where(Instance.proxy_id == row.id)).all():
        instance.proxy_id = None
    add_audit(db, user, "proxy_eliminar", row.label, "")
    db.delete(row)
    db.commit()
    flash(request, "Proxy eliminado.", "ok")
    return redirect("/proxys")


@router.post("/proxys/{proxy_id}/probar")
def proxy_probe(
    proxy_id: int,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(Proxy, proxy_id)
    if row is None:
        raise Missing()
    result = test_proxy(
        {
            "protocol": row.protocol,
            "host": row.host,
            "port": row.port,
            "username": row.username,
            "password": row.password,
        }
    )
    row.last_ok = bool(result.get("ok"))
    row.country_code = str(result.get("country_code") or "")
    row.country_name = str(result.get("country_name") or "")
    row.last_ip = str(result.get("ip") or "")
    if result.get("ok"):
        place = row.country_name or row.country_code or "país desconocido"
        row.last_message = f"OK — {place}" + (f" ({row.last_ip})" if row.last_ip else "")
    else:
        row.last_message = error_text(str(result.get("error") or "test_failed"))
    db.commit()
    return JSONResponse(
        {
            "ok": row.last_ok,
            "message": row.last_message,
            "country": row.country_name,
            "country_code": row.country_code,
            "flag": country_flag(row.country_code),
            "ip": row.last_ip,
        }
    )


@router.post("/instancias/{instance_id}/proxy")
def assign_instance_proxy(
    instance_id: int,
    request: Request,
    proxy_id: str = Form(""),
    next_url: str = Form("/instancias"),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    chosen = None
    if proxy_id.strip():
        if not proxy_id.strip().isdigit():
            raise Missing()
        chosen = db.get(Proxy, int(proxy_id))
        if chosen is None:
            raise Missing()
    instance.proxy_id = chosen.id if chosen else None
    instance.updated_at = utcnow()
    add_audit(db, user, "instancia_proxy", instance.name, chosen.label if chosen else "sin proxy")
    db.commit()
    instance.guest_proxy = chosen
    try:
        state = request.app.state.docker.sync_guest_proxy(instance)
    except DockerOpError as exc:
        flash(request, f"Proxy guardado, pero el Android no pudo usarlo: {exc}", "error")
        target = next_url if next_url.startswith("/instancias") else "/instancias"
        return redirect(target)
    if state == "applied":
        flash(request, "El dispositivo ya usa ese proxy.", "ok")
    elif state == "cleared":
        flash(request, "El dispositivo ya no usa proxy.", "ok")
    else:
        flash(request, "Proxy guardado. El Android lo usa cuando el dispositivo está encendido.", "ok")
    target = next_url if next_url.startswith("/instancias") else "/instancias"
    return redirect(target)


@router.get("/auditoria")
def audit(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    purge_audit(db)
    db.commit()
    rows = list(db.scalars(select(AuditLog).order_by(AuditLog.created_at.desc()).limit(200)).all())
    return render(request, "audit.html", user, nav="auditoria", rows=rows, days=audit_keep_days(db))


@router.post("/auditoria/dias")
def audit_days(
    request: Request,
    days: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    try:
        value = int(days)
    except ValueError:
        value = 0
    if value < 1 or value > 3650:
        flash(request, "Los días tienen que estar entre 1 y 3650.", "warn")
        return redirect("/auditoria")
    row = db.get(Setting, "audit_days")
    if row is None:
        db.add(Setting(key="audit_days", value=str(value)))
    else:
        row.value = str(value)
    purge_audit(db)
    db.commit()
    flash(request, "La auditoría se borra sola después de esos días.", "ok")
    return redirect("/auditoria")


@router.post("/auditoria/borrar")
def audit_clear(
    request: Request,
    confirm: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    if confirm != "si":
        flash(request, "Confirma que quieres borrar la auditoría.", "warn")
        return redirect("/auditoria")
    db.execute(delete(AuditLog))
    db.commit()
    flash(request, "Auditoría borrada.", "ok")
    return redirect("/auditoria")


def _read_upload(upload, limit: int = 64_000) -> str:
    raw = upload.file.read(limit + 1)
    if len(raw) > limit:
        raise FormExpired()
    return raw.decode("utf-8", errors="replace")


def _store_profile(db: Session, user: User, profile: dict) -> DeviceProfile:
    payload = dumps_profile(export_profile_dict(profile))
    if len(payload) > 7900:
        raise ValueError("El perfil es demasiado grande.")
    row = db.scalar(select(DeviceProfile).where(DeviceProfile.name == profile["name"]))
    if row is None:
        row = DeviceProfile(name=profile["name"], payload=payload, created_at=utcnow())
        db.add(row)
    else:
        row.payload = payload
    add_audit(db, user, "perfil_guardar", profile["name"], "")
    return row


def export_profile_dict(profile: dict) -> dict:
    identity = profile["identity"]
    return {
        "version": 1,
        "kind": "perfil-dispositivo",
        "name": profile["name"],
        "image": profile["image"],
        "memory_mb": profile["memory_mb"],
        "cpu": profile["cpu"],
        "width": profile["width"],
        "height": profile["height"],
        "dpi": profile["dpi"],
        "fps": profile["fps"],
        "use_memfd": profile["use_memfd"],
        "description": profile.get("description") or "",
        "identity": {
            "brand": identity.brand,
            "manufacturer": identity.manufacturer,
            "model": identity.model,
            "product_name": identity.product_name,
            "device": identity.device,
            "serial": identity.serial,
            "wifi_mac": identity.wifi_mac,
            "android_id": identity.android_id,
            "imei": identity.imei,
            "sensor_accel": identity.sensor_accel,
            "sensor_gyro": identity.sensor_gyro,
            "sensor_light": identity.sensor_light,
        },
    }


@router.get("/instancias/{instance_id}/perfil.json")
def export_instance_profile(
    instance_id: int,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)
    body = dumps_profile(export_profile(instance)).encode("utf-8")
    return Response(
        content=body,
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{instance.name}-perfil.json"'},
    )


@router.post("/instancias/{instance_id}/perfil")
def apply_instance_profile(
    instance_id: int,
    request: Request,
    profile_id: str = Form(""),
    archivo: UploadFile | None = File(None),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    raw = ""
    if archivo is not None and archivo.filename:
        raw = _read_upload(archivo)
    elif profile_id.isdigit():
        saved = db.get(DeviceProfile, int(profile_id))
        raw = saved.payload if saved else ""
    profile, error = loads_profile(raw) if raw else (None, "Elige un perfil guardado o un archivo JSON.")
    if error or profile is None:
        flash(request, error or "No se pudo leer el perfil.", "warn")
        return redirect(f"/instancias/{instance.id}")
    apply_profile(instance, profile)
    instance.updated_at = utcnow()
    add_audit(db, user, "perfil_aplicar", instance.name, profile["name"])
    db.commit()
    flash(request, "Perfil aplicado. Reinicia el dispositivo para que el arranque use la identidad nueva.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.post("/instancias/{instance_id}/perfil/guardar")
def save_instance_profile(
    instance_id: int,
    request: Request,
    name: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    exported = export_profile(instance, name.strip() or instance.name)
    profile, error = loads_profile(dumps_profile(exported))
    if error or profile is None:
        flash(request, error or "No se pudo guardar el perfil.", "warn")
        return redirect(f"/instancias/{instance.id}")
    try:
        _store_profile(db, user, profile)
        db.commit()
    except ValueError as exc:
        flash(request, str(exc), "warn")
        return redirect(f"/instancias/{instance.id}")
    flash(request, f"Perfil «{profile['name']}» guardado.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.get("/perfiles")
def profiles_page(request: Request, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    return render(
        request,
        "profiles.html",
        user,
        nav="perfiles",
        profiles=list(db.scalars(select(DeviceProfile).order_by(DeviceProfile.name)).all()),
    )


@router.post("/perfiles")
def import_profile_file(
    request: Request,
    archivo: UploadFile = File(...),
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    profile, error = loads_profile(_read_upload(archivo))
    if error or profile is None:
        flash(request, error or "No se pudo importar el perfil.", "warn")
        return redirect("/perfiles")
    try:
        _store_profile(db, user, profile)
        db.commit()
    except ValueError as exc:
        flash(request, str(exc), "warn")
        return redirect("/perfiles")
    flash(request, f"Perfil «{profile['name']}» importado.", "ok")
    return redirect("/perfiles")


@router.get("/perfiles/{profile_id}.json")
def download_profile(profile_id: int, user: User = Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(DeviceProfile, profile_id)
    if row is None:
        raise Missing()
    return Response(
        content=row.payload.encode("utf-8"),
        media_type="application/json",
        headers={"Content-Disposition": f'attachment; filename="{row.name}.json"'},
    )


@router.post("/perfiles/{profile_id}/eliminar")
def delete_profile(
    profile_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(DeviceProfile, profile_id)
    if row is None:
        raise Missing()
    add_audit(db, user, "perfil_eliminar", row.name, "")
    db.delete(row)
    db.commit()
    flash(request, "Perfil eliminado.", "ok")
    return redirect("/perfiles")


@router.post("/instancias/{instance_id}/copias")
def create_device_snapshot(
    instance_id: int,
    request: Request,
    label: str = Form(""),
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    clean = re.sub(r"\s+", " ", (label or "").strip())[:40]
    filename = utcnow().strftime("%Y%m%d-%H%M%S.tar.gz")
    target = snapshot_root(request.app.state.settings.data_dir, instance.id) / filename
    try:
        request.app.state.docker.archive_volume(instance, target)
    except DockerOpError as exc:
        flash(request, str(exc), "warn")
        return redirect(f"/instancias/{instance.id}")
    size_mb = max(int(target.stat().st_size / (1024 * 1024)), 1)
    db.add(
        DeviceSnapshot(
            instance_id=instance.id,
            label=clean,
            filename=filename,
            size_mb=size_mb,
            created_at=utcnow(),
        )
    )
    add_audit(db, user, "snapshot_crear", instance.name, clean or filename)
    db.flush()
    rows = list(
        db.scalars(
            select(DeviceSnapshot)
            .where(DeviceSnapshot.instance_id == instance.id)
            .order_by(DeviceSnapshot.created_at.desc())
        ).all()
    )
    for stale in rows[MAX_PER_DEVICE:]:
        path = archive_path(request.app.state.settings.data_dir, instance.id, stale.filename)
        if path:
            path.unlink(missing_ok=True)
        db.delete(stale)
    db.commit()
    flash(request, "Copia del dispositivo creada.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.post("/instancias/{instance_id}/copias/{snapshot_id}/restaurar")
def restore_device_snapshot(
    instance_id: int,
    snapshot_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    row = db.get(DeviceSnapshot, snapshot_id)
    if row is None or row.instance_id != instance.id:
        raise Missing()
    path = archive_path(request.app.state.settings.data_dir, instance.id, row.filename)
    if path is None:
        flash(request, "El archivo de la copia no es válido.", "warn")
        return redirect(f"/instancias/{instance.id}")
    try:
        request.app.state.docker.restore_volume(instance, path)
    except DockerOpError as exc:
        flash(request, str(exc), "warn")
        return redirect(f"/instancias/{instance.id}")
    add_audit(db, user, "snapshot_restaurar", instance.name, row.filename)
    db.commit()
    flash(request, "Copia restaurada. El dispositivo sigue detenido hasta que lo inicies.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.post("/instancias/{instance_id}/copias/{snapshot_id}/eliminar")
def delete_device_snapshot(
    instance_id: int,
    snapshot_id: int,
    request: Request,
    user: User = Depends(require_admin),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_instance(db, instance_id)
    row = db.get(DeviceSnapshot, snapshot_id)
    if row is None or row.instance_id != instance.id:
        raise Missing()
    path = archive_path(request.app.state.settings.data_dir, instance.id, row.filename)
    if path:
        path.unlink(missing_ok=True)
    add_audit(db, user, "snapshot_eliminar", instance.name, row.filename)
    db.delete(row)
    db.commit()
    flash(request, "Copia eliminada.", "ok")
    return redirect(f"/instancias/{instance.id}")


@router.get("/instancias/{instance_id}/flujo")
def live_stream(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)

    def frames():
        misses = 0
        while misses < 30:
            blob = request.app.state.docker.jpeg_frame(instance)
            if not blob:
                misses += 1
                time.sleep(0.35)
                continue
            misses = 0
            yield b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(blob)).encode() + b"\r\n\r\n" + blob + b"\r\n"
            time.sleep(0.08)

    return StreamingResponse(
        frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@router.post("/instancias/{instance_id}/gesto")
def gesto(
    instance_id: int,
    request: Request,
    x1: int = Form(0),
    y1: int = Form(0),
    x2: int = Form(0),
    y2: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_allowed_instance(db, user, instance_id)
    try:
        request.app.state.docker.swipe(instance, x1, y1, x2, y2)
    except DockerOpError:
        return Response(status_code=409)
    return Response(status_code=204)


@router.get("/cuenta")
def account(request: Request, user: User = Depends(require_user)):
    pending = request.session.get("pending_2fa_secret") or ""
    qr = ""
    uri = ""
    if pending:
        uri = provisioning_uri(pending, user.username)
        qr = qr_svg(uri)
    return render(
        request,
        "account.html",
        user,
        nav="cuenta",
        pending_secret=pending,
        qr_svg=qr,
        otp_uri=uri,
    )


@router.post("/cuenta/2fa/preparar")
def account_prepare_2fa(
    request: Request,
    user: User = Depends(require_user),
    _: str = Depends(require_csrf),
):
    request.session["pending_2fa_secret"] = new_secret()
    return redirect("/cuenta")


@router.post("/cuenta/2fa/activar")
def account_enable_2fa(
    request: Request,
    code: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    secret = request.session.get("pending_2fa_secret") or ""
    row = db.get(User, user.id)
    if row is None or not secret or not verify_code(secret, code):
        flash(request, "El código no coincide. Vuelve a escanear el QR e inténtalo.", "warn")
        return redirect("/cuenta")
    row.twofa_secret = secret
    row.twofa_enabled = True
    request.session.pop("pending_2fa_secret", None)
    add_audit(db, row, "twofa_activar", row.username, "")
    db.commit()
    flash(request, "Segundo factor activado. El próximo ingreso pedirá el código.", "ok")
    return redirect("/cuenta")


@router.post("/cuenta/2fa/apagar")
def account_disable_2fa(
    request: Request,
    password: str = Form(""),
    code: str = Form(""),
    user: User = Depends(require_user),
    db: Session = Depends(get_db),
    _: str = Depends(require_csrf),
):
    row = db.get(User, user.id)
    if row is None or not verify_password(password, row.password_hash) or not verify_code(row.twofa_secret or "", code):
        flash(request, "Clave o código incorrectos.", "warn")
        return redirect("/cuenta")
    row.twofa_enabled = False
    row.twofa_secret = ""
    add_audit(db, row, "twofa_apagar", row.username, "")
    db.commit()
    flash(request, "Segundo factor apagado.", "ok")
    return redirect("/cuenta")


def _metrics_allowed(request: Request) -> bool:
    settings = request.app.state.settings
    supplied = request.query_params.get("token", "")
    header = request.headers.get("authorization", "")
    if header.lower().startswith("bearer "):
        supplied = header.split(" ", 1)[1].strip()
    if settings.metrics_token:
        return secrets.compare_digest(supplied, settings.metrics_token)
    if settings.env in {"development", "test"}:
        return True
    host = request.client.host if request.client else ""
    return host in {"127.0.0.1", "::1"}


@router.get("/metrics")
def metrics(request: Request, db: Session = Depends(get_db)):
    if not _metrics_allowed(request):
        return Response("forbidden\n", status_code=403, media_type="text/plain")
    instances = list(db.scalars(select(Instance)).all())
    snap = request.app.state.docker.snapshot()
    apply_runtime(instances, snap)
    _host, _snap, _alerts, body = current_metrics(
        request.app.state.docker,
        instances,
        expect_docker=sys.platform.startswith("linux"),
    )
    return Response(body, media_type="text/plain; version=0.0.4")


def _post_alerts(url: str, alerts: list[dict]) -> None:
    payload = json.dumps({"alerts": alerts}).encode("utf-8")
    req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
    urllib.request.urlopen(req, timeout=5).close()


def alert_worker(app, stop_event: threading.Event) -> None:
    url = (app.state.settings.alert_webhook_url or "").strip()
    if not url.startswith("https://") and not url.startswith("http://"):
        return
    previous = ""
    while not stop_event.wait(60):
        db = app.state.SessionLocal()
        try:
            instances = list(db.scalars(select(Instance)).all())
        finally:
            db.close()
        snap = app.state.docker.snapshot()
        apply_runtime(instances, snap)
        _host, _snap, alerts, _body = current_metrics(
            app.state.docker,
            instances,
            expect_docker=sys.platform.startswith("linux"),
        )
        current = json.dumps(alerts, sort_keys=True)
        if not alerts or current == previous:
            previous = current
            continue
        previous = current
        try:
            _post_alerts(url, alerts)
        except Exception:
            logger.warning("No se pudo enviar el webhook de alertas")


@router.get("/servidor")
def server(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    settings = request.app.state.settings
    snap = request.app.state.docker.snapshot()
    host = host_snapshot()
    instances, _running = load_instances(db, snap, user)
    planned_mb = sum(int(item.memory_mb) for item in instances)
    planned_cpu = sum(float(item.cpu) for item in instances)
    running_mb = sum(int(item.memory_mb) for item in instances if item.is_running)
    running_cpu = sum(float(item.cpu) for item in instances if item.is_running)
    warnings = capacity_warnings(
        host,
        docker_total_mb=snap.get("memory_total_mb"),
        docker_cpus=snap.get("cpus"),
        allocated_mb=planned_mb,
        allocated_cpu=planned_cpu,
    )
    return render(
        request,
        "server.html",
        user,
        nav="servidor",
        snap=snap,
        host=host,
        host_warnings=warnings,
        running_mb=running_mb,
        running_cpu=running_cpu,
        planned_mb=planned_mb,
        planned_cpu=planned_cpu,
        backups=list_backups(settings.data_dir),
        last_backup=getattr(request.app.state, "last_backup", None),
        security={
            "session_secure": settings.session_secure,
            "trust_proxy": settings.trust_proxy,
            "env": settings.env,
            "max_instances": settings.max_instances,
            "backup_interval_hours": settings.backup_interval_hours,
            "backup_keep": settings.backup_keep,
            "salud_token_set": bool(settings.salud_token),
            "metrics_token_set": bool(settings.metrics_token),
            "alert_webhook": bool(settings.alert_webhook_url),
        },
        alerts=current_metrics(
            request.app.state.docker,
            instances,
            expect_docker=sys.platform.startswith("linux"),
        )[2],
    )


@router.post("/servidor/copia")
def server_backup(
    request: Request,
    user: User = Depends(require_admin),
    _: str = Depends(require_csrf),
):
    result = create_backup(request.app.state.settings)
    request.app.state.last_backup = result
    if result.get("ok"):
        flash(request, f"Copia creada: {result.get('name')}", "ok")
    else:
        flash(request, result.get("message") or "No se pudo crear la copia.", "warn")
    return redirect("/servidor")


@router.get("/api/servidor/host")
def api_server_host(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    snap = request.app.state.docker.snapshot()
    host = host_snapshot()
    instances, _running = load_instances(db, snap, user)
    planned_mb = sum(int(item.memory_mb) for item in instances)
    planned_cpu = sum(float(item.cpu) for item in instances)
    return {
        "ok": True,
        "host": host,
        "docker": {
            "ok": bool(snap.get("ok")),
            "memory_total_mb": snap.get("memory_total_mb"),
            "cpus": snap.get("cpus"),
        },
        "planned_mb": planned_mb,
        "planned_cpu": planned_cpu,
        "warnings": capacity_warnings(
            host,
            docker_total_mb=snap.get("memory_total_mb"),
            docker_cpus=snap.get("cpus"),
            allocated_mb=planned_mb,
            allocated_cpu=planned_cpu,
        ),
    }


@router.get("/instancias/{instance_id}/pantalla")
def pantalla(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)
    frame = request.app.state.docker.screencap(instance)
    state_fn = getattr(request.app.state.docker, "screen_state", None)
    state = state_fn(instance) if state_fn else ("ready" if frame else "booting")
    uptime_fn = getattr(request.app.state.docker, "screen_uptime", None)
    uptime = int(uptime_fn(instance) if uptime_fn else 0)
    hint_fn = getattr(request.app.state.docker, "boot_hint", None)
    hint = (hint_fn(instance) if hint_fn else "") or ""
    headers = {
        "Cache-Control": "no-store",
        "X-Screen-State": state or "booting",
        "X-Uptime-Sec": str(max(0, uptime)),
        "X-Boot-Hint": hint[:180],
    }
    if not frame or state != "ready":
        return Response(status_code=204, headers=headers)
    return Response(content=frame, media_type="image/png", headers=headers)


@router.get("/instancias/{instance_id}/pantalla-guardada")
def pantalla_guardada(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)
    fn = getattr(request.app.state.docker, "last_frame", None)
    frame = fn(instance) if fn else None
    if not frame:
        return Response(status_code=204, headers={"Cache-Control": "no-store"})
    return Response(content=frame, media_type="image/png", headers={"Cache-Control": "no-store"})


@router.post("/instancias/{instance_id}/toque")
def toque(
    instance_id: int,
    request: Request,
    x: int = Form(0),
    y: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_allowed_instance(db, user, instance_id)
    try:
        request.app.state.docker.tap(instance, x, y)
    except DockerOpError:
        return Response(status_code=409)
    return Response(status_code=204)


@router.post("/instancias/{instance_id}/tecla")
def tecla(
    instance_id: int,
    request: Request,
    code: int = Form(0),
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
    _: str = Depends(require_csrf),
):
    instance = get_allowed_instance(db, user, instance_id)
    fn = getattr(request.app.state.docker, "keyevent", None)
    if fn is None:
        return Response(status_code=409)
    try:
        fn(instance, code)
    except DockerOpError:
        return Response(status_code=409)
    return Response(status_code=204)


@router.get("/api/metricas")
def api_metrics(request: Request, user: User = Depends(require_user), db: Session = Depends(get_devices_db)):
    instances, _running = load_instances(db, {"ok": False, "runtime": {}}, user)
    return request.app.state.docker.metrics(instances)


@router.get("/api/instancias/{instance_id}/estado")
def api_estado(
    instance_id: int,
    request: Request,
    user: User = Depends(require_user),
    db: Session = Depends(get_devices_db),
):
    instance = get_allowed_instance(db, user, instance_id)
    docker = request.app.state.docker
    live = docker.stats(instance)
    try:
        logs = docker.logs(instance)
    except DockerOpError:
        logs = ""
    live["ok"] = not live.get("message")
    live["logs"] = logs
    job = getattr(instance, "power_job", "") or ""
    if instance.status == "iniciando" or job:
        live["status_label"] = JOB_LABELS.get(job, "iniciando")
        live["job"] = job
    else:
        live["status_label"] = STATUS_LABELS.get(live.get("status"), live.get("status") or "")
        live["job"] = ""
    hint_fn = getattr(docker, "boot_hint", None)
    live["boot_hint"] = hint_fn(instance) if hint_fn else ""
    up_fn = getattr(docker, "screen_uptime", None)
    live["uptime"] = int(up_fn(instance) if up_fn else 0)
    live["db_status"] = instance.status
    return live


def init_app_state(app: FastAPI, settings) -> None:
    app.state.db_warning = ""
    try:
        engine, session_factory = create_session_factory(settings.database_url)
    except Exception as exc:
        if is_sqlite_url(settings.database_url):
            raise
        logger.exception("PostgreSQL no abrió (%s). El panel usa SQLite local para no dejar 502.", exc)
        fallback = f"sqlite:///{(settings.data_dir / 'panel.db').as_posix()}"
        engine, session_factory = create_session_factory(fallback)
        app.state.db_warning = (
            "PostgreSQL no respondió. El panel arrancó con la base local. "
            "Revisa DATABASE_URI, pg_hba (red Docker 172.16.0.0/12) y que el contenedor llegue a host.docker.internal:5432."
        )
    app.state.settings = settings
    app.state.engine = engine
    app.state.SessionLocal = session_factory
    app.state.docker = DockerService(
        screen_dir=settings.data_dir / "screens",
        background=settings.env != "test",
    )
    app.state.limiter = LoginLimiter()
    ensure_admin(session_factory, settings)
    if settings.env == "test" or not is_sqlite_url(settings.database_url):
        app.state.PlayerSession = session_factory
    else:
        player_file = settings.data_dir / "dispositivos.db"
        legacy = Path(__file__).resolve().parents[2] / "multipremium" / "data" / "dispositivos.db"
        if not player_file.exists() and legacy.is_file():
            player_file.write_bytes(legacy.read_bytes())
        player_url = f"sqlite:///{player_file.as_posix()}"
        _player_engine, player_factory = create_session_factory(player_url)
        app.state.PlayerEngine = _player_engine
        app.state.PlayerSession = player_factory
        sync_users(session_factory, player_factory)
    db = session_factory()
    try:
        purge_audit(db)
        db.commit()
    finally:
        db.close()


@asynccontextmanager
async def app_lifespan(app: FastAPI):
    stop_event = threading.Event()
    app.state.last_backup = {"ok": False, "message": "Todavía no hay copia automática."}
    worker = threading.Thread(
        target=backup_worker,
        args=(app, stop_event),
        name="panel-backup",
        daemon=True,
    )
    worker.start()
    alerts = threading.Thread(
        target=alert_worker,
        args=(app, stop_event),
        name="panel-alerts",
        daemon=True,
    )
    alerts.start()
    yield
    stop_event.set()
    worker.join(timeout=3)
    alerts.join(timeout=1)


def _include_multipremium(app: FastAPI) -> None:
    root = Path(__file__).resolve().parents[2]
    player = root / "multipremium" / "player.py"
    if not player.is_file():
        return
    root_text = str(root)
    if root_text not in sys.path:
        sys.path.insert(0, root_text)
    from multipremium.player import router as player_router

    app.include_router(player_router)


def create_app(settings=None) -> FastAPI:
    settings = settings or load_settings()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if settings.using_default_password:
        logger.warning(
            "Entorno de desarrollo. Usuario %s. Clave inicial admin-local-dev. Cámbiala antes de exponer el panel.",
            settings.admin_username,
        )
    app = FastAPI(
        title="Panel de entornos Android",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=app_lifespan,
    )
    app.add_middleware(
        SessionMiddleware,
        secret_key=settings.session_secret,
        session_cookie="entornos_session",
        max_age=60 * 60 * 12,
        same_site="lax",
        https_only=settings.session_secure,
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.include_router(router)
    _include_multipremium(app)
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")
    init_app_state(app, settings)

    @app.exception_handler(NeedLogin)
    async def _need_login(request: Request, _exc: NeedLogin):
        if request.url.path.startswith("/api/"):
            return JSONResponse({"ok": False, "message": "Necesitas entrar."}, status_code=401)
        return redirect(f"/login?next={quote(request.url.path)}")

    @app.exception_handler(Forbidden)
    async def _forbidden(_request: Request, _exc: Forbidden):
        return simple_page("Sin permiso", "Tu usuario no puede hacer esta acción.", 403)

    @app.exception_handler(FormExpired)
    async def _expired(_request: Request, _exc: FormExpired):
        return simple_page("Formulario vencido", "Vuelve a abrir la página e inténtalo otra vez.", 400)

    @app.exception_handler(Missing)
    async def _missing(_request: Request, _exc: Missing):
        return simple_page("No encontrado", "Ese registro no existe.", 404)

    return app


app = create_app()
