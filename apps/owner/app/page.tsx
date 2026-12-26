"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../lib/api";
import { OwnerShell } from "../lib/ui";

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
    <OwnerShell title="OWNER" showNav={false}>
      <section className="panel" style={{ textAlign: "center", padding: "32px 20px" }}>
        <p className="eyebrow">Salon Management</p>
        <h1 className="title">
          Owner &amp; staff <em>portal.</em>
        </h1>
        <p className="subtitle">Manage your 60-minute rotating QR screen, live check-in feed, customers, rewards, and geofence settings.</p>
        {checking ? (
          <p className="muted small">Checking session…</p>
        ) : (
          <div style={{ display: "grid", gap: 10 }}>
            <Link className="button lg" href="/login">
              Sign in
            </Link>
            <Link className="button secondary lg" href="/signup">
              Register a new salon
            </Link>
          </div>
        )}
      </section>
    </OwnerShell>
  );
}
