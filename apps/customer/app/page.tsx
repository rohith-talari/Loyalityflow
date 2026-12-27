"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { customerFetch } from "../lib/api";
import { CustomerShell } from "../lib/ui";

const OWNER_PORTAL_URL = `${(process.env.NEXT_PUBLIC_OWNER_APP_URL || "https://loyalityflow-owner.onrender.com").replace(/\/$/, "")}/signup`;

const TIERS = [
  {
    id: "bronze",
    label: "Bronze",
    metric: "Signup",
    sub: "On joining",
    detail: "Unlocked automatically the moment you verify your email and collect your first visit stamp at a salon.",
  },
  {
    id: "silver",
    label: "Silver",
    metric: "4 visits",
    sub: "4 lifetime stamps",
    detail: "Permanent milestone at 4 stamped visits — or complete it early when 3 friends you refer visit the same salon.",
  },
  {
    id: "gold",
    label: "Gold",
    metric: "8 visits",
    sub: "Default reward",
    detail: "Matches the default 8-stamp reward cycle (salons can customize 2–50 stamps). Redeeming never removes your badge.",
  },
  {
    id: "vip",
    label: "VIP",
    metric: "16 visits",
    sub: "Top permanent tier",
    detail: "Your highest permanent status at that salon, with separate progress, stamps, and service menus per salon.",
  },
] as const;

