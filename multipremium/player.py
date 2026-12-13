"""Ventana local de MultiPremium, sin cuentas. El panel sigue con su propio acceso."""

from __future__ import annotations

import secrets
import time
from pathlib import Path

from fastapi import APIRouter, Depends, Form, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, StreamingResponse
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.device_identity import apply_identity_to_instance, parse_identity_form
from app.docker_manager import DockerOpError, expected_container_name, expected_volume_name
from app.main import add_audit, client_ip, ensure_otros, get_devices_db, get_instance, load_folders, utcnow
from app.models import Instance
from app.present import apply_runtime
from app.validators import IMAGE_CHOICES, parse_instance_form, submitted_form

UI = Path(__file__).resolve().parent / "ui"
router = APIRouter()


def player_allowed(request: Request) -> bool:
    if request.session.get("mp_ok") == "1":
        return True
    host = client_ip(request)
    if host in {"127.0.0.1", "::1"}:
        return True
    settings = getattr(request.app.state, "settings", None)
    return settings is not None and settings.env == "test" and host == "testclient"


def require_local(request: Request) -> None:
    if player_allowed(request):
        return
    raise HTTPException(status_code=403, detail="MultiPremium solo se abre en este equipo.")


def accept_entry(request: Request, entrada: str) -> bool:
    settings = getattr(request.app.state, "settings", None)
    token = (getattr(settings, "multipremium_token", "") or "").strip()
    if not entrada or not token or not secrets.compare_digest(entrada, token):
        return False
    request.session["mp_ok"] = "1"
    return True


def _file(name: str) -> FileResponse:
    media = "text/html"
    if name.endswith(".css"):
        media = "text/css"
    elif name.endswith(".js"):
        media = "text/javascript"
    return FileResponse(UI / name, media_type=media)


@router.get("/escritorio/ping")
def escritorio_ping(_: None = Depends(require_local)):
    return {"app": "multipremium"}


@router.get("/escritorio")
def escritorio_page(request: Request, entrada: str = ""):
    if accept_entry(request, entrada):
        return RedirectResponse("/escritorio", status_code=303)
    require_local(request)
    return _file("index.html")


@router.get("/escritorio/app.css")
def escritorio_css(_: None = Depends(require_local)):
    return _file("app.css")


@router.get("/escritorio/app.js")
def escritorio_js(_: None = Depends(require_local)):
    return _file("app.js")


