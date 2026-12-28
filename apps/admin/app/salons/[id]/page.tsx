"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AdminApiError, adminFetch, formatInr } from "../../../lib/api";

type Detail = {
  salon: {
    id: string;
    salon_code: string;
    name: string;
    owner_email: string;
    plan: string;
    status: string;
    expires_at: string | null;
    revoked_at: string | null;
    revoke_reason: string | null;
    paid_total_paise: number;
  };
  quotas?: {
    daily_email_limit: number;
    daily_sms_limit: number;
    email_sent_today: number;
    sms_sent_today: number;
  } | null;
  events: { id: string; event_type: string; actor_type: string; reason: string | null; created_at: string }[];
  payments: {
    id: string;
    razorpay_order_id: string;
    razorpay_payment_id: string | null;
    amount_paise: number;
    status: string;
    needs_review: boolean;
    error_code: string | null;
    created_at: string;
  }[];
};

export default function AdminSalonDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id || "";
  const [data, setData] = useState<Detail | null>(null);
  const [action, setAction] = useState<"grant" | "extend" | "revoke" | "restore">("extend");
  const [days, setDays] = useState(30);
  const [reason, setReason] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [emailLimit, setEmailLimit] = useState(100);
  const [smsLimit, setSmsLimit] = useState(50);
  const [quotaBusy, setQuotaBusy] = useState(false);

  const load = useCallback(async () => {
    if (!id) return;
    try {
      const detail = await adminFetch<Detail>(`/api/host-admin/salons/${encodeURIComponent(id)}`);
      setData(detail);
      if (detail.quotas) {
        setEmailLimit(detail.quotas.daily_email_limit);
        setSmsLimit(detail.quotas.daily_sms_limit);
      }
    } catch (e) {
      if (e instanceof AdminApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setNotice((e as Error).message);
    }
  }, [id]);

  useEffect(() => {
    void load();
  }, [load]);

  async function submitAction(e: FormEvent) {
    e.preventDefault();
    if (!confirmed) {
      setNotice("Tick the confirmation box before applying.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await adminFetch(`/api/host-admin/salons/${encodeURIComponent(id)}/subscription`, {
        method: "POST",
        body: { action, days: action === "revoke" ? undefined : Number(days), reason: reason.trim(), confirmed: true },
      });
      setReason("");
      setConfirmed(false);
      setNotice(`Applied "${action}" successfully.`);
      await load();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function saveQuotas(e: FormEvent) {
    e.preventDefault();
    setQuotaBusy(true);
    setNotice("");
    try {
      await adminFetch(`/api/host-admin/salons/${encodeURIComponent(id)}/quotas`, {
        method: "PATCH",
        body: { daily_email_limit: Math.max(0, Math.floor(emailLimit)), daily_sms_limit: Math.max(0, Math.floor(smsLimit)) },
      });
      setNotice("Updated daily email and SMS quotas.");
      await load();
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setQuotaBusy(false);
    }
  }

  return (
    <main style={{ maxWidth: 960, margin: "0 auto", padding: 16 }}>
      <p style={{ marginTop: 0 }}><Link href="/" style={{ color: "var(--muted)", fontSize: 13 }}>← Back to salons</Link></p>
      {notice && <p role="status" className="card" style={{ marginBottom: 14, fontSize: 13 }}>{notice}</p>}
      {data && (
        <>
          <section className="card" style={{ marginBottom: 16 }}>
            <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
              <h1 style={{ margin: 0, fontSize: 26 }}>{data.salon.name}</h1>
              <span className={`pill ${data.salon.status}`}>{data.salon.status}</span>
              <span className="pill">{data.salon.plan}</span>
            </div>
            <p style={{ color: "var(--muted)", fontSize: 13, margin: "6px 0 0" }}>
              {data.salon.salon_code} · Owner: {data.salon.owner_email || "—"} · Expires: {data.salon.expires_at ? new Date(data.salon.expires_at).toLocaleString() : "—"} · Total paid: {formatInr(data.salon.paid_total_paise)}
            </p>
            {data.salon.revoke_reason && (
              <p style={{ color: "#fca5a5", fontSize: 13, margin: "8px 0 0" }}>Revoke reason: {data.salon.revoke_reason}</p>
            )}
          </section>

          <form className="card" onSubmit={saveQuotas} style={{ marginBottom: 16, display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Daily Email &amp; SMS Quotas</h2>
            {data.quotas && (
              <p style={{ margin: 0, fontSize: 12, color: "var(--muted)" }}>
                Used today — Email: <strong>{data.quotas.email_sent_today}/{data.quotas.daily_email_limit}</strong> · SMS: <strong>{data.quotas.sms_sent_today}/{data.quotas.daily_sms_limit}</strong>
              </p>
            )}
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Daily email limit
                <input className="field" type="number" min={0} max={50000} value={emailLimit} onChange={(e) => setEmailLimit(Number(e.target.value) || 0)} style={{ marginTop: 4 }} />
              </label>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Daily SMS limit
                <input className="field" type="number" min={0} max={50000} value={smsLimit} onChange={(e) => setSmsLimit(Number(e.target.value) || 0)} style={{ marginTop: 4 }} />
              </label>
            </div>
            <p style={{ margin: 0, fontSize: 12, color: "var(--muted)" }}>
              Set to 0 to pause marketing sends without deleting customer data. Owners can view but cannot raise these limits.
            </p>
            <button className="btn" disabled={quotaBusy}>
              {quotaBusy ? "Saving…" : "Save quotas"}
            </button>
          </form>

          <form className="card" onSubmit={submitAction} style={{ marginBottom: 16, display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>Subscription Controls</h2>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
              <label style={{ fontSize: 12, color: "var(--muted)" }}>
                Action
                <select className="field" value={action} onChange={(e) => setAction(e.target.value as typeof action)} style={{ marginTop: 4 }}>
                  <option value="grant">Grant Premium</option>
                  <option value="extend">Extend Premium</option>
                  <option value="revoke">Revoke Immediately</option>
                  <option value="restore">Restore Revoked Salon</option>
                </select>
              </label>
              {action !== "revoke" && (
                <label style={{ fontSize: 12, color: "var(--muted)" }}>
                  Days
                  <input className="field" type="number" min={1} max={3650} value={days} onChange={(e) => setDays(Number(e.target.value) || 30)} style={{ marginTop: 4 }} />
                </label>
              )}
            </div>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Reason (required for audit log)
              <input className="field" required minLength={3} maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Manual bank transfer confirmed, or chargeback" style={{ marginTop: 4 }} />
            </label>
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
              I confirm applying <strong>{action}</strong> to <strong>{data.salon.name}</strong>.
            </label>
            <button className={action === "revoke" ? "btn danger" : "btn"} disabled={busy}>
              {busy ? "Saving…" : `Confirm ${action}`}
            </button>
          </form>

          <section className="card" style={{ marginBottom: 16 }}>
            <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Payments ({data.payments.length})</h2>
            {data.payments.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No payments recorded yet.</p>}
            {data.payments.map((p) => (
              <div key={p.id} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 13 }}>
                <strong>{formatInr(p.amount_paise)}</strong> · <span className="pill">{p.status}</span> {p.needs_review && <span className="pill expired">Needs Review</span>}
                <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
                  Order: {p.razorpay_order_id} · Pay: {p.razorpay_payment_id || "—"} {p.error_code ? `· Error: ${p.error_code}` : ""}
                </div>
              </div>
            ))}
          </section>

          <section className="card">
            <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Subscription History</h2>
            {data.events.map((ev) => (
              <div key={ev.id} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 13 }}>
                <strong>{ev.event_type}</strong> <span style={{ color: "var(--muted)" }}>({ev.actor_type} · {new Date(ev.created_at).toLocaleString()})</span>
                {ev.reason && <div style={{ color: "var(--muted)", fontSize: 12 }}>{ev.reason}</div>}
              </div>
            ))}
          </section>
        </>
      )}
    </main>
  );
}
