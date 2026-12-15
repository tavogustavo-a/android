from pathlib import Path
from types import SimpleNamespace

import pytest
from docker.errors import APIError, NotFound
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from app.config import EXAMPLE_SESSION_SECRET, load_settings
from app.docker_manager import DockerOpError, DockerService, build_run_kwargs, config_hash, cpu_percent, png_looks_blank
from app.main import app
from app.models import Instance
from app.present import memory_warning, next_stage
from app.security import hash_password, verify_password

ROOT = Path(__file__).resolve().parents[2]


def csrf_of(page: str) -> str:
    key = 'name="csrf-token" content="'
    start = page.index(key) + len(key)
    end = page.index('"', start)
    return page[start:end]


def login(client: TestClient, username: str, password: str) -> str:
    page = client.get("/login")
    token = csrf_of(page.text)
    response = client.post(
        "/login",
        data={"username": username, "password": password, "csrf": token, "next_url": "/"},
        follow_redirects=False,
    )
    assert response.status_code == 303
    home = client.get("/")
    assert home.status_code == 200
    return csrf_of(home.text)


def instance_payload(token: str, **overrides) -> dict:
    data = {
        "csrf": token,
        "name": "pixel-2",
        "image": "redroid/redroid:14.0.0_64only-latest",
        "description": "Prueba de laboratorio",
        "memory_mb": "1536",
        "cpu": "1",
        "width": "720",
        "height": "1280",
        "dpi": "320",
        "fps": "15",
        "use_memfd": "si",
    }
    data.update(overrides)
    return data


def sample_instance(**overrides):
    data = dict(
        name="pixel-2",
        container_name="redroid-pixel-2",
        volume_name="redroid-data-pixel-2",
        image="redroid/redroid:14.0.0_64only-latest",
        description="",
        memory_mb=1536,
        cpu=1,
        width=720,
        height=1280,
        dpi=320,
        fps=15,
        use_memfd=True,
    )
    data.update(overrides)
    return SimpleNamespace(**data)


def test_password_roundtrip():
    stored = hash_password("clave-de-prueba")
    assert verify_password("clave-de-prueba", stored)
    assert not verify_password("otra-clave-distinta", stored)


def test_capacity_helpers():
    assert next_stage(0) == 1
    assert next_stage(1) == 5
    assert next_stage(50) is None
    assert memory_warning(900, 1000)
    assert memory_warning(100, 1000) is None


def test_cpu_percent():
    stats = {
        "cpu_stats": {
            "cpu_usage": {"total_usage": 200},
            "system_cpu_usage": 1000,
            "online_cpus": 2,
        },
        "precpu_stats": {"cpu_usage": {"total_usage": 100}, "system_cpu_usage": 500},
    }
    assert cpu_percent(stats) == 40.0
    assert cpu_percent({}) == 0.0


def test_production_rejects_example_secret(monkeypatch):
    monkeypatch.setenv("APP_ENV", "production")
    monkeypatch.setenv("SESSION_SECRET", EXAMPLE_SESSION_SECRET)
    monkeypatch.setenv("ADMIN_PASSWORD", "una-clave-real-1")
    with pytest.raises(RuntimeError):
        load_settings()


def test_development_default_password(monkeypatch):
    monkeypatch.setattr("app.config.load_dotenv", lambda path: None)
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("SESSION_SECRET", raising=False)
    monkeypatch.setenv("APP_ENV", "development")
    settings = load_settings()
    assert settings.using_default_password is True
    assert settings.admin_password == "admin-local-dev"


def test_unknown_image_never_connects():
    service = DockerService()
    with pytest.raises(DockerOpError, match="permitida"):
        service.start(sample_instance(image="evil:latest"))


