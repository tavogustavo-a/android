"""Perfil de identidad del invitado Redroid: marca, red y sensores del perfil."""

from __future__ import annotations

import re
import secrets
from dataclasses import dataclass, replace

PROP_SAFE = re.compile(r"^[\w .+\-]{1,80}$")
FINGERPRINT_SAFE = re.compile(r"^[\w./:+\-]{8,180}$")
MAC_RE = re.compile(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$")
IMEI_RE = re.compile(r"^\d{15}$")
ANDROID_ID_RE = re.compile(r"^[0-9a-fA-F]{16}$")
SERIAL_RE = re.compile(r"^[\w.\-]{1,64}$")

IDENTITY_FORM_KEYS = (
    "identity_preset",
    "identity_brand",
    "identity_manufacturer",
    "identity_model",
    "identity_product_name",
    "identity_device",
    "identity_serial",
    "identity_wifi_mac",
    "identity_android_id",
    "identity_imei",
    "identity_sensor_accel",
    "identity_sensor_gyro",
    "identity_sensor_light",
    "identity_fill_unique",
)

BUILD_BY_RELEASE = {
    "16": "BP1A.250505.005",
    "15": "AP3A.241005.015",
    "14": "UP1A.231005.007",
    "13": "TQ3A.230805.001",
    "12": "SQ3A.220705.004",
}
SECURITY_PATCH_BY_RELEASE = {
    "16": "2025-05-05",
    "15": "2024-10-05",
    "14": "2023-10-05",
    "13": "2023-08-05",
    "12": "2022-07-05",
}
FIRST_API_BY_RELEASE = {
    "16": "36",
    "15": "35",
    "14": "34",
    "13": "33",
    "12": "31",
}

DEVICE_PRESETS: list[dict[str, str]] = [
    {"id": "", "label": "Sin perfil (valores por defecto de Redroid)"},
    {
        "id": "samsung-s23",
        "label": "Samsung Galaxy S23",
        "brand": "samsung",
        "manufacturer": "samsung",
        "model": "SM-S911B",
        "product_name": "dm1qxx",
        "device": "dm1q",
    },
    {
        "id": "pixel-8",
        "label": "Google Pixel 8",
        "brand": "google",
        "manufacturer": "Google",
        "model": "Pixel 8",
        "product_name": "shiba",
        "device": "shiba",
    },
    {
        "id": "xiaomi-13",
        "label": "Xiaomi 13",
        "brand": "Xiaomi",
        "manufacturer": "Xiaomi",
        "model": "2211133C",
        "product_name": "fuxi",
        "device": "fuxi",
    },
    {
        "id": "oneplus-11",
        "label": "OnePlus 11",
        "brand": "OnePlus",
        "manufacturer": "OnePlus",
        "model": "CPH2449",
        "product_name": "salami",
        "device": "salami",
    },
    {
        "id": "samsung-s24",
        "label": "Samsung Galaxy S24",
        "brand": "samsung",
        "manufacturer": "samsung",
        "model": "SM-S921B",
        "product_name": "e1sxxx",
        "device": "e1s",
    },
    {
        "id": "pixel-9",
        "label": "Google Pixel 9",
        "brand": "google",
        "manufacturer": "Google",
        "model": "Pixel 9",
        "product_name": "tokay",
        "device": "tokay",
    },
    {
        "id": "moto-edge-40",
        "label": "Motorola Edge 40",
        "brand": "motorola",
        "manufacturer": "motorola",
        "model": "XT2303-2",
        "product_name": "rtwo",
        "device": "rtwo",
    },
]


@dataclass(frozen=True)
class DeviceIdentity:
    brand: str = ""
    manufacturer: str = ""
    model: str = ""
    product_name: str = ""
    device: str = ""
    serial: str = ""
    wifi_mac: str = ""
    android_id: str = ""
    imei: str = ""
    sensor_accel: bool = True
    sensor_gyro: bool = True
    sensor_light: bool = True


def _clean_text(raw: str | None, limit: int) -> str:
    value = " ".join(str(raw or "").split())
    if len(value) > limit:
        value = value[:limit]
    return value


def sanitize_boot_prop(value: str) -> str | None:
    value = value.strip()
    if not value or not PROP_SAFE.fullmatch(value):
        return None
    return value


def android_release(image: str) -> str:
    text = image or ""
    for release in ("16", "15", "14", "13", "12"):
        if f"{release}." in text:
            return release
    return "14"


def luhn_check_digit(body: str) -> str:
    total = 0
    for index, char in enumerate(reversed(body)):
        digit = int(char)
        if index % 2 == 0:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return str((10 - (total % 10)) % 10)


BRAND_REALISM: dict[str, dict[str, list[str]]] = {
    "samsung": {
        "tacs": ["35332210", "35260911", "35982710", "35415011"],
        "ouis": ["5C:0A:5B", "8C:F5:A3", "A0:82:1F", "CC:07:AB"],
    },
    "google": {
        "tacs": ["35847631", "35394711", "35759210", "86415604"],
        "ouis": ["3C:28:6D", "F4:F5:D8", "94:EB:2C", "A4:77:33"],
    },
    "xiaomi": {
        "tacs": ["86891204", "86278504", "86045405", "86415604"],
        "ouis": ["28:6C:07", "64:CC:2E", "9C:99:A0", "0C:1D:AF"],
    },
    "oneplus": {
        "tacs": ["86891104", "86415604", "35789110"],
        "ouis": ["94:65:2D", "C0:EE:FB", "AC:37:43"],
    },
    "motorola": {
        "tacs": ["35502310", "35396011", "35982748"],
        "ouis": ["40:88:05", "60:BE:B5", "E0:CB:1D"],
    },
}


def _brand_key(brand: str) -> str:
    text = (brand or "").strip().lower()
    for key in BRAND_REALISM:
        if key in text:
            return key
    return ""


def _digits(count: int) -> str:
    return "".join(str(secrets.randbelow(10)) for _ in range(count))


def _alnum(count: int) -> str:
    alphabet = "ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(count))


def named_presets() -> list[dict[str, str]]:
    return [preset for preset in DEVICE_PRESETS if preset.get("id")]


def random_imei(brand: str = "") -> str:
    key = _brand_key(brand)
    tac = secrets.choice(BRAND_REALISM[key]["tacs"]) if key else _digits(8)
    if tac[0] == "0":
        tac = str(secrets.randbelow(9) + 1) + tac[1:]
    body = tac + _digits(6)
    return body + luhn_check_digit(body)


def random_mac(brand: str = "") -> str:
    key = _brand_key(brand)
    if key:
        oui = secrets.choice(BRAND_REALISM[key]["ouis"])
        tail = ":".join(f"{secrets.randbelow(256):02X}" for _ in range(3))
        return f"{oui}:{tail}"
    octets = [secrets.randbelow(256) for _ in range(6)]
    octets[0] &= 0xFE
    return ":".join(f"{part:02X}" for part in octets)


def sibling_mac(mac: str) -> str:
    parts = mac.split(":")
    parts[-1] = f"{(int(parts[-1], 16) + 1) & 0xFF:02X}"
    return ":".join(parts)


def random_serial(brand: str = "") -> str:
    key = _brand_key(brand)
    if key == "samsung":
        return "R5" + secrets.choice("CMNRTW") + _alnum(8)
    if key == "google":
        return _digits(2) + _alnum(2) + _digits(2) + "FD" + _alnum(6)
    if key == "xiaomi":
        return secrets.token_hex(8).upper()
    if key == "oneplus":
        return _alnum(15)
    if key == "motorola":
        return "ZY" + _alnum(8)
    return _alnum(11)


def random_android_id() -> str:
    return secrets.token_hex(8)


def fill_missing_ids(identity: DeviceIdentity) -> DeviceIdentity:
    updates: dict[str, str] = {}
    if not any((identity.brand, identity.model, identity.manufacturer)):
        preset = secrets.choice(named_presets())
        updates.update(
            brand=preset["brand"],
            manufacturer=preset["manufacturer"],
            model=preset["model"],
            product_name=preset["product_name"],
            device=preset["device"],
        )
    elif not identity.model:
        matches = [
            preset
            for preset in named_presets()
            if preset.get("brand", "").lower() == identity.brand.lower()
            or preset.get("manufacturer", "").lower() == identity.manufacturer.lower()
        ]
        if matches:
            preset = secrets.choice(matches)
            updates["model"] = preset["model"]
            if not identity.product_name:
                updates["product_name"] = preset["product_name"]
            if not identity.device:
                updates["device"] = preset["device"]
            if not identity.brand:
                updates["brand"] = preset["brand"]
            if not identity.manufacturer:
                updates["manufacturer"] = preset["manufacturer"]
    filled = replace(identity, **updates) if updates else identity
    brand = filled.brand
    id_updates = {}
    if not filled.serial:
        id_updates["serial"] = random_serial(brand)
    if not filled.wifi_mac:
        id_updates["wifi_mac"] = random_mac(brand)
    if not filled.android_id:
        id_updates["android_id"] = random_android_id()
    if not filled.imei:
        id_updates["imei"] = random_imei(brand)
    if not id_updates:
        return filled
    return replace(filled, **id_updates)


def build_fingerprint(identity: DeviceIdentity, image: str) -> str | None:
    if not identity.brand or not identity.model:
        return None
    brand = re.sub(r"[^A-Za-z0-9]", "", identity.brand).lower() or "android"
    product = re.sub(r"[^A-Za-z0-9._\-]", "", identity.product_name) or "product"
    device = re.sub(r"[^A-Za-z0-9._\-]", "", identity.device) or product
    incremental = re.sub(r"[^A-Za-z0-9]", "", identity.serial)[:12] or "000000"
    release = android_release(image)
    build_id = BUILD_BY_RELEASE[release]
    fingerprint = f"{brand}/{product}/{device}:{release}/{build_id}/{incremental}:user/release-keys"
    if not FINGERPRINT_SAFE.fullmatch(fingerprint):
        return None
    return fingerprint


def identity_hash_material(instance) -> str:
    return "|".join(
        [
            getattr(instance, "identity_brand", "") or "",
            getattr(instance, "identity_manufacturer", "") or "",
            getattr(instance, "identity_model", "") or "",
            getattr(instance, "identity_product_name", "") or "",
            getattr(instance, "identity_device", "") or "",
            getattr(instance, "identity_serial", "") or "",
            getattr(instance, "identity_wifi_mac", "") or "",
            getattr(instance, "identity_android_id", "") or "",
            getattr(instance, "identity_imei", "") or "",
            "1" if getattr(instance, "identity_sensor_accel", True) else "0",
            "1" if getattr(instance, "identity_sensor_gyro", True) else "0",
            "1" if getattr(instance, "identity_sensor_light", True) else "0",
        ]
    )


def identity_from_instance(instance) -> DeviceIdentity:
    return DeviceIdentity(
        brand=getattr(instance, "identity_brand", "") or "",
        manufacturer=getattr(instance, "identity_manufacturer", "") or "",
        model=getattr(instance, "identity_model", "") or "",
        product_name=getattr(instance, "identity_product_name", "") or "",
        device=getattr(instance, "identity_device", "") or "",
        serial=getattr(instance, "identity_serial", "") or "",
        wifi_mac=getattr(instance, "identity_wifi_mac", "") or "",
        android_id=getattr(instance, "identity_android_id", "") or "",
        imei=getattr(instance, "identity_imei", "") or "",
        sensor_accel=bool(getattr(instance, "identity_sensor_accel", True)),
        sensor_gyro=bool(getattr(instance, "identity_sensor_gyro", True)),
        sensor_light=bool(getattr(instance, "identity_sensor_light", True)),
    )


def identity_form_defaults() -> dict[str, str]:
    return {
        "identity_preset": "",
        "identity_brand": "",
        "identity_manufacturer": "",
        "identity_model": "",
        "identity_product_name": "",
        "identity_device": "",
        "identity_serial": "",
        "identity_wifi_mac": "",
        "identity_android_id": "",
        "identity_imei": "",
        "identity_sensor_accel": "si",
        "identity_sensor_gyro": "si",
        "identity_sensor_light": "si",
        "identity_fill_unique": "si",
    }


def merge_identity_form(form: dict[str, str], instance) -> None:
    form.update(identity_form_defaults())
    form.update(
        {
            "identity_brand": instance.identity_brand or "",
            "identity_manufacturer": instance.identity_manufacturer or "",
            "identity_model": instance.identity_model or "",
            "identity_product_name": instance.identity_product_name or "",
            "identity_device": instance.identity_device or "",
            "identity_serial": instance.identity_serial or "",
            "identity_wifi_mac": instance.identity_wifi_mac or "",
            "identity_android_id": instance.identity_android_id or "",
            "identity_imei": instance.identity_imei or "",
            "identity_sensor_accel": "si" if instance.identity_sensor_accel else "",
            "identity_sensor_gyro": "si" if instance.identity_sensor_gyro else "",
            "identity_sensor_light": "si" if instance.identity_sensor_light else "",
        }
    )


def parse_identity_form(form: dict) -> tuple[DeviceIdentity | None, list[str]]:
    errors: list[str] = []
    brand = _clean_text(form.get("identity_brand"), 80)
    manufacturer = _clean_text(form.get("identity_manufacturer"), 80)
    model = _clean_text(form.get("identity_model"), 80)
    product_name = _clean_text(form.get("identity_product_name"), 80)
    device = _clean_text(form.get("identity_device"), 80)
    serial = _clean_text(form.get("identity_serial"), 64)

    wifi_mac = (form.get("identity_wifi_mac") or "").strip()
    if wifi_mac:
        wifi_mac = wifi_mac.upper().replace("-", ":")
        if not MAC_RE.fullmatch(wifi_mac):
            errors.append("La MAC Wi‑Fi debe tener formato AA:BB:CC:DD:EE:FF.")

    android_id = (form.get("identity_android_id") or "").strip()
    if android_id and not ANDROID_ID_RE.fullmatch(android_id):
        errors.append("El Android ID debe ser 16 caracteres hexadecimales.")

    imei = (form.get("identity_imei") or "").strip()
    if imei and not IMEI_RE.fullmatch(imei):
        errors.append("El IMEI debe tener 15 dígitos.")

    for label, value in (
        ("Marca", brand),
        ("Fabricante", manufacturer),
        ("Modelo", model),
        ("Nombre de producto", product_name),
        ("Dispositivo", device),
    ):
        if value and sanitize_boot_prop(value) is None:
            errors.append(f"{label}: solo letras, números, espacio, punto, guion y +.")

    if serial and not SERIAL_RE.fullmatch(serial):
        errors.append("El número de serie admite letras, números, punto y guion (hasta 64).")

    identity = DeviceIdentity(
        brand=brand,
        manufacturer=manufacturer,
        model=model,
        product_name=product_name,
        device=device,
        serial=serial,
        wifi_mac=wifi_mac,
        android_id=android_id.lower() if android_id else "",
        imei=imei,
        sensor_accel=form.get("identity_sensor_accel") == "si",
        sensor_gyro=form.get("identity_sensor_gyro") == "si",
        sensor_light=form.get("identity_sensor_light") == "si",
    )
    if errors:
        return None, errors
    if form.get("identity_fill_unique") == "si":
        identity = fill_missing_ids(identity)
        form["identity_brand"] = identity.brand
        form["identity_manufacturer"] = identity.manufacturer
        form["identity_model"] = identity.model
        form["identity_product_name"] = identity.product_name
        form["identity_device"] = identity.device
        form["identity_serial"] = identity.serial
        form["identity_wifi_mac"] = identity.wifi_mac
        form["identity_android_id"] = identity.android_id
        form["identity_imei"] = identity.imei
    return identity, []


def apply_identity_to_instance(instance, identity: DeviceIdentity) -> None:
    instance.identity_brand = identity.brand
    instance.identity_manufacturer = identity.manufacturer
    instance.identity_model = identity.model
    instance.identity_product_name = identity.product_name
    instance.identity_device = identity.device
    instance.identity_serial = identity.serial
    instance.identity_wifi_mac = identity.wifi_mac
    instance.identity_android_id = identity.android_id
    instance.identity_imei = identity.imei
    instance.identity_sensor_accel = identity.sensor_accel
    instance.identity_sensor_gyro = identity.sensor_gyro
    instance.identity_sensor_light = identity.sensor_light


def _prop_pair(prefix: str, value: str, args: list[str]) -> None:
    safe = sanitize_boot_prop(value)
    if not safe:
        return
    args.append(f"ro.product.{prefix}={safe}")
    if prefix in {"brand", "manufacturer", "model", "name", "device"}:
        args.append(f"ro.product.system.{prefix}={safe}")
        args.append(f"ro.product.vendor.{prefix}={safe}")


def identity_boot_args(instance) -> list[str]:
    identity = identity_from_instance(instance)
    args: list[str] = []
    _prop_pair("brand", identity.brand, args)
    _prop_pair("manufacturer", identity.manufacturer, args)
    _prop_pair("model", identity.model, args)
    _prop_pair("name", identity.product_name, args)
    _prop_pair("device", identity.device, args)

    serial = sanitize_boot_prop(identity.serial)
    if serial:
        args.append(f"ro.serialno={serial}")
        args.append(f"ro.boot.serialno={serial}")

    if identity.imei and IMEI_RE.fullmatch(identity.imei):
        args.append(f"ro.ril.oem.imei={identity.imei}")

    if identity.wifi_mac and MAC_RE.fullmatch(identity.wifi_mac):
        mac = identity.wifi_mac.upper()
        args.append(f"ro.boot.wifimacaddr={mac}")
        args.append(f"ro.boot.btmacaddr={sibling_mac(mac)}")

    board = sanitize_boot_prop(identity.device)
    if board:
        args.append(f"ro.product.board={board}")

    release = android_release(getattr(instance, "image", ""))
    build_id = BUILD_BY_RELEASE[release]
    if identity.brand and identity.model:
        args.append(f"ro.build.id={build_id}")
        args.append(f"ro.build.display.id={build_id}")
        args.append(f"ro.build.version.release={release}")
        args.append(f"ro.build.version.security_patch={SECURITY_PATCH_BY_RELEASE[release]}")
        args.append(f"ro.product.first_api_level={FIRST_API_BY_RELEASE[release]}")
        args.append("ro.build.type=user")
        args.append("ro.build.tags=release-keys")
        raw_name = (identity.model or identity.brand).replace(" ", "-")
        device_name = sanitize_boot_prop(raw_name)
        if device_name:
            args.append(f"net.bt.name={device_name}")
            args.append(f"persist.sys.device_name={device_name}")
    fingerprint = build_fingerprint(identity, getattr(instance, "image", ""))
    if fingerprint:
        args.append(f"ro.build.fingerprint={fingerprint}")
        args.append(f"ro.bootimage.build.fingerprint={fingerprint}")

    has_profile = any(
        (
            identity.brand,
            identity.manufacturer,
            identity.model,
            identity.product_name,
            identity.device,
            identity.serial,
            identity.imei,
        )
    )
    if has_profile:
        sensors: list[str] = []
        if identity.sensor_accel:
            sensors.append("accel")
        if identity.sensor_gyro:
            sensors.append("gyro")
        if identity.sensor_light:
            sensors.append("light")
        if sensors:
            args.append(f"ro.boot.panel.sensors={','.join(sensors)}")

    return args


def identity_summary(instance) -> list[tuple[str, str]]:
    rows: list[tuple[str, str]] = []
    identity = identity_from_instance(instance)
    if identity.brand:
        rows.append(("Marca", identity.brand))
    if identity.manufacturer:
        rows.append(("Fabricante", identity.manufacturer))
    if identity.model:
        rows.append(("Modelo", identity.model))
    if identity.product_name:
        rows.append(("Producto", identity.product_name))
    if identity.device:
        rows.append(("Dispositivo", identity.device))
    if identity.serial:
        rows.append(("Serie", identity.serial))
    if identity.wifi_mac:
        rows.append(("MAC Wi‑Fi", identity.wifi_mac))
    if identity.android_id:
        rows.append(("Android ID", identity.android_id))
    if identity.imei:
        rows.append(("IMEI", identity.imei))
    if identity.wifi_mac and MAC_RE.fullmatch(identity.wifi_mac):
        rows.append(("MAC Bluetooth", sibling_mac(identity.wifi_mac)))
    fingerprint = build_fingerprint(identity, getattr(instance, "image", ""))
    if fingerprint:
        rows.append(("Huella", fingerprint))
    sensor_bits = []
    if identity.sensor_accel:
        sensor_bits.append("acelerómetro")
    if identity.sensor_gyro:
        sensor_bits.append("giroscopio")
    if identity.sensor_light:
        sensor_bits.append("luz")
    if sensor_bits:
        rows.append(("Sensores en perfil", ", ".join(sensor_bits)))
    return rows