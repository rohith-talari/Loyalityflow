"use client";
import { FormEvent, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../../lib/api";
import { COMMON_TIMEZONES, OwnerShell } from "../../lib/ui";

export default function SignupPage() {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    ownerFetch<{ public_signup_enabled: boolean }>("/api/auth/config", { skipRefresh: true })
      .then((c) => setAllowed(c.public_signup_enabled))
      .catch(() => setAllowed(false));
  }, []);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const body = Object.fromEntries(new FormData(e.currentTarget));
    try {
      const d = await ownerFetch<{ salon_id: string | null }>("/api/auth/register", { skipRefresh: true, body });
      window.location.href = d.salon_id ? `/settings?salonId=${encodeURIComponent(d.salon_id)}` : "/dashboard";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="SIGN UP" showNav={false}>
      <p className="eyebrow">New Lounge</p>
      <h1 className="title">
        Register your <em>salon.</em>
      </h1>
      {allowed === false && (
        <p className="toast error" role="alert">
          Public salon registration is disabled on this server. Ask a platform administrator to provision your salon.
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {allowed !== false && (
        <form className="panel" onSubmit={submit}>
          <label htmlFor="s-name">
            Salon name
            <input id="s-name" className="field" name="salon_name" maxLength={160} required placeholder="Sharp Studio" />
          </label>
          <label htmlFor="s-owner">
            Your name
            <input id="s-owner" className="field" name="full_name" maxLength={160} defaultValue="Owner" />
          </label>
          <label htmlFor="s-tz">
            IANA timezone
            <input id="s-tz" className="field mono" name="timezone" list="tz-list" defaultValue="Asia/Kolkata" required />
            <datalist id="tz-list">
              {COMMON_TIMEZONES.map((tz) => (
                <option key={tz} value={tz} />
              ))}
            </datalist>
          </label>
          <label htmlFor="s-email">
            Owner email
            <input id="s-email" className="field" name="email" type="email" required autoComplete="email" />
          </label>
          <label htmlFor="s-pass">
            Password (10+ characters)
            <input id="s-pass" className="field" name="password" type="password" minLength={10} required autoComplete="new-password" />
          </label>
          <button className="button lg" disabled={busy}>
            {busy ? "Creating salon…" : "Create salon account"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            Already have an account? <Link href="/login">Sign in</Link>
          </p>
        </form>
      )}
    </OwnerShell>
  );
}
