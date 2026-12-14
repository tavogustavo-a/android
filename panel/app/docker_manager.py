"""Administra contenedores Redroid. ADB no se publica en el host."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from docker.errors import APIError, DockerException, NotFound

from app.device_identity import identity_boot_args
from app.proxy_util import normalize_protocol, place_for_country, radio_for_country
from app.validators import ALLOWED_IMAGES, parse_instance_form, submitted_form

logger = logging.getLogger("panel.docker")

MANAGED_BY = "android-panel"
NETWORK = "android-panel-net"
GOST_IMAGE = "gogost/gost:latest"
SIDECAR_PORT = 8080
_IP_RE = re.compile(r"^[\d.]+$|^[0-9a-fA-F:]+$")
BINDER_PATHS = (
    Path("/dev/binder"),
    Path("/dev/hwbinder"),
    Path("/dev/vndbinder"),
    Path("/dev/binderfs"),
    Path("/dev/binderfs/binder"),
    Path("/host-dev/binder"),
    Path("/host-dev/hwbinder"),
    Path("/host-dev/vndbinder"),
    Path("/host-dev/binderfs"),
)
# Una captura colgada no puede ocupar el worker del panel ni encadenar otra.
SCREEN_JOIN_SEC = 8
# Sube con cada cambio de arranque (PIDs, cgroup, Binder) para recrear el contenedor.
ENGINE_REV = "boot6"


def guest_argv(args: list[str], seconds: int) -> list[str]:
    """Corta el comando dentro de Android si surfaceflinger no contesta."""
    return ["/system/bin/toybox", "timeout", "-s", "9", str(int(seconds)), *guest_bin(args)]


def guest_bin(args: list[str]) -> list[str]:
    """Android no tiene /bin en el PATH que usa Docker exec."""
    if not args:
        return []
    head = args[0]
    if head.startswith("/"):
        return list(args)
    return [f"/system/bin/{head}", *args[1:]]


def exec_output(result) -> tuple[int | None, bytes]:
    code = getattr(result, "exit_code", None)
    output = getattr(result, "output", None)
    if isinstance(result, tuple):
        code, output = result[0], result[1]
    if isinstance(output, tuple):
        output = output[0] or b""
    if not isinstance(output, (bytes, bytearray)):
        output = b""
    return code, bytes(output)


def boot_completed(output: bytes) -> bool:
    lines = [line.strip() for line in output.decode("utf-8", "replace").splitlines() if line.strip()]
    return bool(lines) and lines[-1] == "1"


def png_looks_blank(data: bytes) -> bool:
    if not data or not data.startswith(b"\x89PNG"):
        return True
    try:
        from io import BytesIO

        from PIL import Image
    except ImportError:
        return False
    try:
        image = Image.open(BytesIO(data)).convert("L")
        image.thumbnail((48, 48))
        darkest, brightest = image.getextrema()
    except Exception:
        return False
    return brightest < 20 and brightest - darkest < 12


class DockerOpError(Exception):
    pass


def device_slug(name: str) -> str:
    import unicodedata

    text = unicodedata.normalize("NFKD", name or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    slug = re.sub(r"[^a-z0-9]+", "-", text).strip("-")[:30]
    if not slug:
        slug = "equipo"
    if not slug[0].isalpha():
        slug = f"e{slug}"[:30]
    return slug


def expected_container_name(name: str) -> str:
    return f"redroid-{device_slug(name)}"


def expected_volume_name(name: str) -> str:
    return f"redroid-data-{device_slug(name)}"


def proxy_container_name(name: str) -> str:
    return f"redroid-proxy-{device_slug(name)}"


def proxy_forward_url(proxy) -> str:
    protocol = normalize_protocol(getattr(proxy, "protocol", "http"))
    scheme = "socks5" if protocol == "socks5" else "socks4" if protocol == "socks4" else "http"
    host = str(getattr(proxy, "host", "") or "").strip()
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    port = int(getattr(proxy, "port", 0) or 0)
    username = str(getattr(proxy, "username", "") or "")
    password = str(getattr(proxy, "password", "") or "")
    auth = ""
    if username:
        auth = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    return f"{scheme}://{auth}{host}:{port}"


def sidecar_run_kwargs(instance, proxy) -> dict:
    return {
        "image": GOST_IMAGE,
        "entrypoint": ["gost"],
        "command": ["-L", f"http://:{SIDECAR_PORT}", "-F", proxy_forward_url(proxy)],
        "name": proxy_container_name(instance.container_name.removeprefix("redroid-")),
        "detach": True,
        "network": NETWORK,
        "labels": {
            "managed-by": MANAGED_BY,
            "instance-name": instance.name,
            "role": "proxy",
            "proxy-hash": hashlib.sha256(proxy_forward_url(proxy).encode()).hexdigest()[:16],
        },
        "restart_policy": {"Name": "unless-stopped"},
    }


def host_has_binderfs() -> bool:
    # /host-dev es /dev del servidor. La carpeta basta: el demonio de Docker
    # monta el binderfs real, aunque este proceso no vea los nodos.
    return Path("/host-dev/binderfs").is_dir() or Path("/dev/binderfs").is_dir()


def host_dev_exists(host_path: str) -> bool:
    panel = Path("/host-dev") / host_path.removeprefix("/dev/")
    try:
        return Path(host_path).exists() or panel.exists()
    except OSError:
        return False


def binder_volume_mounts() -> dict[str, dict]:
    # Con binderfs, Redroid monta sus propios nodos. Si enlazamos los del host
    # en /dev/binder, zygote muere al arrancar (13 MB de RAM y pantalla negra).
    return {}


def prefer_bootable_image(instance) -> None:
    image = str(getattr(instance, "image", "") or "")
    if "16.0.0" in image:
        instance.image = "redroid/redroid:15.0.0_64only-latest"


def config_hash(instance) -> str:
    material = "|".join(
        [
            instance.image,
            str(int(instance.memory_mb)),
            f"{float(instance.cpu):.1f}",
            str(int(instance.width)),
            str(int(instance.height)),
            str(int(instance.dpi)),
            str(int(instance.fps)),
            "1" if instance.use_memfd else "0",
            ENGINE_REV,
        ]
    )
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def container_uptime_sec(container) -> float:
    raw = str(((getattr(container, "attrs", None) or {}).get("State") or {}).get("StartedAt") or "")
    match = re.match(r"(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2})", raw)
    if not match:
        return 0.0
    try:
        started = datetime.strptime(match.group(1), "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return 0.0
    return max(0.0, time.time() - started.timestamp())


def container_command(instance) -> list[str]:
    command = [
        f"androidboot.redroid_width={int(instance.width)}",
        f"androidboot.redroid_height={int(instance.height)}",
        f"androidboot.redroid_dpi={int(instance.dpi)}",
        f"androidboot.redroid_fps={int(instance.fps)}",
        "androidboot.redroid_gpu_mode=guest",
        "androidboot.use_memfd=1",
        "androidboot.redroid_net_ndns=8.8.8.8,1.1.1.1",
        "debug.sf.nobootanimation=1",
    ]
    zone = str(getattr(instance, "place_zone", "") or "")
    locale = str(getattr(instance, "place_locale", "") or "")
    country = str(getattr(instance, "place_country", "") or "").strip().upper()
    if zone:
        command.append(f"persist.sys.timezone={zone}")
    if locale:
        command.append(f"persist.sys.locale={locale}")
        command.append(f"ro.product.locale={locale}")
        lang, _, region = locale.partition("-")
        if lang:
            command.append(f"persist.sys.language={lang}")
        if region:
            command.append(f"persist.sys.country={region}")
            command.append(f"ro.product.locale.language={lang}")
            command.append(f"ro.product.locale.region={region}")
    mcc, mnc, operator = radio_for_country(country)
    if mcc and mnc:
        numeric = f"{mcc}{mnc}"
        iso = country.lower()
        command.append(f"gsm.sim.operator.numeric={numeric}")
        command.append(f"gsm.operator.numeric={numeric}")
        command.append(f"gsm.sim.operator.iso-country={iso}")
        command.append(f"gsm.operator.iso-country={iso}")
        if operator:
            command.append(f"gsm.sim.operator.alpha={operator}")
            command.append(f"gsm.operator.alpha={operator}")
        command.append("persist.radio.multisim.config=ss")
    if not instance.use_memfd:
        command = [part for part in command if not part.startswith("androidboot.use_memfd=")]
    command.extend(identity_boot_args(instance))
    return command


def build_run_kwargs(instance) -> dict:
    # Sin "ports": el puerto ADB queda dentro de la red Docker.
    # Privileged basta para Binder. 2048 PIDs ahogan Android 15/16 (zygote).
    volumes = {instance.volume_name: {"bind": "/data", "mode": "rw"}}
    volumes.update(binder_volume_mounts())
    return {
        "image": instance.image,
        "command": container_command(instance),
        "name": instance.container_name,
        "detach": True,
        "privileged": True,
        "cgroupns": "host",
        "security_opt": ["seccomp=unconfined", "apparmor=unconfined"],
        "shm_size": "256m",
        "mem_limit": f"{int(instance.memory_mb)}m",
        "memswap_limit": f"{int(instance.memory_mb)}m",
        "nano_cpus": int(round(float(instance.cpu) * 1_000_000_000)),
        "network": NETWORK,
        "volumes": volumes,
        "labels": {
            "managed-by": MANAGED_BY,
            "instance-name": instance.name,
            "config-hash": config_hash(instance),
        },
        "restart_policy": {"Name": "unless-stopped"},
        "log_config": {"type": "json-file", "config": {"max-size": "10m", "max-file": "3"}},
        "pids_limit": 65535,
    }


def cpu_percent(stats: dict) -> float:
    try:
        cpu_total = stats["cpu_stats"]["cpu_usage"]["total_usage"]
        prev_total = stats["precpu_stats"]["cpu_usage"]["total_usage"]
        system = stats["cpu_stats"]["system_cpu_usage"]
        prev_system = stats["precpu_stats"]["system_cpu_usage"]
    except (KeyError, TypeError):
        return 0.0
    cpu_delta = cpu_total - prev_total
    system_delta = system - prev_system
    if cpu_delta <= 0 or system_delta <= 0:
        return 0.0
    online = stats["cpu_stats"].get("online_cpus") or 0
    if not online:
        per_cpu = stats["cpu_stats"]["cpu_usage"].get("percpu_usage") or []
        online = len(per_cpu) or 1
    return round((cpu_delta / system_delta) * online * 100, 1)


def memory_used_mb(stats: dict) -> int:
    memory = stats.get("memory_stats") or {}
    usage = memory.get("usage") or 0
    details = memory.get("stats") or {}
    if "inactive_file" in details:
        usage -= details.get("inactive_file") or 0
    elif "cache" in details:
        usage -= details.get("cache") or 0
    if usage < 0:
        usage = 0
    return int(usage / (1024 * 1024))


def clean_error(exc: Exception) -> str:
    text = " ".join(str(exc).split())
    lower = text.lower()
    if "already in progress" in lower or ("removal of container" in lower and "409" in text):
        return "Todavía se estaba quitando el contenedor anterior. Espera un momento y vuelve a reconstruir."
    if "409" in text and "conflict" in lower:
        return "Docker aún no terminó la operación anterior. Espera e inténtalo de nuevo."
    return text[:400] or "Error de Docker."


def is_ours(container) -> bool:
    return (container.labels or {}).get("managed-by") == MANAGED_BY


def assert_identity(instance) -> None:
    if instance.container_name != expected_container_name(instance.name):
        raise DockerOpError("El nombre del contenedor no coincide con el entorno.")
    if instance.volume_name != expected_volume_name(instance.name):
        raise DockerOpError("El volumen no coincide con el entorno.")
    if instance.image not in ALLOWED_IMAGES:
        raise DockerOpError("La imagen no está permitida.")


def assert_runnable(instance) -> None:
    assert_identity(instance)
    form = submitted_form(
        {
            "name": instance.name,
            "image": instance.image,
            "description": instance.description or "",
            "memory_mb": str(instance.memory_mb),
            "cpu": str(instance.cpu),
            "width": str(instance.width),
            "height": str(instance.height),
            "dpi": str(instance.dpi),
            "fps": str(instance.fps),
            "use_memfd": "si" if instance.use_memfd else "",
        }
    )
    _spec, errors = parse_instance_form(form, fixed_name=instance.name)
    if errors:
        raise DockerOpError(errors[0])


def binder_facts() -> dict:
    found = []
    for path in BINDER_PATHS:
        try:
            if path.exists():
                found.append(str(path))
        except OSError:
            continue
    kernel = ""
    for path in (Path("/host-proc/version"), Path("/proc/version")):
        try:
            if path.is_file():
                kernel = path.read_text(encoding="utf-8", errors="replace").strip()[:300]
                break
        except OSError:
            continue
    return {"found": found, "kernel": kernel}


class DockerService:
    def __init__(self, screen_dir: Path | None = None, *, background: bool = False) -> None:
        self._down_until = 0.0
        self._down_message = ""
        self._frame_lock = threading.Lock()
        self._frames: dict[str, tuple[float, bytes]] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._inflight: set[str] = set()
        self._screen_state: dict[str, str] = {}
        self._screen_uptime: dict[str, float] = {}
        self._boot_hint: dict[str, str] = {}
        self._op_locks: dict[str, threading.Lock] = {}
        self._op_guard = threading.Lock()
        self._screen_dir = Path(screen_dir) if screen_dir else None
        self._bg_stop = threading.Event()
        if self._screen_dir:
            self._screen_dir.mkdir(parents=True, exist_ok=True)
        if background:
            threading.Thread(target=self._screen_loop, name="screens-bg", daemon=True).start()

    def connect(self):
        if time.time() < self._down_until:
            raise DockerOpError(self._down_message)
        try:
            import docker
        except ImportError as exc:
            raise DockerOpError("Falta el paquete Python docker en el panel.") from exc
        try:
            client = docker.from_env(timeout=600)
            client.ping()
            self._down_until = 0.0
            return client
        except DockerException as exc:
            logger.warning("Docker no disponible: %s", exc)
            self._down_message = (
                "Docker no está disponible en este equipo. El panel sigue activo; los entornos arrancan en el servidor Linux."
            )
            self._down_until = time.time() + 5
            raise DockerOpError(self._down_message) from exc

    def snapshot(self) -> dict:
        facts = binder_facts()
        base = {
            "ok": False,
            "message": "",
            "docker_version": "",
            "os": "",
            "cpus": None,
            "memory_total_mb": None,
            "binder_found": facts["found"],
            "kernel": facts["kernel"],
            "runtime": {},
            "volume_sizes_mb": {},
        }
        try:
            client = self.connect()
        except DockerOpError as exc:
            base["message"] = str(exc)
            return base
        try:
            info = client.info()
        except APIError as exc:
            base["message"] = clean_error(exc)
            return base
        memory = info.get("MemTotal")
        base.update(
            {
                "ok": True,
                "docker_version": info.get("ServerVersion") or "",
                "os": info.get("OperatingSystem") or "",
                "cpus": info.get("NCPU"),
                "memory_total_mb": int(memory / (1024 * 1024)) if memory else None,
            }
        )
        try:
            containers = client.containers.list(all=True, filters={"label": f"managed-by={MANAGED_BY}"})
            base["runtime"] = {
                container.name: {"status": container.status, "id": container.short_id}
                for container in containers
            }
        except APIError as exc:
            base["message"] = clean_error(exc)
        try:
            report = client.df()
            sizes = {}
            for volume in report.get("Volumes") or []:
                name = volume.get("Name")
                size = (volume.get("UsageData") or {}).get("Size")
                if name and isinstance(size, int) and size > 0:
                    sizes[name] = int(size / (1024 * 1024))
            base["volume_sizes_mb"] = sizes
        except APIError:
            logger.warning("No se pudo leer el uso de volúmenes Docker")
        return base

    def owns_container(self, instance) -> bool:
        try:
            client = self.connect()
            container = client.containers.get(instance.container_name)
        except Exception:
            return False
        return is_ours(container)

    def _lock_for(self, name: str) -> threading.Lock:
        with self._op_guard:
            lock = self._op_locks.get(name)
            if lock is None:
                lock = threading.Lock()
                self._op_locks[name] = lock
            return lock

    def start(self, instance) -> None:
        prefer_bootable_image(instance)
        assert_runnable(instance)
        with self._lock_for(instance.container_name):
            self._start_locked(instance)

    def _start_locked(self, instance) -> None:
        client = self.connect()
        try:
            container = client.containers.get(instance.container_name)
        except NotFound:
            self._prepare_and_run(client, instance)
            return
        if not is_ours(container):
            raise DockerOpError("Hay un contenedor con ese nombre que no pertenece al panel.")
        if (container.labels or {}).get("config-hash") != config_hash(instance):
            self._recreate(client, container, instance)
            return
        if container.status != "running":
            try:
                container.start()
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
        self._apply_runtime_identity(client, instance)
        self._sync_guest_proxy(client, instance)

    def stop(self, instance) -> None:
        assert_identity(instance)
        with self._lock_for(instance.container_name):
            client = self.connect()
            try:
                container = client.containers.get(instance.container_name)
            except NotFound:
                self._remove_sidecar(client, instance)
                return
            if not is_ours(container):
                raise DockerOpError("Hay un contenedor con ese nombre que no pertenece al panel.")
            if container.status == "running":
                try:
                    container.stop(timeout=20)
                except APIError as exc:
                    raise DockerOpError(clean_error(exc)) from exc
            self._remove_sidecar(client, instance)

    def restart(self, instance) -> None:
        prefer_bootable_image(instance)
        assert_runnable(instance)
        with self._lock_for(instance.container_name):
            client = self.connect()
            try:
                container = client.containers.get(instance.container_name)
            except NotFound:
                self._prepare_and_run(client, instance)
                return
            if not is_ours(container):
                raise DockerOpError("Hay un contenedor con ese nombre que no pertenece al panel.")
            if (container.labels or {}).get("config-hash") != config_hash(instance):
                self._recreate(client, container, instance)
                return
            try:
                container.restart(timeout=20)
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
            self._apply_runtime_identity(client, instance)
            self._sync_guest_proxy(client, instance)

    def rebuild(self, instance) -> None:
        prefer_bootable_image(instance)
        assert_runnable(instance)
        with self._lock_for(instance.container_name):
            client = self.connect()
            try:
                container = client.containers.get(instance.container_name)
            except NotFound:
                self._prepare_and_run(client, instance)
                return
            if not is_ours(container):
                raise DockerOpError("Hay un contenedor con ese nombre que no pertenece al panel.")
            self._recreate(client, container, instance)

    def remove(self, instance, wipe_volume: bool) -> str:
        assert_identity(instance)
        with self._lock_for(instance.container_name):
            return self._remove_locked(instance, wipe_volume)

    def _remove_locked(self, instance, wipe_volume: bool) -> str:
        try:
            client = self.connect()
        except DockerOpError:
            self._forget_screen(instance.container_name)
            if instance.container_created:
                raise
            return "sin_docker"
        try:
            container = client.containers.get(instance.container_name)
        except NotFound:
            container = None
        if container is not None and not is_ours(container):
            return "ajeno"
        if container is not None:
            try:
                container.remove(force=True)
            except APIError as exc:
                text = str(exc).lower()
                if "already in progress" in text or "no such container" in text:
                    self._wait_container_gone(client, instance.container_name)
                else:
                    raise DockerOpError(clean_error(exc)) from exc
        self._wait_container_gone(client, instance.container_name, seconds=20)
        self._remove_sidecar(client, instance)
        leftover = False
        if wipe_volume:
            leftover = not self._wipe_volume(client, instance.volume_name)
        self._forget_screen(instance.container_name)
        return "volumen" if leftover else "ok"

    def _wipe_volume(self, client, volume_name: str) -> bool:
        for _ in range(8):
            try:
                volume = client.volumes.get(volume_name)
            except NotFound:
                return True
            try:
                volume.remove(force=True)
                return True
            except APIError:
                time.sleep(0.4)
        logger.warning("no se pudo borrar el volumen %s", volume_name)
        return False

    def screen_state(self, instance) -> str:
        with self._frame_lock:
            return self._screen_state.get(instance.container_name, "booting")

    def screen_uptime(self, instance) -> float:
        with self._frame_lock:
            return float(self._screen_uptime.get(instance.container_name, 0.0))

    def boot_hint(self, instance) -> str:
        with self._frame_lock:
            return self._boot_hint.get(instance.container_name, "")

    def last_frame(self, instance) -> bytes | None:
        return self._peek_frame(instance.container_name)

    def _screen_path(self, name: str) -> Path | None:
        if not self._screen_dir:
            return None
        return self._screen_dir / f"{name}.png"

    def _disk_frame(self, name: str) -> bytes | None:
        path = self._screen_path(name)
        if path is None or not path.is_file():
            return None
        try:
            data = path.read_bytes()
        except OSError:
            return None
        return data if data.startswith(b"\x89PNG") else None

    def _save_disk_frame(self, name: str, data: bytes) -> None:
        path = self._screen_path(name)
        if path is None:
            return
        try:
            tmp = path.with_suffix(".tmp")
            tmp.write_bytes(data)
            tmp.replace(path)
        except OSError:
            logger.debug("no se pudo guardar la última pantalla de %s", name)

    def _forget_screen(self, name: str) -> None:
        with self._frame_lock:
            self._frames.pop(name, None)
            self._screen_state.pop(name, None)
            self._screen_uptime.pop(name, None)
            self._boot_hint.pop(name, None)
        path = self._screen_path(name)
        if path is None:
            return
        for victim in (path, path.with_suffix(".tmp")):
            try:
                victim.unlink(missing_ok=True)
            except OSError:
                pass

    def _peek_frame(self, name: str) -> bytes | None:
        with self._frame_lock:
            cached = self._frames.get(name)
            if cached:
                return cached[1]
        return self._disk_frame(name)

    def _release_capture(self, name: str) -> None:
        with self._frame_lock:
            self._inflight.discard(name)
            self._workers.pop(name, None)

    def _remember_state(self, name: str, state: str) -> None:
        with self._frame_lock:
            self._screen_state[name] = state

    def screencap(self, instance) -> bytes | None:
        assert_identity(instance)
        name = instance.container_name
        now = time.time()
        with self._frame_lock:
            cached = self._frames.get(name)
            if cached and now - cached[0] < 2.0:
                self._screen_state[name] = self._screen_state.get(name) or "ready"
                return cached[1]
            stale = cached[1] if cached else None
        if stale is None:
            stale = self._disk_frame(name)
            if stale:
                with self._frame_lock:
                    self._frames.setdefault(name, (now - 10, stale))
                    self._screen_state.setdefault(name, "waking")
        self._kick_capture(name)
        return stale

    def _kick_capture(self, name: str) -> None:
        with self._frame_lock:
            if name in self._inflight:
                if name not in self._screen_state:
                    self._screen_state[name] = "busy"
                return
            self._inflight.add(name)
            self._screen_state.setdefault(name, "busy")
        thread = threading.Thread(target=self._capture_named, args=(name,), daemon=True, name=f"screen-{name}")
        with self._frame_lock:
            self._workers[name] = thread
        thread.start()

    def _capture_named(self, name: str) -> None:
        try:
            client = self.connect()
            container = client.containers.get(name)
            if not is_ours(container) or container.status != "running":
                self._remember_state(name, "down")
                return
            reloader = getattr(container, "reload", None)
            if callable(reloader):
                try:
                    reloader()
                except Exception:
                    pass
            uptime = container_uptime_sec(container)
            with self._frame_lock:
                self._screen_uptime[name] = uptime
            probe = container.exec_run(
                guest_argv(
                    [
                        "/system/bin/sh",
                        "-c",
                        "getprop sys.boot_completed; getprop init.svc.zygote; getprop init.svc.surfaceflinger",
                    ],
                    4,
                ),
                demux=False,
            )
            code, output = exec_output(probe)
            if code == 127:
                probe = container.exec_run(guest_argv(["/system/bin/getprop", "sys.boot_completed"], 3), demux=False)
                code, output = exec_output(probe)
            lines = [line.strip() for line in output.decode("utf-8", "replace").splitlines() if line.strip()]
            boot_line = lines[0] if lines else ""
            zygote = lines[1] if len(lines) > 1 else ""
            surface = lines[2] if len(lines) > 2 else ""
            booted = boot_line == "1"
            if not booted:
                looping = {"stopped", "", "restarting"}
                if not zygote or zygote in looping:
                    hint = "Android aún no arranca. Si pasa de un minuto, reconstruye; Binder tiene que estar en el servidor."
                elif surface in looping:
                    hint = "La pantalla todavía no pinta. Espera el arranque o reconstruye."
                else:
                    hint = "Android está arrancando…"
                with self._frame_lock:
                    self._boot_hint[name] = hint
                self._remember_state(name, "booting")
                return
            result = container.exec_run(guest_argv(["/system/bin/screencap", "-p"], SCREEN_JOIN_SEC), demux=False)
            code, output = exec_output(result)
            if code == 127:
                result = container.exec_run(["/system/bin/screencap", "-p"], demux=False)
                code, output = exec_output(result)
            start = output.find(b"\x89PNG")
            if code not in (0, None) or start < 0:
                self._remember_state(name, "timeout" if code not in (0, None) else "empty")
                return
            frame = output[start:]
            if png_looks_blank(frame):
                with self._frame_lock:
                    self._boot_hint[name] = (
                        "La captura sale negra. Android no pinta todavía. "
                        "Pulsa Reconstruir ahora y, si sigue, revisa Binder en el servidor."
                    )
                self._remember_state(name, "empty")
                return
            with self._frame_lock:
                self._frames[name] = (time.time(), frame)
                self._screen_state[name] = "ready"
                self._boot_hint.pop(name, None)
            self._save_disk_frame(name, frame)
        except (APIError, DockerOpError, NotFound):
            self._remember_state(name, "down")
        finally:
            self._release_capture(name)

    def _screen_loop(self) -> None:
        while not self._bg_stop.wait(4):
            try:
                self._sweep_screens()
            except Exception:
                logger.debug("captura en segundo plano", exc_info=True)

    def _sweep_screens(self) -> None:
        try:
            client = self.connect()
        except DockerOpError:
            return
        try:
            containers = client.containers.list(
                filters={"label": f"managed-by={MANAGED_BY}", "status": "running"}
            )
        except APIError:
            return
        for container in containers:
            if (container.labels or {}).get("role") == "proxy":
                continue
            self._kick_capture(container.name)

    def tap(self, instance, x: int, y: int) -> None:
        assert_identity(instance)
        if not (0 <= int(x) <= 4000 and 0 <= int(y) <= 4000):
            raise DockerOpError("Toque fuera de la pantalla.")
        client = self.connect()
        try:
            container = client.containers.get(instance.container_name)
        except NotFound as exc:
            raise DockerOpError("El entorno no está en ejecución.") from exc
        if not is_ours(container) or container.status != "running":
            raise DockerOpError("El entorno no está en ejecución.")
        container.exec_run(guest_bin(["input", "tap", str(int(x)), str(int(y))]))

    def swipe(self, instance, x1: int, y1: int, x2: int, y2: int) -> None:
        assert_identity(instance)
        points = [int(x1), int(y1), int(x2), int(y2)]
        if any(point < 0 or point > 4000 for point in points):
            raise DockerOpError("El gesto queda fuera de la pantalla.")
        client = self.connect()
        try:
            container = client.containers.get(instance.container_name)
        except NotFound as exc:
            raise DockerOpError("El entorno no está en ejecución.") from exc
        if not is_ours(container) or container.status != "running":
            raise DockerOpError("El entorno no está en ejecución.")
        container.exec_run(guest_bin(["input", "swipe", *(str(point) for point in points), "180"]))

    def keyevent(self, instance, code: int) -> None:
        assert_identity(instance)
        allowed = {3, 4, 24, 25, 26, 187}
        if int(code) not in allowed:
            raise DockerOpError("Esa tecla no está permitida.")
        client = self.connect()
        try:
            container = client.containers.get(instance.container_name)
        except NotFound as exc:
            raise DockerOpError("El entorno no está en ejecución.") from exc
        if not is_ours(container) or container.status != "running":
            raise DockerOpError("El entorno no está en ejecución.")
        container.exec_run(guest_bin(["input", "keyevent", str(int(code))]))

    def jpeg_frame(self, instance, *, max_width: int = 720) -> bytes | None:
        frame = self.screencap(instance)
        if not frame:
            return None
        try:
            from io import BytesIO

            from PIL import Image
        except ImportError:
            return None
        image = Image.open(BytesIO(frame))
        image.thumbnail((max_width, max_width * 2))
        if image.mode != "RGB":
            image = image.convert("RGB")
        output = BytesIO()
        image.save(output, format="JPEG", quality=55, optimize=False)
        return output.getvalue()

    def archive_volume(self, instance, destination: Path) -> None:
        assert_identity(instance)
        destination.parent.mkdir(parents=True, exist_ok=True)
        client = self.connect()
        self._ensure_volume(client, instance)
        if destination.exists():
            destination.unlink()
        try:
            client.containers.run(
                "alpine:3.20",
                ["tar", "-czf", f"/out/{destination.name}", "-C", "/data", "."],
                volumes={
                    instance.volume_name: {"bind": "/data", "mode": "ro"},
                    str(destination.parent): {"bind": "/out", "mode": "rw"},
                },
                network_mode="none",
                remove=True,
                detach=False,
            )
        except (APIError, DockerException) as exc:
            raise DockerOpError(clean_error(exc)) from exc
        if not destination.is_file() or destination.stat().st_size < 32:
            raise DockerOpError("La copia del volumen no se escribió.")

    def restore_volume(self, instance, source: Path) -> None:
        assert_identity(instance)
        if not source.is_file():
            raise DockerOpError("No está el archivo de la copia.")
        client = self.connect()
        self._ensure_volume(client, instance)
        try:
            container = client.containers.get(instance.container_name)
        except NotFound:
            container = None
        if container is not None and is_ours(container) and container.status == "running":
            raise DockerOpError("Detén el dispositivo antes de restaurar la copia.")
        try:
            client.containers.run(
                "alpine:3.20",
                [
                    "sh",
                    "-c",
                    f"find /data -mindepth 1 -delete && tar -xzf /in/{source.name} -C /data",
                ],
                volumes={
                    instance.volume_name: {"bind": "/data", "mode": "rw"},
                    str(source.parent): {"bind": "/in", "mode": "ro"},
                },
                network_mode="none",
                remove=True,
                detach=False,
            )
        except (APIError, DockerException) as exc:
            raise DockerOpError(clean_error(exc)) from exc

    def logs(self, instance) -> str:
        assert_identity(instance)
        try:
            client = self.connect()
            container = client.containers.get(instance.container_name)
        except NotFound:
            return ""
        except DockerOpError:
            return ""
        if not is_ours(container):
            return ""
        raw = container.logs(tail=150, timestamps=True)
        text = raw.decode("utf-8", errors="replace")
        return text[-20000:]

    def stats(self, instance) -> dict:
        base = {
            "status": "missing",
            "cpu_percent": 0,
            "memory_mb": 0,
            "memory_limit_mb": int(instance.memory_mb),
            "message": "",
        }
        try:
            assert_identity(instance)
        except DockerOpError as exc:
            base["message"] = str(exc)
            return base
        try:
            client = self.connect()
        except DockerOpError as exc:
            base["message"] = str(exc)
            return base
        try:
            container = client.containers.get(instance.container_name)
        except NotFound:
            return base
        if not is_ours(container):
            base["message"] = "Hay un contenedor ajeno con el mismo nombre."
            return base
        base["status"] = container.status
        if container.status != "running":
            return base
        try:
            raw = container.stats(stream=False)
        except APIError as exc:
            base["message"] = clean_error(exc)
            return base
        base["cpu_percent"] = cpu_percent(raw)
        base["memory_mb"] = memory_used_mb(raw)
        return base

    def metrics(self, instances) -> dict:
        try:
            client = self.connect()
        except DockerOpError as exc:
            return {"ok": False, "message": str(exc), "cpu_percent": 0, "memory_mb": 0, "instances": []}
        running = []
        for inst in instances:
            try:
                container = client.containers.get(inst.container_name)
            except NotFound:
                continue
            if is_ours(container) and container.status == "running":
                running.append(inst)
        rows = []
        if running:
            with ThreadPoolExecutor(max_workers=4) as pool:
                futures = [pool.submit(self._stat_row, inst) for inst in running]
                for future in futures:
                    rows.append(future.result())
        return {
            "ok": True,
            "message": "",
            "cpu_percent": round(sum(row["cpu_percent"] for row in rows), 1),
            "memory_mb": int(sum(row["memory_mb"] for row in rows)),
            "instances": rows,
        }

    def _stat_row(self, instance) -> dict:
        try:
            data = self.stats(instance)
        except Exception:
            logger.exception("No se pudieron medir las métricas de %s", instance.name)
            data = {"cpu_percent": 0, "memory_mb": 0, "status": "unknown"}
        return {
            "id": instance.id,
            "name": instance.name,
            "cpu_percent": data.get("cpu_percent", 0),
            "memory_mb": data.get("memory_mb", 0),
            "status": data.get("status", "unknown"),
        }

    def _prepare_and_run(self, client, instance) -> None:
        self._ensure_network(client)
        self._ensure_volume(client, instance)
        self._run(client, instance)
        self._sync_guest_proxy(client, instance)

    def sync_guest_proxy(self, instance) -> str:
        try:
            client = self.connect()
        except DockerOpError:
            return "pending"
        try:
            container = client.containers.get(instance.container_name)
        except NotFound:
            self._remove_sidecar(client, instance)
            return "pending"
        if not is_ours(container) or container.status != "running":
            self._remove_sidecar(client, instance)
            return "pending"
        self._sync_guest_proxy(client, instance)
        return "applied" if getattr(instance, "guest_proxy", None) else "cleared"

    def _wait_container_gone(self, client, name: str, seconds: float = 40) -> None:
        deadline = time.time() + seconds
        while time.time() < deadline:
            try:
                client.containers.get(name)
            except NotFound:
                return
            time.sleep(0.4)
        raise DockerOpError("Docker no terminó de quitar el contenedor. Espera e inténtalo de nuevo.")

    def _remove_container(self, client, container) -> None:
        name = container.name
        try:
            if getattr(container, "status", "") == "running":
                container.stop(timeout=20)
        except APIError as exc:
            text = str(exc).lower()
            if "not running" not in text and "already" not in text and "no such container" not in text:
                raise DockerOpError(clean_error(exc)) from exc
        except NotFound:
            return
        try:
            container.remove(force=True)
        except NotFound:
            return
        except APIError as exc:
            text = str(exc).lower()
            if "already in progress" not in text and "no such container" not in text:
                raise DockerOpError(clean_error(exc)) from exc
        self._wait_container_gone(client, name)

    def _recreate(self, client, container, instance) -> None:
        self._remove_container(client, container)
        self._prepare_and_run(client, instance)

    def _sync_guest_proxy(self, client, instance) -> None:
        proxy = getattr(instance, "guest_proxy", None)
        if proxy is None:
            self._remove_sidecar(client, instance)
            self._schedule_android_proxy(instance, "", "")
            return
        ip = self._ensure_sidecar(client, instance, proxy)
        self._schedule_android_proxy(instance, ip, getattr(proxy, "country_code", "") or "")

    def _ensure_sidecar(self, client, instance, proxy) -> str:
        kwargs = sidecar_run_kwargs(instance, proxy)
        name = kwargs["name"]
        expected = (kwargs.get("labels") or {}).get("proxy-hash")
        try:
            sidecar = client.containers.get(name)
        except NotFound:
            sidecar = None
        if sidecar is not None and (sidecar.labels or {}).get("managed-by") != MANAGED_BY:
            raise DockerOpError("Hay un contenedor de proxy con ese nombre que no pertenece al panel.")
        if sidecar is not None and (sidecar.labels or {}).get("proxy-hash") != expected:
            try:
                sidecar.remove(force=True)
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
            sidecar = None
        if sidecar is None:
            image = kwargs.pop("image")
            command = kwargs.pop("command")
            entrypoint = kwargs.pop("entrypoint")
            try:
                sidecar = client.containers.run(image, command, entrypoint=entrypoint, **kwargs)
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
        elif sidecar.status != "running":
            try:
                sidecar.start()
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
        ip = self._wait_sidecar_ip(sidecar)
        if not _IP_RE.fullmatch(ip):
            raise DockerOpError("El proxy interno no obtuvo una dirección utilizable.")
        return ip

    def _wait_sidecar_ip(self, sidecar) -> str:
        for _ in range(10):
            try:
                sidecar.reload()
            except Exception:
                time.sleep(0.3)
                continue
            nets = ((sidecar.attrs or {}).get("NetworkSettings") or {}).get("Networks") or {}
            ip = str((nets.get(NETWORK) or {}).get("IPAddress") or "")
            if ip:
                return ip
            time.sleep(0.3)
        raise DockerOpError("El proxy interno no obtuvo una dirección en la red del dispositivo.")

    def _remove_sidecar(self, client, instance) -> None:
        try:
            sidecar = client.containers.get(proxy_container_name(instance.container_name.removeprefix("redroid-")))
        except NotFound:
            return
        if (sidecar.labels or {}).get("managed-by") != MANAGED_BY:
            return
        try:
            sidecar.remove(force=True)
        except APIError as exc:
            text = str(exc).lower()
            if "already in progress" not in text and "no such container" not in text:
                raise DockerOpError(clean_error(exc)) from exc

    def _schedule_android_proxy(self, instance, host: str, country_code: str = "") -> None:
        host = (host or "").strip()
        if host and not _IP_RE.fullmatch(host):
            return
        try:
            client = self.connect()
            container = client.containers.get(instance.container_name)
        except Exception:
            return
        if not is_ours(container) or container.status != "running":
            return
        container_name = instance.container_name
        port = SIDECAR_PORT

        def worker() -> None:
            for _ in range(12):
                try:
                    live = self.connect()
                    guest = live.containers.get(container_name)
                except Exception:
                    time.sleep(2)
                    continue
                if guest.status != "running":
                    time.sleep(2)
                    continue
                zone, locale = place_for_country(country_code)
                if host:
                    commands = [
                        ["settings", "put", "global", "http_proxy", f"{host}:{port}"],
                        ["settings", "put", "global", "global_http_proxy_host", host],
                        ["settings", "put", "global", "global_http_proxy_port", str(port)],
                        ["settings", "put", "global", "global_http_proxy_exclusion_list", "localhost,127.0.0.1"],
                    ]
                    optional = []
                    if zone:
                        optional.extend(
                            [
                                ["settings", "put", "global", "auto_time", "1"],
                                ["settings", "put", "global", "auto_time_zone", "0"],
                                ["settings", "put", "global", "time_zone", zone],
                                ["setprop", "persist.sys.timezone", zone],
                            ]
                        )
                    if locale:
                        optional.extend(
                            [
                                ["settings", "put", "system", "system_locales", locale],
                                ["setprop", "persist.sys.locale", locale],
                            ]
                        )
                else:
                    commands = [
                        ["settings", "put", "global", "http_proxy", ":0"],
                        ["settings", "delete", "global", "global_http_proxy_host"],
                        ["settings", "delete", "global", "global_http_proxy_port"],
                        ["settings", "put", "global", "auto_time_zone", "1"],
                    ]
                    optional = []
                ready = True
                for cmd in commands:
                    result = guest.exec_run(guest_bin(cmd))
                    if cmd[1] != "delete" and result.exit_code != 0:
                        ready = False
                        break
                if ready:
                    for cmd in optional:
                        guest.exec_run(guest_bin(cmd))
                if ready:
                    return
                time.sleep(2)

        threading.Thread(target=worker, name=f"proxy-{container_name}", daemon=True).start()

    def _ensure_network(self, client) -> None:
        try:
            client.networks.get(NETWORK)
        except NotFound:
            client.networks.create(NETWORK, driver="bridge", check_duplicate=True)

    def _ensure_volume(self, client, instance) -> None:
        try:
            client.volumes.get(instance.volume_name)
        except NotFound:
            client.volumes.create(
                name=instance.volume_name,
                labels={"managed-by": MANAGED_BY, "instance-name": instance.name},
            )

    def _apply_runtime_identity(self, client, instance) -> None:
        android_id = (getattr(instance, "identity_android_id", "") or "").strip().lower()
        valid_id = len(android_id) == 16 and all(ch in "0123456789abcdef" for ch in android_id)
        brand = (getattr(instance, "identity_brand", "") or "").strip()
        model = (getattr(instance, "identity_model", "") or "").strip()
        device_name = " ".join(part for part in (brand, model) if part)[:32]
        container_name = instance.container_name

        def worker() -> None:
            for _ in range(12):
                try:
                    live = self.connect()
                    container = live.containers.get(container_name)
                except Exception:
                    time.sleep(2)
                    continue
                if container.status != "running":
                    time.sleep(2)
                    continue
                pending = [
                    ["settings", "put", "global", "device_provisioned", "1"],
                    ["settings", "put", "secure", "user_setup_complete", "1"],
                    ["settings", "put", "global", "user_setup_complete", "1"],
                    ["settings", "put", "global", "package_verifier_enable", "0"],
                    ["settings", "put", "global", "stay_on_while_plugged_in", "7"],
                    ["settings", "put", "global", "airplane_mode_on", "0"],
                ]
                if valid_id:
                    pending.append(["settings", "put", "secure", "android_id", android_id])
                if device_name:
                    pending.append(["settings", "put", "global", "device_name", device_name])
                    pending.append(["settings", "put", "secure", "bluetooth_name", device_name])
                try:
                    ready = True
                    for cmd in pending:
                        result = container.exec_run(guest_bin(cmd))
                        if getattr(result, "exit_code", 1) != 0:
                            ready = False
                            break
                    if ready:
                        container.exec_run(guest_bin(["svc", "wifi", "enable"]))
                        return
                except Exception:
                    pass
                time.sleep(2)

        threading.Thread(target=worker, name=f"identity-{container_name}", daemon=True).start()

    def _run(self, client, instance):
        kwargs = build_run_kwargs(instance)
        image = kwargs.pop("image")
        command = kwargs.pop("command")
        last_error = None
        for drop in (
            (),
            ("memswap_limit",),
            ("cgroupns",),
            ("shm_size",),
            ("ipc_mode",),
            ("security_opt",),
            ("memswap_limit", "cgroupns", "shm_size", "ipc_mode", "security_opt"),
        ):
            trial = dict(kwargs)
            for key in drop:
                trial.pop(key, None)
            try:
                container = client.containers.run(image, command, **trial)
                self._apply_runtime_identity(client, instance)
                return container
            except APIError as exc:
                last_error = exc
                logger.warning("Docker rechazó %s (%s): %s", instance.name, ",".join(drop) or "completo", exc)
        logger.exception("Docker rechazó el entorno %s", instance.name)
        raise DockerOpError(clean_error(last_error or Exception("Docker rechazó el entorno.")))
