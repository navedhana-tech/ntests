"""Signing: one Ed25519 key signs access tokens, admin sessions, licences and config.

The desktop holds only the public key (GET /v1/keys), so it can check a licence offline and nobody can forge one.
"""

import base64
import hashlib
import os
import secrets
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from .config import settings
from .db import now

ISSUER = 'ntests'


@lru_cache
def private_key() -> Ed25519PrivateKey:
    path = settings().signing_key_path
    if not path.exists():
        if not settings().create_signing_key:
            # Never quietly make a new key: every licence and token in the field would stop verifying at once
            raise RuntimeError(f'No signing key at {path}. Make one with `python -m ntests_server.cli make-signing-key {path}`, '
                               'or set NTESTS_CREATE_SIGNING_KEY=1 for local development.')
        make_key_file(path)
    key = serialization.load_pem_private_key(path.read_bytes(), password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise RuntimeError(f'{path} is not an Ed25519 key')
    return key


def make_key_file(path: Path) -> None:
    """A new key, readable by its owner only from the first byte; refuses to replace an existing file."""
    pem = Ed25519PrivateKey.generate().private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'wb') as f:
        f.write(pem)


def public_key_b64() -> str:
    raw = private_key().public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return b64(raw)


def key_id() -> str:
    """A short name for the current key, so a key can be rotated while old tokens still say which one signed them."""
    return hashlib.sha256(public_key_b64().encode()).hexdigest()[:16]


def sign(claims: dict[str, Any], lifetime: timedelta, kind: str) -> str:
    issued = now()
    body = {**claims, 'iss': ISSUER, 'typ': kind, 'iat': issued, 'exp': issued + lifetime}
    return jwt.encode(body, private_key(), algorithm='EdDSA', headers={'kid': key_id()})


def verify(token: str, kind: str) -> dict[str, Any]:
    """The claims of a token this server signed, of this kind and not expired; jwt.InvalidTokenError otherwise."""
    claims = jwt.decode(token, private_key().public_key(), algorithms=['EdDSA'], issuer=ISSUER, options={'require': ['exp', 'iat', 'typ']})
    if claims.get('typ') != kind:
        raise jwt.InvalidTokenError(f'expected a {kind} token')
    return claims


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b'=').decode()


def unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def valid_public_key(text: str) -> bool:
    try:
        Ed25519PublicKey.from_public_bytes(unb64(text))
        return True
    except (ValueError, TypeError):
        return False


def device_signed(public_key: str, message: bytes, signature: str) -> bool:
    """Whether the device holding this public key signed the message (proof the request comes from that PC)."""
    try:
        Ed25519PublicKey.from_public_bytes(unb64(public_key)).verify(unb64(signature), message)
        return True
    except (InvalidSignature, ValueError, TypeError):
        return False


# Secrets the server hands out once and keeps only as a hash: refresh tokens and device codes
def new_secret() -> str:
    return secrets.token_urlsafe(32)


def digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


# What a person types from the desktop into the website: no 0/O or 1/I, grouped like ABCD-EFGH
_CODE_LETTERS = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'


def new_user_code() -> str:
    letters = ''.join(secrets.choice(_CODE_LETTERS) for _ in range(8))
    return f'{letters[:4]}-{letters[4:]}'


_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def password_matches(hashed: str, password: str) -> bool:
    try:
        return _hasher.verify(hashed, password)
    except (VerifyMismatchError, InvalidHashError):
        return False
