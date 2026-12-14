"""Parseo y prueba de proxies HTTP, HTTPS, SOCKS4 y SOCKS5."""

from __future__ import annotations

import json
import re
import socket
import urllib.error
import urllib.request
from urllib.parse import quote, unquote

SUPPORTED_PROTOCOLS = ("http", "https", "socks5", "socks4")
IP_API_HOST = "ip-api.com"
IP_API_PATH = "/json/?fields=status,message,country,countryCode,query"
IP_API_URL = f"http://{IP_API_HOST}{IP_API_PATH}"

_PROTO_PREFIX = re.compile(
    r"^(?P<proto>https?|socks5h?|socks4a?|socks)\s*(://|:)?\s*",
    re.I,
)

ERROR_TEXT = {
    "empty": "Escribe un proxy.",
    "invalid_format": "No reconocí ese formato.",
    "timeout": "El proxy no respondió a tiempo.",
    "auth": "El proxy rechazó el usuario o la clave.",
    "denied": "El proxy denegó la conexión.",
    "refused": "El proxy rechazó la conexión.",
    "unreachable": "No hay ruta hasta el proxy.",
    "host_unresolved": "No se pudo resolver el host del proxy.",
    "reset": "El proxy cortó la conexión.",
    "ssl": "Falló la conexión segura del proxy.",
    "socks_fail": "Falló el protocolo SOCKS.",
    "geo_failed": "Conectó, pero no se pudo saber el país.",
    "test_failed": "No se pudo probar el proxy.",
    "http_status": "El proxy respondió con un error.",
}


def error_text(code: str) -> str:
    return ERROR_TEXT.get(code or "", ERROR_TEXT["test_failed"])


def country_flag(code: str) -> str:
    value = (code or "").strip().upper()
    if len(value) != 2 or not value.isalpha():
        return ""
    return "".join(chr(0x1F1E6 + ord(char) - ord("A")) for char in value)


# Zona y idioma que coinciden con el país que ya detectó el proxy.
_COUNTRY_ZONE = {
    "CO": "America/Bogota",
    "MX": "America/Mexico_City",
    "AR": "America/Argentina/Buenos_Aires",
    "CL": "America/Santiago",
    "PE": "America/Lima",
    "EC": "America/Guayaquil",
    "VE": "America/Caracas",
    "BR": "America/Sao_Paulo",
    "US": "America/New_York",
    "CA": "America/Toronto",
    "ES": "Europe/Madrid",
    "GB": "Europe/London",
    "PT": "Europe/Lisbon",
    "FR": "Europe/Paris",
    "DE": "Europe/Berlin",
    "IT": "Europe/Rome",
}
_SPANISH = {"CO", "MX", "AR", "CL", "PE", "EC", "VE", "ES", "UY", "PY", "BO", "CR", "PA", "DO", "GT", "HN", "SV", "NI"}
# MCC, MNC y nombre comercial frecuente del país del proxy (no es SIM real).
_COUNTRY_RADIO = {
    "CO": ("732", "101", "Claro"),
    "MX": ("334", "020", "Telcel"),
    "AR": ("722", "310", "Claro"),
    "CL": ("730", "01", "Entel"),
    "PE": ("716", "06", "Movistar"),
    "EC": ("740", "01", "Claro"),
    "VE": ("734", "04", "Movistar"),
    "BR": ("724", "10", "Vivo"),
    "US": ("310", "260", "T-Mobile"),
    "CA": ("302", "720", "Rogers"),
    "ES": ("214", "07", "Movistar"),
    "GB": ("234", "30", "EE"),
    "PT": ("268", "01", "Vodafone"),
    "FR": ("208", "01", "Orange"),
    "DE": ("262", "01", "Telekom"),
    "IT": ("222", "01", "TIM"),
    "UY": ("748", "01", "Antel"),
    "PY": ("744", "02", "Claro"),
    "BO": ("736", "02", "Entel"),
    "CR": ("712", "03", "Claro"),
    "PA": ("714", "04", "Digicel"),
    "DO": ("370", "02", "Claro"),
    "GT": ("704", "01", "Claro"),
    "HN": ("708", "001", "Claro"),
    "SV": ("706", "01", "Claro"),
    "NI": ("710", "21", "Claro"),
}


