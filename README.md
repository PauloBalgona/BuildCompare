# Security configuration

Set `SECRET_KEY` in `.env` or the deployment environment to a unique, random value
of at least 32 characters. Generate one with:

```powershell
python -c "import secrets; print(secrets.token_hex(32))"
```

The application refuses to start if the key is missing or too short. Never commit
the generated secret. State-changing forms and admin requests also require CSRF
tokens.

# Abuse and scale limits

Auth endpoints already have per-IP rate limits. The default `memory://` limiter
storage is for local development only; multi-worker deployments should set
`RATELIMIT_STORAGE_URI` to a shared Redis/Valkey service so counters are shared
across workers. Configure `TRUSTED_PROXY_COUNT` only when the app is behind a
known proxy that overwrites `X-Forwarded-For`; leave it at `0` for direct access.
Request bodies are capped by `MAX_CONTENT_LENGTH` (default: permit-size limit plus
1 MiB).

Flask rate limits cannot stop volumetric or distributed DDoS attacks by themselves.
Use the hosting provider's DDoS protection and place a CDN/WAF or equivalent edge
filter in front of the app. User management already fetches 10 rows per page and
uses database indexes; profile query plans and add cursor pagination/search indexes
before scaling beyond the current workload.

# Database migrations

Apply database migrations before deploying updated application code:

```powershell
python -m flask --app app:create_app db upgrade
```

The current migration adds an authentication version used to invalidate password
reset links after use and revoke sessions created before a password reset.

# Local demo accounts

The demo seeder creates an approved customer and an approved hardware-owner account
for presentations. It is disabled by default, does not create an admin account, and
leaves any existing demo-email accounts unchanged.

After applying database migrations, enable it only for a local or demo database:

```powershell
python -m flask --app app:create_app db upgrade
$env:ALLOW_DEMO_SEEDING = "true"
$env:DEMO_SEED_PASSWORD = "Choose-A-Strong-Password123!"
python -m flask --app app:create_app seed-demo-users
```

Both demo accounts use the password supplied in `DEMO_SEED_PASSWORD`:

- `demo.customer@example.test`
- `demo.owner@example.test`

Do not enable demo seeding or use demo accounts in production.