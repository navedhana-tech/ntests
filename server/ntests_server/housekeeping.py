"""Deleting what the privacy promise says is kept for a limited time. Run daily (cron or the host's scheduler)."""

from datetime import timedelta

from sqlalchemy import delete
from sqlalchemy.orm import Session

from .db import now
from .models import AuditEvent, DeviceCode, Heartbeat, RefreshToken

HEARTBEAT_DAYS = 90
AUDIT_DAYS = 365


def run(db: Session) -> dict[str, int]:
    t = now()
    done = {
        'heartbeats': db.execute(delete(Heartbeat).where(Heartbeat.at < t - timedelta(days=HEARTBEAT_DAYS))).rowcount,  # type: ignore[attr-defined]
        'device_codes': db.execute(delete(DeviceCode).where(DeviceCode.expires_at < t - timedelta(days=1))).rowcount,  # type: ignore[attr-defined]
        'refresh_tokens': db.execute(delete(RefreshToken).where(RefreshToken.expires_at < t)).rowcount,  # type: ignore[attr-defined]
        'audit_events': db.execute(delete(AuditEvent).where(AuditEvent.at < t - timedelta(days=AUDIT_DAYS))).rowcount,  # type: ignore[attr-defined]
    }
    db.commit()
    return done