def test_identity_boot_args_include_product_props():
    from app.device_identity import identity_boot_args, parse_identity_form
    from app.docker_manager import container_command

    identity, errors = parse_identity_form(
        {
            "identity_brand": "samsung",
            "identity_manufacturer": "samsung",
            "identity_model": "SM-S911B",
            "identity_product_name": "dm1qxx",
            "identity_device": "dm1q",
            "identity_serial": "R58M90ABCDE",
            "identity_wifi_mac": "02:11:22:33:44:55",
            "identity_imei": "123456789012345",
            "identity_sensor_accel": "si",
            "identity_sensor_gyro": "",
            "identity_sensor_light": "si",
        }
    )
    assert not errors
    inst = sample_instance(
        identity_brand=identity.brand,
        identity_manufacturer=identity.manufacturer,
        identity_model=identity.model,
        identity_product_name=identity.product_name,
        identity_device=identity.device,
        identity_serial=identity.serial,
        identity_wifi_mac=identity.wifi_mac,
        identity_imei=identity.imei,
        identity_sensor_accel=True,
        identity_sensor_gyro=False,
        identity_sensor_light=True,
    )
    args = identity_boot_args(inst)
    assert "ro.product.model=SM-S911B" in args
    assert "ro.product.system.model=SM-S911B" in args
    lowered = [part.lower() for part in args]
    assert "ro.boot.wifimacaddr=02:11:22:33:44:55" in lowered
    assert "ro.boot.btmacaddr=02:11:22:33:44:56" in lowered
    assert any(part.startswith("ro.build.fingerprint=samsung/dm1qxx/dm1q:14/") for part in args)
    assert "ro.build.version.security_patch=2023-10-05" in args
    assert "ro.product.first_api_level=34" in args
    command = container_command(inst)
    assert any(part.startswith("ro.product.") for part in command)


def test_fill_unique_ids_when_brand_is_set():
    from app.device_identity import luhn_check_digit, parse_identity_form

    form = {
        "identity_brand": "google",
        "identity_model": "Pixel 8",
        "identity_fill_unique": "si",
        "identity_sensor_accel": "si",
        "identity_sensor_gyro": "si",
        "identity_sensor_light": "si",
    }
    identity, errors = parse_identity_form(form)
    assert not errors
    assert identity.serial
    assert identity.model == "Pixel 8"
    assert len(identity.android_id) == 16
    assert len(identity.imei) == 15
    assert identity.imei[-1] == luhn_check_digit(identity.imei[:14])
    assert identity.wifi_mac.count(":") == 5


def test_empty_identity_picks_a_real_phone():
    from app.device_identity import luhn_check_digit, parse_identity_form

    identity, errors = parse_identity_form({"identity_fill_unique": "si"})
    assert not errors
    assert identity.brand
    assert identity.model
    assert identity.product_name
    assert len(identity.imei) == 15
    assert identity.imei[-1] == luhn_check_digit(identity.imei[:14])
    assert identity.wifi_mac.count(":") == 5


def test_place_for_country_matches_proxy_country():
    from app.proxy_util import place_for_country, radio_for_country

    assert place_for_country("co") == ("America/Bogota", "es-CO")
    assert place_for_country("br") == ("America/Sao_Paulo", "pt-BR")
    assert place_for_country("") == ("", "")
    assert radio_for_country("co") == ("732", "101", "Claro")
    assert radio_for_country("") == ("", "", "")


def test_guest_proxy_sidecar_stays_on_the_private_network():
    from app.docker_manager import proxy_forward_url, sidecar_run_kwargs

    proxy = SimpleNamespace(protocol="socks5", host="10.0.0.8", port=1080, username="user", password="se cret")
    assert proxy_forward_url(proxy).startswith("socks5://user:se%20cret@10.0.0.8:1080")
    https_proxy = SimpleNamespace(protocol="https", host="10.1.2.3", port=8080, username="", password="")
    assert proxy_forward_url(https_proxy) == "http://10.1.2.3:8080"
    kwargs = sidecar_run_kwargs(sample_instance(), proxy)
    assert "ports" not in kwargs
    assert kwargs["network"] == "android-panel-net"
    assert kwargs["name"] == "redroid-proxy-pixel-2"
    joined = " ".join(kwargs["command"])
    assert "http://:8080" in joined
    assert "socks5://user:se%20cret@10.0.0.8:1080" in joined


def test_parse_identity_rejects_bad_mac():
    from app.device_identity import parse_identity_form

    _identity, errors = parse_identity_form({"identity_wifi_mac": "not-a-mac"})
    assert errors


def test_clean_error_hides_docker_409():
    from docker.errors import APIError

    from app.docker_manager import clean_error

    exc = APIError(
        "409 Client Error for http://docker/localhost/v1.52/containers/abc"
        '?v=False&link=False&force=True: Conflict ("removal of container abc is already in progress")'
    )
    message = clean_error(exc)
    assert "http://" not in message
    assert "409" not in message
    assert "reconstruir" in message.lower()


