"""Licences: which plan an org is on, how many seats, which features, until when.

The desktop gets a signed copy with each config fetch and checks the signature offline. It keeps working for
offline_grace_days after the copy expires, so a PC without internet for a week loses nothing.
"""

import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from .config import settings
from .db import now
from .keys import sign
from .models import Licence, Membership

PLANS: dict[str, list[str]] = {
    # The features each plan turns on by default; a licence can carry its own list
    'trial': ['web_testing', 'release_gate'],
    'team': ['web_testing', 'release_gate', 'specialists', 'results_sync'],
    'enterprise': ['web_testing', 'release_gate', 'specialists', 'results_sync', 'sso', 'audit_export'],
}


def active(db: Session, org_id: uuid.UUID) -> Licence | None:
    """The org's licence in force now: not revoked, started, not expired; the one ending last if there are several."""
    t = now()
    return db.scalars(
        select(Licence)
        .where(Licence.org_id == org_id, Licence.revoked_at.is_(None), Licence.starts_at <= t, Licence.expires_at > t)
        .order_by(Licence.expires_at.desc())
    ).first()


def seats_used(db: Session, org_id: uuid.UUID) -> int:
    return db.scalar(select(func.count()).select_from(Membership).where(Membership.org_id == org_id)) or 0


def signed_copy(licence: Licence | None, org_id: uuid.UUID, device_id: uuid.UUID) -> str:
    """The token the desktop stores. It lives at most licence_days, or less if the licence ends sooner, so a revoke
    reaches every PC within that time even if a PC never asks again."""
    s = settings()
    if licence is None:
        claims = {'org': str(org_id), 'dev': str(device_id), 'plan': None, 'seats': 0, 'features': [], 'grace_days': 0}
        return sign(claims, timedelta(days=1), 'licence')
    lifetime = min(timedelta(days=s.licence_days), licence.expires_at - now())
    claims = {
        'org': str(org_id), 'dev': str(device_id), 'lic': str(licence.id), 'plan': licence.plan, 'seats': licence.seats,
        'features': licence.features, 'grace_days': s.offline_grace_days,
    }
    return sign(claims, lifetime, 'licence')
