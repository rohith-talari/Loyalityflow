"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../lib/api";
import { OwnerShell } from "../lib/ui";

const CUSTOMER_APP_URL = (process.env.NEXT_PUBLIC_CUSTOMER_APP_URL || "https://loyalityflow-customer.onrender.com").replace(/\/$/, "");

export default function OwnerHomePage() {
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    ownerFetch<{ user: { salon_id: string | null } }>("/api/auth/me", { skipRefresh: true })
      .then((res) => {
        window.location.href = res.user.salon_id
          ? `/dashboard?salonId=${encodeURIComponent(res.user.salon_id)}`
          : "/dashboard";
      })
      .catch(() => setChecking(false));
  }, []);

  return (
    <OwnerShell title="OWNER" showNav={false} wide>
      <div className="lf-owner-landing">
        <section className="lf-owner-hero" aria-labelledby="lf-owner-hero-title">
          <div style={{ display: "grid", gap: 12 }}>
            <p className="eyebrow" style={{ margin: 0 }}>
              For Salon Owners &amp; Teams
            </p>
            <h1 id="lf-owner-hero-title" className="lf-owner-title">
              Repeat visits, menus &amp; updates — <em>in one scan.</em>
            </h1>
            <p className="subtitle" style={{ margin: 0, maxWidth: 640 }}>
              Replace lost paper punch cards with a 60-minute rotating counter QR, automatic customer stamps, menu photo
              import, and Brevo email updates. Every salon&apos;s data stays strictly isolated in PostgreSQL.
            </p>
          </div>

          <div className="lf-owner-actions">
            <Link className="button lg" href="/signup">
              Register a new salon
            </Link>
            <Link className="button secondary lg" href="/login">
              Sign in
            </Link>
          </div>
          {checking && (
            <p className="muted small" style={{ margin: "-8px 0 0" }}>
              Checking session…
            </p>
          )}

          <div className="lf-metric-strip">
            <div>
              <p className="lf-metric-val">60 Min QR</p>
              <p className="lf-metric-label">Geofenced + 20h cooldown</p>
            </div>
            <div>
              <p className="lf-metric-val">3 Ref = 1</p>
              <p className="lf-metric-label">Badge per 3 friend visits</p>
            </div>
            <div>
              <p className="lf-metric-val">Strict RLS</p>
              <p className="lf-metric-label">Tenant isolation</p>
            </div>
          </div>
        </section>

        <section aria-labelledby="lf-caps-heading">
          <p className="eyebrow" style={{ marginBottom: 4 }}>
            Built Into Your Portal
          </p>
          <h2 id="lf-caps-heading" className="title" style={{ marginBottom: 14 }}>
            Everything behind the <em>front desk.</em>
          </h2>
          <div className="lf-cap-grid">
            <article className="lf-cap-card">
              <span className="lf-cap-tag">Check-In &amp; Kiosk</span>
              <h2>Rotating counter QR</h2>
              <p>Full-screen display with live countdown and auto-refresh, plus a revocable kiosk link for reception tablets.</p>
            </article>
            <article className="lf-cap-card">
              <span className="lf-cap-tag">Service Menu</span>
              <h2>Photo-to-menu import</h2>
              <p>Upload a JPG, PNG, or WebP price list to convert via Gemini Vision or Tesseract OCR, then edit, hide, or feature items.</p>
            </article>
            <article className="lf-cap-card">
              <span className="lf-cap-tag">Customer Outreach</span>
              <h2>Email updates &amp; reminders</h2>
              <p>Send to your opted-in clients with your salon email as Reply-To, one-click unsubscribe, and reserved OTP quota.</p>
            </article>
            <article className="lf-cap-card">
              <span className="lf-cap-tag">Security &amp; Audit</span>
              <h2>Protected multi-salon access</h2>
              <p>Email OTP password reset, Remember Me with 10-day re-verification, and immutable visit logs with clean reversal.</p>
            </article>
          </div>
        </section>

        <section aria-labelledby="lf-ladder-heading">
          <p className="eyebrow" style={{ marginBottom: 4 }}>
            Customer Progression
          </p>
          <h2 id="lf-ladder-heading" className="title" style={{ marginBottom: 14 }}>
            Badges your clients <em>earn &amp; keep.</em>
          </h2>
          <div className="lf-ladder">
            <div className="lf-ladder-card bronze">
              <span className="lf-ladder-tier">Bronze</span>
              <span className="lf-ladder-req">On signup</span>
            </div>
            <div className="lf-ladder-card silver">
              <span className="lf-ladder-tier">Silver</span>
              <span className="lf-ladder-req">4 visits</span>
            </div>
            <div className="lf-ladder-card gold">
              <span className="lf-ladder-tier">Gold</span>
              <span className="lf-ladder-req">8 visits</span>
            </div>
            <div className="lf-ladder-card vip">
              <span className="lf-ladder-tier">VIP</span>
              <span className="lf-ladder-req">16 visits</span>
            </div>
          </div>
          <p className="muted small" style={{ margin: "10px 0 0" }}>
            Reward thresholds default to 8 stamps and can be adjusted per salon (2–50). Earned badges stay permanently even after redeeming.
          </p>
        </section>

        <footer className="lf-owner-footer">
          <span style={{ fontFamily: "var(--font-serif)", fontSize: 28, color: "var(--text-ivory)", lineHeight: 1 }}>
            LoyaltyFlow.
          </span>
          <div className="lf-owner-footer-links">
            <Link href="/login">Sign in</Link>
            <Link href="/signup">Register salon</Link>
            <Link href="/forgot-password">Reset password</Link>
            <a href={`${CUSTOMER_APP_URL}/login`}>Customer app ↗</a>
          </div>
        </footer>
      </div>
    </OwnerShell>
  );
}
