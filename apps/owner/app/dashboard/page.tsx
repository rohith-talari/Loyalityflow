"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerFetch, ownerLoginUrl, ownerLogout, resolveCurrentSlot, setTabSessionSlot } from "../../lib/api";
import { LoadingPanel, OwnerShell, formatLocalDateTime } from "../../lib/ui";

type MeResponse = {
  user: {
    email: string;
    role: string;
    salon_id: string | null;
    email_verified?: boolean;
    needs_email_verification?: boolean;
  };
  salons: { id: string; name: string; timezone: string }[];
};

type Overview = {
  salon: {
    id: string;
    name: string;
    timezone: string;
    cooldown_hours: number;
    geofence_radius_meters: number;
    location_configured: boolean;
    stamps_required: number;
    reward_name: string;
  };
  members: number | null;
  visits: number | null;
  repeat: number | null;
  rewards: { id: string }[];
};

type Checkin = {
  visit_id: string;
  customer_name: string;
  member_code: string;
  loyalty_badge: string;
  status: "stamped" | "voided";
  distance_meters: number | null;
  stamped_at: string;
};

type ReviewItem = {
  id: string;
  customer_name: string;
  member_code: string;
  reviewer_name: string;
  status: "pending" | "approved" | "rejected";
  stamps_awarded: number;
  submitted_at: string;
};

