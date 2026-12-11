"""Demo data for trying the admin site locally. Never run against a real database: it refuses unless the database
name ends in _dev or _demo (or --yes-this-is-a-throwaway is passed).

  python dev/seed.py            prints the staff sign-in, password and two-factor key it made
"""

import sys
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from pyotp import random_base32
from pyotp.totp import TOTP

from ntests_server import licences
from ntests_server.config import settings
from ntests_server.db import Base, _sessions, engine, now
from ntests_server.keys import hash_password
from ntests_server.models import AuditEvent, Device, Heartbeat, Licence, Membership, Org, User

PASSWORD = 'demo password 123'


def main() -> None:
    url = settings().database_url
    if not url.split('?')[0].rstrip('/').endswith(('_dev', '_demo')) and '--yes-this-is-a-throwaway' not in sys.argv:
        sys.exit(f'Refusing to seed {url}: use a database whose name ends in _dev or _demo')
    Base.metadata.drop_all(engine())
    Base.metadata.create_all(engine())
    t = now()
    secret = random_base32()
    with _sessions()() as db:
        staff = User(email='staff@ntests.io', name='Navedhana', password_hash=hash_password(PASSWORD), totp_secret=secret, is_platform_admin=True)
        db.add(staff)
        orgs = []
        for name, plan, seats, days in [('Acme Retail', 'team', 10, 200), ('Brightpath Bank', 'enterprise', 50, 9), ('Corvid Labs', 'trial', 3, 21), ('Delta Freight', None, 0, 0)]:
            org = Org(name=name, slug=name.lower().replace(' ', '-'))
            db.add(org)
            db.flush()
            orgs.append(org)
            if plan:
                db.add(Licence(org_id=org.id, plan=plan, seats=seats, features=licences.PLANS[plan], starts_at=t - timedelta(days=30), expires_at=t + timedelta(days=days)))
        people = [
            ('priya@acmeretail.io', 'Priya Raman', 0, 'admin'), ('omar@acmeretail.io', 'Omar Haddad', 0, 'project_manager'),
            ('lena@acmeretail.io', 'Lena Fischer', 0, 'developer'), ('client@acmeretail.io', 'Sam Okafor', 0, 'client'),
            ('ravi@brightpath.io', 'Ravi Kumar', 1, 'admin'), ('mei@brightpath.io', 'Mei Tanaka', 1, 'developer'),
            ('joe@corvidlabs.io', 'Joe Park', 2, 'admin'), ('ana@deltafreight.io', 'Ana Souza', 3, 'admin'),
        ]
        users = []
        for email, name, i, role in people:
            u = User(email=email, name=name, password_hash=hash_password(PASSWORD), last_sign_in_at=t - timedelta(hours=len(users) * 7))
            db.add(u)
            db.flush()
            db.add(Membership(org_id=orgs[i].id, user_id=u.id, role=role))
            users.append((u, orgs[i]))
        machines = [
            (2, 'LENA-DEV-01', 'Windows 11 24H2', '1.0.0-rc.1', True, 5, 0, 12), (1, 'OMAR-LAPTOP', 'Windows 11 23H2', '1.0.0-rc.1', True, 2, 1, 4),
            (0, 'QA-RIG-02', 'Windows 11 24H2', '0.9.4', False, 0, 0, 20), (5, 'MEI-WORKSTATION', 'Windows 10 22H2', '1.0.0-rc.1', True, 11, 3, 3),
            (4, 'BRIGHTPATH-CI-1', 'Windows Server 2022', '0.9.4', True, 31, 2, 1), (6, 'JOE-MBP-WIN', 'Windows 11 24H2', '1.0.0-rc.1', True, 0, 0, 60 * 26),
        ]
        for idx, name, osname, version, model_up, runs, failed, minutes_ago in machines:
            u, org = users[idx]
            d = Device(org_id=org.id, user_id=u.id, name=name, os=osname, public_key='A' * 43, registered_at=t - timedelta(days=12),
                       last_seen_at=t - timedelta(minutes=minutes_ago), app_version=version, engine_version=version, agents_version=version,
                       model_up=model_up, disk_free_gb=40 + 7.3 * idx, runs_24h=runs, failed_runs_24h=failed, update_channel='beta' if idx == 5 else 'stable')
            db.add(d)
            db.flush()
            for k in range(8):
                db.add(Heartbeat(device_id=d.id, org_id=org.id, at=t - timedelta(minutes=minutes_ago + 15 * k), payload={
                    'app_version': version, 'engine_version': version, 'agents_version': version, 'os': osname, 'model_up': model_up,
                    'disk_free_gb': 40 + 7.3 * idx, 'runs_24h': runs, 'failed_runs_24h': failed, 'projects': 3}))
        for i, (action, target, org) in enumerate([('sign_in', None, None), ('licence.issued', 'enterprise, 50 seats, 39 days', orgs[1]),
                                                  ('member.added', 'mei@brightpath.io', orgs[1]), ('device.registered', 'MEI-WORKSTATION', orgs[1]),
                                                  ('org.created', 'Delta Freight', orgs[3]), ('device.channel', 'JOE-MBP-WIN', orgs[2])]):
            db.add(AuditEvent(at=t - timedelta(hours=6 - i), actor_user_id=staff.id, actor_email='staff@ntests.io', org_id=org.id if org else None,
                              action=action, target=target, details={}, ip='127.0.0.1'))
        db.commit()
    print(f'Sign in as staff@ntests.io / {PASSWORD!r}; two-factor key {secret} (current code {TOTP(secret).now()}).')
    print(f'Org admins (password {PASSWORD!r}): priya@acmeretail.io, ravi@brightpath.io, joe@corvidlabs.io')


if __name__ == '__main__':
    main()