def place_for_country(code: str) -> tuple[str, str]:
    value = (code or "").strip().upper()
    if len(value) != 2 or not value.isalpha():
        return "", ""
    zone = _COUNTRY_ZONE.get(value, "")
    if value == "BR":
        locale = "pt-BR"
    elif value == "PT":
        locale = "pt-PT"
    elif value in _SPANISH:
        locale = f"es-{value}"
    elif value == "US":
        locale = "en-US"
    elif value == "GB":
        locale = "en-GB"
    elif zone:
        locale = f"en-{value}"
    else:
        locale = ""
    return zone, locale


def radio_for_country(code: str) -> tuple[str, str, str]:
    value = (code or "").strip().upper()
    if value not in _COUNTRY_RADIO:
        return "", "", ""
    return _COUNTRY_RADIO[value]


def normalize_protocol(value: str) -> str:
    protocol = (value or "http").strip().lower()
    if protocol in ("socks", "socks5h"):
        return "socks5"
    if protocol == "socks4a":
        return "socks4"
    if protocol in SUPPORTED_PROTOCOLS:
        return protocol
    return "http"


def _looks_port(value: str) -> bool:
    try:
        port = int((value or "").strip())
    except (TypeError, ValueError):
        return False
    return 1 <= port <= 65535


def _looks_host(value: str) -> bool:
    host = (value or "").strip().strip("[]")
    if not host:
        return False
    if host.count(".") >= 1 or ":" in host:
        return True
    return bool(re.fullmatch(r"[A-Za-z0-9._-]+", host))


def _split_host_port(rest: str) -> tuple[str, int]:
    text = (rest or "").strip()
    if text.startswith("["):
        end = text.find("]")
        if end < 0:
            raise ValueError("invalid_format")
        host = text[1:end]
        tail = text[end + 1 :].lstrip(":")
        if not _looks_port(tail):
            raise ValueError("invalid_format")
        return host, int(tail)
    if text.count(":") == 1:
        host, port_s = text.rsplit(":", 1)
        if not _looks_port(port_s):
            raise ValueError("invalid_format")
        return host.strip(), int(port_s)
    raise ValueError("invalid_format")


def parse_proxy_line(raw: str) -> dict[str, str | int]:
    text = (raw or "").strip().strip("'\"")
    if not text:
        raise ValueError("empty")
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() and not ln.strip().startswith("#")]
    if not lines:
        raise ValueError("empty")
    text = re.sub(r"\s+", " ", lines[0]).strip()

    protocol = "http"
    proto_match = _PROTO_PREFIX.match(text)
    if proto_match:
        protocol = normalize_protocol(proto_match.group("proto"))
        text = text[proto_match.end() :].lstrip()

    username = ""
    password = ""
    if "@" in text:
        auth, rest = text.rsplit("@", 1)
        host, port = _split_host_port(rest)
        if ":" in auth:
            username, password = auth.split(":", 1)
        else:
            username = auth
    elif text.startswith("["):
        host, port = _split_host_port(text)
    else:
        parts = [part.strip() for part in text.split(":")]
        if len(parts) == 2 and _looks_port(parts[1]):
            host, port = parts[0], int(parts[1])
        elif len(parts) == 3 and _looks_port(parts[1]):
            host, port = parts[0], int(parts[1])
            username = parts[2]
        elif len(parts) >= 4 and _looks_port(parts[1]) and _looks_host(parts[0]):
            host = parts[0]
            port = int(parts[1])
            username = parts[2]
            password = ":".join(parts[3:])
        elif len(parts) >= 4 and _looks_port(parts[-1]) and _looks_host(parts[-2]):
            host = parts[-2]
            port = int(parts[-1])
            username = parts[0]
            password = ":".join(parts[1:-2])
        else:
            raise ValueError("invalid_format")

    host = (host or "").strip().strip("[]")
    username = unquote((username or "").strip())
    password = unquote(password or "")
    if not host or int(port) <= 0 or int(port) > 65535:
        raise ValueError("invalid_format")
    return {
        "protocol": protocol,
        "host": host,
        "port": int(port),
        "username": username,
        "password": password,
    }


