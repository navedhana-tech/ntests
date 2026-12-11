"""The admin site's API. Every route takes the caller's scope (scope.Admin) and reads nothing outside it."""

import re
import secrets
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException, Query, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .. import audit, licences
from ..db import now
from ..deps import DB, CurrentAdmin, end_sessions, parse_id
from ..keys import hash_password
from ..models import ROLES, AuditEvent, Device, Heartbeat, Licence, Membership, Org, User
from ..scope import Admin
from .auth import invite_link

router = APIRouter(prefix='/api/admin', tags=['admin'])

Role = Literal['admin', 'project_manager', 'developer', 'client']
assert set(Role.__args__) == set(ROLES)  # type: ignore[attr-defined]

ONLINE = timedelta(minutes=30)  # two missed heartbeats and a PC counts as offline


# Overview

class Count(BaseModel):
    label: str
    count: int


class Overview(BaseModel):
    orgs: int
    users: int
    devices: int
    devices_online: int
    devices_seen_24h: int
    runs_24h: int
    failed_runs_24h: int
    model_down: int
    licences_ending_14d: int
    app_versions: list[Count]


@router.get('/overview')
def overview(a: CurrentAdmin, db: DB) -> Overview:
    t = now()
    live = select(Device).where(a.where(Device.org_id), Device.revoked_at.is_(None)).subquery()

    def count(q) -> int:
        return db.scalar(q) or 0

    users = count(select(func.count(func.distinct(Membership.user_id))).where(a.where(Membership.org_id))) if not a.platform \
        else count(select(func.count()).select_from(User))
    versions = db.execute(select(live.c.app_version, func.count()).where(live.c.app_version.is_not(None))
                          .group_by(live.c.app_version).order_by(func.count().desc())).all()
    return Overview(
        orgs=count(select(func.count()).select_from(Org).where(a.where(Org.id))),
        users=users,
        devices=count(select(func.count()).select_from(live)),
        devices_online=count(select(func.count()).select_from(live).where(live.c.last_seen_at > t - ONLINE)),
        devices_seen_24h=count(select(func.count()).select_from(live).where(live.c.last_seen_at > t - timedelta(days=1))),
        runs_24h=count(select(func.coalesce(func.sum(live.c.runs_24h), 0)).where(live.c.last_seen_at > t - timedelta(days=1))),
        failed_runs_24h=count(select(func.coalesce(func.sum(live.c.failed_runs_24h), 0)).where(live.c.last_seen_at > t - timedelta(days=1))),
        model_down=count(select(func.count()).select_from(live).where(live.c.model_up.is_(False), live.c.last_seen_at > t - ONLINE)),
        licences_ending_14d=count(select(func.count()).select_from(Licence).where(
            a.where(Licence.org_id), Licence.revoked_at.is_(None), Licence.expires_at > t, Licence.expires_at <= t + timedelta(days=14))),
        app_versions=[Count(label=v, count=c) for v, c in versions],
    )


# Orgs

class LicenceOut(BaseModel):
    id: str
    org_id: str
    org_name: str
    plan: str
    seats: int
    seats_used: int
    features: list[str]
    starts_at: datetime
    expires_at: datetime
    revoked_at: datetime | None
    state: Literal['active', 'scheduled', 'expired', 'revoked']


def licence_out(db: Session, lic: Licence, org: Org) -> LicenceOut:
    t = now()
    state = 'revoked' if lic.revoked_at else 'expired' if lic.expires_at <= t else 'scheduled' if lic.starts_at > t else 'active'
    return LicenceOut(id=str(lic.id), org_id=str(org.id), org_name=org.name, plan=lic.plan, seats=lic.seats, seats_used=licences.seats_used(db, org.id),
                      features=lic.features, starts_at=lic.starts_at, expires_at=lic.expires_at, revoked_at=lic.revoked_at, state=state)


class OrgOut(BaseModel):
    id: str
    name: str
    slug: str
    status: str
    results_sync: bool
    created_at: datetime
    members: int
    devices: int
    plan: str | None
    seats: int | None
    licence_ends: datetime | None


