"""Validación de entornos e usuarios. La imagen solo puede ser de la lista cerrada."""

from __future__ import annotations

import re
from dataclasses import dataclass

from app.device_identity import identity_form_defaults, merge_identity_form

NAME_RE = re.compile(r"^[a-z][a-z0-9-]{1,30}[a-z0-9]$")
USER_RE = re.compile(r"^[a-z][a-z0-9_-]{2,31}$")

IMAGE_CHOICES: list[tuple[str, str]] = [
    ("redroid/redroid:16.0.0_64only-latest", "Android 16, solo 64 bits"),
    ("redroid/redroid:15.0.0_64only-latest", "Android 15, solo 64 bits"),
    ("redroid/redroid:14.0.0_64only-latest", "Android 14, solo 64 bits"),
    ("redroid/redroid:13.0.0_64only-latest", "Android 13, solo 64 bits"),
    ("redroid/redroid:12.0.0_64only-latest", "Android 12, solo 64 bits"),
]
ALLOWED_IMAGES = {value for value, _label in IMAGE_CHOICES}
IMAGE_LABELS = {value: label for value, label in IMAGE_CHOICES}

LIMITS = {
    "memory_mb": (1024, 6144),
    "width": (480, 1080),
    "height": (800, 1920),
    "dpi": (160, 480),
    "fps": (10, 30),
}


@dataclass(frozen=True)
class InstanceSpec:
    name: str
    image: str
    description: str
    memory_mb: int
    cpu: float
    width: int
    height: int
    dpi: int
    fps: int
    use_memfd: bool


def default_form() -> dict[str, str]:
    form = {
        "name": "",
        "image": IMAGE_CHOICES[0][0],
        "description": "",
        "memory_mb": "1536",
        "cpu": "1",
        "width": "720",
        "height": "1280",
        "dpi": "320",
        "fps": "15",
        "use_memfd": "si",
    }
    form.update(identity_form_defaults())
    return form


def submitted_form(source) -> dict[str, str]:
    form = default_form()
    for key in form:
        if key in (
            "use_memfd",
            "identity_sensor_accel",
            "identity_sensor_gyro",
            "identity_sensor_light",
            "identity_fill_unique",
        ):
            form[key] = "si" if source.get(key) == "si" else ""
        elif source.get(key) is not None:
            form[key] = str(source.get(key)).strip()
    return form


def form_from_instance(instance) -> dict[str, str]:
    form = default_form()
    form.update(
        {
            "name": instance.name,
            "image": instance.image,
            "description": instance.description or "",
            "memory_mb": str(instance.memory_mb),
            "cpu": f"{float(instance.cpu):g}",
            "width": str(instance.width),
            "height": str(instance.height),
            "dpi": str(instance.dpi),
            "fps": str(instance.fps),
            "use_memfd": "si" if instance.use_memfd else "",
        }
    )
    merge_identity_form(form, instance)
    return form


def _parse_int(raw: str, label: str, low: int, high: int, errors: list[str]) -> int:
    try:
        number = int(str(raw).strip())
    except (TypeError, ValueError):
        errors.append(f"{label} debe ser un número entero.")
        return low
    if not low <= number <= high:
        errors.append(f"{label} debe estar entre {low} y {high}.")
    return number


def parse_instance_form(form: dict, *, fixed_name: str | None = None) -> tuple[InstanceSpec | None, list[str]]:
    errors: list[str] = []
    if fixed_name is None:
        name = (form.get("name") or "").strip().lower()
        if not NAME_RE.fullmatch(name):
            errors.append(
                "El nombre usa minúsculas, números y guiones, de 3 a 32 caracteres, y empieza por una letra."
            )
    else:
        name = fixed_name
        if not NAME_RE.fullmatch(name):
            errors.append("El nombre guardado del entorno no es válido.")

    image = (form.get("image") or "").strip()
    if image not in ALLOWED_IMAGES:
        errors.append("La imagen tiene que ser una de la lista.")

    description = " ".join((form.get("description") or "").split())
    if len(description) > 200:
        errors.append("La descripción admite hasta 200 caracteres.")

    memory_mb = _parse_int(form.get("memory_mb", ""), "La memoria", *LIMITS["memory_mb"], errors)
    width = _parse_int(form.get("width", ""), "El ancho", *LIMITS["width"], errors)
    height = _parse_int(form.get("height", ""), "El alto", *LIMITS["height"], errors)
    dpi = _parse_int(form.get("dpi", ""), "La densidad", *LIMITS["dpi"], errors)
    fps = _parse_int(form.get("fps", ""), "Los cuadros por segundo", *LIMITS["fps"], errors)

    cpu_raw = str(form.get("cpu", "")).strip().replace(",", ".")
    try:
        cpu = float(cpu_raw)
    except ValueError:
        errors.append("La CPU debe ser un número.")
        cpu = 1.0
    else:
        if not 0.5 <= cpu <= 4 or abs(cpu * 2 - round(cpu * 2)) > 1e-6:
            errors.append("La CPU va de 0.5 a 4, en pasos de 0.5.")

    if errors:
        return None, errors
    return (
        InstanceSpec(
            name=name,
            image=image,
            description=description,
            memory_mb=memory_mb,
            cpu=cpu,
            width=width,
            height=height,
            dpi=dpi,
            fps=fps,
            use_memfd=form.get("use_memfd") == "si",
        ),
        [],
    )


DEV_PASSWORDS = {"admin-local-dev", "cambia-esta-clave"}


def password_error(password: str, *, allow_default: bool) -> str | None:
    if len(password) < 10:
        return "La clave debe tener al menos 10 caracteres."
    if len(password) > 200:
        return "La clave admite hasta 200 caracteres."
    if not allow_default and password in DEV_PASSWORDS:
        return "Esa clave solo sirve para el entorno de desarrollo."
    return None


def parse_new_user(form: dict, *, allow_default: bool) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    username = (form.get("username") or "").strip().lower()
    if not USER_RE.fullmatch(username):
        errors.append("El usuario usa minúsculas, números, guion o guion bajo, de 3 a 32 caracteres.")
    password = form.get("password") or ""
    message = password_error(password, allow_default=allow_default)
    if message:
        errors.append(message)
    role = (form.get("role") or "").strip()
    if role not in {"admin", "operator"}:
        errors.append("El rol tiene que ser administrador u operador.")
    if errors:
        return None, errors
    return {"username": username, "password": password, "role": role}, []


def parse_edit_user(form: dict, *, allow_default: bool) -> tuple[dict | None, list[str]]:
    errors: list[str] = []
    role = (form.get("role") or "").strip()
    if role not in {"admin", "operator"}:
        errors.append("El rol tiene que ser administrador u operador.")
    password = form.get("password") or ""
    if password:
        message = password_error(password, allow_default=allow_default)
        if message:
            errors.append(message)
    if errors:
        return None, errors
    return {"role": role, "active": form.get("active") == "si", "password": password}, []
