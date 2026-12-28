# Domain Change Checklist

Use this checklist whenever moving LoyaltyFlow to new hostnames (e.g. custom domain instead of `*.onrender.com`).

## 1. DNS & TLS
- [ ] Add `CNAME` / `A` records for all 4 services (API, Customer, Owner, Host Admin).
- [ ] Confirm HTTPS TLS certificates are active on every domain before cutting over traffic.

## 2. Environment Variables (No Hardcoded URLs)
Update on **Render API service**:
- [ ] `PUBLIC_API_BASE_URL=https://api.yourdomain.com`
- [ ] `PUBLIC_CUSTOMER_BASE_URL=https://app.yourdomain.com`
- [ ] `PUBLIC_FRONTEND_BASE_URL=https://app.yourdomain.com`
- [ ] `PUBLIC_OWNER_BASE_URL=https://owner.yourdomain.com`
- [ ] `HOST_ADMIN_ORIGIN=https://admin.yourdomain.com`
- [ ] `FRONTEND_ORIGINS=https://app.yourdomain.com,https://owner.yourdomain.com` (no trailing slashes, no `*`)
- [ ] `COOKIE_SECURE=true` and confirm `COOKIE_DOMAIN` (leave unset for host-only cookies — recommended!).

Update on **Next.js services** (triggers rebuild):
- [ ] Customer: `API_PROXY_URL`, `NEXT_PUBLIC_OWNER_APP_URL`
- [ ] Owner: `API_PROXY_URL`, `NEXT_PUBLIC_CUSTOMER_APP_URL`
- [ ] Host Admin: `API_PROXY_URL`

## 3. CORS, Cookies & Redirects
- [ ] Set 301 redirects from old customer & owner hostnames to the new ones (keep old QR links working if any printed links exist!).
- [ ] Note on `loyaltyflow-landing.html`: update static hrefs if hosting that standalone HTML page.

## 4. QR Links & Reception Tablets
- [ ] Rotating 60-minute QRs automatically pick up `PUBLIC_CUSTOMER_BASE_URL` on the next refresh.
- [ ] Reception tablets using `/display?kiosk=...` must update their bookmarked hostname to the new owner domain (existing hashed kiosk tokens stay valid — no need to regenerate unless exposed!).
- [ ] Referral links (`PUBLIC_CUSTOMER_BASE_URL/join?salon=...&ref=...`) update automatically.

## 5. Webhooks & Email Sender Domain
- [ ] Update **Razorpay webhook URL** to `https://api.yourdomain.com/api/webhooks/razorpay` (same secret stays valid).
- [ ] Update any inbound **SMS STOP / opt-out webhook** URL to `https://api.yourdomain.com/api/webhooks/opt-out`.
- [ ] Verify SPF, DKIM, and DMARC records for your email sender domain in **Brevo / Amazon SES** and run a test email from **Host Admin → Email Provider**.

## 6. Who Must Log In Again?
Because HttpOnly session cookies (`lf_access`, `lfc_access`, `lfh_access`) are scoped strictly to each hostname:
- **Salon owners & staff**: **YES** — must sign in again on the new owner domain.
- **Customers**: **YES** — must sign in again with an email code on the new customer domain (cards, stamps, and badges stay intact!).
- **Host admin**: **YES** — must sign in again with password + authenticator 2FA code on the new admin domain.
- **Reception kiosk tablets**: **NO login needed**, just reopen the bookmarked `/display?kiosk=...` URL on the new owner domain.
