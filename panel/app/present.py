"""Textos, estados y la cuenta de capacidad que muestra el panel."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

STAGES = (1, 5, 10, 20, 50)

STATUS_LABELS = {
    "running": "en ejecución",
    "exited": "detenida",
    "created": "creada",
    "dead": "error",
    "paused": "pausada",
    "restarting": "reiniciando",
    "missing": "sin contenedor",
    "unknown": "sin confirmar",
}

DB_STATUS_LABELS = {
    "detenida": "detenida",
    "en_ejecucion": "en ejecución",
    "iniciando": "en segundo plano",
    "error": "error",
}

JOB_LABELS = {
    "start": "iniciando en segundo plano",
    "stop": "apagando en segundo plano",
    "restart": "reiniciando en segundo plano",
    "rebuild": "reconstruyendo en segundo plano",
}

ACTION_LABELS = {
    "login_ok": "Inicio de sesión",
    "login_fallido": "Intento fallido",
    "logout": "Cierre de sesión",
    "instancia_crear": "Creó un entorno",
    "instancia_editar": "Editó un entorno",
    "instancia_iniciar": "Inició un entorno",
    "instancia_detener": "Detuvo un entorno",
    "instancia_reiniciar": "Reinició un entorno",
    "instancia_reconstruir": "Reconstruyó un entorno",
    "instancia_recursos": "Cambió RAM, CPU o pantalla",
    "instancia_eliminar": "Eliminó un entorno",
    "instancia_error": "Error en un entorno",
    "usuario_crear": "Creó un usuario",
    "usuario_editar": "Editó un usuario",
    "usuario_eliminar": "Eliminó un usuario",
    "carpeta_crear": "Creó una carpeta",
    "carpeta_renombrar": "Cambió el nombre de una carpeta",
    "carpeta_eliminar": "Eliminó una carpeta",
    "instancia_mover": "Movió un dispositivo de carpeta",
    "instancia_proxy": "Asignó un proxy",
    "proxy_crear": "Guardó un proxy",
    "proxy_editar": "Editó un proxy",
    "proxy_eliminar": "Eliminó un proxy",
    "placa_crear": "Creó una placa",
    "placa_eliminar": "Eliminó una placa",
    "perfil_guardar": "Guardó un perfil",
    "perfil_aplicar": "Aplicó un perfil",
    "perfil_eliminar": "Eliminó un perfil",
    "snapshot_crear": "Creó una copia del dispositivo",
    "snapshot_restaurar": "Restauró una copia del dispositivo",
    "snapshot_eliminar": "Eliminó una copia del dispositivo",
    "twofa_activar": "Activó el segundo factor",
    "twofa_apagar": "Apagó el segundo factor",
}

ROLE_LABELS = {
    "admin": "administrador",
    "operator": "operador",
}

try:
    BOGOTA = ZoneInfo("America/Bogota")
except Exception:
    BOGOTA = timezone(timedelta(hours=-5))


def format_dt(value) -> str:
    if not value:
        return "—"
    if not isinstance(value, datetime):
        return str(value)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(BOGOTA).strftime("%d/%m/%Y %H:%M")


def format_cpu(value) -> str:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return "—"
    if number.is_integer():
        return str(int(number))
    return f"{number:.1f}"


def human_mb(value) -> str:
    if value is None:
        return "—"
    amount = int(value)
    if amount >= 1024 and amount % 1024 == 0:
        return f"{amount // 1024} GB"
    if amount > 1024:
        return f"{amount / 1024:.1f} GB"
    return f"{amount} MB"


def next_stage(running: int) -> int | None:
    for stage in STAGES:
        if running < stage:
            return stage
    return None


def memory_warning(allocated_mb: int, host_mb: int | None) -> str | None:
    if not host_mb or host_mb <= 0:
        return None
    if allocated_mb > host_mb * 0.85:
        return (
            f"La RAM asignada suma {allocated_mb} MB y el servidor tiene {host_mb} MB. "
            "Mide el consumo real antes de crear más entornos."
        )
    return None


def bar_bucket(allocated_mb: int, host_mb: int | None) -> tuple[int, int | None, bool]:
    if not host_mb:
        return 0, None, False
    pct = int(round(allocated_mb / host_mb * 100))
    bucket = max(0, min(10, int(round(min(pct, 100) / 10))))
    return bucket, pct, pct >= 85


def apply_runtime(instances, snap: dict) -> int:
    runtime = snap.get("runtime") or {}
    docker_ok = bool(snap.get("ok"))
    running = 0
    for inst in instances:
        inst.is_booting = False
        if docker_ok:
            info = runtime.get(inst.container_name)
            status = info["status"] if info else "missing"
            inst.runtime_status = status
            inst.runtime_label = STATUS_LABELS.get(status, status)
            inst.is_running = status == "running"
            job = getattr(inst, "power_job", "") or ""
            if inst.status == "iniciando" or job:
                inst.runtime_status = "starting"
                inst.runtime_label = JOB_LABELS.get(job, "en segundo plano")
                inst.is_booting = True
                if inst.is_running:
                    inst.runtime_status = "running"
        else:
            inst.runtime_status = "error" if inst.status == "error" else inst.status
            inst.runtime_label = DB_STATUS_LABELS.get(inst.status, inst.status)
            inst.is_running = inst.status == "en_ejecucion"
        if inst.is_running:
            running += 1
    return running