def test_recreate_waits_if_remove_already_started(monkeypatch):
    inst = sample_instance()
    gets = {"n": 0}

    class Existing:
        name = inst.container_name
        status = "running"
        labels = {"managed-by": "android-panel"}

        def stop(self, timeout=20):
            return None

        def remove(self, force=True):
            raise APIError('Conflict ("removal of container x is already in progress")')

    class Containers:
        def __init__(self):
            self.ran = None

        def get(self, name):
            if name != inst.container_name:
                raise NotFound("missing")
            gets["n"] += 1
            if gets["n"] >= 3:
                raise NotFound("missing")
            return Existing()

        def run(self, image, command=None, **kwargs):
            self.ran = (image, command, kwargs)
            return SimpleNamespace(status="running")

    class FakeClient:
        def __init__(self):
            self.containers = Containers()
            self.networks = FakeLookup()
            self.volumes = FakeLookup()

    service = DockerService()
    client = FakeClient()
    monkeypatch.setattr(service, "connect", lambda: client)
    monkeypatch.setattr(service, "_wait_container_gone", lambda *args, **kwargs: None)
    service.rebuild(inst)
    assert client.containers.ran is not None


def test_start_does_not_publish_ports(monkeypatch):
    containers = FakeContainers()

    class FakeClient:
        def __init__(self):
            self.containers = containers
            self.networks = FakeLookup()
            self.volumes = FakeLookup()

    service = DockerService()
    monkeypatch.setattr(service, "connect", lambda: FakeClient())
    service.start(sample_instance())
    _image, command, kwargs = containers.ran
    assert "ports" not in kwargs
    assert kwargs["network"] == "android-panel-net"
    assert "5555" not in repr(kwargs)
    assert kwargs["privileged"] is True
    assert "androidboot.redroid_gpu_mode=guest" in command
    assert "androidboot.use_memfd=1" in command
    assert not any(part.startswith("ro.serialno") or part.startswith("ro.build.") for part in command)
    assert not any("swiftshader" in part for part in command)
    assert "ipc_mode" not in kwargs
    assert kwargs["pids_limit"] == 65535
    assert kwargs.get("cgroupns") == "host"
    assert all(not str(src).startswith("/dev") for src in kwargs["volumes"])


def test_config_hash_stays_put_if_identity_or_binder_change(monkeypatch):
    from app import docker_manager

    inst = sample_instance()
    first = config_hash(inst)
    monkeypatch.setattr(docker_manager, "host_has_binderfs", lambda: True)
    assert config_hash(inst) == first
    monkeypatch.setattr(docker_manager, "host_has_binderfs", lambda: False)
    other = sample_instance()
    other.identity_android_id = "0123456789abcdef"
    other.identity_brand = "Samsung"
    assert config_hash(other) == first


def test_rebuild_recreates_container_and_keeps_volume(monkeypatch):
    inst = sample_instance()
    removed = []

    class Existing:
        name = inst.container_name
        status = "running"
        labels = {"managed-by": "android-panel", "config-hash": "viejo"}

        def stop(self, timeout=20):
            removed.append("stop")

        def remove(self, force=True):
            removed.append("remove")

    class Containers:
        def __init__(self):
            self.ran = None
            self.gone = False

        def get(self, name):
            if name == inst.container_name and not self.gone:
                if "remove" in removed:
                    self.gone = True
                    raise NotFound("missing")
                return Existing()
            raise NotFound("missing")

        def run(self, image, command=None, **kwargs):
            self.ran = (image, command, kwargs)
            return SimpleNamespace(status="running")

    class FakeClient:
        def __init__(self):
            self.containers = Containers()
            self.networks = FakeLookup()
            self.volumes = FakeLookup()

    service = DockerService()
    client = FakeClient()
    monkeypatch.setattr(service, "connect", lambda: client)
    service.rebuild(inst)
    assert removed == ["stop", "remove"]
    assert client.containers.ran is not None
    _image, _command, kwargs = client.containers.ran
    assert "ports" not in kwargs
    assert kwargs["mem_limit"] == "1536m"


def test_start_reuses_stopped_container(monkeypatch):
    inst = sample_instance()
    started = []

    class Existing:
        status = "exited"
        labels = {"managed-by": "android-panel", "config-hash": config_hash(inst)}

        def start(self):
            started.append(True)
            self.status = "running"

    class Containers:
        def get(self, name):
            if name == inst.container_name:
                return Existing()
            raise NotFound("missing")

        def run(self, *args, **kwargs):
            raise AssertionError("no debe crear otro contenedor")

    class FakeClient:
        def __init__(self):
            self.containers = Containers()
            self.networks = FakeLookup()
            self.volumes = FakeLookup()

    service = DockerService()
    monkeypatch.setattr(service, "connect", lambda: FakeClient())
    service.start(inst)
    assert started == [True]


