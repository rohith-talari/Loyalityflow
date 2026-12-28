"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AdminApiError, adminFetch } from "../../lib/api";

type HealthRes = {
  database_ok: boolean;
  redis_ok: boolean;
  stats: {
    alembic_version: string;
    salons_total: number;
    salons_active: number;
    queued_messages: number;
    sending_messages: number;
    failed_messages: number;
    sent_today_email: number;
    sent_today_sms: number;
    email_daily_cap: number;
    sms_daily_cap: number;
  };
  active_email_provider: string;
  active_email_sender: string;
  audit_retention_days: number;
  last_backup_at: string | null;
  last_backup_status: string;
  env_keys_present: {
    brevo_api_key: boolean;
    aws_ses_credentials: boolean;
    razorpay_keys: boolean;
    vapid_push_keys?: boolean;
  };
  server_time: string;
};

export default function HostSystemHealthPage() {
  const [data, setData] = useState<HealthRes | null>(null);
  const [retentionDays, setRetentionDays] = useState(365);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const res = await adminFetch<HealthRes>("/api/host-admin/system-health");
      setData(res);
      setRetentionDays(res.audit_retention_days || 365);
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

  async function saveRetention(e: FormEvent) {
    e.preventDefault();
    if (!confirmed) {
      setNotice("Tick confirmation first.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await adminFetch("/api/host-admin/retention", {
        method: "PATCH",
        body: { audit_retention_days: Number(retentionDays), reason: reason.trim(), confirmed: true },
      });
      setReason("");
      setConfirmed(false);
      setNotice("Log retention policy updated.");
      await load();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 960, margin: "0 auto", padding: 16 }}>
      <p style={{ marginTop: 0 }}>
        <Link href="/" style={{ color: "var(--muted)", fontSize: 13 }}>← Back to salons</Link>
      </p>
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 14 }}>
        <h1 style={{ margin: 0, fontSize: 26 }}>System Health &amp; Data Protection</h1>
        <button type="button" className="btn secondary" onClick={() => void load()}>Refresh</button>
      </div>

      {notice && <p role="status" className="card" style={{ marginBottom: 14, fontSize: 13 }}>{notice}</p>}

      {data && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 10, marginBottom: 16 }}>
            <div className="card">
              <div style={{ fontSize: 20, fontWeight: 800, color: data.database_ok ? "#6ee7b7" : "#fca5a5" }}>
                {data.database_ok ? "OK" : "DOWN"}
              </div>
              <div style={{ fontSize: 11, color: "var(--muted)" }}>DATABASE</div>
            </div>
            <div className="card">
              <div style={{ fontSize: 20, fontWeight: 800, color: data.redis_ok ? "#6ee7b7" : "#fca5a5" }}>
                {data.redis_ok ? "OK" : "DOWN"}
              </div>
              <div style={{ fontSize: 11, color: "var(--muted)" }}>REDIS</div>
            </div>
            <div className="card">
              <div style={{ fontSize: 14, fontWeight: 700, wordBreak: "break-word" }}>{data.stats.alembic_version}</div>
              <div style={{ fontSize: 11, color: "var(--muted)" }}>SCHEMA VERSION</div>
            </div>
            <div className="card">
              <div style={{ fontSize: 20, fontWeight: 800 }}>{data.stats.salons_active}/{data.stats.salons_total}</div>
              <div style={{ fontSize: 11, color: "var(--muted)" }}>ACTIVE SALONS</div>
            </div>
          </div>

          <section className="card" style={{ marginBottom: 16, fontSize: 13 }}>
            <h2 style={{ margin: "0 0 8px", fontSize: 18 }}>Queues &amp; Providers</h2>
            <p style={{ margin: "0 0 6px" }}>
              Active email: <strong>{data.active_email_provider.toUpperCase()}</strong> ({data.active_email_sender || "—"}) ·{" "}
              <Link href="/email" style={{ color: "#93c5fd" }}>Manage email provider →</Link>
            </p>
            <p style={{ margin: "0 0 6px", color: "var(--muted)" }}>
              Messages: <strong>{data.stats.queued_messages}</strong> queued · <strong>{data.stats.sending_messages}</strong> sending · <strong>{data.stats.failed_messages}</strong> failed
            </p>
            <p style={{ margin: 0, color: "var(--muted)" }}>
              Sent today: {data.stats.sent_today_email}/{data.stats.email_daily_cap} email · {data.stats.sent_today_sms}/{data.stats.sms_daily_cap} SMS
            </p>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap", marginTop: 10 }}>
              <span className="pill">Brevo Key: {data.env_keys_present.brevo_api_key ? "SET" : "MISSING"}</span>
              <span className="pill">AWS SES Keys: {data.env_keys_present.aws_ses_credentials ? "SET" : "MISSING"}</span>
              <span className="pill">Razorpay Keys: {data.env_keys_present.razorpay_keys ? "SET" : "MISSING"}</span>
              <span className="pill">VAPID Push Keys: {data.env_keys_present.vapid_push_keys ? "SET" : "MISSING"}</span>
            </div>
          </section>

          <section className="card" style={{ marginBottom: 16, fontSize: 13 }}>
            <h2 style={{ margin: "0 0 8px", fontSize: 18 }}>Backups &amp; Database Switching</h2>
            <p style={{ margin: "0 0 6px", color: "var(--muted)" }}>
              Last recorded backup: <strong>{data.last_backup_at ? new Date(data.last_backup_at).toLocaleString() : "Not recorded yet"}</strong> {data.last_backup_status ? `(${data.last_backup_status})` : ""}
            </p>
            <p style={{ margin: 0, color: "var(--muted)" }}>
              Database switching is intentionally a deliberate terminal procedure (never a web button) using <code>backend/scripts/db_backup.py</code>, <code>db_restore_test.py</code>, and <code>db_verify.py</code>. See <code>docs/HOST_RUNBOOK.md</code>.
            </p>
          </section>

          <form className="card" onSubmit={saveRetention} style={{ display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Log Retention Policy</h2>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Keep owner activity logs for (days, 30–3650)
              <input className="field" type="number" min={30} max={3650} value={retentionDays} onChange={(e) => setRetentionDays(Number(e.target.value) || 365)} style={{ marginTop: 4 }} />
            </label>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Reason (required)
              <input className="field" required minLength={3} maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Annual compliance policy" style={{ marginTop: 4 }} />
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              I confirm updating log retention policy (logs are never auto-deleted without archiving first).
            </label>
            <button className="btn" disabled={busy}>{busy ? "Saving…" : "Update retention"}</button>
          </form>
        </>
      )}
    </main>
  );
}
