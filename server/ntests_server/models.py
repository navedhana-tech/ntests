"""The tables. Every row that belongs to a customer carries org_id, and every admin query is scoped by it (scope.py)."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, now

ROLES = ('admin', 'project_manager', 'developer', 'client')
"""Roles inside an org. admin is the org admin; the other three are the desktop app's role views."""


def new_id() -> uuid.UUID:
    return uuid.uuid4()


class Org(Base):
    __tablename__ = 'orgs'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(200))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    status: Mapped[str] = mapped_column(String(20), default='active')  # active | suspended
    # When false, the desktop is told not to sync run results at all (only health and licence)
    results_sync: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    memberships: Mapped[list['Membership']] = relationship(back_populates='org', cascade='all, delete-orphan')


class User(Base):
    __tablename__ = 'users'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(320), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(Text)
    # Two-factor sign-in. Required for platform admins before they can use the admin site
    totp_secret: Mapped[str | None] = mapped_column(String(64))
    is_platform_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(20), default='active')  # active | suspended
    # Goes up on every suspension, password change and two-factor change; sessions and links carry it, so all made
    # before such a change stop working, and stay stopped after a reinstatement
    session_epoch: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    last_sign_in_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    memberships: Mapped[list['Membership']] = relationship(back_populates='user', cascade='all, delete-orphan')


class Membership(Base):
    __tablename__ = 'memberships'
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), primary_key=True)
    role: Mapped[str] = mapped_column(String(30))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    org: Mapped[Org] = relationship(back_populates='memberships')
    user: Mapped[User] = relationship(back_populates='memberships')


class Licence(Base):
    __tablename__ = 'licences'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'), index=True)
    plan: Mapped[str] = mapped_column(String(40))
    seats: Mapped[int] = mapped_column(Integer)
    features: Mapped[list[str]] = mapped_column(JSON, default=list)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Device(Base):
    """A PC with the desktop app, registered by a signed-in user. Its private key never leaves the PC's keychain."""

    __tablename__ = 'devices'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'), index=True)
    name: Mapped[str] = mapped_column(String(200))
    os: Mapped[str] = mapped_column(String(100))
    public_key: Mapped[str] = mapped_column(String(64))  # raw Ed25519 key, base64url
    update_channel: Mapped[str] = mapped_column(String(20), default='stable')
    registered_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # The latest heartbeat, kept on the row so the device list needs no join
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    app_version: Mapped[str | None] = mapped_column(String(40))
    engine_version: Mapped[str | None] = mapped_column(String(40))
    agents_version: Mapped[str | None] = mapped_column(String(40))
    model_up: Mapped[bool | None] = mapped_column(Boolean)
    disk_free_gb: Mapped[float | None] = mapped_column(Float)
    runs_24h: Mapped[int | None] = mapped_column(Integer)
    failed_runs_24h: Mapped[int | None] = mapped_column(Integer)


class DeviceCode(Base):
    """A pending desktop sign-in: the desktop shows user_code, a person approves it on the website."""

    __tablename__ = 'device_codes'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    device_code_hash: Mapped[str] = mapped_column(String(64), unique=True)
    user_code: Mapped[str] = mapped_column(String(9), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    os: Mapped[str] = mapped_column(String(100))
    public_key: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='CASCADE'))
    org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'))
    denied: Mapped[bool] = mapped_column(Boolean, default=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('devices.id', ondelete='CASCADE'))


class RefreshToken(Base):
    __tablename__ = 'refresh_tokens'
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=new_id)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('devices.id', ondelete='CASCADE'), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now)


class Heartbeat(Base):
    """Health history, kept 90 days (housekeeping.py). Only the allow-listed fields of api/device.py's Heartbeat."""

    __tablename__ = 'heartbeats'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('devices.id', ondelete='CASCADE'), index=True)
    org_id: Mapped[uuid.UUID] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)


class FeatureFlag(Base):
    """A flag's value for everyone (org_id null) or for one org, which wins over the default. One row per key and org,
    the everyone row included (nulls not distinct, PostgreSQL 15 and later)."""

    __tablename__ = 'feature_flags'
    __table_args__ = (UniqueConstraint('key', 'org_id', name='uq_flag_key_org', postgresql_nulls_not_distinct=True),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(80))
    org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('orgs.id', ondelete='CASCADE'))
    enabled: Mapped[bool] = mapped_column(Boolean)


class AuditEvent(Base):
    """Every admin action and every sign-in. Never updated or deleted by the app; kept a year."""

    __tablename__ = 'audit_events'
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=now, index=True)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('users.id', ondelete='SET NULL'))
    actor_email: Mapped[str | None] = mapped_column(String(320))
    actor_device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('devices.id', ondelete='SET NULL'))
    org_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey('orgs.id', ondelete='SET NULL'), index=True)
    action: Mapped[str] = mapped_column(String(80))
    target: Mapped[str | None] = mapped_column(String(200))
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    ip: Mapped[str | None] = mapped_column(String(64))
