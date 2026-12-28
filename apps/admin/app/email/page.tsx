"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AdminApiError, adminFetch } from "../../lib/api";

type EmailSettingsRes = {
  settings: {
    email_provider: string;
    email_from: string;
    email_from_name: string;
    ses_region: string;
    email_test_ok_at: string | null;
    email_test_provider: string;
    email_test_sender: string;
    email_test_recipient_masked: string;
  };
  active_provider: string;
  active_from_email: string;
  env_keys_present: {
    brevo_api_key: boolean;
    aws_access_key_id: boolean;
    aws_secret_access_key: boolean;
    smtp_host: boolean;
  };
  global_email_quota: {
    daily_cap: number;
    otp_reserved: number;
    transactional_sent: number;
    marketing_sent: number;
    marketing_remaining: number;
  };
  global_sms_quota: {
    daily_cap: number;
    otp_reserved: number;
    transactional_sent: number;
    marketing_sent: number;
    marketing_remaining: number;
  };
};

export default function HostEmailProviderPage() {
  const [data, setData] = useState<EmailSettingsRes | null>(null);
  const [provider, setProvider] = useState<"brevo" | "ses" | "smtp">("brevo");
  const [fromEmail, setFromEmail] = useState("");
  const [fromName, setFromName] = useState("LoyaltyFlow");
  const [sesRegion, setSesRegion] = useState("ap-south-1");
  const [testTo, setTestTo] = useState("");
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await adminFetch<EmailSettingsRes>("/api/host-admin/email-settings");
      setData(res);
      const cur = (res.active_provider === "ses" || res.active_provider === "smtp" ? res.active_provider : "brevo") as "brevo" | "ses" | "smtp";
      setProvider(cur);
      setFromEmail(res.active_from_email || "");
      setFromName(res.settings.email_from_name || "LoyaltyFlow");
      setSesRegion(res.settings.ses_region || "ap-south-1");
    } catch (e) {
      if (e instanceof AdminApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setNotice((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function sendTest(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setNotice("");
    try {
      await adminFetch("/api/host-admin/email-settings/test", {
        method: "POST",
        body: { provider, from_email: fromEmail.trim(), from_name: fromName.trim(), ses_region: sesRegion.trim(), test_to: testTo.trim() },
      });
      setNotice(`Test email passed via ${provider.toUpperCase()}. You can now confirm and switch.`);
      await load();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function switchProvider(e: FormEvent) {
    e.preventDefault();
    if (!confirmed) {
      setNotice("Tick the confirmation box before switching.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await adminFetch("/api/host-admin/email-settings/switch", {
        method: "POST",
        body: {
          provider,
          from_email: fromEmail.trim(),
          from_name: fromName.trim(),
          ses_region: sesRegion.trim(),
          reason: reason.trim(),
          confirmed: true,
        },
      });
      setReason("");
      setConfirmed(false);
      setNotice(`Switched active email provider to ${provider.toUpperCase()}. Queued emails stay intact.`);
      await load();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const testMatches =
    data?.settings.email_test_ok_at &&
    data.settings.email_test_provider === provider &&
    data.settings.email_test_sender.toLowerCase() === fromEmail.trim().toLowerCase();

  return (
    <main style={{ maxWidth: 880, margin: "0 auto", padding: 16 }}>
      <p style={{ marginTop: 0 }}>
        <Link href="/" style={{ color: "var(--muted)", fontSize: 13 }}>← Back to salons</Link>
      </p>
      <h1 style={{ margin: "0 0 6px", fontSize: 26 }}>Email Provider (One-time codes only)</h1>
      <p style={{ margin: "0 0 16px", fontSize: 13, color: "var(--muted)" }}>
        Email is strictly reserved for one-time verification &amp; login codes (owner, customer, host). Salon updates and reminders use in-app notifications. API keys stay in environment variables only.
      </p>

      {notice && <p role="status" className="card" style={{ marginBottom: 14, fontSize: 13 }}>{notice}</p>}

      {data && (
        <>
          <section className="card" style={{ marginBottom: 16, fontSize: 13 }}>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center" }}>
              <strong>Active:</strong>
              <span className="pill active">{data.active_provider.toUpperCase()}</span>
              <span style={{ color: "var(--muted)" }}>{data.active_from_email || "Sender not set"}</span>
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
              <span className="pill">BREVO_API_KEY: {data.env_keys_present.brevo_api_key ? "SET" : "MISSING"}</span>
              <span className="pill">AWS_ACCESS_KEY_ID: {data.env_keys_present.aws_access_key_id ? "SET" : "MISSING"}</span>
              <span className="pill">AWS_SECRET_ACCESS_KEY: {data.env_keys_present.aws_secret_access_key ? "SET" : "MISSING"}</span>
              <span className="pill">SMTP_HOST: {data.env_keys_present.smtp_host ? "SET" : "MISSING"}</span>
            </div>
            <p style={{ margin: "10px 0 0", color: "var(--muted)", fontSize: 12 }}>
              One-time codes sent today: <strong>{data.global_email_quota.transactional_sent}/{data.global_email_quota.daily_cap}</strong> · Remaining daily code quota: <strong>{Math.max(0, data.global_email_quota.daily_cap - (data.global_email_quota.transactional_sent + data.global_email_quota.marketing_sent))}</strong> · SMS today: {data.global_sms_quota.marketing_sent + data.global_sms_quota.transactional_sent}/{data.global_sms_quota.daily_cap}
            </p>
          </section>

          <form className="card" onSubmit={sendTest} style={{ marginBottom: 16, display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Step 1 — Configure &amp; Send Test Email</h2>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 8 }}>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Provider
                <select className="field" value={provider} onChange={(e) => setProvider(e.target.value as typeof provider)} style={{ marginTop: 4 }}>
                  <option value="brevo">Brevo (HTTPS API)</option>
                  <option value="ses">Amazon SES (HTTPS SigV4)</option>
                  <option value="smtp">SMTP Fallback</option>
                </select>
              </label>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                From name
                <input className="field" value={fromName} onChange={(e) => setFromName(e.target.value)} style={{ marginTop: 4 }} />
              </label>
              {provider === "ses" && (
                <label style={{ fontSize: 12, color: "var(--muted)" }}>
                  AWS SES Region
                  <input className="field" value={sesRegion} onChange={(e) => setSesRegion(e.target.value)} placeholder="ap-south-1" style={{ marginTop: 4 }} />
                </label>
              )}
            </div>
            <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(220px, 1fr))", gap: 8 }}>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Verified sender email
                <input className="field" type="email" required value={fromEmail} onChange={(e) => setFromEmail(e.target.value)} style={{ marginTop: 4 }} />
              </label>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Send test to
                <input className="field" type="email" required value={testTo} onChange={(e) => setTestTo(e.target.value)} placeholder="you@yourdomain.com" style={{ marginTop: 4 }} />
              </label>
            </div>
            <button className="btn secondary" disabled={busy}>
              {busy ? "Sending…" : "Send test email"}
            </button>
            {data.settings.email_test_ok_at && (
              <p style={{ margin: 0, fontSize: 12, color: "var(--muted)" }}>
                Last passing test: <strong>{data.settings.email_test_provider.toUpperCase()}</strong> ({data.settings.email_test_sender}) → {data.settings.email_test_recipient_masked} at {new Date(data.settings.email_test_ok_at).toLocaleString()}
              </p>
            )}
          </form>

          <form className="card" onSubmit={switchProvider} style={{ display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Step 2 — Confirm &amp; Switch Provider</h2>
            <p style={{ margin: 0, fontSize: 12, color: testMatches ? "#6ee7b7" : "var(--muted)" }}>
              {testMatches
                ? "Test passed for this exact provider and sender."
                : "Pass Step 1 for this exact provider and sender before switching."}
            </p>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Reason (required for audit log)
              <input className="field" required minLength={3} maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Moving to Amazon SES for higher volume" style={{ marginTop: 4 }} />
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              I confirm switching live email sending to <strong>{provider.toUpperCase()}</strong>.
            </label>
            <button className="btn" disabled={busy || !testMatches}>
              {busy ? "Switching…" : `Switch to ${provider.toUpperCase()}`}
            </button>
          </form>
        </>
      )}
    </main>
  );
}
