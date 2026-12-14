# Entornos Android

Panel para administrar contenedores [Redroid](https://github.com/remote-android/redroid-doc) en un servidor Linux. Cada entorno tiene su volumen, sus límites de CPU y RAM, y se inicia, detiene o reinicia por separado.

El objetivo de 50 entornos es una meta de capacidad. Se valida en este orden: diagnóstico, 1 prueba, luego 5, 10, 20 y solo después 50. La RAM asignada no promete que el servidor aguante esa carga.

Uso previsto: desarrollo, pruebas y administración remota. Las apps que rechazan entornos virtualizados pueden negarse a abrir. Este proyecto no guarda claves, PIN, OTP ni biometría, y no automatiza aplicaciones.

## Arrancar el panel en este equipo

```powershell
cd panel
py -3 -m venv .venv
.\.venv\Scripts\python -m pip install -r requirements.txt -r requirements-dev.txt
.\.venv\Scripts\python -m uvicorn app.main:app --host 127.0.0.1 --port 8080
```

Abre `http://127.0.0.1:8080`.

En desarrollo, si no defines `ADMIN_PASSWORD`, el usuario es `admin` y la clave inicial es `admin-local-dev`. Cámbiala en Usuarios antes de exponer el panel. En producción el proceso no arranca con esa clave ni con el secreto de ejemplo.

Los contenedores Android arrancan en el servidor Linux. En Windows el panel guarda la configuración y muestra que Docker o Binder no están disponibles.

## Primero, en el servidor

Por SSH, desde esta carpeta:

```bash
bash scripts/diagnostico.sh
```

El script solo lee sistema, CPU, memoria, discos, kernel, Binder y Docker. No instala ni modifica nada.

Con Binder presente y Docker usable, una sola prueba:

```bash
bash scripts/prueba-una-instancia.sh --confirmo
```

Ese contenedor publica ADB solo en `127.0.0.1:5555`. La conexión se hace desde el propio servidor. Si luego creas en el panel un entorno llamado `prueba`, usa otro nombre o borra antes el contenedor del script: el panel no adopta contenedores que no creó él.

## Desplegar el panel

En el servidor Linux:

```bash
cp .env.example .env
py -3 -c "import secrets; print(secrets.token_urlsafe(48))"
```

Pega el resultado en `SESSION_SECRET` y elige una `ADMIN_PASSWORD` propia. Luego:

```bash
docker compose up -d --build
```

Compose publica el panel en `127.0.0.1:8080`. Entra con un túnel SSH o pon HTTPS delante con `deploy/Caddyfile`. Con HTTPS, en `.env` usa `SESSION_SECURE=1` y `TRUST_PROXY=1`.

Recomendado en el servidor:

- `sudo bash scripts/configurar-firewall.sh` — UFW: SSH, 80/443; el panel no se expone.
- En producción, `DATABASE_URL` apunta a un PostgreSQL propio (`android_panel`). No uses la base de tupremiumm: mismo servidor, otro rol y otra base. Sin `DATABASE_URL`, el panel cae a SQLite local (desarrollo).
- `BACKUP_INTERVAL_HOURS` y `BACKUP_KEEP` copian SQLite en `data/backups/`. Con PostgreSQL usa `pg_dump` de esa base (ver `servidor_android.txt`).
- Página **Servidor** y `GET /api/servidor/host` — RAM/CPU en vivo; al encender dispositivos se frena si el host pasa ~85 % RAM o la CPU está saturada.
- Opcional: `SALUD_TOKEN` para que `GET /salud?token=…` lo use un monitor externo.
- `GET /metrics` para Prometheus y `deploy/prometheus-alerts.yml`. En producción define `METRICS_TOKEN`. `ALERT_WEBHOOK_URL` recibe un POST cuando aparece una alerta.
- Cuenta (clic en el usuario): segundo factor TOTP.
- Perfil completo: exportar/importar JSON desde el dispositivo o en `/perfiles`.
- Copias del volumen de cada dispositivo (hace falta Docker y `alpine:3.20` en el servidor).
- La pantalla grande transmite JPEG continuo y acepta toque y deslizamiento.

El panel habla con Docker por el socket y crea contenedores privilegiados, que es lo que Redroid necesita. Esos contenedores van a la red `android-panel-net`, con volumen propio, límite de memoria, CPU y procesos. No se publica el puerto 5555.

## Permisos

- Administrador: crea y elimina entornos, cambia límites, gestiona usuarios.
- Operador: ve el estado e inicia, detiene o reinicia entornos ya creados.

Cada entrada, cambio y error queda en Auditoría.

## Pruebas

```powershell
cd panel
.\.venv\Scripts\python -m pytest
```
