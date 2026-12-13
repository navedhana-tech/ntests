"""What the desktop app calls (/v1), and the website page where a person approves a desktop sign-in (/api/device).

The desktop always calls out; the server never opens a connection to a PC.

Sign-in is the OAuth device flow: the desktop asks for a code, shows it, the person approves it on the website, and the
desktop collects its tokens. The desktop makes an Ed25519 key pair first and keeps the private half in the OS keychain;
every token refresh is signed with it, so a copied refresh token is useless on another machine.
"""

import hashlib
import json
from datetime import timedelta
from typing import Literal

from fastapi import APIRouter, Header, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from .. import CONTRACT_VERSION, audit, licences, limits
from ..config import settings
from ..db import now
from ..deps import DB, CurrentDevice, SignedInUser, parse_id
from ..keys import device_signed, digest, key_id, new_secret, new_user_code, public_key_b64, sign, valid_public_key
from ..models import Device, DeviceCode, FeatureFlag, Heartbeat, Membership, Org, RefreshToken, User

router = APIRouter(tags=['desktop'])

POLL_SECONDS = 5
# A refresh retried this soon with the same token (its answer lost on the network) is answered again, not punished
REUSE_GRACE = timedelta(seconds=60)


class Keys(BaseModel):
    kid: str
    public_key: str
    algorithm: Literal['Ed25519'] = 'Ed25519'
    contract: int


@router.get('/v1/keys')
def keys() -> Keys:
    """The public key the desktop checks licences and config with. It can be shipped inside the app as well."""
    return Keys(kid=key_id(), public_key=public_key_b64(), contract=CONTRACT_VERSION)


class Authorize(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=200)
    os: str = Field(min_length=1, max_length=100)
    public_key: str = Field(max_length=64)


class Authorization(BaseModel):
    device_code: str
    user_code: str
    verification_uri: str
    expires_in: int
    interval: int


@router.post('/v1/device/authorize')
def authorize(body: Authorize, request: Request, db: DB) -> Authorization:
    if not valid_public_key(body.public_key):
        raise HTTPException(400, 'public_key must be a raw Ed25519 public key, base64url')
    limits.user_codes.check(f'authorize|{request.client.host if request.client else "?"}')
    device_code = new_secret()
    minutes = settings().device_code_minutes
    code = DeviceCode(device_code_hash=digest(device_code), user_code=new_user_code(), name=body.name, os=body.os,
                      public_key=body.public_key, expires_at=now() + timedelta(minutes=minutes))
    db.add(code)
    db.commit()
    return Authorization(device_code=device_code, user_code=code.user_code, verification_uri=f'{settings().public_url}/device',
                         expires_in=minutes * 60, interval=POLL_SECONDS)


# The website side: a signed-in person sees what is asking and picks the org it belongs to

class PendingDevice(BaseModel):
    user_code: str
    name: str
    os: str
    expires_at: str


def _pending(db, user_code: str, who: str) -> DeviceCode:
    limits.user_codes.check(f'code|{who}')
    code = db.scalar(select(DeviceCode).where(DeviceCode.user_code == user_code.strip().upper()))
    if code is None or code.expires_at <= now() or code.approved_by is not None or code.denied:
        raise HTTPException(404, 'No sign-in is waiting for that code. Check it, or start again in the app.')
    return code


@router.get('/api/device/{user_code}')
def pending(user_code: str, user: SignedInUser, db: DB) -> PendingDevice:
    code = _pending(db, user_code, str(user.id))
    return PendingDevice(user_code=code.user_code, name=code.name, os=code.os, expires_at=code.expires_at.isoformat())


class Approve(BaseModel):
    org_id: str


@router.post('/api/device/{user_code}/approve', status_code=204)
def approve(user_code: str, body: Approve, user: SignedInUser, request: Request, db: DB) -> None:
    code = _pending(db, user_code, str(user.id))
    membership = db.scalar(select(Membership).join(Org).where(
        Membership.user_id == user.id, Membership.org_id == parse_id(body.org_id), Org.status == 'active'))
    if membership is None:
        raise HTTPException(403, 'You are not a member of that org')
    code.approved_by, code.org_id = user.id, membership.org_id
    audit.record(db, request, 'device.approved', actor=user, org_id=membership.org_id, target=code.name, os=code.os)
    db.commit()


