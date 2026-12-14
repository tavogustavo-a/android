#!/usr/bin/env bash
# Fase 2: un solo Android de prueba, con ADB solo en localhost.
# Uso previsto: prueba tecnica de un contenedor Android.
# Ejecuta antes: bash scripts/diagnostico.sh

set -euo pipefail

if [[ "${1:-}" != "--confirmo" ]]; then
  echo "Crea un entorno Android de prueba."
  echo "Antes ejecuta: bash scripts/diagnostico.sh"
  echo "Uso: bash scripts/prueba-una-instancia.sh --confirmo"
  exit 1
fi

if [[ ! -e /dev/binder && ! -d /dev/binderfs ]]; then
  echo "No hay Binder en /dev. No se crea el entorno."
  echo "Revisa la salida del diagnostico y el kernel antes de seguir."
  exit 1
fi

if ! command -v docker >/dev/null 2>&1; then
  echo "Docker no esta instalado."
  exit 1
fi

docker network inspect android-panel-net >/dev/null 2>&1 || docker network create android-panel-net

if docker container inspect redroid-prueba >/dev/null 2>&1; then
  echo "Ya existe el contenedor redroid-prueba. No se creo otro."
  exit 1
fi

docker run -d \
  --name redroid-prueba \
  --privileged \
  --restart unless-stopped \
  --memory 2g \
  --cpus 1 \
  --pids-limit 65535 \
  --network android-panel-net \
  -p 127.0.0.1:5555:5555 \
  --cgroupns=host \
  --shm-size 256m \
  -v redroid-prueba-data:/data \
  redroid/redroid:15.0.0_64only-latest \
  androidboot.redroid_width=720 \
  androidboot.redroid_height=1280 \
  androidboot.redroid_dpi=320 \
  androidboot.redroid_fps=15 \
  androidboot.redroid_gpu_mode=guest \
  androidboot.use_memfd=1

echo
echo "Entorno de prueba creado."
echo "ADB escucha solo en 127.0.0.1:5555."
echo "Conectate desde el propio servidor. No reenvies ese puerto hacia Internet."
