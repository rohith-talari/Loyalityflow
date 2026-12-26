# LoyaltyFlow API Contract

All endpoints are served by the single Flask API (`backend/`). Both Next.js PWAs (`apps/customer` on `:3000`, `apps/owner` on `:3001`) proxy `/api/:path*` same-origin via `API_PROXY_URL`.

Error responses return `{ "error": string, "code"?: string }` plus `X-Request-Id`.

## Authentication & Role Isolation
- **Customer auth (`lfc_*` cookies, `aud="loyaltyflow-customer"`, `role="customer"`):**
  - `lfc_access` (`HttpOnly`, `15m`), `lfc_refresh` (`HttpOnly`, `path=/api/customer/auth`, `7d` rotating with family replay detection), `lfc_csrf` (double-submit `X-CSRF-Token`).
  - Strictly rejected on every staff/owner/admin endpoint.
- **Owner / staff auth (`lf_*` cookies, `aud="loyaltyflow-staff"`):**
  - `lf_access` (`HttpOnly`, `15m`), `lf_refresh` (`HttpOnly`, `path=/api/auth`, `7d` rotating with family replay detection), `lf_csrf` (double-submit `X-CSRF-Token`).
  - Roles: `platform_admin`, `owner`, `manager`, `receptionist`, `staff`.
  - Strictly rejected on every `/api/customer/*` endpoint.

## Health & Public
- `GET /health` → `200 { status: "ok" }`
- `GET /ready` → `200` / `503` (checks PostgreSQL + Redis)
- `GET /api/public/default-salon` → `{ salon_id, name, timezone }`
- `GET /api/salons/:salonId/public` → salon metadata, `geofence_radius_meters`, `location_configured`, loyalty rules, `join_url`, `join_qr_data_url`
- `GET /api/salons/:salonId/display-qr` → ensures active 60-minute rotating QR window; returns `{ scan_url, qr_data_url, window_start, expires_at, rotation_minutes, total_rotation_seconds, seconds_until_rotation, location_configured, geofence_radius_meters }`
- `GET/POST /api/unsubscribe?token=<signed>` → email opt-out
- `POST /api/webhooks/opt-out` → HMAC-SHA256 verified `STOP` webhook (`X-LoyaltyFlow-Signature`)

## Service Menu
- `GET /api/public/salons/:salonId/menu` → active services (`price_minor` in paise), loyalty reward summary, latest public `updates`, and public `photos`
- `GET /api/public/salons/:salonId/menu-photos/:photoId` → sanitized JPEG menu photo when `show_on_menu=true`
- `GET /api/salons/:salonId/services` (any staff); `POST` to add, `PATCH .../:serviceId` to edit, `POST .../services/preset` to load samples, `POST .../services/import-photo` to convert menu photo (Gemini Vision / Tesseract OCR / text paste), `POST .../services/parse-text`, `POST .../services/bulk` (`owner` / `manager`)
- `PATCH /api/salons/:salonId/checkins/:visitId/service` → tag service on a stamped visit for treatment reminder scheduling
- `GET /api/salons/:salonId/updates`, `POST /api/salons/:salonId/updates` → publish salon updates to the customer site and email/SMS opted-in clients
- `POST /api/salons/:salonId/reminders/run` → trigger due haircut & treatment reminders immediately (email + SMS, STOP-suppressed)

