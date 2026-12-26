"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { customerFetch, fetchDefaultSalonId } from "../lib/api";
import { CustomerShell, Stamps } from "../lib/ui";

export default function HomePage() {
  const [salonId, setSalonId] = useState("");
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    fetchDefaultSalonId().then(setSalonId);
    customerFetch("/api/customer/auth/me", { skipRefresh: true })
      .then(() => {
        window.location.href = "/card";
      })
      .catch(() => {
        setChecking(false);
      });
  }, []);

  const joinHref = salonId ? `/join?salon=${encodeURIComponent(salonId)}` : "/join";
  const loginHref = salonId ? `/login?salon=${encodeURIComponent(salonId)}` : "/login";

  return (
    <CustomerShell title="LOYALTY" showNav={false}>
      <section className="card">
        <p className="eyebrow">Digital Stamp Card</p>
        <h2>Collect. Unlock. Enjoy.</h2>
        <p className="muted small" style={{ margin: "6px 0 0" }}>
          Point your phone camera at the salon QR to earn a stamp. No app install needed.
        </p>
        <Stamps filled={5} total={8} />
        <p className="small" style={{ margin: "0 0 18px", color: "var(--text-warm)" }}>
          Bronze • Silver at 4 • Gold at 8 • VIP at 16
        </p>
        {checking ? (
          <p className="muted small">Checking your session…</p>
        ) : (
          <div style={{ display: "grid", gap: 10 }}>
            <Link className="button lg" href={joinHref}>
              Create account
            </Link>
            <Link className="button secondary lg" href={loginHref}>
              Log in
            </Link>
          </div>
        )}
      </section>
    </CustomerShell>
  );
}