def org_out(db: Session, org: Org) -> OrgOut:
    lic = licences.active(db, org.id)
    return OrgOut(id=str(org.id), name=org.name, slug=org.slug, status=org.status, results_sync=org.results_sync, created_at=org.created_at,
                  members=licences.seats_used(db, org.id),
                  devices=db.scalar(select(func.count()).select_from(Device).where(Device.org_id == org.id, Device.revoked_at.is_(None))) or 0,
                  plan=lic.plan if lic else None, seats=lic.seats if lic else None, licence_ends=lic.expires_at if lic else None)


@router.get('/orgs')
def list_orgs(a: CurrentAdmin, db: DB, q: str = '') -> list[OrgOut]:
    query = select(Org).where(a.where(Org.id)).order_by(Org.name)
    if q:
        query = query.where(Org.name.ilike(f'%{_like(q)}%'))
    return [org_out(db, o) for o in db.scalars(query.limit(500))]


class NewOrg(BaseModel):
    name: str = Field(min_length=1, max_length=200)


def _slug(db: Session, name: str) -> str:
    base = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')[:60] or 'org'
    slug = base
    while db.scalar(select(Org.id).where(Org.slug == slug)):
        slug = f'{base}-{secrets.token_hex(2)}'
    return slug


@router.post('/orgs', status_code=201)
def create_org(body: NewOrg, a: CurrentAdmin, request: Request, db: DB) -> OrgOut:
    a.require_platform()
    org = Org(name=body.name.strip(), slug=_slug(db, body.name))
    db.add(org)
    db.flush()
    audit.record(db, request, 'org.created', actor=a.user, org_id=org.id, target=org.name)
    db.commit()
    return org_out(db, org)


class MemberOut(BaseModel):
    user_id: str
    email: str
    name: str
    role: str
    status: str
    last_sign_in_at: datetime | None
    devices: int


class OrgDetail(BaseModel):
    org: OrgOut
    members: list[MemberOut]
    licences: list[LicenceOut]


def _org(db: Session, a: Admin, org_id: str) -> Org:
    org = db.get(Org, parse_id(org_id))
    a.require(org.id if org else None)
    assert org is not None
    return org


@router.get('/orgs/{org_id}')
def get_org(org_id: str, a: CurrentAdmin, db: DB) -> OrgDetail:
    org = _org(db, a, org_id)
    rows = db.execute(select(Membership, User).join(User).where(Membership.org_id == org.id).order_by(User.name)).all()
    members = [MemberOut(user_id=str(u.id), email=u.email, name=u.name, role=m.role, status=u.status, last_sign_in_at=u.last_sign_in_at,
                         devices=db.scalar(select(func.count()).select_from(Device).where(
                             Device.user_id == u.id, Device.org_id == org.id, Device.revoked_at.is_(None))) or 0)
               for m, u in rows]
    lics = db.scalars(select(Licence).where(Licence.org_id == org.id).order_by(Licence.expires_at.desc())).all()
    return OrgDetail(org=org_out(db, org), members=members, licences=[licence_out(db, x, org) for x in lics])


class OrgPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    status: Literal['active', 'suspended'] | None = None
    results_sync: bool | None = None


@router.patch('/orgs/{org_id}')
def update_org(org_id: str, body: OrgPatch, a: CurrentAdmin, request: Request, db: DB) -> OrgOut:
    org = _org(db, a, org_id)
    if body.status is not None and body.status != org.status:
        a.require_platform()  # an org admin can't suspend or reinstate their own org
        org.status = body.status
        audit.record(db, request, f'org.{"suspended" if body.status == "suspended" else "reinstated"}', actor=a.user, org_id=org.id, target=org.name)
    if body.name is not None and body.name.strip() != org.name:
        audit.record(db, request, 'org.renamed', actor=a.user, org_id=org.id, target=body.name.strip(), before=org.name)
        org.name = body.name.strip()
    if body.results_sync is not None and body.results_sync != org.results_sync:
        org.results_sync = body.results_sync
        audit.record(db, request, 'org.results_sync', actor=a.user, org_id=org.id, target=org.name, on=body.results_sync)
    db.commit()
    return org_out(db, org)


