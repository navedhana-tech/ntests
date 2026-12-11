"""Who may see what. Every admin route asks an Admin for its scope; nothing reads customer rows without it.

A platform admin (company staff) sees every org. An org admin sees only orgs where their role is admin. Tests in
tests/test_isolation.py call every admin route as an org admin of another org and expect nothing back.
"""

import uuid
from dataclasses import dataclass, field

from fastapi import HTTPException
from sqlalchemy import ColumnElement, true

from .models import User


@dataclass
class Admin:
    user: User
    platform: bool
    org_ids: set[uuid.UUID] = field(default_factory=set)

    def where(self, org_column) -> ColumnElement[bool]:
        """The filter that limits a query on any table with an org_id to what this admin may see."""
        return true() if self.platform else org_column.in_(self.org_ids)

    def can(self, org_id: uuid.UUID | None) -> bool:
        return self.platform or (org_id is not None and org_id in self.org_ids)

    def require(self, org_id: uuid.UUID | None) -> None:
        # 404, not 403: an org admin can't tell another org's ids from ids that don't exist
        if not self.can(org_id):
            raise HTTPException(404, 'Not found')

    def require_platform(self) -> None:
        if not self.platform:
            raise HTTPException(403, 'Only platform admins can do this')
