"""Plantillas de perfil completo: identidad, pantalla y límites."""

from __future__ import annotations

import json
import re

from app.device_identity import apply_identity_to_instance, parse_identity_form
from app.validators import ALLOWED_IMAGES, LIMITS

PROFILE_VERSION = 1
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 _-]{1,38}$")


def export_profile(instance, name: str = "") -> dict:
    label = (name or instance.name or "perfil").strip()
    return {
        "version": PROFILE_VERSION,
        "kind": "perfil-dispositivo",
        "name": label[:40],
        "image": instance.image,
        "memory_mb": int(instance.memory_mb),
        "cpu": float(instance.cpu),
        "width": int(instance.width),
        "height": int(instance.height),
        "dpi": int(instance.dpi),
        "fps": int(instance.fps),
        "use_memfd": bool(instance.use_memfd),
        "description": (instance.description or "")[:200],
        "identity": {
            "brand": instance.identity_brand or "",
            "manufacturer": instance.identity_manufacturer or "",
            "model": instance.identity_model or "",
            "product_name": instance.identity_product_name or "",
            "device": instance.identity_device or "",
            "serial": instance.identity_serial or "",
            "wifi_mac": instance.identity_wifi_mac or "",
            "android_id": instance.identity_android_id or "",
            "imei": instance.identity_imei or "",
            "sensor_accel": bool(instance.identity_sensor_accel),
            "sensor_gyro": bool(instance.identity_sensor_gyro),
            "sensor_light": bool(instance.identity_sensor_light),
        },
    }


def dumps_profile(profile: dict) -> str:
    return json.dumps(profile, ensure_ascii=False, indent=2)


def loads_profile(raw: str) -> tuple[dict | None, str | None]:
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        return None, "El archivo no es un JSON válido."
    if not isinstance(data, dict):
        return None, "El perfil tiene que ser un objeto JSON."
    if data.get("kind") not in (None, "perfil-dispositivo"):
        return None, "Ese archivo no es un perfil de dispositivo."
    if int(data.get("version") or 1) != PROFILE_VERSION:
        return None, "La versión del perfil no es compatible."
    name = str(data.get("name") or "perfil").strip()
    if not NAME_RE.fullmatch(name):
        return None, "El nombre del perfil usa letras, números, espacio, guion o guion bajo (2 a 40)."
    image = str(data.get("image") or "")
    if image not in ALLOWED_IMAGES:
        return None, "La imagen del perfil no está en la lista permitida."
    try:
        memory_mb = int(data.get("memory_mb"))
        width = int(data.get("width"))
        height = int(data.get("height"))
        dpi = int(data.get("dpi"))
        fps = int(data.get("fps"))
        cpu = float(data.get("cpu"))
    except (TypeError, ValueError):
        return None, "Memoria, pantalla o CPU del perfil no son números."
    for key, value in (
        ("memory_mb", memory_mb),
        ("width", width),
        ("height", height),
        ("dpi", dpi),
        ("fps", fps),
    ):
        low, high = LIMITS[key]
        if not low <= value <= high:
            return None, f"{key} debe estar entre {low} y {high}."
    if not 0.5 <= cpu <= 4 or abs(cpu * 2 - round(cpu * 2)) > 1e-6:
        return None, "La CPU del perfil va de 0.5 a 4, en pasos de 0.5."
    identity = data.get("identity") or {}
    if not isinstance(identity, dict):
        return None, "La identidad del perfil no es válida."
    form = {
        "identity_brand": str(identity.get("brand") or ""),
        "identity_manufacturer": str(identity.get("manufacturer") or ""),
        "identity_model": str(identity.get("model") or ""),
        "identity_product_name": str(identity.get("product_name") or ""),
        "identity_device": str(identity.get("device") or ""),
        "identity_serial": str(identity.get("serial") or ""),
        "identity_wifi_mac": str(identity.get("wifi_mac") or ""),
        "identity_android_id": str(identity.get("android_id") or ""),
        "identity_imei": str(identity.get("imei") or ""),
        "identity_sensor_accel": "si" if identity.get("sensor_accel", True) else "",
        "identity_sensor_gyro": "si" if identity.get("sensor_gyro", True) else "",
        "identity_sensor_light": "si" if identity.get("sensor_light", True) else "",
    }
    parsed, errors = parse_identity_form(form)
    if errors or parsed is None:
        return None, errors[0] if errors else "La identidad del perfil no es válida."
    return {
        "name": name,
        "image": image,
        "memory_mb": memory_mb,
        "cpu": cpu,
        "width": width,
        "height": height,
        "dpi": dpi,
        "fps": fps,
        "use_memfd": bool(data.get("use_memfd", True)),
        "description": str(data.get("description") or "")[:200],
        "identity": parsed,
    }, None


def apply_profile(instance, profile: dict) -> None:
    instance.image = profile["image"]
    instance.memory_mb = profile["memory_mb"]
    instance.cpu = profile["cpu"]
    instance.width = profile["width"]
    instance.height = profile["height"]
    instance.dpi = profile["dpi"]
    instance.fps = profile["fps"]
    instance.use_memfd = profile["use_memfd"]
    if profile.get("description"):
        instance.description = profile["description"]
    apply_identity_to_instance(instance, profile["identity"])
