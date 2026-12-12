"""Código TOTP opcional. El ingreso lo pide solo si el usuario lo activó."""

from __future__ import annotations

import io

import pyotp
import segno


def new_secret() -> str:
    return pyotp.random_base32()


def provisioning_uri(secret: str, username: str) -> str:
    return pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="Entornos")


def qr_svg(uri: str) -> str:
    buffer = io.BytesIO()
    segno.make(uri, error="m").save(buffer, kind="svg", xmldecl=False, scale=4, border=2)
    return buffer.getvalue().decode("utf-8")


def verify_code(secret: str, code: str) -> bool:
    cleaned = "".join(ch for ch in (code or "") if ch.isdigit())
    if not secret or len(cleaned) != 6:
        return False
    try:
        return bool(pyotp.TOTP(secret).verify(cleaned, valid_window=1))
    except Exception:
        return False
