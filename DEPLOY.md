# Deploying LoyaltyFlow on Render

LoyaltyFlow deploys as **5 Render resources** from [`render.yaml`](render.yaml):
1. `loyaltyflow-db` — PostgreSQL database
2. `loyaltyflow-redis` — Redis / Key Value store (rate limiting, OTP resend cooldown, QR token cache)
3. `loyaltyflow-api` — Flask API (`rootDir: backend`, auto-runs `flask --app run.py db upgrade` on boot)
4. `loyaltyflow-customer` — Customer PWA (`rootDir: apps/customer`, proxies `/api/*` same-origin to the API)
5. `loyaltyflow-owner` — Owner & Staff PWA (`rootDir: apps/owner`, proxies `/api/*` same-origin to the API)

> **Important:** Because both web apps use Next.js `rewrites()` to proxy only their own allowlisted `/api/*` paths to `API_PROXY_URL` (customer site: `/api/public/*`, `/api/customer/*`, `/api/salons/:salonId/public`; owner site: `/api/public/*`, `/api/auth/*`, `/api/salons/*`, `/api/admin/*`), **HttpOnly login cookies stay same-origin** on each site (`lfc_*` on the customer site, `lf_*` on the owner site) and neither site exposes the other's API routes. `API_PROXY_URL` is read at **build time**, so trigger a manual redeploy of both web apps after setting it.

---

## Step-by-Step Deployment

### 1. Push Repository
1. Ensure `.env` and `.env.local` files are **never** committed (`.gitignore` already excludes them; copy from `.env.example` only locally).
2. Push this folder to a private GitHub repository with `render.yaml` at the repo root.

### 2. Create Blueprint on Render
1. Open Render Dashboard → **New** → **Blueprint**.
2. Select your GitHub repository and review the 5 services defined in `render.yaml`.
3. Click **Apply** and wait for the initial URLs to be assigned (e.g.:
   - API: `https://loyaltyflow-api.onrender.com`
   - Customer app: `https://loyaltyflow-customer.onrender.com`
   - Owner app: `https://loyaltyflow-owner.onrender.com`).

### 3. Configure Environment Variables

On **`loyaltyflow-api`**:
- `PUBLIC_API_BASE_URL` → `https://loyaltyflow-api.onrender.com`
- `PUBLIC_CUSTOMER_BASE_URL` → `https://loyaltyflow-customer.onrender.com`
- `PUBLIC_FRONTEND_BASE_URL` → `https://loyaltyflow-customer.onrender.com`
- `PUBLIC_OWNER_BASE_URL` → `https://loyaltyflow-owner.onrender.com`
- `FRONTEND_ORIGINS` → `https://loyaltyflow-customer.onrender.com,https://loyaltyflow-owner.onrender.com` (exact comma-separated `https://` origins, **no trailing slashes**, no `*`)
- **Brevo HTTPS email API (required in production — startup fails closed if missing):**
  - `EMAIL_PROVIDER` → `brevo` (pluggable interface; `smtp` is optional fallback, `dev` is forbidden in production)
  - `BREVO_API_KEY` → your Brevo v3 API key
  - `EMAIL_FROM` → your verified sender email address in Brevo (e.g. `noreply@yourdomain.com`)
  - `EMAIL_FROM_NAME` → `LoyaltyFlow` (salon updates use each salon's name as display name and the salon's email as `Reply-To`)
  - `EMAIL_DAILY_GLOBAL_LIMIT` → `300` (adjust to your Brevo plan)
  - `EMAIL_OTP_RESERVED_DAILY` → `100` (reserved headroom strictly for login/signup/verification codes so salon updates never block sign-in)
- **PostgreSQL RLS runtime role (required in production — app refuses superuser/`BYPASSRLS`):**
  - `MIGRATION_DATABASE_URL` → owner connection string used only during startup `db upgrade` / `ensure_app_role.py`
  - `APP_DB_USER` → `loyalty_app`
  - `APP_DB_PASSWORD` → strong random secret (never put passwords in migrations)
  - `DATABASE_URL` → `postgresql+psycopg://loyalty_app:<APP_DB_PASSWORD>@<host>:5432/<db>` (non-superuser, `NOBYPASSRLS`)

On **`loyaltyflow-customer`**:
- `API_PROXY_URL` → `https://loyaltyflow-api.onrender.com` (no trailing slash)

On **`loyaltyflow-owner`**:
- `API_PROXY_URL` → `https://loyaltyflow-api.onrender.com` (no trailing slash)
- `NEXT_PUBLIC_CUSTOMER_APP_URL` → `https://loyaltyflow-customer.onrender.com`

### 4. Redeploy Both Web Apps
Trigger **Manual Deploy → Clear build cache & deploy** on both `loyaltyflow-customer` and `loyaltyflow-owner` so the Next.js build bakes in `API_PROXY_URL` for `/api/:path*` rewrites.

### 5. First-Time Salon Setup
1. Open the **Owner** URL → `/signup` and register your salon (or disable `ALLOW_PUBLIC_SALON_SIGNUP=false` afterward and use a `platform_admin` account created via CLI/Shell).
2. Open **Settings** on the owner site, stand inside your salon, tap **Use my current location** (or enter exact latitude/longitude), confirm **Radius (meters)** (default `100`), cooldown (`20` hours), and reward rules, and tap **Save settings**.
   > Scanning fails closed with `409 salon_location_not_set` until salon coordinates are saved.
3. Open **QR** (`/display`) on a reception tablet/screen (it refreshes every 60 minutes and requests Screen Wake Lock where supported).
4. On your phone, scan the QR → verify email signup OTP → confirm instant stamp and **Bronze** badge unlock!

### 6. Optional: Background Workers (Birthday & Win-Back Campaigns + Scheduled QR Rotation)
The free Render blueprint omits Celery worker and beat services to stay free.
- **Note:** `display-qr` lazily rotates the 60-minute salon QR on demand, so scanning works even without Celery Beat.
- To enable **birthday & 45-day win-back emails** and scheduled sweeps, add paid Render Background Worker services using `rootDir: backend`:
  - Worker: `celery -A app.celery_entry.celery worker --loglevel=INFO --concurrency=2`
  - Beat (**strictly 1 instance**): `celery -A app.celery_entry.celery beat --loglevel=INFO -s /tmp/celerybeat-schedule`
  (Pass the same `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `JWT_SECRET_KEY`, `SMTP_*`, and `PUBLIC_*` env vars.)

### 7. Security Notes & Known Trade-Offs
- Browser geolocation (`distance_meters <= geofence_radius_meters`) deters casual remote scans, **but client GPS can be spoofed by a determined attacker**. Layer it with the 60-minute rotating physical QR, verified email login, 20-hour cooldown, live owner check-in feed, and owner stamp voiding.
- On Render free tier, web services spin down after inactivity; cold starts can delay the first request by ~30–60s.
- To install either site as a PWA, open it over `https://` in Safari (iOS: Share → Add to Home Screen) or Chrome (Android: Install app / Add to Home screen).
