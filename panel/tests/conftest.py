import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import app, init_app_state


class FakeDocker:
    def __init__(self):
        self.started = []
        self.removed = []

    def snapshot(self):
        return {
            "ok": True,
            "message": "",
            "docker_version": "test",
            "os": "Test OS",
            "cpus": 8,
            "memory_total_mb": 65536,
            "binder_found": [],
            "kernel": "test-kernel",
            "runtime": {name: {"status": "running", "id": "abc"} for name in self.started},
            "volume_sizes_mb": {},
        }

    def metrics(self, instances):
        return {"ok": True, "message": "", "cpu_percent": 0, "memory_mb": 0, "instances": []}

    def stats(self, instance):
        return {
            "status": "running" if instance.container_name in self.started else "missing",
            "cpu_percent": 0,
            "memory_mb": 0,
            "memory_limit_mb": instance.memory_mb,
            "message": "",
        }

    def logs(self, instance):
        return ""

    def start(self, instance):
        self.started.append(instance.container_name)

    def stop(self, instance):
        if instance.container_name in self.started:
            self.started.remove(instance.container_name)

    def restart(self, instance):
        if instance.container_name not in self.started:
            self.started.append(instance.container_name)

    def rebuild(self, instance):
        if instance.container_name not in self.started:
            self.started.append(instance.container_name)

    def remove(self, instance, wipe_volume: bool) -> str:
        self.removed.append((instance.container_name, wipe_volume))
        if instance.container_name in self.started:
            self.started.remove(instance.container_name)
        return "ok"

    def owns_container(self, instance) -> bool:
        return instance.container_name in self.started

    def sync_guest_proxy(self, instance) -> str:
        return "pending"

    def jpeg_frame(self, instance, max_width=720):
        return None

    def last_frame(self, instance):
        return None

    def screen_state(self, instance):
        return "booting"

    def screen_uptime(self, instance):
        return 0.0

    def boot_hint(self, instance):
        return ""

    def swipe(self, instance, x1, y1, x2, y2):
        return None

    def tap(self, instance, x, y):
        return None

    def keyevent(self, instance, code):
        self.keys = getattr(self, "keys", [])
        self.keys.append(int(code))

    def archive_volume(self, instance, destination):
        from app.docker_manager import DockerOpError

        raise DockerOpError("sin docker de prueba")

    def restore_volume(self, instance, source):
        from app.docker_manager import DockerOpError

        raise DockerOpError("sin docker de prueba")


@pytest.fixture
def settings(tmp_path):
    return Settings(
        env="test",
        session_secret="test-secret-test-secret-test-secret",
        session_secure=False,
        trust_proxy=False,
        database_url=f"sqlite:///{(tmp_path / 'test.db').as_posix()}",
        data_dir=tmp_path,
        admin_username="admin",
        admin_password="clave-de-prueba",
        using_default_password=False,
        max_instances=50,
        backup_interval_hours=0,
        backup_keep=7,
        salud_token="",
    )


@pytest.fixture
def client(settings):
    init_app_state(app, settings)
    app.state.docker = FakeDocker()
    with TestClient(app) as test_client:
        yield test_client
