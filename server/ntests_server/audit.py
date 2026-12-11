"""Writes the audit log. Called by every route that changes something and by every sign-in, in the same transaction,
so an action that happened is always logged and a logged action always happened."""

import uuid
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from .models import AuditEvent, User


def record(db: Session, request: Request | None, action: str, *, actor: User | None = None, actor_email: str | None = None,
           device_id: uuid.UUID | None = None, org_id: uuid.UUID | None = None, target: str | None = None, **details: Any) -> None:
    db.add(AuditEvent(
        actor_user_id=actor.id if actor else None,
        actor_email=actor.email if actor else actor_email,
        actor_device_id=device_id,
        org_id=org_id,
        action=action,
        target=target,
        details={k: v for k, v in details.items() if v is not None},
        ip=request.client.host if request and request.client else None,
    ))
