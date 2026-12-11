# Contracts

The one place the desktop, the server and the admin site agree on the API.

- `openapi.json` is written by the server from its Pydantic models. Never edit it by hand.
- `api.ts` is generated from it for TypeScript (the admin site, and later the desktop screens).
- Python callers (the desktop's sync client, later) use the same shapes; a client is generated from `openapi.json` when it lands.

After changing a server route or model:

```
cd server;  python -m ntests_server.cli openapi ../packages/contracts/openapi.json
cd ../packages/contracts;  pnpm install;  pnpm generate
```

`server/tests/test_contract.py` fails when `openapi.json` is out of date, so CI catches a forgotten step.
