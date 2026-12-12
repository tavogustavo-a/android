"""Envío del correo de recuperación. Solo sale si SMTP está en el entorno."""

from __future__ import annotations

import os
import smtplib
from email.message import EmailMessage


def smtp_ready() -> bool:
    return bool(os.environ.get("SMTP_HOST", "").strip() and os.environ.get("SMTP_FROM", "").strip())


def send_reset_email(to_email: str, reset_link: str, html_body: str) -> bool:
    host = os.environ.get("SMTP_HOST", "").strip()
    sender = os.environ.get("SMTP_FROM", "").strip()
    if not host or not sender or not to_email:
        return False
    port = int(os.environ.get("SMTP_PORT", "587") or "587")
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASSWORD", "").replace(" ", "")
    message = EmailMessage()
    message["Subject"] = "Restablecer contraseña - tupremium androids"
    message["From"] = sender
    message["To"] = to_email
    message.set_content(
        "Pediste restablecer la contraseña.\n\n"
        f"Abre este enlace:\n{reset_link}\n\n"
        "Si no fuiste tú, ignora este correo. La clave no cambia."
    )
    message.add_alternative(html_body, subtype="html")
    if port == 465:
        with smtplib.SMTP_SSL(host, port, timeout=20) as smtp:
            if user:
                smtp.login(user, password)
            smtp.send_message(message)
    else:
        with smtplib.SMTP(host, port, timeout=20) as smtp:
            smtp.starttls()
            if user:
                smtp.login(user, password)
            smtp.send_message(message)
    return True