def test_screencap_returns_last_saved_frame_while_booting(tmp_path, monkeypatch):
    from datetime import datetime, timezone

    service = DockerService(screen_dir=tmp_path)
    inst = sample_instance()
    png = b"\x89PNG\r\n\x1a\nlast"
    (tmp_path / f"{inst.container_name}.png").write_bytes(png)
    started = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z")

    class Container:
        status = "running"
        labels = {"managed-by": "android-panel"}
        attrs = {"State": {"StartedAt": started}}

        def exec_run(self, cmd, demux=False):
            if any("getprop" in str(part) for part in cmd):
                return SimpleNamespace(exit_code=0, output=b"\n")
            raise AssertionError("no debe capturar si Android aún arranca")

    class Client:
        class containers:
            @staticmethod
            def get(name):
                return Container()

    monkeypatch.setattr(service, "connect", lambda: Client())
    assert service.screencap(inst) == png
    assert service.last_frame(inst) == png


def test_screencap_waits_for_boot_and_does_not_stack(monkeypatch):
    import threading
    import time

    from app import docker_manager

    calls = []
    release = threading.Event()

    class Container:
        status = "running"
        labels = {"managed-by": "android-panel"}

        def exec_run(self, cmd, demux=False):
            calls.append(list(cmd))
            if any("getprop" in str(part) for part in cmd):
                return SimpleNamespace(exit_code=0, output=b"\n")
            release.wait(1)
            return SimpleNamespace(exit_code=0, output=b"\x89PNG\r\n\x1a\nxx")

    class Client:
        class containers:
            @staticmethod
            def get(name):
                return Container()

    service = DockerService()
    monkeypatch.setattr(service, "connect", lambda: Client())
    monkeypatch.setattr(docker_manager, "SCREEN_JOIN_SEC", 0.2)
    inst = sample_instance()
    started = time.time()
    assert service.screencap(inst) is None
    assert time.time() - started < 0.4
    for _ in range(40):
        if inst.container_name not in service._inflight and calls:
            break
        threading.Event().wait(0.05)
    assert service.screen_state(inst) == "booting"
    assert calls and "screencap" not in calls[0]

    calls.clear()

    class Ready(Container):
        def exec_run(self, cmd, demux=False):
            calls.append(list(cmd))
            if any("getprop" in str(part) for part in cmd):
                return SimpleNamespace(exit_code=0, output=b"1\nrunning\nrunning\n")
            release.wait(1)
            return SimpleNamespace(exit_code=0, output=b"\x89PNG\r\n\x1a\nxx")

    class ReadyClient:
        class containers:
            @staticmethod
            def get(name):
                return Ready()

    monkeypatch.setattr(service, "connect", lambda: ReadyClient())
    started = time.time()
    assert service.screencap(inst) is None
    assert time.time() - started < 0.4
    for _ in range(40):
        if any(any("screencap" in str(part) for part in cmd) for cmd in calls):
            break
        threading.Event().wait(0.05)
    assert service.screencap(inst) is None
    assert sum(1 for cmd in calls if any("screencap" in str(part) for part in cmd)) == 1
    release.set()
    for _ in range(40):
        if inst.container_name not in service._inflight:
            break
        threading.Event().wait(0.05)
    frame = service.screencap(inst)
    assert frame is not None and frame.startswith(b"\x89PNG")


def test_blank_png_is_not_a_ready_screen(tmp_path, monkeypatch):
    import threading
    from io import BytesIO

    from PIL import Image

    buf = BytesIO()
    Image.new("RGB", (32, 32), (0, 0, 0)).save(buf, format="PNG")
    blank = buf.getvalue()
    assert png_looks_blank(blank) is True

    color = BytesIO()
    Image.new("RGB", (32, 32), (40, 180, 80)).save(color, format="PNG")
    assert png_looks_blank(color.getvalue()) is False

    class Container:
        status = "running"
        labels = {"managed-by": "android-panel"}
        attrs = {"State": {"StartedAt": "2026-01-01T00:00:00.000000000Z"}}

        def exec_run(self, cmd, demux=False):
            if any("getprop" in str(part) for part in cmd):
                return SimpleNamespace(exit_code=0, output=b"1\nrunning\nrunning\n")
            return SimpleNamespace(exit_code=0, output=blank)

    class Client:
        class containers:
            @staticmethod
            def get(name):
                return Container()

    service = DockerService(screen_dir=tmp_path)
    monkeypatch.setattr(service, "connect", lambda: Client())
    inst = sample_instance()
    service.screencap(inst)
    for _ in range(40):
        if service.screen_state(inst) in {"empty", "ready"}:
            break
        threading.Event().wait(0.05)
    assert service.screen_state(inst) == "empty"
    assert service.last_frame(inst) is None


