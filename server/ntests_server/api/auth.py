"""Signing in on the website (the admin site and the page that approves a desktop sign-in)."""

import uuid
from datetime import timedelta
from typing import Annotated

import jwt
from fastapi import APIRouter, Body, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr, Field
from pyotp import random_base32
from pyotp.totp import TOTP
from sqlalchemy import select

from .. import audit, limits
from ..config import settings
from ..db import now
from ..deps import ADMIN_COOKIE, DB, SignedInUser, end_sessions, session_version
from ..keys import hash_password, password_matches, sign, verify
from ..models import Membership, Org, User

router = APIRouter(prefix='/api/auth', tags=['auth'])

# Verified against when the email is unknown, so a wrong email takes as long as a wrong password
_DUMMY_HASH = hash_password('not a real password')


class SignIn(BaseModel):
    email: EmailStr
    password: str = Field(max_length=200)
    totp: str | None = Field(default=None, max_length=10)


class OrgRole(BaseModel):
    id: str
    name: str
    role: str


class Me(BaseModel):
    id: str
    email: str
    name: str
    platform_admin: bool
    totp_on: bool
    orgs: list[OrgRole]


def me_of(db, user: User) -> Me:
    # Suspended orgs are left out: their members can neither admin them nor sign a PC into them
    rows = db.execute(select(Org, Membership.role).join(Membership).where(Membership.user_id == user.id, Org.status == 'active').order_by(Org.name)).all()
    return Me(id=str(user.id), email=user.email, name=user.name, platform_admin=user.is_platform_admin, totp_on=bool(user.totp_secret),
              orgs=[OrgRole(id=str(o.id), name=o.name, role=r) for o, r in rows])


def _set_session(response: Response, user: User) -> None:
    s = settings()
    token = sign({'sub': str(user.id), 'sv': session_version(user)}, timedelta(hours=s.admin_session_hours), 'admin')
    response.set_cookie(ADMIN_COOKIE, token, max_age=s.admin_session_hours * 3600, httponly=True, samesite='strict',
                        secure=s.secure_cookies, path='/api')


@router.post('/sign-in')
def sign_in(body: SignIn, request: Request, response: Response, db: DB) -> Me:
    email = body.email.lower()
    ip = request.client.host if request.client else '?'
    limits.sign_in.check(f'{ip}|{email}')
    user = db.scalar(select(User).where(User.email == email))
    ok = password_matches(user.password_hash if user else _DUMMY_HASH, body.password) and user is not None
    if not ok or user is None or user.status != 'active':
        audit.record(db, request, 'sign_in.failed', actor_email=email)
        db.commit()
        raise HTTPException(401, 'Wrong email or password')
    if user.totp_secret:
        if not body.totp:
            raise HTTPException(401, detail={'code': 'totp_required', 'message': 'Enter the code from your authenticator app'})
        if not TOTP(user.totp_secret).verify(body.totp, valid_window=1):
            audit.record(db, request, 'sign_in.failed', actor=user, reason='totp')
            db.commit()
            raise HTTPException(401, 'That code is wrong or expired')
    limits.sign_in.reset(f'{ip}|{email}')
    user.last_sign_in_at = now()
    audit.record(db, request, 'sign_in', actor=user)
    db.commit()
    _set_session(response, user)
    return me_of(db, user)


@router.post('/sign-out', status_code=204)
def sign_out(response: Response) -> None:
    response.delete_cookie(ADMIN_COOKIE, path='/api')


@router.get('/me')
def me(user: SignedInUser, db: DB) -> Me:
    return me_of(db, user)


class TotpSetup(BaseModel):
    secret: str
    uri: str


@router.post('/totp/setup')
def totp_setup(user: SignedInUser) -> TotpSetup:
    """A new secret to show as a QR code. Nothing is saved until /totp/enable proves the app has it."""
    secret = random_base32()
    return TotpSetup(secret=secret, uri=TOTP(secret).provisioning_uri(name=user.email, issuer_name='ntests'))


@router.post('/totp/enable')
def totp_enable(user: SignedInUser, request: Request, response: Response, db: DB,
                secret: Annotated[str, Body(pattern=r'^[A-Z2-7]{32}$')], code: Annotated[str, Body(max_length=10)],
                current: Annotated[str | None, Body(max_length=10)] = None) -> Me:
    """Turns on two-factor sign-in, or moves it to a new phone. Moving it needs a code from the old one, so a stolen
    session can't lock the owner out by swapping in its own authenticator."""
    if user.totp_secret and not (current and TOTP(user.totp_secret).verify(current, valid_window=1)):
        raise HTTPException(400, 'Enter a code from your current authenticator to move two-factor sign-in')
    if not TOTP(secret).verify(code, valid_window=1):
        raise HTTPException(400, 'That code is wrong; check the time on your phone and try again')
    user.totp_secret = secret
    end_sessions(user)
    audit.record(db, request, 'totp.enabled', actor=user, target=user.email)
    db.commit()
    _set_session(response, user)  # the old session no longer counts once 2FA changes
    return me_of(db, user)


class SetPassword(BaseModel):
    token: str
    password: str = Field(min_length=12, max_length=200)


class PasswordSet(BaseModel):
    # Empty when the account has two-factor sign-in: a link must never stand in for the second factor, so the person
    # signs in normally with the new password and their code
    me: Me | None


@router.post('/set-password')
def set_password(body: SetPassword, request: Request, response: Response, db: DB) -> PasswordSet:
    """Finishes an invite or a reset link. The link stops working once used, because the session version changes."""
    try:
        claims = verify(body.token, 'invite')
        user = db.get(User, uuid.UUID(claims['sub']))
    except (jwt.InvalidTokenError, KeyError, ValueError) as e:
        raise HTTPException(400, 'This link is not valid or has expired; ask your admin for a new one') from e
    if user is None or user.status != 'active' or claims.get('sv') != session_version(user):
        raise HTTPException(400, 'This link was already used or replaced; ask your admin for a new one')
    user.password_hash = hash_password(body.password)
    end_sessions(user)
    audit.record(db, request, 'password.set', actor=user, target=user.email)
    db.commit()
    if user.totp_secret:
        return PasswordSet(me=None)
    _set_session(response, user)
    return PasswordSet(me=me_of(db, user))


def invite_link(user: User) -> str:
    token = sign({'sub': str(user.id), 'sv': session_version(user)}, timedelta(days=7), 'invite')
    return f'{settings().public_url}/set-password#{token}'
