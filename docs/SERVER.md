# The ntests server and admin site

Design and approval: [ntests desktop and server split, and admin site design](https://claude.ai/artifact/HY3t3BCVPAuxXVYEBQ3hwe)
(approved 2026-12-11). This page is how it is built; the design doc is why.

## What runs where

| Runs on | Folder | Job |
|---|---|---|
| The user's PC | `apps/desktop`, `backend/` (to be renamed `engine/`), `agents/` | Screens, browsers, agents, the model, test logins, evidence |
| Servers | `server/` | Accounts, orgs, devices, licences, health, audit log, the API for the admin site |
| An admin's browser | `apps/admin`, served by the server | The admin site |
| Both sides | `packages/contracts` | The API as OpenAPI, with generated TypeScript types |

The server never imports the desktop's code or the agents', and the reverse: they meet only through
`packages/contracts`. The desktop must work with the server switched off.

## What the server will never do

- Open a connection to a PC. The desktop always calls out over HTTPS.
- Run a command on a PC, see its screen, or read a test login. The admin site changes settings, licences and
  channels, and signs a PC out; nothing more.
- Accept a heartbeat field it doesn't name. `HeartbeatIn` in `server/ntests_server/api/device.py` refuses unknown
  fields, and its text fields refuse slashes and colons, so a web address or a file path can't ride along.

## Desktop sign-in

1. The desktop makes an Ed25519 key pair and keeps the private half in the OS keychain.
2. `POST /v1/device/authorize` with the PC's name, system and public key gives a `user_code` (like `GDS5-VLRC`) and a
   secret `device_code`.
3. The app shows the code and opens `<server>/device`. The person signs in there, types the code and picks the org.
4. The app polls `POST /v1/device/token` every 5 s and gets `access_token` (1 hour) and `refresh_token` (60 days).
5. To refresh, the app signs `ntests-refresh|<refresh token>|<unix time>` with its key. A refresh token works once;
   seeing it twice signs the PC out, because it means a copy exists.

Then, every 15 minutes while the app is open: `POST /v1/devices/heartbeat` and `GET /v1/config` (with `If-None-Match`).
The config carries a signed licence the app checks offline with the key from `GET /v1/keys`. It keeps working for
`grace_days` (14) after that copy expires.

Every desktop call may send `X-Ntests-Contract: 1`. The server takes the current and previous contract version and
answers 426 to anything older, so the app can tell the person to update.

## Who can do what on the admin site

| | Platform admin (company staff) | Org admin (a customer's admin) |
|---|---|---|
| Sees | Every org | Only orgs where their role is admin |
| Orgs | Create, rename, suspend, delete | Rename, turn run-result sync on or off |
| Members | Add, change role, remove | The same, in their orgs; an org always keeps one admin |
| Users | Suspend, make a password reset link | See the people in their orgs |
| Licences | Issue, change seats, extend, revoke | See them |
| Devices | See, change update channel, sign out | The same, in their orgs |
| Audit log | Everything | Their orgs' events |

Platform admins must turn on two-factor sign-in before any admin page opens; the server enforces it, not just the
site. Make the first one with `python -m ntests_server.cli create-platform-admin you@company.com "Your Name"`.

Every admin route takes an `Admin` scope (`server/ntests_server/scope.py`), and `server/tests/test_isolation.py`
calls every admin route as another org's admin. A new admin route fails that test until it is added there.

## Run it locally

Needs PostgreSQL 15 or later, Python 3.11+ and pnpm.

```
cd server
pip install -e ".[dev]"
set NTESTS_DATABASE_URL=postgresql+psycopg://ntests:ntests@localhost:5432/ntests_dev
python -m ntests_server.cli make-signing-key signing-key.pem   # once; keep it secret and backed up
set NTESTS_SIGNING_KEY_PATH=signing-key.pem
alembic upgrade head
python dev/seed.py                     # demo orgs, PCs and a staff login; refuses unless the database ends in _dev
uvicorn ntests_server.main:app --port 8090
```

For the admin site, either build it once (`cd apps/admin && pnpm install && pnpm build`, then the server serves it
at http://localhost:8090) or run `pnpm dev` there for live reload at http://localhost:5174.

Tests: `NTESTS_TEST_DATABASE_URL=... python -m pytest -q` from `server/`. They need a real PostgreSQL.

## After changing an API route or model

```
cd server && python -m ntests_server.cli openapi ../packages/contracts/openapi.json
cd ../packages/contracts && pnpm generate
cd ../../server && alembic revision --autogenerate -m "what changed"    # when a table changed
```

CI (`.github/workflows/server.yml`) fails if the contract, the generated types or the migrations are behind.

## The desktop side

`backend/ntests/account.py` is the client. In the app, Settings > Account takes the server address, starts the device
sign-in (the browser opens the approve page with a code), then keeps the PC's key and refresh token in the OS keychain.
While the app is open it sends an allow-listed heartbeat every 15 minutes and fetches the config and licence. Sign out
tells the server (`POST /v1/device/sign-out`) and forgets the tokens. Theme tokens and the mascot are shared by both apps
in `packages/ui`.

## Not built yet

- Licence enforcement in the desktop. The app signs in, checks the signed licence and shows its state in Settings,
  but does not limit anything yet; that is turned on once the server is hosted.
- The `backend/` to `engine/` rename, done last so it does not clash with other open branches.
- Email. Invite and reset links are shown once to the admin, who sends them.
- PostgreSQL row-level security. Org scoping is enforced in one place in the app and tested on every route; row-level
  security is a second lock to add before the first paying customer.
- Phases S2 to S6 of the design: crash reports and logs, updates and feature flags in the admin site, result sync,
  support tickets, billing.
