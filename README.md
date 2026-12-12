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

# Run with Docker

Docker packages the Python runtime and application dependencies so the app can
run consistently on any device with Docker installed. The app requires a
`SECRET_KEY`; create a local `.env` file from `.env.example`, then set a random
secret of at least 32 characters as described in the security configuration
above. The `.env` file is passed to the container at runtime and is not copied
into the image.

Build the image and apply database migrations:

```powershell
docker build -t buildcompare .
docker run --rm --env-file .env -v buildcompare_instance:/app/instance -v buildcompare_uploads:/app/app/static/uploads buildcompare flask --app app:create_app db upgrade
```

Start the app:

```powershell
docker run --name buildcompare -p 5000:5000 --env-file .env -v buildcompare_instance:/app/instance -v buildcompare_uploads:/app/app/static/uploads buildcompare
```

Open `http://localhost:5000`. The named Docker volumes keep the SQLite database
and uploaded files when the container is replaced. Back up these volumes if the
data matters. The image is portable, but its local volumes are not shared or
synchronized between devices; use a shared database and file storage service
when multiple devices must access the same production data.

# Realtime workspaces

Staff, delivery, and owner workspace changes are delivered over Socket.IO.
Platform user changes notify connected administrators. The server publishes
small, role- and store-scoped refresh notifications only after a database
transaction commits; browsers then reload the authorized page over HTTP.
Existing HTTP routes remain responsible for reads, writes, validation, and
permissions. If an owner has unsaved form changes, the refresh is deferred.
The browser uses WebSocket-only transport (so a server misconfiguration cannot
silently hold long-polling requests) and retains a 30-second HTTP fallback while
disconnected. It refreshes after a WebSocket reconnect.

Run the local app with WebSocket support using:

```powershell
python run.py
```

For the already-deployed Render **Web Service**:

1. Push the updated branch to the repository connected to Render and deploy it.
2. In **Settings → Build & Deploy**, set the build command to
   `pip install -r requirements.txt`.
3. Set the start command to:

```text
gunicorn --worker-class gthread --workers 1 --threads 100 wsgi:app
```

4. Keep the service at one instance for now. WebSockets use the same HTTPS host
   and connect securely as WSS; no extra public port is needed.
5. To scale to multiple instances later, add a shared Redis/Valkey service and
   set `SOCKETIO_MESSAGE_QUEUE` (or `REDIS_URL`) to its private connection URL.
   Multi-instance Socket.IO also needs load-balancer sticky sessions.
6. Product images use Supabase Storage. Create a public bucket named
   `product-images`, then set these variables in the Render service environment:

   ```text
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=<server-side service_role key>
   SUPABASE_STORAGE_BUCKET=product-images
   SUPABASE_STORAGE_TIMEOUT_SECONDS=15
   ```

   Keep the service role key server-side; never expose it to browser code.
   Existing product rows and legacy local image paths are preserved. Old local
   image files are not migrated automatically; re-upload or restore any that are
   no longer available.

The threading server needs `simple-websocket`, which is included in
`requirements.txt`. Without Redis/Valkey, notifications are local to one server
process. The browser retains a 30-second HTTP fallback if the WebSocket
connection cannot be established.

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