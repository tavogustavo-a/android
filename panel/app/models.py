"""Tablas del panel: usuarios, entornos y auditoría."""

from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    pass


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="operator")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    email: Mapped[str] = mapped_column(String(120), default="")
    twofa_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    twofa_secret: Mapped[str] = mapped_column(String(64), default="")
    reset_token: Mapped[str] = mapped_column(String(100), default="")
    reset_token_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reset_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Folder(Base):
    __tablename__ = "folders"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Board(Base):
    __tablename__ = "boards"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    memory_mb: Mapped[int] = mapped_column(Integer)
    cpu: Mapped[float] = mapped_column(Float)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Proxy(Base):
    __tablename__ = "proxies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(80), default="")
    protocol: Mapped[str] = mapped_column(String(12), default="http")
    host: Mapped[str] = mapped_column(String(180))
    port: Mapped[int] = mapped_column(Integer)
    username: Mapped[str] = mapped_column(String(180), default="")
    password: Mapped[str] = mapped_column(String(180), default="")
    country_code: Mapped[str] = mapped_column(String(8), default="")
    country_name: Mapped[str] = mapped_column(String(80), default="")
    last_ip: Mapped[str] = mapped_column(String(64), default="")
    last_ok: Mapped[bool] = mapped_column(Boolean, default=False)
    last_message: Mapped[str] = mapped_column(String(200), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class Instance(Base):
    __tablename__ = "instances"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    folder_id: Mapped[int | None] = mapped_column(ForeignKey("folders.id"), nullable=True)
    proxy_id: Mapped[int | None] = mapped_column(ForeignKey("proxies.id"), nullable=True)
    board_id: Mapped[int | None] = mapped_column(ForeignKey("boards.id"), nullable=True)
    name: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    container_name: Mapped[str] = mapped_column(String(48), unique=True)
    volume_name: Mapped[str] = mapped_column(String(64), unique=True)
    image: Mapped[str] = mapped_column(String(160))
    description: Mapped[str] = mapped_column(String(200), default="")
    memory_mb: Mapped[int] = mapped_column(Integer)
    cpu: Mapped[float] = mapped_column(Float)
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    dpi: Mapped[int] = mapped_column(Integer)
    fps: Mapped[int] = mapped_column(Integer)
    use_memfd: Mapped[bool] = mapped_column(Boolean, default=True)
    identity_brand: Mapped[str] = mapped_column(String(80), default="")
    identity_manufacturer: Mapped[str] = mapped_column(String(80), default="")
    identity_model: Mapped[str] = mapped_column(String(80), default="")
    identity_product_name: Mapped[str] = mapped_column(String(80), default="")
    identity_device: Mapped[str] = mapped_column(String(80), default="")
    identity_serial: Mapped[str] = mapped_column(String(64), default="")
    identity_wifi_mac: Mapped[str] = mapped_column(String(17), default="")
    identity_android_id: Mapped[str] = mapped_column(String(16), default="")
    identity_imei: Mapped[str] = mapped_column(String(20), default="")
    identity_sensor_accel: Mapped[bool] = mapped_column(Boolean, default=True)
    identity_sensor_gyro: Mapped[bool] = mapped_column(Boolean, default=True)
    identity_sensor_light: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(24), default="detenida")
    power_job: Mapped[str] = mapped_column(String(24), default="")
    last_error: Mapped[str] = mapped_column(String(500), default="")
    container_created: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class UserDevice(Base):
    __tablename__ = "user_devices"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), primary_key=True)


class UserFolder(Base):
    __tablename__ = "user_folders"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), primary_key=True)
    folder_id: Mapped[int] = mapped_column(ForeignKey("folders.id"), primary_key=True)


class Setting(Base):
    __tablename__ = "settings"

    key: Mapped[str] = mapped_column(String(40), primary_key=True)
    value: Mapped[str] = mapped_column(String(80), default="")


class DeviceProfile(Base):
    __tablename__ = "device_profiles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(40), unique=True)
    payload: Mapped[str] = mapped_column(String(8000))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class DeviceSnapshot(Base):
    __tablename__ = "device_snapshots"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    instance_id: Mapped[int] = mapped_column(ForeignKey("instances.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(40), default="")
    filename: Mapped[str] = mapped_column(String(80))
    size_mb: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class AuditLog(Base):
    __tablename__ = "audit_logs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True)
    username: Mapped[str] = mapped_column(String(32), default="")
    action: Mapped[str] = mapped_column(String(48))
    target: Mapped[str] = mapped_column(String(64), default="")
    detail: Mapped[str] = mapped_column(String(400), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
