"""Administra contenedores Redroid. ADB no se publica en el host."""

from __future__ import annotations

import hashlib
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import quote

from docker.errors import APIError, DockerException, NotFound

from app.device_identity import identity_boot_args, identity_hash_material
from app.proxy_util import place_for_country
from app.proxy_util import normalize_protocol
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


def guest_argv(args: list[str], seconds: int) -> list[str]:
    """Corta el comando dentro de Android si surfaceflinger no contesta."""
    return ["/system/bin/toybox", "timeout", "-s", "9", str(int(seconds)), *args]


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
            identity_hash_material(instance),
        ]
    )
    return hashlib.sha256(material.encode()).hexdigest()[:16]


def container_command(instance) -> list[str]:
    command = [
        f"androidboot.redroid_width={int(instance.width)}",
        f"androidboot.redroid_height={int(instance.height)}",
        f"androidboot.redroid_dpi={int(instance.dpi)}",
        f"androidboot.redroid_fps={int(instance.fps)}",
        "androidboot.redroid_gpu_mode=guest",
    ]
    if instance.use_memfd:
        command.append("androidboot.use_memfd=1")
    command.extend(identity_boot_args(instance))
    return command


def build_run_kwargs(instance) -> dict:
    # Sin "ports": el puerto ADB queda dentro de la red Docker.
    return {
        "image": instance.image,
        "command": container_command(instance),
        "name": instance.container_name,
        "detach": True,
        "privileged": True,
        "mem_limit": f"{int(instance.memory_mb)}m",
        "memswap_limit": f"{int(instance.memory_mb)}m",
        "nano_cpus": int(round(float(instance.cpu) * 1_000_000_000)),
        "network": NETWORK,
        "volumes": {instance.volume_name: {"bind": "/data", "mode": "rw"}},
        "labels": {
            "managed-by": MANAGED_BY,
            "instance-name": instance.name,
            "config-hash": config_hash(instance),
        },
        "restart_policy": {"Name": "unless-stopped"},
        "log_config": {"type": "json-file", "config": {"max-size": "10m", "max-file": "3"}},
        "pids_limit": 2048,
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
    def __init__(self) -> None:
        self._down_until = 0.0
        self._down_message = ""
        self._frame_lock = threading.Lock()
        self._frames: dict[str, tuple[float, bytes]] = {}
        self._workers: dict[str, threading.Thread] = {}
        self._inflight: set[str] = set()
        self._screen_state: dict[str, str] = {}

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
                if name and isinstance(size, int) and size >= 0:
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

    def start(self, instance) -> None:
        assert_runnable(instance)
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
        assert_runnable(instance)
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

    def remove(self, instance, wipe_volume: bool) -> str:
        assert_identity(instance)
        try:
            client = self.connect()
        except DockerOpError:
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
                if container.status == "running":
                    container.stop(timeout=20)
                container.remove(force=True)
            except APIError as exc:
                raise DockerOpError(clean_error(exc)) from exc
        self._remove_sidecar(client, instance)
        if wipe_volume:
            try:
                volume = client.volumes.get(instance.volume_name)
            except NotFound:
                volume = None
            if volume is not None:
                try:
                    volume.remove(force=True)
                except APIError as exc:
                    raise DockerOpError(clean_error(exc)) from exc
        return "ok"

    def screen_state(self, instance) -> str:
        return self._screen_state.get(instance.container_name, "booting")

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
            if cached and now - cached[0] < 0.25:
                self._screen_state[name] = "ready"
                return cached[1]
            if name in self._inflight:
                self._screen_state[name] = "busy"
                return None
            self._inflight.add(name)
        try:
            client = self.connect()
            container = client.containers.get(name)
        except (DockerOpError, NotFound):
            self._release_capture(name)
            self._remember_state(name, "down")
            return None
        if not is_ours(container) or container.status != "running":
            self._release_capture(name)
            self._remember_state(name, "down")
            return None

        box: dict = {}

        def work() -> None:
            try:
                probe = container.exec_run(guest_argv(["getprop", "sys.boot_completed"], 3), demux=False)
                code, output = exec_output(probe)
                if code == 127:
                    probe = container.exec_run(["getprop", "sys.boot_completed"], demux=False)
                    code, output = exec_output(probe)
                if not boot_completed(output):
                    box["state"] = "booting"
                    return
                result = container.exec_run(guest_argv(["screencap", "-p"], SCREEN_JOIN_SEC), demux=False)
                code, output = exec_output(result)
                if code == 127:
                    result = container.exec_run(["screencap", "-p"], demux=False)
                    code, output = exec_output(result)
                start = output.find(b"\x89PNG")
                if code not in (0, None) or start < 0:
                    box["state"] = "timeout" if code not in (0, None) else "empty"
                    return
                frame = output[start:]
                with self._frame_lock:
                    self._frames[name] = (time.time(), frame)
                box["frame"] = frame
                box["state"] = "ready"
            except APIError:
                box["state"] = "down"
            finally:
                self._release_capture(name)

        thread = threading.Thread(target=work, name=f"screen-{name}", daemon=True)
        with self._frame_lock:
            self._workers[name] = thread
        thread.start()
        thread.join(SCREEN_JOIN_SEC)
        if thread.is_alive():
            self._remember_state(name, box.get("state") or "busy")
            return None
        state = box.get("state", "empty")
        self._remember_state(name, state)
        return box.get("frame")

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
        container.exec_run(["input", "tap", str(int(x)), str(int(y))])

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
        container.exec_run(["input", "swipe", *(str(point) for point in points), "180"])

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
        container.exec_run(["input", "keyevent", str(int(code))])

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

    def _recreate(self, client, container, instance) -> None:
        try:
            if container.status == "running":
                container.stop(timeout=20)
            container.remove(force=True)
        except APIError as exc:
            raise DockerOpError(clean_error(exc)) from exc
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
                    result = guest.exec_run(cmd)
                    if cmd[1] != "delete" and result.exit_code != 0:
                        ready = False
                        break
                if ready:
                    for cmd in optional:
                        guest.exec_run(cmd)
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
        if not valid_id and not device_name:
            return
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
                pending = []
                if valid_id:
                    pending.append(["settings", "put", "secure", "android_id", android_id])
                if device_name:
                    pending.append(["settings", "put", "global", "device_name", device_name])
                ready = True
                for cmd in pending:
                    result = container.exec_run(cmd)
                    if result.exit_code != 0:
                        ready = False
                        break
                if ready:
                    return
                time.sleep(2)

        threading.Thread(target=worker, name=f"identity-{container_name}", daemon=True).start()

    def _run(self, client, instance):
        kwargs = build_run_kwargs(instance)
        image = kwargs.pop("image")
        command = kwargs.pop("command")
        try:
            container = client.containers.run(image, command, **kwargs)
        except APIError as exc:
            if "memswap_limit" in kwargs and "swap" in str(exc).lower():
                kwargs.pop("memswap_limit", None)
                try:
                    container = client.containers.run(image, command, **kwargs)
                except APIError as retry_exc:
                    logger.exception("Docker rechazó el entorno %s", instance.name)
                    raise DockerOpError(clean_error(retry_exc)) from retry_exc
            else:
                logger.exception("Docker rechazó el entorno %s", instance.name)
                raise DockerOpError(clean_error(exc)) from exc
        self._apply_runtime_identity(client, instance)
        return container
