"""Sesión de base de datos y alta del administrador inicial."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker

from app.models import Base, User
from app.security import hash_password


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def create_session_factory(database_url: str):
    connect_args = {"check_same_thread": False} if database_url.startswith("sqlite") else {}
    engine = create_engine(database_url, connect_args=connect_args)
    if database_url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _sqlite_fk(dbapi_conn, _connection_record) -> None:
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.close()

    Base.metadata.create_all(engine)
    _ensure_user_columns(engine)
    _ensure_instance_columns(engine)
    factory = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    return engine, factory


def _ensure_user_columns(engine) -> None:
    if not str(engine.url).startswith("sqlite"):
        return
    columns = {
        "email": "VARCHAR(120) DEFAULT ''",
        "twofa_enabled": "BOOLEAN DEFAULT 0",
        "twofa_secret": "VARCHAR(64) DEFAULT ''",
        "reset_token": "VARCHAR(100) DEFAULT ''",
        "reset_token_at": "DATETIME",
        "reset_count": "INTEGER DEFAULT 0",
    }
    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(users)").fetchall()}
        for name, ddl in columns.items():
            if name not in existing:
                conn.exec_driver_sql(f"ALTER TABLE users ADD COLUMN {name} {ddl}")


def _ensure_instance_columns(engine) -> None:
    if not str(engine.url).startswith("sqlite"):
        return
    with engine.begin() as conn:
        existing = {row[1] for row in conn.exec_driver_sql("PRAGMA table_info(instances)").fetchall()}
        if "folder_id" not in existing:
            conn.exec_driver_sql("ALTER TABLE instances ADD COLUMN folder_id INTEGER")
        if "proxy_id" not in existing:
            conn.exec_driver_sql("ALTER TABLE instances ADD COLUMN proxy_id INTEGER")
        if "board_id" not in existing:
            conn.exec_driver_sql("ALTER TABLE instances ADD COLUMN board_id INTEGER")
        identity_columns = {
            "identity_brand": "VARCHAR(80) DEFAULT ''",
            "identity_manufacturer": "VARCHAR(80) DEFAULT ''",
            "identity_model": "VARCHAR(80) DEFAULT ''",
            "identity_product_name": "VARCHAR(80) DEFAULT ''",
            "identity_device": "VARCHAR(80) DEFAULT ''",
            "identity_serial": "VARCHAR(64) DEFAULT ''",
            "identity_wifi_mac": "VARCHAR(17) DEFAULT ''",
            "identity_android_id": "VARCHAR(16) DEFAULT ''",
            "identity_imei": "VARCHAR(20) DEFAULT ''",
            "identity_sensor_accel": "BOOLEAN DEFAULT 1",
            "identity_sensor_gyro": "BOOLEAN DEFAULT 1",
            "identity_sensor_light": "BOOLEAN DEFAULT 1",
        }
        for column, ddl in identity_columns.items():
            if column not in existing:
                conn.exec_driver_sql(f"ALTER TABLE instances ADD COLUMN {column} {ddl}")
        if "power_job" not in existing:
            conn.exec_driver_sql("ALTER TABLE instances ADD COLUMN power_job VARCHAR(24) DEFAULT ''")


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