@router.post('/api/device/{user_code}/deny', status_code=204)
def deny(user_code: str, user: SignedInUser, request: Request, db: DB) -> None:
    code = _pending(db, user_code, str(user.id))
    code.denied = True
    audit.record(db, request, 'device.denied', actor=user, target=code.name)
    db.commit()


class DeviceToken(BaseModel):
    model_config = ConfigDict(extra='forbid')
    device_code: str = Field(max_length=100)


class Tokens(BaseModel):
    device_id: str
    org_id: str
    access_token: str
    refresh_token: str
    expires_in: int


def _issue(db, device: Device) -> Tokens:
    s = settings()
    refresh = new_secret()
    db.add(RefreshToken(device_id=device.id, token_hash=digest(refresh), expires_at=now() + timedelta(days=s.refresh_token_days)))
    access = sign({'sub': str(device.id), 'org': str(device.org_id)}, timedelta(minutes=s.access_token_minutes), 'device')
    return Tokens(device_id=str(device.id), org_id=str(device.org_id), access_token=access, refresh_token=refresh,
                  expires_in=s.access_token_minutes * 60)


@router.post('/v1/device/token')
def token(body: DeviceToken, request: Request, db: DB) -> Tokens:
    """Polled by the desktop every `interval` seconds. Errors use the device-flow words, so any OAuth client reads them."""
    code = db.scalar(select(DeviceCode).where(DeviceCode.device_code_hash == digest(body.device_code)).with_for_update())
    if code is None or code.device_id is not None:
        raise HTTPException(400, detail={'error': 'invalid_grant'})
    if code.denied:
        raise HTTPException(400, detail={'error': 'access_denied'})
    if code.expires_at <= now():
        raise HTTPException(400, detail={'error': 'expired_token'})
    if code.approved_by is None or code.org_id is None:
        raise HTTPException(400, detail={'error': 'authorization_pending', 'interval': POLL_SECONDS})
    # Things may have changed since the approval: the person removed from the org, or the org or person suspended
    member = db.scalar(select(Membership).join(Org).join(User, Membership.user_id == User.id).where(
        Membership.org_id == code.org_id, Membership.user_id == code.approved_by, Org.status == 'active', User.status == 'active'))
    if member is None:
        raise HTTPException(400, detail={'error': 'access_denied'})
    device = Device(org_id=code.org_id, user_id=code.approved_by, name=code.name, os=code.os, public_key=code.public_key)
    db.add(device)
    db.flush()
    code.device_id = device.id
    tokens = _issue(db, device)
    audit.record(db, request, 'device.registered', device_id=device.id, org_id=device.org_id, target=device.name)
    db.commit()
    return tokens


class Refresh(BaseModel):
    model_config = ConfigDict(extra='forbid')
    refresh_token: str = Field(max_length=100)
    timestamp: int = Field(ge=0, le=2**40)
    signature: str = Field(max_length=200)


def refresh_message(refresh_token: str, timestamp: int) -> bytes:
    """What the desktop signs with its device key to refresh: binds the token to that PC and to this minute."""
    return f'ntests-refresh|{refresh_token}|{timestamp}'.encode()


@router.post('/v1/device/refresh')
def refresh(body: Refresh, request: Request, db: DB) -> Tokens:
    row = db.scalar(select(RefreshToken).where(RefreshToken.token_hash == digest(body.refresh_token)).with_for_update())
    device = db.get(Device, row.device_id) if row else None
    if row is None or device is None or device.revoked_at is not None or row.expires_at <= now():
        raise HTTPException(401, 'Sign in again')
    if abs(now().timestamp() - body.timestamp) > 300 or not device_signed(device.public_key, refresh_message(body.refresh_token, body.timestamp), body.signature):
        raise HTTPException(401, 'The refresh must be signed by this device within 5 minutes')
    # Checked before the token is used up, so a suspension that is later lifted doesn't strand the PC
    org, owner = db.get(Org, device.org_id), db.get(User, device.user_id)
    if org is None or org.status != 'active' or owner is None or owner.status != 'active':
        raise HTTPException(403, 'This account or org is suspended')
    if row.used_at is not None and now() - row.used_at > REUSE_GRACE:
        # A refresh token is good once. Seeing it again, after the short grace for a retry whose answer was lost,
        # means a copy exists, so the device is signed out.
        device.revoked_at = now()
        audit.record(db, request, 'device.revoked', device_id=device.id, org_id=device.org_id, target=device.name, reason='refresh token reused')
        db.commit()
        raise HTTPException(401, 'This device was signed out for safety; sign in again')
    row.used_at = row.used_at or now()
    tokens = _issue(db, device)
    db.commit()
    return tokens