@router.delete('/orgs/{org_id}', status_code=204)
def delete_org(org_id: str, a: CurrentAdmin, request: Request, db: DB) -> None:
    a.require_platform()
    org = _org(db, a, org_id)
    audit.record(db, request, 'org.deleted', actor=a.user, target=f'{org.name} ({org.id})')
    db.delete(org)
    db.commit()


# Members

class NewMember(BaseModel):
    email: EmailStr
    name: str = Field(min_length=1, max_length=200)
    role: Role


class Invited(BaseModel):
    member: MemberOut
    # Shown once to the admin to send on; there is no email sending yet. Empty when the person already had an account.
    invite_link: str | None


@router.post('/orgs/{org_id}/members', status_code=201)
def add_member(org_id: str, body: NewMember, a: CurrentAdmin, request: Request, db: DB) -> Invited:
    org = _org(db, a, org_id)
    lic = licences.active(db, org.id)
    if lic and licences.seats_used(db, org.id) >= lic.seats:
        raise HTTPException(409, f'All {lic.seats} seats are taken. Free one or add seats to the licence.')
    email = body.email.lower()
    user = db.scalar(select(User).where(User.email == email))
    link = None
    if user is None:
        # No usable password until the person sets one from the invite link
        user = User(email=email, name=body.name.strip(), password_hash=hash_password(secrets.token_urlsafe(32)))
        db.add(user)
        db.flush()
        link = invite_link(user)
    elif db.get(Membership, (org.id, user.id)):
        raise HTTPException(409, f'{email} is already a member')
    db.add(Membership(org_id=org.id, user_id=user.id, role=body.role))
    audit.record(db, request, 'member.added', actor=a.user, org_id=org.id, target=email, role=body.role)
    db.commit()
    return Invited(member=MemberOut(user_id=str(user.id), email=user.email, name=user.name, role=body.role, status=user.status,
                                    last_sign_in_at=user.last_sign_in_at, devices=0), invite_link=link)


class RolePatch(BaseModel):
    role: Role


def _membership(db: Session, a: Admin, org_id: str, user_id: str) -> tuple[Org, Membership, User]:
    org = _org(db, a, org_id)
    m = db.get(Membership, (org.id, parse_id(user_id)))
    if m is None:
        raise HTTPException(404, 'Not found')
    return org, m, m.user


def _last_admin(db: Session, org: Org, m: Membership) -> bool:
    admins = db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org.id, Membership.role == 'admin')) or 0
    return m.role == 'admin' and admins <= 1


@router.patch('/orgs/{org_id}/members/{user_id}')
def change_role(org_id: str, user_id: str, body: RolePatch, a: CurrentAdmin, request: Request, db: DB) -> MemberOut:
    org, m, user = _membership(db, a, org_id, user_id)
    if body.role != 'admin' and _last_admin(db, org, m) and not a.platform:
        raise HTTPException(409, 'An org needs at least one admin. Make someone else admin first.')
    audit.record(db, request, 'member.role', actor=a.user, org_id=org.id, target=user.email, before=m.role, after=body.role)
    m.role = body.role
    db.commit()
    return MemberOut(user_id=str(user.id), email=user.email, name=user.name, role=m.role, status=user.status, last_sign_in_at=user.last_sign_in_at, devices=0)


@router.delete('/orgs/{org_id}/members/{user_id}', status_code=204)
def remove_member(org_id: str, user_id: str, a: CurrentAdmin, request: Request, db: DB) -> None:
    org, m, user = _membership(db, a, org_id, user_id)
    if _last_admin(db, org, m) and not a.platform:
        raise HTTPException(409, 'An org needs at least one admin. Make someone else admin first.')
    # Their PCs in this org are signed out too: a removed member keeps no access through a device
    for d in db.scalars(select(Device).where(Device.org_id == org.id, Device.user_id == user.id, Device.revoked_at.is_(None))):
        d.revoked_at = now()
    audit.record(db, request, 'member.removed', actor=a.user, org_id=org.id, target=user.email)
    db.delete(m)
    db.commit()


# Users