export default function HomePage() {
  const [checking, setChecking] = useState(true);
  const [selectedTier, setSelectedTier] = useState<(typeof TIERS)[number]["id"]>("silver");
  const [salonId, setSalonId] = useState("");
  const [referralCode, setReferralCode] = useState("");

  useEffect(() => {
    customerFetch<{ customer: object | null; salons?: object[] }>("/api/customer/auth/me", { skipRefresh: true })
      .then((res) => {
        window.location.href = res.customer ? "/card" : "/my-salons";
      })
      .catch(() => {
        setChecking(false);
      });
  }, []);

  const activeTier = TIERS.find((t) => t.id === selectedTier) ?? TIERS[0];

  function openSalonSignup(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const id = salonId.trim();
    if (!id) return;
    const params = new URLSearchParams({ salon: id });
    const ref = referralCode.trim().toUpperCase();
    if (ref) params.set("ref", ref);
    window.location.href = `/join?${params.toString()}`;
  }

  return (
    <CustomerShell title="LOYALTY" showNav={false} wide>
      <div className="lf-landing">
        <section className="lf-hero" aria-labelledby="lf-customer-hero-title">
          <div className="lf-hero-copy">
            <p className="eyebrow" style={{ margin: 0 }}>
              Digital Salon Stamp Card
            </p>
            <h1 id="lf-customer-hero-title" className="lf-hero-title">
              Scan once. Earn stamps. <em>Keep every badge.</em>
            </h1>
            <p className="subtitle" style={{ margin: 0 }}>
              Point your phone camera at your salon&apos;s counter QR to join and collect stamps automatically. No app
              install needed — one email unlocks all your joined salons.
            </p>
            <div className="lf-hero-actions">
              <Link className="button lg" href="/login">
                {checking ? "Open My Salons" : "Log in to My Salons"}
              </Link>
              <a className="button secondary lg" href="#how-it-works">
                How it works
              </a>
            </div>
            <p className="lf-hero-note">
              {checking ? "Checking your session…" : "New customer? Scan the 60-minute QR code at your salon's counter to start."}
            </p>
          </div>

          <div className="lf-deck-wrap" aria-hidden="true">
            <div className="lf-metal-card bronze lf-deck-card pos-bronze">
              <div className="lf-metal-top">
                <span className="lf-metal-brand">LoyaltyFlow</span>
                <span className="lf-metal-tier">Bronze</span>
              </div>
              <div className="lf-metal-bottom">
                <span className="lf-metal-chip" />
                <span className="lf-metal-metric">On signup</span>
              </div>
            </div>
            <div className="lf-metal-card silver lf-deck-card pos-silver">
              <div className="lf-metal-top">
                <span className="lf-metal-brand">LoyaltyFlow</span>
                <span className="lf-metal-tier">Silver</span>
              </div>
              <div className="lf-metal-bottom">
                <span className="lf-metal-chip" />
                <span className="lf-metal-metric">4 visits</span>
              </div>
            </div>
            <div className="lf-metal-card vip lf-deck-card pos-vip">
              <div className="lf-metal-top">
                <span className="lf-metal-brand">LoyaltyFlow</span>
                <span className="lf-metal-tier">VIP</span>
              </div>
              <div className="lf-metal-bottom">
                <span className="lf-metal-chip" />
                <span className="lf-metal-metric">16 visits</span>
              </div>
            </div>
          </div>
        </section>

        <section id="how-it-works" aria-labelledby="lf-steps-heading">
          <div className="lf-section-head">
            <p className="eyebrow" style={{ margin: 0 }}>
              Three Quick Steps
            </p>
            <h2 id="lf-steps-heading" className="lf-section-title">
              Built for a <em>ten-second</em> check-in.
            </h2>
          </div>
          <div className="lf-step-grid">
            <article className="lf-step-card">
              <span className="lf-step-num">Step 01</span>
              <h3>Scan counter QR</h3>
              <p>Open your normal camera app and scan the salon&apos;s live 60-minute rotating QR code.</p>
            </article>
            <article className="lf-step-card">
              <span className="lf-step-num">Step 02</span>
              <h3>Verify email once</h3>
              <p>New visitors verify with a 6-digit code. Returning members get stamped automatically (20h cooldown).</p>
            </article>
            <article className="lf-step-card">
              <span className="lf-step-num">Step 03</span>
              <h3>Claim &amp; refer</h3>
              <p>Unlock rewards with a staff-verified code, browse that salon&apos;s menu, and earn a badge per 3 friend visits.</p>
            </article>
          </div>
        </section>

        <section id="badges" aria-labelledby="lf-tiers-heading">
          <div className="lf-section-head">
            <p className="eyebrow" style={{ margin: 0 }}>
              Permanent Milestones
            </p>
            <h2 id="lf-tiers-heading" className="lf-section-title">
              Badges &amp; <em>tiers.</em>
            </h2>
          </div>
          <div className="lf-tier-grid" role="group" aria-label="LoyaltyFlow badge tiers">
            {TIERS.map((tier) => (
              <button
                key={tier.id}
                type="button"
                className="lf-tier-btn"
                aria-pressed={selectedTier === tier.id}
                onClick={() => setSelectedTier(tier.id)}
              >
                <span className={`lf-metal-card ${tier.id} lf-tier-mini`} aria-hidden="true">
                  <span className="lf-metal-brand">{tier.label}</span>
                  <span className="lf-metal-metric">{tier.metric}</span>
                </span>
                <span>
                  <span className="lf-tier-name" style={{ display: "block" }}>
                    {tier.label}
                  </span>
                  <span className="lf-tier-sub" style={{ display: "block" }}>
                    {tier.sub}
                  </span>
                </span>
              </button>
            ))}
          </div>
          <div className="lf-tier-detail" aria-live="polite">
            <p>
              <strong>{activeTier.label}:</strong> {activeTier.detail}
            </p>
          </div>
        </section>

        <section aria-label="Join with salon ID or invite link">
          <details className="lf-join-details">
            <summary>
              <span>Have a salon ID or friend&apos;s referral code?</span>
              <span aria-hidden="true">↓</span>
            </summary>
            <form onSubmit={openSalonSignup} style={{ display: "grid", gap: 12 }}>
              <p className="muted small" style={{ margin: 0 }}>
                Most customers join by scanning the counter QR. If a salon shared its ID directly, open its signup page below.
              </p>
              <div>
                <label htmlFor="lf-salon-id">Salon ID</label>
                <input
                  id="lf-salon-id"
                  type="text"
                  className="field mono"
                  placeholder="Paste salon UUID"
                  value={salonId}
                  onChange={(e) => setSalonId(e.target.value)}
                  required
                />
              </div>
              <div>
                <label htmlFor="lf-ref-code">Referral Code (Optional)</label>
                <input
                  id="lf-ref-code"
                  type="text"
                  className="field mono"
                  placeholder="ABCD1234"
                  maxLength={16}
                  value={referralCode}
                  onChange={(e) => setReferralCode(e.target.value.toUpperCase())}
                />
              </div>
              <button type="submit" className="button lg">
                Open Salon Signup
              </button>
            </form>
          </details>
        </section>

        <footer className="lf-footer">
          <span className="lf-footer-brand">LoyaltyFlow.</span>
          <div className="lf-footer-links">
            <Link href="/login">My Salons Login</Link>
            <a href="#how-it-works">How it works</a>
            <a href="#badges">Badges</a>
            <a href={OWNER_PORTAL_URL}>For salon owners ↗</a>
          </div>
          <p style={{ margin: 0, fontSize: 12 }}>
            Each salon&apos;s cards, stamps, badges, and menus stay strictly separate.
          </p>
        </footer>
      </div>
    </CustomerShell>
  );
}