def test_device_list_renders_as_a_status_line():
    from types import SimpleNamespace

    from jinja2 import Environment, FileSystemLoader, select_autoescape

    env = Environment(
        loader=FileSystemLoader(str(ROOT / "panel" / "app" / "templates")),
        autoescape=select_autoescape(["html"]),
    )
    template = env.from_string("{% set large = false %}{% include '_device.html' %}")
    on = template.render(
        instance=SimpleNamespace(
            id=1,
            name="pixel-2",
            is_running=True,
            is_booting=False,
            power_job="",
            proxy_id=1,
            proxy_label="casa",
        ),
        user=SimpleNamespace(role="admin"),
    )
    off = template.render(
        instance=SimpleNamespace(
            id=2,
            name="apagado",
            is_running=False,
            is_booting=False,
            power_job="",
            proxy_id=None,
            proxy_label="",
        ),
        user=SimpleNamespace(role="admin"),
    )
    assert "device-line is-on" in on
    assert "Encendido" not in on
    assert "casa" in on
    assert 'href="/instancias/1"' in on
    assert "data-open-proxy" in on
    assert "data-gear" in on
    assert "device-line is-off" in off
    assert "Apagado" not in off
    assert 'class="phone"' not in off


def test_wipe_instance_store_removes_screens_and_snapshots(tmp_path):
    from app.snapshots import wipe_instance_store

    shots = tmp_path / "screens"
    shots.mkdir()
    (shots / "redroid-e2.png").write_bytes(b"png")
    (shots / "redroid-e2.tmp").write_bytes(b"tmp")
    copies = tmp_path / "snapshots" / "2"
    copies.mkdir(parents=True)
    (copies / "20260101-010101.tar.gz").write_bytes(b"gz")
    wipe_instance_store(tmp_path, 2, "redroid-e2")
    assert not (shots / "redroid-e2.png").exists()
    assert not (shots / "redroid-e2.tmp").exists()
    assert not copies.exists()


def test_gear_delete_opens_a_confirm_modal():
    html = (ROOT / "panel" / "app" / "templates" / "base.html").read_text(encoding="utf-8")
    js = (ROOT / "panel" / "app" / "static" / "app.js").read_text(encoding="utf-8")
    assert "¿Estás seguro de eliminar?" in html
    assert 'name="confirm" value="si"' in html
    assert "Sí, eliminar" in html
    assert 'data-gear-action="delete"' in html
    assert 'querySelectorAll("[data-gear-action]")' in js
    assert "gearDeleteModal" in js


def test_scripts_keep_adb_off_the_public_internet():
    diagnostic = (ROOT / "scripts" / "diagnostico.sh").read_text(encoding="utf-8").lower()
    for forbidden in ("apt-get", "modprobe", "docker run", "mkfs", "chmod"):
        assert forbidden not in diagnostic
    phase2 = (ROOT / "scripts" / "prueba-una-instancia.sh").read_text(encoding="utf-8")
    assert "127.0.0.1:5555:5555" in phase2
    assert "0.0.0.0" not in phase2
    assert "--confirmo" in phase2


