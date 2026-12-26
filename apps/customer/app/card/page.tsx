"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch } from "../../lib/api";
import { BadgeItem, CustomerShell, LoadingPanel, Stamps, badgePillClass, formatLocalDateTime } from "../../lib/ui";

type CardData = {
  customer_id: string;
  member_code: string;
  salon_id: string;
  salon: string;
  timezone: string;
  name: string;
  stamps: number;
  lifetime_stamps: number;
  required: number;
  reward: string;
  referral_bonus_stamps: number;
  referral_url: string | null;
  referral_count: number;
  loyalty_badge: string;
  badge_display: string;
  reward_ready: boolean;
  badges: BadgeItem[];
  next_badge: string | null;
  stamps_to_next_badge: number;
  badge_progress_pct: number;
  next_eligible_at: string | null;
  public_updates?: { id: string; title: string; body: string; created_at: string }[];
};

export default function CardPage() {
  const [card, setCard] = useState<CardData | null>(null);
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(true);
  const [legacyToken, setLegacyToken] = useState("");
  const [copied, setCopied] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const d = await customerFetch<CardData>("/api/customer/card");
      setCard(d);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        const hashTok = window.location.hash.slice(1).trim();
        if (hashTok) {
          setLegacyToken(hashTok);
          setLoading(false);
          return;
        }
        try {
          const me = await customerFetch<{ account: object | null }>("/api/customer/auth/me", { skipRefresh: true });
          if (me.account) {
            window.location.href = "/my-salons";
            return;
          }
        } catch {}
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  if (legacyToken && !card) {
    return (
      <CustomerShell title="CLAIM CARD" showNav={false}>
        <section className="panel">
          <p className="eyebrow">Legacy Card Detected</p>
          <h1 className="title" style={{ fontSize: 34 }}>
            Claim your <em>account.</em>
          </h1>
          <p className="subtitle">
            We&apos;ve moved to secure email sign-in. Verify your registered email to keep all your stamps, rewards, and
            badges.
          </p>
          <Link className="button lg" href={`/login?claimToken=${encodeURIComponent(legacyToken)}`}>
            Claim this card via email OTP
          </Link>
        </section>
      </CustomerShell>
    );
  }

  return (
    <CustomerShell title="CARD" brandName={card?.salon}>
      {loading && !card && <LoadingPanel text="Loading your stamp card…" />}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {card && (
        <>
          <section className="card">
            <p className="eyebrow">{card.salon}</p>
            <h2>{card.name}</h2>
            <div className="row" style={{ justifyContent: "center", gap: 8, margin: "8px 0 4px" }}>
              <span className="pill mono">{card.member_code}</span>
              <span className={badgePillClass(card.loyalty_badge, card.reward_ready)}>★ {card.badge_display}</span>
            </div>
            <Stamps filled={card.stamps} total={card.required} />
            <p style={{ margin: "0 0 6px" }}>
              {card.reward_ready
                ? `Reward ready: ${card.reward}`
                : `${Math.max(0, card.required - card.stamps)} more stamp${card.required - card.stamps === 1 ? "" : "s"} to ${card.reward}`}
            </p>
            {card.next_eligible_at && (
              <p className="pill" style={{ marginTop: 8 }}>
                Next stamp after {formatLocalDateTime(card.next_eligible_at, card.timezone)}
              </p>
            )}
            <p className="muted small" style={{ margin: "16px 0 0" }}>
              To collect a stamp, scan the salon QR with your phone camera.
            </p>
          </section>

          <section className="panel">
            <div className="row between">
              <h2 style={{ margin: 0, fontSize: 24 }}>Badge progress</h2>
              <Link href="/badges" className="small" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>
                View shelf →
              </Link>
            </div>
            <p className="muted small" style={{ margin: "4px 0 0" }}>
              {card.next_badge
                ? `${card.lifetime_stamps} lifetime stamp(s) • ${card.stamps_to_next_badge} more to ${card.next_badge}`
                : `${card.lifetime_stamps} lifetime stamp(s) • Top VIP badge unlocked`}
            </p>
            <div
              className="progress-track"
              role="progressbar"
              aria-valuenow={card.badge_progress_pct}
              aria-valuemin={0}
              aria-valuemax={100}
            >
              <div className="progress-fill" style={{ width: `${card.badge_progress_pct}%` }} />
            </div>
            <div className="row between" style={{ marginTop: 10 }}>
              <Link href="/history" className="button secondary" style={{ flex: 1, whiteSpace: "nowrap" }}>
                History
              </Link>
              <Link href="/my-salons" className="button secondary" style={{ flex: 1, whiteSpace: "nowrap" }}>
                My Salons
              </Link>
            </div>
          </section>

          {card.public_updates && card.public_updates.length > 0 && (
            <section className="panel" aria-label="Salon updates">
              <div className="row between" style={{ marginBottom: 4 }}>
                <h2 style={{ margin: 0, fontSize: 24 }}>Salon updates</h2>
                <Link href={`/menu?salon=${encodeURIComponent(card.salon_id)}`} className="small">
                  Menu →
                </Link>
              </div>
              {card.public_updates.slice(0, 2).map((u) => (
                <div className="item" key={u.id} style={{ display: "block" }}>
                  <strong>{u.title}</strong>
                  <p className="muted small" style={{ margin: "4px 0 0" }}>
                    {u.body}
                  </p>
                </div>
              ))}
            </section>
          )}

          {card.referral_url && (
            <section className="panel">
              <h2 style={{ fontSize: 24 }}>Bring a friend</h2>
              <p className="muted small" style={{ marginTop: 0 }}>
                Earn <strong>{card.referral_bonus_stamps}</strong> bonus stamp when a friend completes their first scan.
                ({card.referral_count} completed)
              </p>
              <button
                type="button"
                className="button secondary lg"
                onClick={() =>
                  navigator.clipboard.writeText(card.referral_url!).then(() => {
                    setCopied(true);
                    setTimeout(() => setCopied(false), 2500);
                  })
                }
              >
                {copied ? "Invite link copied" : "Copy invite link"}
              </button>
            </section>
          )}
        </>
      )}
    </CustomerShell>
  );
}