## Customer Accounts (`/api/customer/*`)
- `POST /api/customer/auth/signup/request-code` → `{ salon_id, name, email, phone?, birthday?, ref?, terms_accepted, marketing_ok? }` (RL + 60s resend cooldown)
- `POST /api/customer/auth/login/request-code` → `{ salon_id, email }` (generic `200` to avoid enumeration; RL + resend cooldown)
- `POST /api/customer/auth/claim/request-code` → `{ token }` (legacy `/card#<token>` or raw token; emails OTP to registered address)
- `POST /api/customer/auth/verify-code` → `{ salon_id?, email?, token?, code, purpose? }` (max 5 attempts before lockout; grants `Bronze` badge on signup; sets `lfc_*` cookies)
- `POST /api/customer/auth/refresh` → rotates `customer_refresh_tokens`
- `POST /api/customer/auth/logout` → revokes refresh family, clears `lfc_*` cookies
- `GET /api/customer/auth/me` → logged-in customer summary
- `GET /api/customer/card` → stamps, permanent `badges[]`, progress, active rewards, history, referral link, cooldown
- `GET /api/customer/badges` → full badge shelf (`Bronze` 0, `Silver` 4, `Gold` 8, `VIP` 16) + progress to next tier
- `GET /api/customer/rewards` → active + past rewards (`available`, `redeemed`, `expired`, `voided`)
- `GET /api/customer/history` → chronological `stamp_ledger` rows
- `PATCH /api/customer/profile` → `{ name?, phone?, birthday? }` (CSRF required for cookies)
- `POST /api/customer/preferences` → `{ marketing_ok: boolean }` (append-only `consent_records`, suppresses queued messages)
- `POST /api/customer/reissue` → rotates opaque legacy member token preserving stamps, rewards, and badges
- `POST /api/customer/scan` (`Idempotency-Key` supported, RL) → `{ salon_id, qr_token, latitude, longitude, accuracy_meters? }`
  - `401` if not logged in, `410 qr_expired` if QR rotated/expired, `409 salon_location_not_set` if owner has not set lat/lng, `400 invalid_location` if missing GPS, `403 out_of_range` if distance `> geofence_radius_meters`, `409 cooldown_active` if within `cooldown_hours`.
  - Double scans on the same 60-min QR return `200 { already_stamped: true }` (1 stamp).

## Owner / Staff Portal (`/api/auth/*`, `/api/salons/:salonId/*`, `/api/admin/*`)
- `GET /api/auth/config`, `POST /api/auth/register`, `POST /api/auth/login`, `POST /api/auth/refresh`, `POST /api/auth/logout`, `GET /api/auth/me`, `POST /api/auth/change-password`
- `GET /api/salons/:salonId/checkins?date=&status=` → live check-in feed (`stamped`/`voided`, distance, badge, rewards unlocked, referral flag)
- `POST /api/salons/:salonId/checkins/:visitId/void` (`owner` / `platform_admin` only, `Idempotency-Key`) → `{ reason }` reverses stamp, dependent rewards, badges above new `lifetime_stamps` (always keeping `Bronze`), referral bonus, and logs immutable audit events
- `GET /api/salons/:salonId/overview` → KPIs, available & recently redeemed rewards, campaign emails
- `GET /api/salons/:salonId/customers?q=` → directory search (`CUST-...`, UUID, name, email, phone)
- `POST /api/salons/:salonId/customers/:customerId/reissue` / `opt-out`
- `POST /api/salons/:salonId/rewards/:rewardId/redeem` / `void` (`{ reason, restore? }`) and `POST /api/salons/:salonId/rewards/redeem-by-code`
- `GET /api/salons/:salonId/audit-logs?date=&event_type=`
- `GET /api/salons/:salonId/settings`, `PATCH /api/salons/:salonId/settings` (`latitude`, `longitude`, `geofence_radius_meters`, `timezone`, `cooldown_hours`, reward rules, email campaign settings)
- `GET /api/salons/:salonId/team`, `POST /api/salons/:salonId/staff`, `POST /api/salons/:salonId/staff/:staffId/deactivate`
- `GET/POST /api/admin/salons`, `POST /api/admin/salons/:salonId/staff` (`platform_admin` only)

## Removed Legacy Endpoints (`404`)
`POST /api/checkins`, `GET /api/salons/:salonId/pending-visits`, `POST /api/salons/:salonId/visits/:visitId/approve`, `POST /api/salons/:salonId/visits/:visitId/reject`, `POST /api/salons/:salonId/scan`.