def test_login_create_and_permissions(client):
    assert client.get("/salud").json()["ok"] is True
    anonymous = client.get("/", follow_redirects=False)
    assert anonymous.status_code == 303
    assert anonymous.headers["location"].startswith("/login")

    login_page = client.get("/login")
    bad = client.post(
        "/login",
        data={"username": "admin", "password": "clave-incorrecta", "csrf": csrf_of(login_page.text), "next_url": "/"},
        follow_redirects=False,
    )
    assert bad.status_code == 401

    token = login(client, "admin", "clave-de-prueba")
    created = client.post("/instancias", data=instance_payload(token, name="Pixel-2"), follow_redirects=False)
    assert created.status_code == 303
    assert created.headers["location"] == "/instancias/1"

    db = app.state.SessionLocal()
    try:
        instance = db.get(Instance, 1)
        assert instance.name == "pixel-2"
        assert instance.container_name == "redroid-pixel-2"
        kwargs = build_run_kwargs(instance)
        assert "ports" not in kwargs
    finally:
        db.close()

    denied = client.post(
        "/instancias",
        data=instance_payload(csrf_of(client.get("/").text), image="evil:latest", name="otro-equipo"),
        follow_redirects=False,
    )
    assert denied.status_code == 400
    db = app.state.SessionLocal()
    try:
        assert db.scalar(select(func.count()).select_from(Instance)) == 1
    finally:
        db.close()

    user_page = client.get("/usuarios")
    client.post(
        "/usuarios",
        data={
            "csrf": csrf_of(user_page.text),
            "username": "opera",
            "password": "clave-operador",
            "role": "operator",
            "device_ids": "1",
        },
        follow_redirects=False,
    )
    with TestClient(app) as operator:
        login(operator, "opera", "clave-operador")
        forbidden = operator.get("/usuarios")
        assert forbidden.status_code == 403
        detail = operator.get("/instancias/1")
        started = operator.post(
            "/instancias/1/iniciar",
            data={"csrf": csrf_of(detail.text)},
            follow_redirects=False,
        )
        assert started.status_code == 303
        assert app.state.docker.started == ["redroid-pixel-2"]
        blocked = operator.post(
            "/instancias/1/eliminar",
            data={"csrf": csrf_of(operator.get("/instancias/1").text), "confirm": "si"},
            follow_redirects=False,
        )
        assert blocked.status_code == 403

    audit = client.get("/auditoria")
    assert "Creó un entorno" in audit.text
    assert "pixel-2" in audit.text

    missing = client.post(
        "/instancias/1/eliminar",
        data={"csrf": csrf_of(client.get("/instancias/1").text)},
        follow_redirects=False,
    )
    assert missing.status_code == 303
    removed = client.post(
        "/instancias/1/eliminar",
        data={"csrf": csrf_of(client.get("/instancias/1").text), "confirm": "si", "wipe": "si"},
        follow_redirects=False,
    )
    assert removed.status_code == 303
    assert app.state.docker.removed == [("redroid-pixel-2", True)]


def test_folder_name_and_operator_access(client):
    token = login(client, "admin", "clave-de-prueba")
    first = client.post("/instancias", data=instance_payload(token, name="uno"), follow_redirects=False)
    assert first.status_code == 303
    token = csrf_of(client.get("/instancias").text)
    second = client.post("/instancias", data=instance_payload(token, name="dos"), follow_redirects=False)
    assert second.status_code == 303
    token = csrf_of(client.get("/instancias").text)
    created = client.post("/carpetas", data={"csrf": token, "name": "grupo"}, follow_redirects=False)
    folder_id = created.headers["location"].rsplit("=", 1)[-1]
    assert created.headers["location"].endswith(f"/instancias?carpeta={folder_id}")
    token = csrf_of(client.get("/instancias").text)
    moved = client.post(
        "/instancias/1/carpeta",
        data={"csrf": token, "folder_id": folder_id},
        follow_redirects=False,
    )
    assert moved.headers["location"].endswith(f"/instancias?carpeta={folder_id}")
    inside = client.get(f"/instancias?carpeta={folder_id}")
    assert "<title>grupo · tupremium androids</title>" in inside.text
    assert "uno" in inside.text
    renamed = client.post(
        f"/carpetas/{folder_id}/nombre",
        data={"csrf": csrf_of(inside.text), "name": "ventas"},
        follow_redirects=False,
    )
    titled = client.get(renamed.headers["location"])
    assert "<title>ventas · tupremium androids</title>" in titled.text
    users = client.get("/usuarios")
    client.post(
        "/usuarios",
        data={
            "csrf": csrf_of(users.text),
            "username": "opera",
            "password": "clave-operador",
            "role": "operator",
            "folder_ids": folder_id,
        },
        follow_redirects=False,
    )
    with TestClient(app) as operator:
        login(operator, "opera", "clave-operador")
        home = operator.get("/instancias")
        assert 'data-name="uno"' in home.text
        opened = operator.get(f"/instancias?carpeta={folder_id}")
        assert 'data-name="uno"' in opened.text
        assert 'data-name="dos"' not in opened.text
        assert operator.get("/instancias/1").status_code == 200
        assert operator.get("/instancias/2").status_code == 403
        assert 'data-name="dos"' not in home.text
        blocked = operator.get("/instancias?carpeta=99", follow_redirects=False)
        assert blocked.status_code == 303
        assert blocked.headers["location"] == "/instancias"


