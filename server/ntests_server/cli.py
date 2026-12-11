"""Operator commands: python -m ntests_server.cli <command>

  create-platform-admin EMAIL NAME   makes (or promotes) a platform admin and prints a link to set the password
  make-signing-key PATH              makes the Ed25519 signing key (once, before first start; keep it secret)
  openapi PATH                       writes the API contract (packages/contracts/openapi.json)
  housekeeping                       deletes heartbeats past 90 days, used device codes, old refresh tokens
"""

import json
import secrets
import sys
from pathlib import Path

from sqlalchemy import select

from .db import _sessions
from .keys import hash_password


def main(argv: list[str]) -> int:
    if not argv:
        print(__doc__)
        return 2
    command, *args = argv
    if command == 'openapi':
        from .main import create_app
        Path(args[0]).write_text(json.dumps(create_app().openapi(), indent=2, sort_keys=True) + '\n', encoding='utf-8')
        return 0
    if command == 'make-signing-key':
        from .keys import make_key_file
        make_key_file(Path(args[0]))
        print(f'Wrote {args[0]}. Back it up somewhere safe: losing it signs every desktop out.')
        return 0
    if command == 'create-platform-admin':
        from . import audit
        from .api.auth import invite_link
        from .models import User
        email, name = args[0].lower(), ' '.join(args[1:]) or args[0]
        with _sessions()() as db:
            user = db.scalar(select(User).where(User.email == email))
            if user is None:
                user = User(email=email, name=name, password_hash=hash_password(secrets.token_urlsafe(32)))
                db.add(user)
            user.is_platform_admin = True
            db.flush()
            audit.record(db, None, 'platform_admin.granted', actor_email='cli', target=email)
            db.commit()
            print(f'{email} is a platform admin. Set the password here within 7 days, then turn on two-factor sign-in:')
            print(invite_link(user))
        return 0
    if command == 'housekeeping':
        from .housekeeping import run
        with _sessions()() as db:
            print(json.dumps(run(db)))
        return 0
    print(__doc__)
    return 2


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