class UserOut(BaseModel):
    id: str
    email: str
    name: str
    status: str
    platform_admin: bool
    totp_on: bool
    created_at: datetime
    last_sign_in_at: datetime | None
    orgs: list[str]


def _user_orgs(db: Session, a: Admin, user: User) -> list[str]:
    return list(db.scalars(select(Org.name).join(Membership).where(Membership.user_id == user.id, a.where(Org.id)).order_by(Org.name)))


@router.get('/users')
def list_users(a: CurrentAdmin, db: DB, q: str = '') -> list[UserOut]:
    query = select(User).order_by(User.email)
    if not a.platform:
        query = query.where(User.id.in_(select(Membership.user_id).where(a.where(Membership.org_id))))
    if q:
        query = query.where(User.email.ilike(f'%{_like(q)}%') | User.name.ilike(f'%{_like(q)}%'))
    return [UserOut(id=str(u.id), email=u.email, name=u.name, status=u.status, platform_admin=u.is_platform_admin, totp_on=bool(u.totp_secret),
                    created_at=u.created_at, last_sign_in_at=u.last_sign_in_at, orgs=_user_orgs(db, a, u))
            for u in db.scalars(query.limit(500))]


class UserPatch(BaseModel):
    status: Literal['active', 'suspended'] | None = None
    name: str | None = Field(default=None, min_length=1, max_length=200)


@router.patch('/users/{user_id}')
def update_user(user_id: str, body: UserPatch, a: CurrentAdmin, request: Request, db: DB) -> UserOut:
    a.require_platform()
    user = db.get(User, parse_id(user_id))
    if user is None:
        raise HTTPException(404, 'Not found')
    if body.status and body.status != user.status:
        if user.id == a.user.id:
            raise HTTPException(409, "You can't suspend yourself")
        user.status = body.status
        if body.status == 'suspended':
            end_sessions(user)
        audit.record(db, request, f'user.{"suspended" if body.status == "suspended" else "reinstated"}', actor=a.user, target=user.email)
    if body.name and body.name != user.name:
        user.name = body.name
        audit.record(db, request, 'user.renamed', actor=a.user, target=user.email)
    db.commit()
    return UserOut(id=str(user.id), email=user.email, name=user.name, status=user.status, platform_admin=user.is_platform_admin,
                   totp_on=bool(user.totp_secret), created_at=user.created_at, last_sign_in_at=user.last_sign_in_at, orgs=_user_orgs(db, a, user))


class Link(BaseModel):
    link: str


@router.post('/users/{user_id}/reset-link')
def reset_link(user_id: str, a: CurrentAdmin, request: Request, db: DB) -> Link:
    """A one-time link to set a new password (also turns off nothing else). Platform admins only, since it takes over an account."""
    a.require_platform()
    user = db.get(User, parse_id(user_id))
    if user is None:
        raise HTTPException(404, 'Not found')
    audit.record(db, request, 'user.reset_link', actor=a.user, target=user.email)
    db.commit()
    return Link(link=invite_link(user))


# Licences

@router.get('/licences')
def list_licences(a: CurrentAdmin, db: DB, state: Literal['all', 'active', 'ending'] = 'all') -> list[LicenceOut]:
    t = now()
    query = select(Licence, Org).join(Org, Licence.org_id == Org.id).where(a.where(Licence.org_id)).order_by(Licence.expires_at)
    if state in ('active', 'ending'):
        query = query.where(Licence.revoked_at.is_(None), Licence.starts_at <= t, Licence.expires_at > t)
    if state == 'ending':
        query = query.where(Licence.expires_at <= t + timedelta(days=14))
    return [licence_out(db, lic, org) for lic, org in db.execute(query.limit(1000)).all()]


class NewLicence(BaseModel):
    org_id: str
    plan: Literal['trial', 'team', 'enterprise']
    seats: int = Field(ge=1, le=100_000)
    days: int = Field(ge=1, le=3660)
    features: list[str] | None = None


