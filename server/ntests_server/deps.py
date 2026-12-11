"""Who is calling: an admin in the browser (session cookie) or a desktop (device access token)."""

import uuid
from typing import Annotated

import jwt
from fastapi import Depends, Header, HTTPException, Request
from sqlalchemy import select
from sqlalchemy.orm import Session

from . import CONTRACT_VERSION
from .db import session
from .keys import digest, verify
from .models import Device, Membership, Org, User
from .scope import Admin

DB = Annotated[Session, Depends(session)]

ADMIN_COOKIE = 'ntests_admin'
# Every admin API call must carry this header. A cross-site page can't add a custom header without a CORS preflight,
# which this server never grants, so a forged form post from another site is refused even though the cookie rides along.
ADMIN_HEADER = 'X-Ntests-Admin'


def signed_in_user(request: Request, db: DB, x_ntests_admin: Annotated[str | None, Header()] = None) -> User:
    if x_ntests_admin != '1':
        raise HTTPException(403, f'Send {ADMIN_HEADER}: 1')
    token = request.cookies.get(ADMIN_COOKIE)
    if not token:
        raise HTTPException(401, 'Sign in first')
    try:
        claims = verify(token, 'admin')
        user = db.get(User, uuid.UUID(claims['sub']))
    except (jwt.InvalidTokenError, KeyError, ValueError) as e:
        raise HTTPException(401, 'Your session ended; sign in again') from e
    # A session made before the password or 2FA changed (sv = session version) no longer counts
    if user is None or user.status != 'active' or claims.get('sv') != session_version(user):
        raise HTTPException(401, 'Your session ended; sign in again')
    return user


def session_version(user: User) -> str:
    return digest(f'{user.session_epoch}|{user.password_hash}|{user.totp_secret or ""}')[:12]


def end_sessions(user: User) -> None:
    """Every session cookie and invite or reset link made for this user so far stops working."""
    user.session_epoch = (user.session_epoch or 0) + 1


def admin(user: Annotated[User, Depends(signed_in_user)], db: DB) -> Admin:
    if user.is_platform_admin:
        if not user.totp_secret:
            raise HTTPException(403, 'Platform admins must turn on two-factor sign-in first')
        return Admin(user, platform=True)
    org_ids = set(db.scalars(select(Membership.org_id).join(Org).where(
        Membership.user_id == user.id, Membership.role == 'admin', Org.status == 'active')))
    if not org_ids:
        raise HTTPException(403, 'You are not an admin of any org')
    return Admin(user, platform=False, org_ids=org_ids)


CurrentAdmin = Annotated[Admin, Depends(admin)]
SignedInUser = Annotated[User, Depends(signed_in_user)]


def device(db: DB, authorization: Annotated[str | None, Header()] = None,
           x_ntests_contract: Annotated[int | None, Header()] = None) -> Device:
    if x_ntests_contract is not None and x_ntests_contract not in (CONTRACT_VERSION, CONTRACT_VERSION - 1):
        raise HTTPException(426, f'This app speaks contract {x_ntests_contract}; the server speaks {CONTRACT_VERSION}. Update the app.')
    if not authorization or not authorization.startswith('Bearer '):
        raise HTTPException(401, 'Send the device access token as Authorization: Bearer <token>')
    try:
        claims = verify(authorization.removeprefix('Bearer '), 'device')
        found = db.get(Device, uuid.UUID(claims['sub']))
    except (jwt.InvalidTokenError, KeyError, ValueError) as e:
        raise HTTPException(401, 'The access token is not valid; refresh it') from e
    if found is None or found.revoked_at is not None:
        raise HTTPException(401, 'This device was signed out by an admin; sign in again')
    org = db.get(Org, found.org_id)
    owner = db.get(User, found.user_id)
    if org is None or org.status != 'active' or owner is None or owner.status != 'active':
        raise HTTPException(403, 'This account or org is suspended')
    return found


CurrentDevice = Annotated[Device, Depends(device)]


def parse_id(text: str) -> uuid.UUID:
    """An id from a URL or body; a malformed one is simply not found."""
    try:
        return uuid.UUID(text)
    except ValueError as e:
        raise HTTPException(404, 'Not found') from e
