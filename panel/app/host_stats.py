"""Lectura liviana de CPU/RAM del host (incluye /host-proc dentro del contenedor)."""

from __future__ import annotations

import os
from pathlib import Path

HOST_RAM_CAP = 0.85
HOST_CPU_LOAD_CAP = 0.95

_PROC_ROOT = Path("/host-proc") if (Path("/host-proc") / "meminfo").is_file() else Path("/proc")


def proc_path(name: str) -> Path:
    return _PROC_ROOT / name


def _read_int(line: str) -> int | None:
    parts = line.split()
    if len(parts) < 2:
        return None
    try:
        return int(parts[1])
    except ValueError:
        return None


def parse_meminfo(text: str) -> dict[str, int]:
    values: dict[str, int] = {}
    for raw in text.splitlines():
        if ":" not in raw:
            continue
        key, rest = raw.split(":", 1)
        key = key.strip()
        number = rest.strip().split()[0] if rest.strip() else ""
        if number.isdigit():
            values[key] = int(number)
    return values


def memory_snapshot() -> dict:
    path = proc_path("meminfo")
    if not path.is_file():
        return {
            "available": False,
            "total_mb": None,
            "available_mb": None,
            "used_mb": None,
            "used_percent": None,
            "ram_pressure": False,
        }
    values = parse_meminfo(path.read_text(encoding="utf-8", errors="replace"))
    total_kb = values.get("MemTotal")
    if not total_kb:
        return {
            "available": False,
            "total_mb": None,
            "available_mb": None,
            "used_mb": None,
            "used_percent": None,
            "ram_pressure": False,
        }
    avail_kb = values.get("MemAvailable")
    if avail_kb is None:
        avail_kb = values.get("MemFree", 0)
    used_kb = max(total_kb - avail_kb, 0)
    total_mb = int(round(total_kb / 1024))
    available_mb = int(round(avail_kb / 1024))
    used_mb = int(round(used_kb / 1024))
    used_percent = int(round(used_kb / total_kb * 100)) if total_kb else None
    ram_pressure = bool(used_percent is not None and used_percent >= int(HOST_RAM_CAP * 100))
    return {
        "available": True,
        "total_mb": total_mb,
        "available_mb": available_mb,
        "used_mb": used_mb,
        "used_percent": used_percent,
        "ram_pressure": ram_pressure,
    }


def cpu_snapshot() -> dict:
    cpus = os.cpu_count() or 0
    load_path = proc_path("loadavg")
    load_1 = load_5 = load_15 = None
    if load_path.is_file():
        parts = load_path.read_text(encoding="utf-8", errors="replace").split()
        if len(parts) >= 3:
            try:
                load_1 = float(parts[0])
                load_5 = float(parts[1])
                load_15 = float(parts[2])
            except ValueError:
                pass
    cpu_pressure = False
    if cpus and load_1 is not None:
        cpu_pressure = load_1 >= cpus * HOST_CPU_LOAD_CAP
    return {
        "cpus": cpus or None,
        "load_1": load_1,
        "load_5": load_5,
        "load_15": load_15,
        "cpu_pressure": cpu_pressure,
    }


def host_snapshot() -> dict:
    mem = memory_snapshot()
    cpu = cpu_snapshot()
    pressure = []
    if mem.get("ram_pressure"):
        pressure.append("ram")
    if cpu.get("cpu_pressure"):
        pressure.append("cpu")
    return {
        **mem,
        **cpu,
        "pressure": pressure,
        "healthy": not pressure,
        "ram_cap_percent": int(HOST_RAM_CAP * 100),
    }


def allocated_capacity(instances, *, running_only: bool) -> tuple[int, float]:
    memory_mb = 0
    cpu = 0.0
    for item in instances:
        if running_only and not getattr(item, "is_running", False):
            continue
        memory_mb += int(item.memory_mb)
        cpu += float(item.cpu)
    return memory_mb, cpu


def capacity_warnings(
    host: dict,
    *,
    docker_total_mb: int | None,
    docker_cpus: int | float | None,
    allocated_mb: int,
    allocated_cpu: float,
    starting_mb: int = 0,
    starting_cpu: float = 0.0,
) -> list[str]:
    warnings: list[str] = []
    total_mb = host.get("total_mb") or docker_total_mb
    cpus = host.get("cpus") or docker_cpus
    if total_mb:
        planned_mb = allocated_mb + starting_mb
        if planned_mb > int(total_mb * HOST_RAM_CAP):
            warnings.append(
                "La RAM planificada supera el "
                f"{int(HOST_RAM_CAP * 100)} % del servidor ({planned_mb} MB de {total_mb} MB)."
            )
    if cpus:
        planned_cpu = allocated_cpu + starting_cpu
        if planned_cpu > float(cpus) + 0.001:
            warnings.append(
                f"La CPU planificada supera los núcleos del servidor ({planned_cpu:.1f} de {cpus})."
            )
    if host.get("ram_pressure"):
        warnings.append(
            f"El host ya usa más del {host.get('ram_cap_percent', 85)} % de RAM en este momento."
        )
    if host.get("cpu_pressure"):
        warnings.append("La carga de CPU del host está cerca del límite.")
    return warnings