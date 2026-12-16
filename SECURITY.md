# Security notes

## Design

- **Local only.** The server binds to `127.0.0.1`. The Host header must be
  `127.0.0.1`, `localhost` or `::1`; otherwise the request is rejected with 403.
- **Origin checks.** Browser requests must come from `127.0.0.1:8000` or
  `127.0.0.1:5173`. WebSocket handshakes use the same check; a bad origin is closed
  with code 1008.
- **Secrets.** Keys live in `.env` (gitignored). They are never included in API
  responses or logs. Error text is passed through a redactor that removes keys, bearer
  tokens and `apikey=` query values.
- **Input validation.** Symbol and timeframe checks, Pydantic body models, bounded
  query parameters, and a strict watchlist. No SQL is built from user strings.
- **Headers.** `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Cache-Control: no-store`.
- **No trading surface.** There is no order-placing call and a test fails if any of the
  common order functions or order endpoints appear in the code.
- **Untrusted text.** X post text and news titles are escaped before display and can
  only affect their own sentiment score. They are never treated as instructions.

## Audits

Run these after installing:

```bash
.venv\Scripts\python -m pip install pip-audit
.venv\Scripts\python -m pip-audit
cd frontend
npm audit
```

Results of the last run by the build:

- `npm audit --omit=dev`: **0 vulnerabilities**.
- `pip-audit`: **no known vulnerabilities** after upgrading fastapi to 0.168.0,
  starlette to 1.10.0, python-dotenv to 1.2.4, pyarrow to 23.0.1, lightgbm to 4.6.0
  and pytest to 9.0.3.


## What this app does not protect you from

- A compromised browser extension reading the local page.
- Someone with access to your Windows user account and its files.
- A bad trading decision. This is analysis software. It cannot prevent losses and it
  does not promise profit.
