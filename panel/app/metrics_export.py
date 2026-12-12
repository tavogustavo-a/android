"""Texto Prometheus y alertas del panel."""

from __future__ import annotations

from app.host_stats import host_snapshot


def _label(value: str) -> str:
    return str(value).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def evaluate_alerts(host: dict, snap: dict, instances, *, expect_docker: bool = False) -> list[dict]:
    alerts: list[dict] = []
    used = host.get("used_percent")
    if used is not None and used >= int(host.get("ram_cap_percent") or 85):
        alerts.append(
            {
                "name": "HostRamAlta",
                "severity": "warning",
                "summary": f"RAM del host en {used} %.",
            }
        )
    if host.get("cpu_pressure"):
        alerts.append(
            {
                "name": "HostCpuAlta",
                "severity": "warning",
                "summary": "La carga de CPU del host está cerca del límite.",
            }
        )
    if expect_docker and snap.get("ok") is False:
        alerts.append(
            {
                "name": "DockerCaido",
                "severity": "critical",
                "summary": "Docker no responde.",
            }
        )
    errors = [item for item in instances if (item.last_error or "").strip()]
    if errors:
        alerts.append(
            {
                "name": "DispositivoConError",
                "severity": "warning",
                "summary": f"{len(errors)} dispositivo(s) con último error.",
            }
        )
    return alerts


def render_prometheus(host: dict, snap: dict, instances, alerts: list[dict]) -> str:
    running = sum(1 for item in instances if getattr(item, "is_running", False))
    lines = [
        "# HELP panel_up El proceso del panel responde.",
        "# TYPE panel_up gauge",
        "panel_up 1",
        "# HELP panel_docker_up Docker acepta conexión.",
        "# TYPE panel_docker_up gauge",
        f"panel_docker_up {1 if snap.get('ok') else 0}",
        "# HELP panel_alerts Alertas activas.",
        "# TYPE panel_alerts gauge",
        f"panel_alerts {len(alerts)}",
        "# HELP panel_instances Dispositivos registrados.",
        "# TYPE panel_instances gauge",
        f'panel_instances{{state="total"}} {len(instances)}',
        f'panel_instances{{state="running"}} {running}',
    ]
    if host.get("used_percent") is not None:
        lines.extend(
            [
                "# HELP panel_host_ram_used_ratio RAM usada del host, de 0 a 1.",
                "# TYPE panel_host_ram_used_ratio gauge",
                f"panel_host_ram_used_ratio {host['used_percent'] / 100:.4f}",
            ]
        )
    if host.get("load_1") is not None:
        lines.extend(
            [
                "# HELP panel_host_load1 Carga de CPU a 1 minuto.",
                "# TYPE panel_host_load1 gauge",
                f"panel_host_load1 {host['load_1']}",
            ]
        )
    lines.extend(
        [
            "# HELP panel_host_cpu_pressure 1 si la carga de CPU está cerca del límite.",
            "# TYPE panel_host_cpu_pressure gauge",
            f"panel_host_cpu_pressure {1 if host.get('cpu_pressure') else 0}",
        ]
    )
    lines.extend(
        [
            "# HELP panel_instance_memory_limit_mb Límite de RAM del dispositivo.",
            "# TYPE panel_instance_memory_limit_mb gauge",
        ]
    )
    for item in instances:
        lines.append(
            f'panel_instance_memory_limit_mb{{name="{_label(item.name)}"}} {int(item.memory_mb)}'
        )
    for alert in alerts:
        lines.append(
            f'panel_alert{{name="{_label(alert["name"])}",severity="{_label(alert["severity"])}"}} 1'
        )
    return "\n".join(lines) + "\n"


def current_metrics(docker, instances, *, expect_docker: bool = False) -> tuple[dict, dict, list[dict], str]:
    host = host_snapshot()
    snap = docker.snapshot()
    alerts = evaluate_alerts(host, snap, instances, expect_docker=expect_docker)
    return host, snap, alerts, render_prometheus(host, snap, instances, alerts)