@router.get("/api/escritorio/estado")
def escritorio_estado(
    request: Request,
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    snap = request.app.state.docker.snapshot()
    instances = list(db.scalars(select(Instance).order_by(Instance.name)).all())
    running = apply_runtime(instances, snap)
    folders = {item.id: item.name for item in load_folders(db)}
    rows = [
        {
            "id": item.id,
            "name": item.name,
            "running": bool(item.is_running),
            "status": item.runtime_label,
            "folder": folders.get(item.folder_id, "otros"),
            "memory_mb": item.memory_mb,
            "cpu": item.cpu,
            "image": item.image,
            "width": item.width,
            "height": item.height,
            "error": item.last_error or "",
        }
        for item in instances
    ]
    return {
        "ok": True,
        "docker_ok": bool(snap.get("ok")),
        "docker_message": snap.get("message") or "",
        "running": running,
        "images": [{"id": value, "label": label} for value, label in IMAGE_CHOICES],
        "instances": rows,
    }


@router.post("/api/escritorio/instancias")
def escritorio_crear(
    request: Request,
    name: str = Form(""),
    image: str = Form(""),
    memory_mb: str = Form("1536"),
    cpu: str = Form("1"),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    count = db.scalar(select(func.count()).select_from(Instance)) or 0
    if count >= request.app.state.settings.max_instances:
        return JSONResponse({"ok": False, "message": "Llegaste al máximo de entornos."}, status_code=400)
    form = submitted_form(
        {
            "name": name,
            "image": image or IMAGE_CHOICES[0][0],
            "description": "Creado desde MultiPremium",
            "memory_mb": memory_mb or "1536",
            "cpu": cpu or "1",
            "width": "720",
            "height": "1280",
            "dpi": "320",
            "fps": "15",
            "use_memfd": "si",
            "identity_fill_unique": "si",
        }
    )
    spec, errors = parse_instance_form(form)
    identity, id_errors = parse_identity_form(form)
    errors.extend(id_errors)
    if spec and db.scalar(select(Instance).where(func.lower(Instance.name) == spec.name.lower())):
        errors.append("Ya existe un entorno con ese nombre.")
        spec = None
    if spec is None or identity is None:
        return JSONResponse({"ok": False, "message": errors[0] if errors else "No se pudo crear."}, status_code=400)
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
        last_error="",
        container_created=False,
        created_by_id=None,
        created_at=utcnow(),
        updated_at=utcnow(),
        folder_id=ensure_otros(db).id,
        board_id=None,
    )
    apply_identity_to_instance(instance, identity)
    db.add(instance)
    db.flush()
    add_audit(db, None, "instancia_crear", instance.name, "multipremium")
    db.commit()
    return {"ok": True, "id": instance.id, "name": instance.name}


@router.post("/api/escritorio/instancias/{instance_id}/editar")
def escritorio_editar(
    instance_id: int,
    name: str = Form(""),
    image: str = Form(""),
    memory_mb: str = Form(""),
    cpu: str = Form(""),
    width: str = Form(""),
    height: str = Form(""),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)
    form = submitted_form(
        {
            "name": (name or instance.name).strip().lower(),
            "image": image or instance.image,
            "description": instance.description or "",
            "memory_mb": memory_mb or str(instance.memory_mb),
            "cpu": cpu or str(instance.cpu),
            "width": width or str(instance.width),
            "height": height or str(instance.height),
            "dpi": str(instance.dpi),
            "fps": str(instance.fps),
            "use_memfd": "si" if instance.use_memfd else "",
        }
    )
    spec, errors = parse_instance_form(form)
    if spec and spec.name != instance.name:
        if instance.container_created:
            errors.append("El nombre ya no se puede cambiar porque el Android ya se creó.")
            spec = None
        elif db.scalar(select(Instance).where(func.lower(Instance.name) == spec.name.lower(), Instance.id != instance.id)):
            errors.append("Ya existe un entorno con ese nombre.")
            spec = None
    if spec is None:
        return JSONResponse({"ok": False, "message": errors[0] if errors else "No se pudo guardar."}, status_code=400)
    instance.name = spec.name
    instance.container_name = expected_container_name(spec.name)
    instance.volume_name = expected_volume_name(spec.name)
    instance.image = spec.image
    instance.memory_mb = spec.memory_mb
    instance.cpu = spec.cpu
    instance.width = spec.width
    instance.height = spec.height
    instance.updated_at = utcnow()
    add_audit(db, None, "instancia_editar", instance.name, "multipremium")
    db.commit()
    return {"ok": True, "id": instance.id, "name": instance.name}


@router.get("/escritorio/ventana")
def escritorio_ventana(_: None = Depends(require_local)):
    return _file("ventana.html")


@router.post("/api/escritorio/instancias/{instance_id}/energia")
def escritorio_energia(
    instance_id: int,
    request: Request,
    action: str = Form(""),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    if action not in {"start", "stop", "restart"}:
        return JSONResponse({"ok": False, "message": "Acción inválida."}, status_code=400)
    instance = get_instance(db, instance_id)
    from app.main import change_power

    change_power(request, db, None, instance, action)
    flash = request.session.get("flash") or {}
    return {"ok": flash.get("category") == "ok", "message": flash.get("message") or ""}


@router.post("/api/escritorio/instancias/{instance_id}/tecla")
def escritorio_tecla(
    instance_id: int,
    request: Request,
    code: int = Form(0),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)
    try:
        request.app.state.docker.keyevent(instance, code)
    except DockerOpError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=409)
    return {"ok": True}


@router.post("/escritorio/instancias/{instance_id}/toque")
def escritorio_toque(
    instance_id: int,
    request: Request,
    x: int = Form(0),
    y: int = Form(0),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)
    try:
        request.app.state.docker.tap(instance, x, y)
    except DockerOpError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=409)
    return {"ok": True}


@router.post("/escritorio/instancias/{instance_id}/gesto")
def escritorio_gesto(
    instance_id: int,
    request: Request,
    x1: int = Form(0),
    y1: int = Form(0),
    x2: int = Form(0),
    y2: int = Form(0),
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)
    try:
        request.app.state.docker.swipe(instance, x1, y1, x2, y2)
    except DockerOpError as exc:
        return JSONResponse({"ok": False, "message": str(exc)}, status_code=409)
    return {"ok": True}


@router.get("/escritorio/instancias/{instance_id}/flujo")
def escritorio_flujo(
    instance_id: int,
    request: Request,
    _: None = Depends(require_local),
    db: Session = Depends(get_devices_db),
):
    instance = get_instance(db, instance_id)

    def frames():
        misses = 0
        while misses < 30:
            blob = request.app.state.docker.jpeg_frame(instance)
            if not blob:
                misses += 1
                time.sleep(0.35)
                continue
            misses = 0
            yield (
                b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: "
                + str(len(blob)).encode()
                + b"\r\n\r\n"
                + blob
                + b"\r\n"
            )
            time.sleep(0.08)

    return StreamingResponse(
        frames(),
        media_type="multipart/x-mixed-replace; boundary=frame",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