def parse_proxy_lines(raw: str) -> list[dict[str, str | int]]:
    rows = []
    for line in (raw or "").splitlines():
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        rows.append(parse_proxy_line(text))
    if not rows:
        raise ValueError("empty")
    return rows


def build_proxy_url(data: dict) -> str:
    protocol = normalize_protocol(str(data.get("protocol") or "http"))
    host = str(data.get("host") or "").strip()
    port = int(data.get("port") or 0)
    username = str(data.get("username") or "")
    password = str(data.get("password") or "")
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if username:
        auth = f"{quote(username, safe='')}:{quote(password, safe='')}"
        return f"{protocol}://{auth}@{host_fmt}:{port}"
    return f"{protocol}://{host_fmt}:{port}"


def proxy_display(data: dict, *, mask_password: bool = True) -> str:
    protocol = normalize_protocol(str(data.get("protocol") or "http"))
    host = str(data.get("host") or "")
    port = int(data.get("port") or 0)
    username = str(data.get("username") or "")
    password = str(data.get("password") or "")
    host_fmt = f"[{host}]" if ":" in host and not host.startswith("[") else host
    if username:
        shown = "****" if mask_password and password else password
        return f"{protocol}://{username}:{shown}@{host_fmt}:{port}"
    return f"{protocol}://{host_fmt}:{port}"


def classify_proxy_error(exc: BaseException | str) -> str:
    if isinstance(exc, (TimeoutError, socket.timeout)):
        return "timeout"
    text = str(exc or "").lower()
    reason = getattr(exc, "reason", None)
    if reason is not None:
        text = f"{text} {reason}".lower()
        if isinstance(reason, (TimeoutError, socket.timeout)):
            return "timeout"
    errno = getattr(exc, "errno", None)
    if errno is None and reason is not None:
        errno = getattr(reason, "errno", None)
    code = getattr(exc, "code", None)
    if any(name in text for name in ("timeout", "timed out", "time-out", "timedout")):
        return "timeout"
    if code == 407 or "407" in text or "proxy authentication" in text or "proxy_auth" in text:
        return "auth"
    if "proxy" in text and any(name in text for name in ("403", "401", "denied", "forbidden")):
        return "denied"
    if code and 400 <= int(code) < 600:
        return "http_status"
    if errno in (11001, 11002, 8, -2, -3) or "getaddrinfo" in text or "name or service not known" in text:
        return "host_unresolved"
    if errno in (10061, 111) or "connection refused" in text or "actively refused" in text:
        return "refused"
    if errno in (10051, 10065, 101, 113) or "unreachable" in text or "no route" in text:
        return "unreachable"
    if errno in (10054, 104) or "reset" in text:
        return "reset"
    if "ssl" in text or "certificate" in text:
        return "ssl"
    if "socks" in text:
        return "socks_fail"
    return "test_failed"


def _recv_exact(sock: socket.socket, size: int) -> bytes:
    buf = b""
    while len(buf) < size:
        chunk = sock.recv(size - len(buf))
        if not chunk:
            raise OSError("connection closed")
        buf += chunk
    return buf


def _read_http_body(sock: socket.socket) -> bytes:
    chunks: list[bytes] = []
    while True:
        piece = sock.recv(4096)
        if not piece:
            break
        chunks.append(piece)
    raw = b"".join(chunks)
    _, _, body = raw.partition(b"\r\n\r\n")
    return body or raw


