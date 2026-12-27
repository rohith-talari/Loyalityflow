# LoyaltyFlow — Multi-Salon Digital Stamp Platform

LoyaltyFlow pairs a hardened **Flask + PostgreSQL + Redis** API with **three separate mobile-first Next.js 15 web apps**:
- **`apps/customer`** (`:3000`) — Passwordless email-OTP customer accounts, scan-to-stamp (60-minute QR + GPS radius), stamp grid, permanent badge shelf (`Bronze`, `Silver`, `Gold`, `VIP`), 30-day rewards, ledger history, profile & STOP preferences.
- **`apps/owner`** (`:3001`) — Owner/staff login & signup, Today dashboard, full-screen 60-minute rotating QR kiosk (with Screen Wake Lock), live check-in feed with owner stamp voiding, customer directory cards, referrals, reward redemption/void/reversal, plan & billing (`/upgrade`), geofence & team settings.
- **`apps/admin`** (`:3002`) — Separate, search-engine-blocked Host Admin console for the single host operator (Argon2id + TOTP 2FA + recovery codes) to manage salon subscriptions, reconcile payments, inspect audit logs, and download on-demand CSVs.

## Key Security & Architecture Rules
1. **Scan-to-stamp, no staff approval**: Active 60-minute rotating QR opens `apps/customer` `/scan`. Server verifies: valid QR (`410`), logged-in customer (`401`), salon GPS configured (`409`), Haversine distance within salon radius (`403`, default `100 m`), and `20h` cooldown (`409`).
2. **Atomic & idempotent**: `FOR UPDATE` locking + partial unique index `uq_visits_customer_qr_stamped ON visits (customer_id, daily_qr_id) WHERE status = 'stamped'` + `Idempotency-Key` ensure double scans award exactly 1 stamp.
3. **Permanent badges (`customer_badges`)**: `Bronze` at signup, `Silver` at `4`, `Gold` at `8`, `VIP` at `16` lifetime stamps. Redeeming a reward never removes a badge. Voiding a stamp reverses dependent rewards, revokes badges above updated `lifetime_stamps` (always keeping `Bronze`), reverses referral bonuses, and writes immutable audit logs.
4. **Strict cookie & role separation**:
   - Customers: `lfc_access`, `lfc_refresh`, `lfc_csrf`, JWT `aud="loyaltyflow-customer"`.
   - Owners/staff: `lf_access`, `lf_refresh`, `lf_csrf`, JWT `aud="loyaltyflow-staff"`.
   - Neither role can access the other's endpoints; salons are strictly isolated.
5. **Immutable ledger & audit logs**: PostgreSQL triggers + SQLAlchemy event listeners block `UPDATE`/`DELETE` on `audit_logs`, `stamp_ledger`, and `consent_records`.
6. **Same-origin allowlisted `/api` proxy**: Each app only rewrites its own API namespaces to `API_PROXY_URL` (`apps/customer`: `/api/public/*`, `/api/customer/*`, `/api/salons/:salonId/public`; `apps/owner`: `/api/public/*`, `/api/auth/*`, `/api/salons/*`, `/api/admin/*`) so HttpOnly cookies stay same-origin and cross-role endpoints are never exposed even when sharing `localhost`.

## Quick Start (Docker Compose)
```bash
docker compose up --build
```
- Customer PWA: http://localhost:3000
- Owner PWA: http://localhost:3001
- Flask API: http://localhost:5000 (`/health`, `/ready`)
- Local dev OTP codes are printed to API logs when `DEV_LOG_OTP=true` and `SMTP_HOST` is blank:
  ```bash
  docker compose logs -f api
  ```
- Seeded dev owner login: `owner@sharpstudio.local` / `OwnerPass123!` (configure salon latitude/longitude in Settings before scanning).

## Testing
```bash
cd backend
.venv\Scripts\python.exe -m pytest -p no:cacheprovider -v tests
```
Set `TEST_DATABASE_URL=postgresql+psycopg://...` to run against PostgreSQL 16 (including Alembic `0001`–`0004` upgrades/downgrades and immutability triggers).

See [DEPLOY.md](DEPLOY.md) for Render Blueprint deployment and [docs/API.md](docs/API.md) for the API contract.
