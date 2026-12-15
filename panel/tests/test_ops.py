import sqlite3
from pathlib import Path

from app.backup import backup_filename, create_backup, prune_backups, run_sqlite_backup
from app.config import Settings, normalize_database_url, rewrite_db_host_for_docker
from app.host_stats import HOST_RAM_CAP, capacity_warnings, host_snapshot, parse_meminfo


def test_parse_meminfo_and_pressure():
    text = "MemTotal:       8192000 kB\nMemAvailable:   1024000 kB\n"
    values = parse_meminfo(text)
    assert values["MemTotal"] == 8192000
    host = host_snapshot()
    assert "healthy" in host
    assert host["ram_cap_percent"] == int(HOST_RAM_CAP * 100)


def test_sqlite_backup_roundtrip(tmp_path):
    source = tmp_path / "panel.db"
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")
    conn.execute("INSERT INTO t (name) VALUES ('demo')")
    conn.commit()
    conn.close()

    dest = tmp_path / "backups" / backup_filename()
    run_sqlite_backup(source, dest)
    assert dest.is_file()

    read = sqlite3.connect(dest)
    row = read.execute("SELECT name FROM t").fetchone()
    read.close()
    assert row[0] == "demo"


def test_create_backup_and_prune(tmp_path):
    settings = Settings(
        env="test",
        session_secret="x" * 32,
        session_secure=False,
        trust_proxy=False,
        database_url=f"sqlite:///{(tmp_path / 'panel.db').as_posix()}",
        data_dir=tmp_path,
        admin_username="admin",
        admin_password="clave-de-prueba",
        using_default_password=False,
        max_instances=50,
        backup_interval_hours=0,
        backup_keep=2,
        salud_token="",
    )
    db = sqlite3.connect(tmp_path / "panel.db")
    db.execute("CREATE TABLE ping (id INTEGER)")
    db.commit()
    db.close()
    first = create_backup(settings)
    second = create_backup(settings)
    assert first["ok"] and second["ok"]
    backups = list((tmp_path / "backups").glob("*.db"))
    assert len(backups) <= 2


def test_capacity_warnings_use_ram_cap():
    warnings = capacity_warnings(
        {"total_mb": 10000, "ram_pressure": False, "cpu_pressure": False, "ram_cap_percent": 85},
        docker_total_mb=10000,
        docker_cpus=8,
        allocated_mb=9000,
        allocated_cpu=4,
    )
    assert any("85" in item for item in warnings)
    live = capacity_warnings(
        {"total_mb": 10000, "ram_pressure": True, "cpu_pressure": False, "ram_cap_percent": 85},
        docker_total_mb=10000,
        docker_cpus=8,
        allocated_mb=1000,
        allocated_cpu=1,
    )
    assert any("RAM" in item for item in live)


def test_normalize_database_url_uses_psycopg():
    assert normalize_database_url("postgres://u:p@127.0.0.1:5432/android_panel") == (
        "postgresql+psycopg://u:p@127.0.0.1:5432/android_panel"
    )
    assert normalize_database_url("postgresql://u:p@host/db").startswith("postgresql+psycopg://")
    assert normalize_database_url("postgresql+psycopg://u:p@host/db").startswith("postgresql+psycopg://")
    docker = rewrite_db_host_for_docker(
        "postgresql+psycopg://gustavo1994:clave@localhost:5432/imapdb",
        in_docker=True,
    )
    assert "@host.docker.internal:5432/imapdb" in docker
    assert "gustavo1994" in docker
    same = rewrite_db_host_for_docker(
        "postgresql+psycopg://gustavo1994:clave@localhost:5432/imapdb",
        in_docker=False,
    )
    assert "@localhost:5432/imapdb" in same


def test_create_backup_skips_postgres(tmp_path):
    settings = Settings(
        env="test",
        session_secret="x" * 32,
        session_secure=False,
        trust_proxy=False,
        database_url="postgresql+psycopg://android_panel:x@127.0.0.1:5432/android_panel",
        data_dir=tmp_path,
        admin_username="admin",
        admin_password="clave-de-prueba",
        using_default_password=False,
        max_instances=50,
        backup_interval_hours=0,
        backup_keep=2,
        salud_token="",
    )
    result = create_backup(settings)
    assert result["ok"] is False
    assert "PostgreSQL" in result["message"]


def test_prune_backups(tmp_path):
    directory = tmp_path / "backups"
    directory.mkdir()
    for name in ("20260101-120000.db", "20260102-120000.db", "20260103-120000.db"):
        (directory / name).write_bytes(b"x" * 1024)
    removed = prune_backups(directory, 2)
    assert len(removed) == 1
    assert len(list(directory.glob("*.db"))) == 2