def _socks5_http_get(data: dict, timeout: float) -> bytes:
    sock = socket.create_connection((str(data["host"]), int(data["port"])), timeout=timeout)
    sock.settimeout(timeout)
    try:
        user = str(data.get("username") or "")
        password = str(data.get("password") or "")
        sock.sendall(b"\x05\x02\x00\x02" if user else b"\x05\x01\x00")
        version, method = _recv_exact(sock, 2)
        if version != 5:
            raise OSError("socks_handshake")
        if method == 2:
            user_b = user.encode("utf-8")[:255]
            pass_b = password.encode("utf-8")[:255]
            sock.sendall(bytes([1, len(user_b)]) + user_b + bytes([len(pass_b)]) + pass_b)
            _, status = _recv_exact(sock, 2)
            if status != 0:
                raise OSError("proxy_auth")
        elif method != 0:
            raise OSError("socks_handshake")
        host_b = IP_API_HOST.encode("idna")
        sock.sendall(b"\x05\x01\x00\x03" + bytes([len(host_b)]) + host_b + (80).to_bytes(2, "big"))
        resp = _recv_exact(sock, 4)
        if resp[0] != 5 or resp[1] != 0:
            raise OSError("socks_connect")
        atyp = resp[3]
        if atyp == 1:
            _recv_exact(sock, 6)
        elif atyp == 3:
            length = _recv_exact(sock, 1)[0]
            _recv_exact(sock, length + 2)
        elif atyp == 4:
            _recv_exact(sock, 18)
        else:
            raise OSError("socks_connect")
        sock.sendall(
            (
                f"GET {IP_API_PATH} HTTP/1.0\r\n"
                f"Host: {IP_API_HOST}\r\n"
                "User-Agent: TupremiumProxyCheck/1.0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
        )
        return _read_http_body(sock)
    finally:
        sock.close()


def _socks4_http_get(data: dict, timeout: float) -> bytes:
    dest_ip = socket.gethostbyname(IP_API_HOST)
    parts = [int(part) for part in dest_ip.split(".")]
    user = str(data.get("username") or "").encode("utf-8")[:255]
    payload = bytes([4, 1]) + (80).to_bytes(2, "big") + bytes(parts) + user + b"\x00"
    sock = socket.create_connection((str(data["host"]), int(data["port"])), timeout=timeout)
    sock.settimeout(timeout)
    try:
        sock.sendall(payload)
        resp = _recv_exact(sock, 8)
        if resp[1] != 0x5A:
            raise OSError("socks_connect")
        sock.sendall(
            (
                f"GET {IP_API_PATH} HTTP/1.0\r\n"
                f"Host: {IP_API_HOST}\r\n"
                "User-Agent: TupremiumProxyCheck/1.0\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
        )
        return _read_http_body(sock)
    finally:
        sock.close()


def _geo_from_payload(payload: dict) -> dict:
    if payload.get("status") != "success":
        return {"ok": False, "error": "geo_failed", "country_code": "", "country_name": "", "ip": ""}
    return {
        "ok": True,
        "error": "",
        "ip": str(payload.get("query") or ""),
        "country_code": str(payload.get("countryCode") or "").upper(),
        "country_name": str(payload.get("country") or ""),
    }


def _fail(code: str) -> dict:
    return {"ok": False, "error": code, "country_code": "", "country_name": "", "ip": ""}


def test_proxy(data: dict, *, timeout: float = 14.0) -> dict:
    protocol = normalize_protocol(str(data.get("protocol") or "http"))
    try:
        if protocol.startswith("socks"):
            raw = _socks5_http_get(data, timeout) if protocol == "socks5" else _socks4_http_get(data, timeout)
            payload = json.loads(raw.decode("utf-8", errors="replace"))
        else:
            proxy_url = build_proxy_url(data)
            if protocol == "https":
                proxy_url = proxy_url.replace("https://", "http://", 1)
            opener = urllib.request.build_opener(
                urllib.request.ProxyHandler({"http": proxy_url, "https": proxy_url})
            )
            request = urllib.request.Request(IP_API_URL, headers={"User-Agent": "TupremiumProxyCheck/1.0"})
            with opener.open(request, timeout=timeout) as response:
                payload = json.loads(response.read().decode("utf-8"))
    except json.JSONDecodeError:
        return _fail("test_failed")
    except Exception as exc:
        return _fail(classify_proxy_error(exc))
    return _geo_from_payload(payload)