@router.post('/licences', status_code=201)
def create_licence(body: NewLicence, a: CurrentAdmin, request: Request, db: DB) -> LicenceOut:
    a.require_platform()
    org = _org(db, a, body.org_id)
    features = body.features if body.features is not None else licences.PLANS[body.plan]
    lic = Licence(org_id=org.id, plan=body.plan, seats=body.seats, features=features, expires_at=now() + timedelta(days=body.days), created_by=a.user.id)
    db.add(lic)
    db.flush()
    audit.record(db, request, 'licence.issued', actor=a.user, org_id=org.id, target=f'{body.plan}, {body.seats} seats, {body.days} days')
    db.commit()
    return licence_out(db, lic, org)


class LicencePatch(BaseModel):
    seats: int | None = Field(default=None, ge=1, le=100_000)
    extend_days: int | None = Field(default=None, ge=1, le=3660)


def _licence(db: Session, a: Admin, licence_id: str) -> tuple[Licence, Org]:
    lic = db.get(Licence, parse_id(licence_id))
    a.require(lic.org_id if lic else None)
    assert lic is not None
    org = db.get(Org, lic.org_id)
    assert org is not None
    return lic, org


@router.patch('/licences/{licence_id}')
def update_licence(licence_id: str, body: LicencePatch, a: CurrentAdmin, request: Request, db: DB) -> LicenceOut:
    a.require_platform()
    lic, org = _licence(db, a, licence_id)
    if lic.revoked_at:
        raise HTTPException(409, 'A revoked licence stays revoked; issue a new one')
    if body.seats is not None and body.seats != lic.seats:
        audit.record(db, request, 'licence.seats', actor=a.user, org_id=org.id, target=str(lic.id), before=lic.seats, after=body.seats)
        lic.seats = body.seats
    if body.extend_days:
        lic.expires_at = max(lic.expires_at, now()) + timedelta(days=body.extend_days)
        audit.record(db, request, 'licence.extended', actor=a.user, org_id=org.id, target=str(lic.id), days=body.extend_days)
    db.commit()
    return licence_out(db, lic, org)


@router.post('/licences/{licence_id}/revoke')
def revoke_licence(licence_id: str, a: CurrentAdmin, request: Request, db: DB) -> LicenceOut:
    a.require_platform()
    lic, org = _licence(db, a, licence_id)
    if not lic.revoked_at:
        lic.revoked_at = now()
        audit.record(db, request, 'licence.revoked', actor=a.user, org_id=org.id, target=str(lic.id))
        db.commit()
    return licence_out(db, lic, org)


# Devices

class DeviceOut(BaseModel):
    id: str
    org_id: str
    org_name: str
    user_email: str
    name: str
    os: str
    update_channel: str
    registered_at: datetime
    revoked_at: datetime | None
    last_seen_at: datetime | None
    online: bool
    app_version: str | None
    engine_version: str | None
    agents_version: str | None
    model_up: bool | None
    disk_free_gb: float | None
    runs_24h: int | None
    failed_runs_24h: int | None


def device_out(d: Device, org: Org, user: User) -> DeviceOut:
    online = d.revoked_at is None and d.last_seen_at is not None and d.last_seen_at > now() - ONLINE
    return DeviceOut(id=str(d.id), org_id=str(org.id), org_name=org.name, user_email=user.email, name=d.name, os=d.os, update_channel=d.update_channel,
                     registered_at=d.registered_at, revoked_at=d.revoked_at, last_seen_at=d.last_seen_at, online=online, app_version=d.app_version,
                     engine_version=d.engine_version, agents_version=d.agents_version, model_up=d.model_up, disk_free_gb=d.disk_free_gb,
                     runs_24h=d.runs_24h, failed_runs_24h=d.failed_runs_24h)


@router.get('/devices')
def list_devices(a: CurrentAdmin, db: DB, org_id: str | None = None, version: str | None = None,
                 state: Literal['all', 'online', 'offline', 'revoked'] = 'all') -> list[DeviceOut]:
    t = now()
    query = (select(Device, Org, User).join(Org, Device.org_id == Org.id).join(User, Device.user_id == User.id)
             .where(a.where(Device.org_id)).order_by(Device.last_seen_at.desc().nulls_last()))
    if org_id:
        query = query.where(Device.org_id == parse_id(org_id))
    if version:
        query = query.where(Device.app_version == version)
    if state == 'revoked':
        query = query.where(Device.revoked_at.is_not(None))
    elif state != 'all':
        query = query.where(Device.revoked_at.is_(None))
        seen = Device.last_seen_at > t - ONLINE
        query = query.where(seen if state == 'online' else (Device.last_seen_at.is_(None) | ~seen))
    return [device_out(d, o, u) for d, o, u in db.execute(query.limit(2000)).all()]