export default function DashboardPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [overview, setOverview] = useState<Overview | null>(null);
  const [recent, setRecent] = useState<Checkin[]>([]);
  const [reviews, setReviews] = useState<ReviewItem[]>([]);
  const [reviewMsg, setReviewMsg] = useState("");
  const [error, setError] = useState("");

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setMe(res);
        const isAdmin = res.user.role === "platform_admin";
        if (!isAdmin && req && res.user.salon_id !== req) {
          window.location.href = ownerLoginUrl(curNext, { add: true });
          return;
        }
        const chosen = isAdmin ? req || res.salons[0]?.id || "" : res.user.salon_id || "";
        if (!isAdmin && chosen) setTabSessionSlot(chosen);
        setSalonId(chosen);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const [ov, ci, rv] = await Promise.all([
        ownerFetch<Overview>(`/api/salons/${encodeURIComponent(salonId)}/overview`),
        ownerFetch<{ items: Checkin[] }>(`/api/salons/${encodeURIComponent(salonId)}/checkins`),
        ownerFetch<{ items: ReviewItem[] }>(`/api/salons/${encodeURIComponent(salonId)}/reviews`).catch(() => ({ items: [] })),
      ]);
      setOverview(ov);
      setRecent(ci.items.slice(0, 5));
      setReviews(rv.items || []);
      setError("");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId]);

  useEffect(() => {
    if (!salonId) return;
    void load();
    const id = setInterval(() => void load(), 10000);
    return () => clearInterval(id);
  }, [salonId, load]);

  const isAdminSession =
    typeof window !== "undefined" && new URLSearchParams(window.location.search).get("session") === "admin";
  const q = salonId
    ? `?salonId=${encodeURIComponent(salonId)}${isAdminSession ? "&session=admin" : ""}`
    : "";

  async function logout() {
    await ownerLogout(resolveCurrentSlot(), false);
    window.location.href = "/login";
  }

  return (
    <OwnerShell title="TODAY" brandName={overview?.salon.name} salonId={salonId}>
      <div className="row between" style={{ marginBottom: 10 }}>
        <div>
          <p className="eyebrow">Dashboard</p>
          <h1 className="title" style={{ margin: 0 }}>
            {overview?.salon.name ?? "Today"}
          </h1>
          <p className="muted small" style={{ margin: "4px 0 0" }}>
            {me?.user.email} ({me?.user.role})
          </p>
        </div>
        <div className="row" style={{ gap: 8, flexWrap: "wrap" }}>
          {me?.user.role === "platform_admin" && (
            <Link href="/salons" className="button secondary">
              All Salons
            </Link>
          )}
          <button type="button" className="button secondary" onClick={logout}>
            Log out
          </button>
        </div>
      </div>

      {me && me.salons.length > 1 && (
        <label>
          Active salon
          <select
            className="field"
            value={salonId}
            onChange={(e) => {
              setSalonId(e.target.value);
              window.history.replaceState({}, "", `/dashboard?salonId=${encodeURIComponent(e.target.value)}`);
            }}
          >
            {me.salons.map((s) => (
              <option key={s.id} value={s.id}>
                {s.name} ({s.timezone})
              </option>
            ))}
          </select>
        </label>
      )}

      {me?.user.needs_email_verification && (
        <p className="toast" role="status" style={{ borderColor: "var(--accent-amber)" }}>
          Please verify your salon email address. Your counter QR keeps working meanwhile.{" "}
          <Link href="/verify-email">Verify email →</Link>
        </p>
      )}

      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}

      {!overview && !error && <LoadingPanel text="Loading today's summary…" />}

      {overview && (
        <>
          {!overview.salon.location_configured && (
            <p className="toast error" role="alert">
              Salon location is not set yet. <Link href={`/settings${q}`}>Set location in Settings</Link> before customers
              can scan.
            </p>
          )}

          <div className="stats">
            <div className="stat-card">
              <b>{overview.members ?? "–"}</b>
              <span>Members</span>
            </div>
            <div className="stat-card">
              <b>{overview.visits ?? "–"}</b>
              <span>Visits (30d)</span>
            </div>
            <div className="stat-card">
              <b>{overview.repeat ?? "–"}</b>
              <span>Repeat</span>
            </div>
            <div className="stat-card">
              <b>{overview.rewards.length}</b>
              <span>Open Rewards</span>
            </div>
          </div>

          <div className="grid-2" style={{ marginBottom: 16 }}>
            <Link href={`/display${q}`} className="button lg">
              Open QR screen
            </Link>
            <Link href={`/feed${q}`} className="button secondary lg">
              Live check-in feed
            </Link>
          </div>
          <div style={{ marginBottom: 16 }}>
            <Link href={`/rewards${q}`} className="button secondary lg">
              Redeem / manage rewards ({overview.rewards.length})
            </Link>
          </div>

          {reviews.filter((r) => r.status === "pending").length > 0 && (
            <section className="panel" aria-label="Pending Google reviews">
              <h2 style={{ marginTop: 0 }}>Pending Google reviews</h2>
              <p className="muted small" style={{ marginTop: 0 }}>
                Check your Google Business Profile, then approve genuine reviews to award <strong>1/4 badge (+1 stamp)</strong>.
              </p>
              {reviewMsg && (
                <p className="toast ok" role="status">
                  {reviewMsg}
                </p>
              )}
              {reviews
                .filter((r) => r.status === "pending")
                .map((r) => (
                  <div className="item" key={r.id}>
                    <div>
                      <strong>{r.reviewer_name}</strong>{" "}
                      <span className="muted small">({r.customer_name} • {r.member_code})</span>
                      <div className="muted small">{formatLocalDateTime(r.submitted_at, overview.salon.timezone)}</div>
                    </div>
                    <div className="row" style={{ gap: 6 }}>
                      <button
                        type="button"
                        className="button"
                        onClick={async () => {
                          try {
                            await ownerFetch(
                              `/api/salons/${encodeURIComponent(salonId)}/reviews/${encodeURIComponent(r.id)}/approve`,
                              { body: {} }
                            );
                            setReviewMsg(`Approved ${r.reviewer_name} — awarded 1/4 badge (+1 stamp).`);
                            await load();
                          } catch (e) {
                            setError((e as Error).message);
                          }
                        }}
                      >
                        Approve (+1/4 badge)
                      </button>
                      <button
                        type="button"
                        className="button danger"
                        onClick={async () => {
                          try {
                            await ownerFetch(
                              `/api/salons/${encodeURIComponent(salonId)}/reviews/${encodeURIComponent(r.id)}/reject`,
                              { body: {} }
                            );
                            setReviewMsg(`Rejected review claim from ${r.reviewer_name}.`);
                            await load();
                          } catch (e) {
                            setError((e as Error).message);
                          }
                        }}
                      >
                        Reject
                      </button>
                    </div>
                  </div>
                ))}
            </section>
          )}

          <section className="panel">
            <div className="row between" style={{ marginBottom: 8 }}>
              <h2 style={{ margin: 0 }}>Recent check-ins</h2>
              <Link href={`/feed${q}`} className="small" style={{ minHeight: 44, display: "inline-flex", alignItems: "center" }}>
                View all →
              </Link>
            </div>
            {recent.length === 0 ? (
              <p className="muted small empty-state">No check-ins yet. Display the rotating QR at reception to begin.</p>
            ) : (
              recent.map((c) => (
                <div className="item" key={c.visit_id}>
                  <div>
                    <strong>{c.customer_name}</strong>{" "}
                    <span className="mono muted small">{c.member_code}</span>
                    <div className="muted small">
                      {formatLocalDateTime(c.stamped_at, overview.salon.timezone)}
                      {c.distance_meters !== null ? ` • ${c.distance_meters} m` : ""}
                    </div>
                  </div>
                  <div className="row" style={{ gap: 6 }}>
                    <span className="pill">{c.loyalty_badge}</span>
                    <span className={c.status === "voided" ? "pill warn" : "pill ok"}>{c.status}</span>
                  </div>
                </div>
              ))
            )}
          </section>
        </>
      )}
    </OwnerShell>
  );
}
