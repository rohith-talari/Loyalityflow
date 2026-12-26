"use client";
import { FormEvent, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../../lib/api";
import { OwnerShell } from "../../lib/ui";

export default function LoginPage() {
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const body = Object.fromEntries(new FormData(e.currentTarget));
    try {
      const d = await ownerFetch<{ salon_id: string | null }>("/api/auth/login", { skipRefresh: true, body });
      const nextParam = new URLSearchParams(window.location.search).get("next");
      if (nextParam && nextParam.startsWith("/")) {
        window.location.href = nextParam;
      } else if (d.salon_id) {
        window.location.href = `/dashboard?salonId=${encodeURIComponent(d.salon_id)}`;
      } else {
        window.location.href = "/settings";
      }
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="SIGN IN" showNav={false}>
      <p className="eyebrow">Authorized Access</p>
      <h1 className="title">
        Owner &amp; staff <em>sign in.</em>
      </h1>
      <p className="subtitle">Protected with HttpOnly JWT cookies, rotating refresh tokens, and CSRF validation.</p>

      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}

      <form className="panel" onSubmit={submit}>
        <label htmlFor="o-email">
          Email
          <input id="o-email" className="field" name="email" type="email" required autoComplete="email" />
        </label>
        <label htmlFor="o-pass">
          Password
          <input
            id="o-pass"
            className="field"
            name="password"
            type="password"
            minLength={10}
            required
            autoComplete="current-password"
          />
        </label>
        <button className="button lg" disabled={busy}>
          {busy ? "Signing in…" : "Sign in"}
        </button>
        <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
          New salon? <Link href="/signup">Register here</Link>
        </p>
      </form>
    </OwnerShell>
  );
}
