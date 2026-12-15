"""Sesión de base de datos y alta del administrador inicial."""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from sqlalchemy import create_engine, event, inspect, select, text
from sqlalchemy.orm import sessionmaker

from app.config import is_sqlite_url
from app.models import Base, User
from app.security import hash_password

logger = logging.getLogger("panel.db")
PG_SCHEMA = "android_panel"

USER_COLUMNS = {
    "email": "VARCHAR(120) DEFAULT ''",
    "twofa_enabled": "BOOLEAN DEFAULT FALSE",
    "twofa_secret": "VARCHAR(64) DEFAULT ''",
    "reset_token": "VARCHAR(100) DEFAULT ''",
    "reset_token_at": "TIMESTAMP WITH TIME ZONE",
    "reset_count": "INTEGER DEFAULT 0",
}
INSTANCE_COLUMNS = {
    "folder_id": "INTEGER",
    "proxy_id": "INTEGER",
    "board_id": "INTEGER",
    "identity_brand": "VARCHAR(80) DEFAULT ''",
    "identity_manufacturer": "VARCHAR(80) DEFAULT ''",
    "identity_model": "VARCHAR(80) DEFAULT ''",
    "identity_product_name": "VARCHAR(80) DEFAULT ''",
    "identity_device": "VARCHAR(80) DEFAULT ''",
    "identity_serial": "VARCHAR(64) DEFAULT ''",
    "identity_wifi_mac": "VARCHAR(17) DEFAULT ''",
    "identity_android_id": "VARCHAR(16) DEFAULT ''",
    "identity_imei": "VARCHAR(20) DEFAULT ''",
    "identity_sensor_accel": "BOOLEAN DEFAULT TRUE",
    "identity_sensor_gyro": "BOOLEAN DEFAULT TRUE",
    "identity_sensor_light": "BOOLEAN DEFAULT TRUE",
    "power_job": "VARCHAR(24) DEFAULT ''",
}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _set_metadata_schema(schema: str | None) -> None:
    Base.metadata.schema = schema
    for table in Base.metadata.tables.values():
        table.schema = schema


def _schema_name(engine) -> str | None:
    if engine.dialect.name == "sqlite":
        return None
    return PG_SCHEMA


def _table_sql(engine, table: str) -> str:
    schema = _schema_name(engine)
    return f"{schema}.{table}" if schema else table


def create_session_factory(database_url: str):
    kwargs: dict = {"pool_pre_ping": True}
    sqlite = is_sqlite_url(database_url)
    if sqlite:
        kwargs["connect_args"] = {"check_same_thread": False}
        _set_metadata_schema(None)
    else:
        kwargs["pool_size"] = 5
        kwargs["max_overflow"] = 10
        _set_metadata_schema(PG_SCHEMA)
    engine = create_engine(database_url, **kwargs)
    if sqlite:

        @event.listens_for(engine, "connect")
        def _sqlite_fk(dbapi_conn, _connection_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    else:

        @event.listens_for(engine, "connect")
        def _pg_search_path(dbapi_conn, _connection_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute(f"SET search_path TO {PG_SCHEMA}, public")
            cursor.close()

        with engine.begin() as conn:
            conn.execute(text(f"CREATE SCHEMA IF NOT EXISTS {PG_SCHEMA}"))
            conn.execute(text(f"GRANT ALL ON SCHEMA {PG_SCHEMA} TO CURRENT_USER"))

    Base.metadata.create_all(engine)
    _ensure_columns(engine, "users", USER_COLUMNS)
    _ensure_columns(engine, "instances", INSTANCE_COLUMNS)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine, factory


def _column_names(engine, table: str) -> set[str]:
    inspector = inspect(engine)
    schema = _schema_name(engine)
    names = inspector.get_table_names(schema=schema)
    if table not in names:
        return set()
    return {column["name"] for column in inspector.get_columns(table, schema=schema)}


def _ensure_columns(engine, table: str, columns: dict[str, str]) -> None:
    existing = _column_names(engine, table)
    if not existing:
        return
    sqlite = engine.dialect.name == "sqlite"
    qualified = _table_sql(engine, table)
    with engine.begin() as conn:
        for name, ddl in columns.items():
            if name in existing:
                continue
            definition = ddl
            if sqlite:
                definition = (
                    definition.replace("TIMESTAMP WITH TIME ZONE", "DATETIME")
                    .replace(" DEFAULT TRUE", " DEFAULT 1")
                    .replace(" DEFAULT FALSE", " DEFAULT 0")
                )
            conn.execute(text(f"ALTER TABLE {qualified} ADD COLUMN {name} {definition}"))


def sync_users(source_factory, dest_factory) -> None:
    """Copia usuarios del panel a la base de dispositivos para que las claves foráneas existan."""
    if source_factory is dest_factory:
        return
    source = source_factory()
    dest = dest_factory()
    try:
        rows = list(source.scalars(select(User)).all())
        for user in rows:
            payload = {column.key: getattr(user, column.key) for column in User.__table__.columns}
            dest.merge(User(**payload))
        dest.commit()
    finally:
        source.close()
        dest.close()


def ensure_admin(session_factory, settings) -> None:
    db = session_factory()
    try:
        existing = db.scalar(select(User).where(User.username == settings.admin_username))
        if existing:
            if not settings.using_default_password:
                existing.password_hash = hash_password(settings.admin_password)
                existing.role = "admin"
                existing.active = True
                db.commit()
            return
        db.add(
            User(
                username=settings.admin_username,
                password_hash=hash_password(settings.admin_password),
                role="admin",
                active=True,
                created_at=utcnow(),
            )
        )
        db.commit()
    finally:
        db.close()
