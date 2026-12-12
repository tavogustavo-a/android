import pyotp
from fastapi.testclient import TestClient

from app.main import app
from app.profiles import dumps_profile, export_profile, loads_profile
from app.snapshots import archive_path
from app.totp import qr_svg
from tests.test_panel import csrf_of, instance_payload, login


def test_escritorio_player_shell(client):
    ping = client.get("/escritorio/ping")
    assert ping.status_code == 200
    assert ping.json()["app"] == "multipremium"
    page = client.get("/escritorio")
    assert page.status_code == 200
    assert "MultiPremium" in page.text
    page_text = page.text
    assert "login" not in page_text
    assert "Usuario" not in page_text
    estado = client.get("/api/escritorio/estado")
    assert estado.status_code == 200
    body = estado.json()
    assert body["ok"] is True
    assert "user" not in body
    assert "instances" in body


def test_profile_roundtrip_and_metrics(client):
    token = login(client, "admin", "clave-de-prueba")
    created = client.post("/instancias", data=instance_payload(token, name="perfil-a"), follow_redirects=False)
    assert created.status_code == 303
    exported = client.get("/instancias/1/perfil.json")
    assert exported.status_code == 200
    assert b"perfil-dispositivo" in exported.content
    profile, error = loads_profile(exported.text)
    assert error is None and profile["name"]
    saved = client.post(
        "/instancias/1/perfil/guardar",
        data={"csrf": csrf_of(client.get("/instancias/1").text), "name": "Laboratorio"},
        follow_redirects=False,
    )
    assert saved.status_code == 303
    page = client.get("/perfiles")
    assert page.status_code == 200
    assert "Laboratorio" in page.text
    downloaded = client.get("/perfiles/1.json")
    assert downloaded.status_code == 200
    again, err = loads_profile(downloaded.text)
    assert err is None and again["image"].startswith("redroid/")
    metrics = client.get("/metrics")
    assert metrics.status_code == 200
    assert "panel_up 1" in metrics.text
    assert "panel_instances" in metrics.text


def test_account_enables_totp(client):
    login(client, "admin", "clave-de-prueba")
    start = client.post("/cuenta/2fa/preparar", data={"csrf": csrf_of(client.get("/cuenta").text)}, follow_redirects=False)
    assert start.status_code == 303
    page = client.get("/cuenta")
    assert "<svg" in page.text
    secret = page.text.split('class="mono">', 1)[1].split("<", 1)[0].strip()
    code = pyotp.TOTP(secret).now()
    enabled = client.post(
        "/cuenta/2fa/activar",
        data={"csrf": csrf_of(page.text), "code": code},
        follow_redirects=False,
    )
    assert enabled.status_code == 303
    client.post("/salir", data={"csrf": csrf_of(client.get("/cuenta").text)}, follow_redirects=False)
    login_page = client.get("/login")
    challenged = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "clave-de-prueba",
            "csrf": csrf_of(login_page.text),
            "next_url": "/",
        },
        follow_redirects=False,
    )
    assert challenged.headers["location"] == "/login/codigo"


def test_archive_path_rejects_escape(tmp_path):
    assert archive_path(tmp_path, 3, "../panel.db") is None
    assert archive_path(tmp_path, 3, "20260101-120000.tar.gz") is not None


def test_qr_svg_is_markup():
    assert qr_svg("otpauth://totp/Entornos:admin?secret=JBSWY3DPEHPK3PXP&issuer=Entornos").startswith("<svg")


def test_export_profile_shape():
    instance = type(
        "Row",
        (),
        {
            "name": "lab",
            "image": "redroid/redroid:14.0.0_64only-latest",
            "memory_mb": 1536,
            "cpu": 1,
            "width": 720,
            "height": 1280,
            "dpi": 320,
            "fps": 15,
            "use_memfd": True,
            "description": "",
            "identity_brand": "samsung",
            "identity_manufacturer": "samsung",
            "identity_model": "SM-S911B",
            "identity_product_name": "dm1qxx",
            "identity_device": "dm1q",
            "identity_serial": "R5CT10ABCDE",
            "identity_wifi_mac": "00:11:22:33:44:55",
            "identity_android_id": "0123456789abcdef",
            "identity_imei": "356938035643809",
            "identity_sensor_accel": True,
            "identity_sensor_gyro": True,
            "identity_sensor_light": False,
        },
    )()
    profile, error = loads_profile(dumps_profile(export_profile(instance, "Lab")))
    assert error is None
    assert profile["identity"].model == "SM-S911B"
    assert profile["identity"].sensor_light is False