@router.post('/v1/device/sign-out', status_code=204)
def sign_out(device: CurrentDevice, request: Request, db: DB) -> None:
    """The app signs its own PC out (Settings, Sign out): its tokens stop working, as if an admin had done it."""
    device.revoked_at = now()
    audit.record(db, request, 'device.signed_out', device_id=device.id, org_id=device.org_id, target=device.name)
    db.commit()


class HeartbeatIn(BaseModel):
    """Everything a heartbeat may carry. Unknown fields are refused, so nothing else can leak in by accident:
    no URLs, no page text, no test data, no file paths."""

    model_config = ConfigDict(extra='forbid')
    app_version: str = Field(max_length=40, pattern=r'^[0-9A-Za-z.+-]+$')
    engine_version: str = Field(max_length=40, pattern=r'^[0-9A-Za-z.+-]+$')
    agents_version: str = Field(max_length=40, pattern=r'^[0-9A-Za-z.+-]+$')
    os: str = Field(max_length=100, pattern=r'^[\w .()+,-]+$')
    model_up: bool
    disk_free_gb: float = Field(ge=0, le=1_000_000)
    runs_24h: int = Field(ge=0, le=1_000_000)
    failed_runs_24h: int = Field(ge=0, le=1_000_000)
    projects: int = Field(ge=0, le=100_000)


@router.post('/v1/devices/heartbeat', status_code=204)
def heartbeat(body: HeartbeatIn, device: CurrentDevice, db: DB) -> None:
    device.last_seen_at = now()
    device.app_version, device.engine_version, device.agents_version = body.app_version, body.engine_version, body.agents_version
    device.os, device.model_up, device.disk_free_gb = body.os, body.model_up, body.disk_free_gb
    device.runs_24h, device.failed_runs_24h = body.runs_24h, body.failed_runs_24h
    db.add(Heartbeat(device_id=device.id, org_id=device.org_id, payload=body.model_dump()))
    db.commit()


class Config(BaseModel):
    licence: str
    flags: dict[str, bool]
    results_sync: bool
    update_channel: str
    heartbeat_seconds: int = 900
    contract: int = CONTRACT_VERSION


def flags_for(db, org_id) -> dict[str, bool]:
    rows = db.scalars(select(FeatureFlag).where((FeatureFlag.org_id.is_(None)) | (FeatureFlag.org_id == org_id))).all()
    out: dict[str, bool] = {}
    for f in sorted(rows, key=lambda f: f.org_id is not None):  # org values last, so they win
        out[f.key] = f.enabled
    return out


@router.get('/v1/config', response_model=Config, responses={304: {'description': 'Unchanged since the ETag sent'}})
def config(device: CurrentDevice, db: DB, response: Response, if_none_match: str | None = Header(default=None)) -> Config | Response:
    """Licence, flags and settings. The ETag covers what the desktop acts on, so an unchanged config costs one 304."""
    org = db.get(Org, device.org_id)
    assert org is not None  # the device dependency checked it
    lic = licences.active(db, org.id)
    flags = flags_for(db, org.id)
    results_sync = org.results_sync and bool(lic and 'results_sync' in lic.features)
    basis = json.dumps([str(lic.id) if lic else None, lic.expires_at.isoformat() if lic else None, lic.seats if lic else None,
                        lic.features if lic else None, flags, results_sync, device.update_channel, now().date().isoformat()], sort_keys=True)
    etag = '"' + hashlib.sha256(basis.encode()).hexdigest()[:20] + '"'
    if if_none_match == etag:
        return Response(status_code=304, headers={'ETag': etag})
    response.headers['ETag'] = etag
    return Config(licence=licences.signed_copy(lic, org.id, device.id), flags=flags, results_sync=results_sync, update_channel=device.update_channel)
