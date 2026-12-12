#!/usr/bin/env bash
# Diagnóstico de solo lectura para el servidor Linux.
# No instala paquetes, no carga módulos y no crea contenedores.

set -u

section() {
  echo
  echo "=== $1 ==="
}

section "SISTEMA"
if [[ -r /etc/os-release ]]; then
  head -n 12 /etc/os-release
else
  echo "No se pudo leer /etc/os-release"
fi

section "TIPO DE VIRTUALIZACION"
if command -v systemd-detect-virt >/dev/null 2>&1; then
  systemd-detect-virt || true
else
  echo "systemd-detect-virt no esta instalado"
fi

section "CPU"
if command -v lscpu >/dev/null 2>&1; then
  lscpu | grep -E 'Model name|Nombre del modelo|Vendor|CPU\(s\)|Socket|Core|Núcleo|Nucleo|Thread|Hilo|Architecture|Arquitectura|Hypervisor' || true
else
  echo "lscpu no esta instalado"
fi

section "MEMORIA"
free -h || true

section "DISCOS"
lsblk -o NAME,SIZE,TYPE,MODEL || true
echo
df -hT || true

section "KERNEL"
uname -r || true
if [[ -r /proc/version ]]; then
  cat /proc/version
fi

section "CONFIGURACION BINDER DEL KERNEL"
config="/boot/config-$(uname -r)"
if [[ -r "$config" ]]; then
  grep -E 'CONFIG_ANDROID_BINDER|CONFIG_ASHMEM' "$config" || echo "El config no menciona binder ni ashmem"
else
  echo "No se pudo leer $config"
fi
if [[ -r /proc/filesystems ]]; then
  grep -E 'binder' /proc/filesystems || echo "binderfs no aparece en /proc/filesystems"
fi

section "DISPOSITIVOS BINDER"
found=0
for path in /dev/binder /dev/hwbinder /dev/vndbinder /dev/binderfs; do
  if [[ -e "$path" ]]; then
    ls -l "$path"
    found=1
  fi
done
if [[ "$found" -eq 0 ]]; then
  echo "No se encontraron dispositivos /dev/binder*"
fi

section "MODULOS"
if command -v lsmod >/dev/null 2>&1; then
  lsmod | grep -E 'binder|ashmem' || echo "No hay modulos binder ni ashmem cargados"
else
  echo "lsmod no esta disponible"
fi

section "DOCKER"
if command -v docker >/dev/null 2>&1; then
  docker version --format 'Cliente {{.Client.Version}} / Servidor {{.Server.Version}}' || echo "Docker esta instalado, pero el daemon no responde o faltan permisos"
  docker info --format 'OS={{.OperatingSystem}} CPUs={{.NCPU}} Memoria={{.MemTotal}}' || true
else
  echo "Docker no esta instalado"
fi

echo
echo "Fin del diagnostico. Esta salida no incluye contraseñas ni claves."
echo "Con ella se decide si la prueba de un entorno Android puede hacerse en este servidor."
