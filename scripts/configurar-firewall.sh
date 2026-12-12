#!/usr/bin/env bash
# Activa UFW con reglas mínimas para el panel Android.
# El panel sigue en 127.0.0.1:8080; ADB no se publica.
# Uso: sudo bash scripts/configurar-firewall.sh

set -euo pipefail

SSH_PORT="${PANEL_SSH_PORT:-22}"

if [[ "${EUID:-$(id -u)}" -ne 0 ]]; then
  echo "Ejecuta con sudo."
  exit 1
fi

if ! command -v ufw >/dev/null 2>&1; then
  echo "ufw no está instalado. En Debian/Ubuntu: apt install ufw"
  exit 1
fi

echo "Puerto SSH: ${SSH_PORT}"
echo "Se permitirán entrantes: SSH, HTTP (80), HTTPS (443)."
echo "El panel en 127.0.0.1:8080 no necesita regla pública."

ufw default deny incoming
ufw default allow outgoing
ufw allow "${SSH_PORT}"/tcp comment "SSH panel-android"
ufw allow 80/tcp comment "HTTP"
ufw allow 443/tcp comment "HTTPS"
ufw --force enable
ufw status verbose

echo
echo "Listo. Comprueba otra sesión SSH antes de cerrar esta."