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

Local development defaults to SQLite. Production on Render must set `DATABASE_URL`
to the PostgreSQL connection URL from the attached Render database; the app
normalizes standard `postgres://` and `postgresql://` URLs to the Psycopg 3 driver
and refuses to start on Render if PostgreSQL is not configured. Keep the URL in
the hosting environment, not in source control.

Back up any existing database before deploying, then apply migrations to the
PostgreSQL database:

```powershell
python -m flask --app app:create_app db upgrade
```

For automatic Render deployments, set the web service's **Pre-Deploy Command**
to the same command. Render runs it against the service environment before
switching traffic to the new release. If the service plan does not provide a
pre-deploy command, run it once from a secure maintenance environment using the
same `DATABASE_URL` before deploying. Do not put migrations in the Docker
startup command: overlapping app instances can otherwise run them concurrently.

After upgrading, verify that `flask db current` reports the same revision as
`flask db heads`. The repository's CI also runs `flask db upgrade` against a
fresh PostgreSQL 16 database before it triggers a deploy.

Pointing `DATABASE_URL` at PostgreSQL creates or updates its schema; it does not
copy records from a local SQLite database. Plan a separate data import if local
data must be retained. PostgreSQL migrations enable `pg_trgm` for marketplace
search indexes, so the role used for the initial migration must be allowed to
install that extension.

The `quotations` and `quotation_items` tables are already created by the owner
commerce migration. The customer quotation feature adds `customer_carts` and
`customer_cart_items`, and extends quotation status with `cancelled`; run the
migration command above before deploying this feature.

# PayMongo custom checkout

Customer online payments use PayMongo's Payment Intent API with an in-app
checkout. Card details are tokenized in the customer's browser using the
PayMongo public key; the secret key stays server-side. The current UI supports
cards, GCash, Maya, QR Ph, and optionally GrabPay, ShopeePay, and BillEase.
PayPal is not a PayMongo payment method.

Starting online checkout does not place an order, reserve stock, or remove
materials from the cart. The order and inventory changes are finalized only
after a signed PayMongo payment notification is verified by the server.

The existing Render service already has PayMongo environment variables;
keep credentials and webhook secrets in Render's environment settings, not in
this repository. Custom checkout also requires a matching `PAYMONGO_PUBLIC_KEY`
(`pk_test_...` or `pk_live_...`) beside the matching secret key. Keep all
credentials out of browser code and source control. For local setup, copy the
names from `.env.example` and use test credentials first.

Apply database migrations before deploying. Configure the PayMongo webhook at
`https://<your-domain>/webhooks/paymongo/test` to send `payment.paid` and
`payment.failed` events. Keep `checkout_session.payment.paid` enabled only
while older hosted checkout sessions may still be pending. For live payments,
configure the matching `/webhooks/paymongo/live` endpoint and live webhook
secret. PayMongo notifications are signature-verified, and the server retrieves
the Payment Intent before marking an order as paid.

Set `PAYMONGO_PAYMENT_METHOD_TYPES` to methods enabled on your PayMongo
account. The default is `card,gcash,paymaya,qrph`. For card payments, serve
checkout over HTTPS in production; raw card details are sent from the browser
directly to PayMongo and are never submitted to BuildCompare's server.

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

Staff, delivery, owner workspace, marketplace, customer quotation, and cart
changes are delivered over Socket.IO. Platform user changes notify connected
administrators. The server publishes small, role-, store-, and customer-scoped
refresh notifications only after a database transaction commits; browsers then
reload the authorized page over HTTP.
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

4. WebSockets use the same HTTPS host and connect securely as WSS; no extra
   public port is needed. Production pages use WebSocket-only Socket.IO
   connections, so load-balancer sticky sessions are not needed.
5. To scale to multiple instances, create a Redis/Valkey **Key Value** service
   in the same Render region, then copy its **internal/private URL** into the
   web service's `SOCKETIO_MESSAGE_QUEUE` environment variable. Keep one
   Gunicorn worker per web-service instance and scale the number of instances.
   The queue is optional for one instance; without it, Socket.IO events are
   delivered only to clients connected to the same process. If clients are
   changed to use polling transport, sticky sessions are required instead.
6. Product and category images use Supabase Storage. Create a public bucket
   named `product-images` (objects use `products/` and `categories/` prefixes),
   then set these variables in the Render service environment:

   ```text
   SUPABASE_URL=https://<project-ref>.supabase.co
   SUPABASE_SERVICE_ROLE_KEY=<server-side service_role key>
   SUPABASE_STORAGE_BUCKET=product-images
   SUPABASE_STORAGE_TIMEOUT_SECONDS=15
   ```

   Keep the service role key server-side; never expose it to browser code.
   Existing product rows and legacy local image paths are preserved. Old local
   product/category image files are not migrated automatically; re-upload or
   restore any that are no longer available.

The threading server needs `simple-websocket`, and Socket.IO's Redis manager
uses the `redis` package; both are included in `requirements.txt`. Redis/Valkey
shares Socket.IO broadcasts between instances, but it does not create events
for data changes that have no emitter. The browser retains a 30-second HTTP
fallback if the WebSocket connection cannot be established.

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