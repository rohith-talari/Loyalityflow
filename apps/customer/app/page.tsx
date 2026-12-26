"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { customerFetch } from "../lib/api";
import { CustomerShell, Stamps } from "../lib/ui";

export default function HomePage() {
  const [checking, setChecking] = useState(true);

  useEffect(() => {
    customerFetch<{ customer: object | null; salons?: object[] }>("/api/customer/auth/me", { skipRefresh: true })
      .then((res) => {
        window.location.href = res.customer ? "/card" : "/my-salons";
      })
      .catch(() => {
        setChecking(false);
      });
  }, []);

  return (
    <CustomerShell title="LOYALTY" showNav={false}>
      <section className="card">
        <p className="eyebrow">Digital Stamp Card</p>
        <h2>Collect. Unlock. Enjoy.</h2>
        <p className="muted small" style={{ margin: "6px 0 0" }}>
          Point your phone camera at your salon&apos;s QR code to join and earn a stamp. No app install needed.
        </p>
        <Stamps filled={5} total={8} />
        <p className="small" style={{ margin: "0 0 18px", color: "var(--text-warm)" }}>
          Bronze • Silver at 4 • Gold at 8 • VIP at 16
        </p>
        {checking ? (
          <p className="muted small">Checking your session…</p>
        ) : (
          <div style={{ display: "grid", gap: 10 }}>
            <Link className="button lg" href="/login">
              Log in to My Salons
            </Link>
            <p className="muted small" style={{ margin: "6px 0 0" }}>
              New customer? Scan the QR at your salon&apos;s counter to create your card.
            </p>
          </div>
        )}
      </section>
    </CustomerShell>
  );
}