def test_audit_expires_and_can_be_cleared(client):
    from datetime import timedelta

    from app.database import utcnow
    from app.models import AuditLog

    login(client, "admin", "clave-de-prueba")
    db = app.state.SessionLocal()
    try:
        db.add(
            AuditLog(
                username="viejo",
                action="login_fallido",
                target="caducado",
                detail="fuera de plazo",
                created_at=utcnow() - timedelta(days=20),
            )
        )
        db.add(
            AuditLog(
                username="nuevo",
                action="login_ok",
                target="reciente",
                detail="dentro de plazo",
                created_at=utcnow(),
            )
        )
        db.commit()
    finally:
        db.close()
    page = client.get("/auditoria")
    assert "caducado" not in page.text
    assert "reciente" in page.text
    assert 'value="15"' in page.text
    saved = client.post(
        "/auditoria/dias",
        data={"csrf": csrf_of(page.text), "days": "30"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    updated = client.get("/auditoria")
    assert 'value="30"' in updated.text
    cleared = client.post(
        "/auditoria/borrar",
        data={"csrf": csrf_of(updated.text), "confirm": "si"},
        follow_redirects=False,
    )
    assert cleared.status_code == 303
    empty = client.get("/auditoria")
    assert "reciente" not in empty.text
    assert "Todavía no hay actividad." in empty.text


def test_proxy_formats_save_and_country(client, monkeypatch):
    from app.proxy_util import parse_proxy_line, test_proxy

    for line, port in (
        ("1.2.3.4:8080", 8080),
        ("user:pass@1.2.3.4:8080", 8080),
        ("http://user:pass@1.2.3.4:8080", 8080),
        ("socks5://user:pass@1.2.3.4:1080", 1080),
        ("socks4://1.2.3.4:1080", 1080),
        ("1.2.3.4:8080:user:p:ass", 8080),
        ("user:pass:1.2.3.4:8080", 8080),
        ("https://1.2.3.4:443", 443),
    ):
        parsed = parse_proxy_line(line)
        assert parsed["host"] == "1.2.3.4"
        assert parsed["port"] == port

    failed = test_proxy(
        {"protocol": "http", "host": "127.0.0.1", "port": 1, "username": "", "password": ""},
        timeout=1,
    )
    assert failed["ok"] is False
    assert failed["error"]

    login(client, "admin", "clave-de-prueba")
    page = client.get("/proxys")
    assert page.status_code == 200
    created = client.post(
        "/proxys",
        data={"csrf": csrf_of(page.text), "label": "casa", "proxy": "user:secret@10.1.2.3:8080"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    saved = client.get("/proxys")
    assert "casa" in saved.text
    assert "****" in saved.text

    def fake_test(data, timeout=14.0):
        assert data["host"] == "10.1.2.3"
        return {"ok": True, "error": "", "ip": "190.0.0.8", "country_code": "CO", "country_name": "Colombia"}

    monkeypatch.setattr("app.main.test_proxy", fake_test)
    probed = client.post("/proxys/1/probar", data={"csrf": csrf_of(saved.text)})
    body = probed.json()
    assert body["ok"] is True
    assert body["country"] == "Colombia"
    assert body["country_code"] == "CO"
    again = client.get("/proxys")
    assert "Colombia" in again.text
    assert "190.0.0.8" in again.text

    token = csrf_of(client.get("/instancias").text)
    made = client.post("/instancias", data=instance_payload(token, name="pixel-2"), follow_redirects=False)
    assert made.status_code == 303
    assigned = client.post(
        "/instancias/1/proxy",
        data={"csrf": csrf_of(client.get("/instancias").text), "proxy_id": "1", "next_url": "/instancias"},
        follow_redirects=False,
    )
    assert assigned.status_code == 303
    listed = client.get("/instancias")
    assert "device-line" in listed.text
    assert "Apagado" in listed.text
    assert "casa" in listed.text
    assert "/instancias/1/editar" in listed.text or "data-gear-action=\"edit\"" in listed.text
    db = app.state.SessionLocal()
    try:
        from app.models import Instance

        assert db.get(Instance, 1).proxy_id == 1
    finally:
        db.close()


def test_board_capacity(client):
    token = login(client, "admin", "clave-de-prueba")
    page = client.get("/placas")
    created = client.post(
        "/placas",
        data={"csrf": csrf_of(page.text), "name": "nodo", "memory_mb": "2048", "cpu": "2"},
        follow_redirects=False,
    )
    assert created.status_code == 303
    first = client.post(
        "/instancias",
        data=instance_payload(csrf_of(client.get("/instancias/nueva").text), name="uno", board_id="1"),
        follow_redirects=False,
    )
    assert first.status_code == 303
    second = client.post(
        "/instancias",
        data=instance_payload(csrf_of(client.get("/instancias/nueva").text), name="dos", board_id="1"),
        follow_redirects=False,
    )
    assert second.status_code == 400
    assert "placa" in second.text.lower()
    listed = client.get("/instancias/nueva")
    assert "nodo" in listed.text
    assert "Límite del equipo" in listed.text


def test_posted_identity_checkbox_fills_a_real_phone():
    from app.device_identity import parse_identity_form
    from app.validators import submitted_form

    form = submitted_form(
        instance_payload("token", name="real-uno", identity_fill_unique="si")
    )
    identity, errors = parse_identity_form(form)
    assert not errors
    assert identity.brand
    assert identity.model
    assert len(identity.imei) == 15
    assert len(identity.android_id) == 16


def test_api_requires_login(client):
    response = client.get("/api/metricas")
    assert response.status_code == 401


def test_create_saves_real_phone_identity(client):
    token = login(client, "admin", "clave-de-prueba")
    created = client.post(
        "/instancias",
        data=instance_payload(token, name="real-uno", identity_fill_unique="si"),
        follow_redirects=False,
    )
    assert created.status_code == 303
    db = app.state.SessionLocal()
    try:
        instance = db.get(Instance, 1)
        assert instance.identity_brand
        assert instance.identity_model
        assert len(instance.identity_imei) == 15
        assert len(instance.identity_android_id) == 16
        assert instance.identity_wifi_mac.count(":") == 5
    finally:
        db.close()


def test_power_actions_reply_json_without_blocking(client):
    token = login(client, "admin", "clave-de-prueba")
    client.post("/instancias", data=instance_payload(token, name="fondo"), follow_redirects=False)
    csrf = csrf_of(client.get("/instancias/1").text)
    started = client.post(
        "/instancias/1/iniciar",
        data={"csrf": csrf},
        headers={"Accept": "application/json"},
    )
    assert started.status_code == 200
    payload = started.json()
    assert payload["ok"] is True
    assert "servidor" in payload["message"].lower()
    csrf = csrf_of(client.get("/instancias/1").text)
    stopped = client.post(
        "/instancias/1/detener",
        data={"csrf": csrf},
        headers={"Accept": "application/json"},
    )
    assert stopped.status_code == 200
    body = stopped.json()
    assert body["ok"] is True
    assert "servidor" in body["message"].lower()
    db = app.state.SessionLocal()
    try:
        instance = db.get(Instance, 1)
        assert instance.status == "detenida"
        assert instance.power_job == ""
    finally:
        db.close()


def test_phone_key_route_sends_back(client):
    token = login(client, "admin", "clave-de-prueba")
    client.post("/instancias", data=instance_payload(token, name="tecla"), follow_redirects=False)
    csrf = csrf_of(client.get("/instancias/1").text)
    client.post("/instancias/1/iniciar", data={"csrf": csrf}, headers={"Accept": "application/json"})
    csrf = csrf_of(client.get("/instancias/1").text)
    sent = client.post("/instancias/1/tecla", data={"csrf": csrf, "code": "4"})
    assert sent.status_code == 204
    assert 4 in app.state.docker.keys


def test_switch_image_rebuilds_to_android_15(client):
    token = login(client, "admin", "clave-de-prueba")
    client.post("/instancias", data=instance_payload(token, name="viejo"), follow_redirects=False)
    csrf = csrf_of(client.get("/instancias/1").text)
    switched = client.post(
        "/instancias/1/imagen",
        data={"csrf": csrf, "image": "redroid/redroid:15.0.0_64only-latest"},
        headers={"Accept": "application/json"},
    )
    assert switched.status_code == 200
    assert switched.json()["ok"] is True
    db = app.state.SessionLocal()
    try:
        instance = db.get(Instance, 1)
        assert instance.image == "redroid/redroid:15.0.0_64only-latest"
    finally:
        db.close()


def test_proxy_place_enters_boot_command():
    inst = sample_instance(place_country="CO", place_zone="America/Bogota", place_locale="es-CO")
    from app.docker_manager import container_command

    command = container_command(inst)
    assert "persist.sys.timezone=America/Bogota" in command
    assert "persist.sys.locale=es-CO" in command
    assert "persist.sys.language=es" in command
    assert "persist.sys.country=CO" in command
    assert "gsm.sim.operator.numeric=732101" in command
    assert "gsm.sim.operator.iso-country=co" in command


class FakeLookup:
    def get(self, name):
        return object()


class FakeContainers:
    def __init__(self):
        self.ran = None

    def get(self, name):
        raise NotFound("missing")

    def run(self, image, command=None, **kwargs):
        self.ran = (image, command, kwargs)
        return SimpleNamespace(status="running")