class HeartbeatOut(BaseModel):
    at: datetime
    payload: dict


class DeviceDetail(BaseModel):
    device: DeviceOut
    heartbeats: list[HeartbeatOut]


def _device(db: Session, a: Admin, device_id: str) -> tuple[Device, Org, User]:
    d = db.get(Device, parse_id(device_id))
    a.require(d.org_id if d else None)
    assert d is not None
    org, user = db.get(Org, d.org_id), db.get(User, d.user_id)
    assert org is not None and user is not None
    return d, org, user


@router.get('/devices/{device_id}')
def get_device(device_id: str, a: CurrentAdmin, db: DB) -> DeviceDetail:
    d, org, user = _device(db, a, device_id)
    beats = db.scalars(select(Heartbeat).where(Heartbeat.device_id == d.id).order_by(Heartbeat.at.desc()).limit(96)).all()
    return DeviceDetail(device=device_out(d, org, user), heartbeats=[HeartbeatOut(at=b.at, payload=b.payload) for b in beats])


class DevicePatch(BaseModel):
    update_channel: Literal['stable', 'beta']


@router.patch('/devices/{device_id}')
def update_device(device_id: str, body: DevicePatch, a: CurrentAdmin, request: Request, db: DB) -> DeviceOut:
    d, org, user = _device(db, a, device_id)
    if body.update_channel != d.update_channel:
        audit.record(db, request, 'device.channel', actor=a.user, org_id=org.id, target=d.name, before=d.update_channel, after=body.update_channel)
        d.update_channel = body.update_channel
        db.commit()
    return device_out(d, org, user)


@router.post('/devices/{device_id}/revoke')
def revoke_device(device_id: str, a: CurrentAdmin, request: Request, db: DB) -> DeviceOut:
    """Signs the PC out: its tokens stop working at once. The app keeps its local data and can sign in again."""
    d, org, user = _device(db, a, device_id)
    if d.revoked_at is None:
        d.revoked_at = now()
        audit.record(db, request, 'device.revoked', actor=a.user, org_id=org.id, target=d.name, owner=user.email)
        db.commit()
    return device_out(d, org, user)


# Audit log

class AuditOut(BaseModel):
    id: int
    at: datetime
    actor: str | None
    org_id: str | None
    org_name: str | None
    action: str
    target: str | None
    details: dict
    ip: str | None


@router.get('/audit')
def audit_log(a: CurrentAdmin, db: DB, org_id: str | None = None, action: str | None = None, actor: str | None = None,
              before: int | None = None, limit: int = Query(default=100, ge=1, le=500)) -> list[AuditOut]:
    """Newest first; pass the last id as `before` for the next page. Org admins see their orgs' events only, and
    platform-wide events (with no org) only show to platform admins."""
    query = (select(AuditEvent, Org.name).outerjoin(Org, AuditEvent.org_id == Org.id).where(a.where(AuditEvent.org_id))
             .order_by(AuditEvent.id.desc()).limit(limit))
    if org_id:
        query = query.where(AuditEvent.org_id == parse_id(org_id))
    if action:
        query = query.where(AuditEvent.action.startswith(action))
    if actor:
        query = query.where(AuditEvent.actor_email.ilike(f'%{_like(actor)}%'))
    if before:
        query = query.where(AuditEvent.id < before)
    return [AuditOut(id=e.id, at=e.at, actor=e.actor_email or (f'device {e.actor_device_id}' if e.actor_device_id else None),
                     org_id=str(e.org_id) if e.org_id else None, org_name=name, action=e.action, target=e.target, details=e.details, ip=e.ip)
            for e, name in db.execute(query).all()]


def _like(text: str) -> str:
    """Search text with LIKE's own wildcards taken literally."""
    return text.replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_')

