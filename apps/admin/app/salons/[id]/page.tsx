"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { useParams } from "next/navigation";
import { AdminApiError, adminFetch, downloadAdminCsv, formatInr } from "../../../lib/api";

type Detail = {
  salon: {
    id: string;
    salon_code: string;
    name: string;
    owner_email: string;
    is_active?: boolean;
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

type Tab = "overview" | "owners" | "customers" | "visits" | "staff" | "rewards" | "referrals" | "email" | "logs";

type GenericRow = Record<string, unknown>;

export default function AdminSalonDetailPage() {
  const params = useParams<{ id: string }>();
  const id = params?.id || "";
  const [tab, setTab] = useState<Tab>("overview");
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

  const [tabRows, setTabRows] = useState<GenericRow[]>([]);
  const [usage, setUsage] = useState<{ counts: { channel: string; status: string; count: number }[]; global_email: Record<string, unknown>; global_sms: Record<string, unknown> } | null>(null);
  const [logFrom, setLogFrom] = useState("");
  const [logTo, setLogTo] = useState("");
  const [logEvent, setLogEvent] = useState("");

  // Disable/enable confirmation modal state (always requires confirmation + reason, never deletes)
  const [statusModal, setStatusModal] = useState<{
    label: string;
    path: string;
    nextActive: boolean;
  } | null>(null);
  const [statusReason, setStatusReason] = useState("");
  const [statusConfirmed, setStatusConfirmed] = useState(false);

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

  const loadTab = useCallback(async () => {
    if (!id || tab === "overview") return;
    try {
      if (tab === "email") {
        setUsage(await adminFetch(`/api/host-admin/salons/${encodeURIComponent(id)}/email-usage`));
        return;
      }
      if (tab === "logs") {
        const sp = new URLSearchParams();
        if (logFrom) sp.set("from", logFrom);
        if (logTo) sp.set("to", logTo);
        if (logEvent.trim()) sp.set("event_type", logEvent.trim());
        const r = await adminFetch<{ items: GenericRow[] }>(`/api/host-admin/salons/${encodeURIComponent(id)}/logs${sp.toString() ? `?${sp}` : ""}`);
        setTabRows(r.items || []);
        return;
      }
      const map: Record<string, string> = {
        owners: "owners",
        customers: "customers",
        visits: "visits",
        staff: "service-staff",
        rewards: "rewards",
        referrals: "referrals",
      };
      const r = await adminFetch<{ items: GenericRow[] }>(`/api/host-admin/salons/${encodeURIComponent(id)}/${map[tab]}`);
      setTabRows(r.items || []);
    } catch (e) {
      setNotice((e as Error).message);
    }
  }, [id, tab, logFrom, logTo, logEvent]);

  useEffect(() => {
    void load();
  }, [load]);

  useEffect(() => {
    void loadTab();
  }, [loadTab]);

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

  async function submitStatusChange(e: FormEvent) {
    e.preventDefault();
    if (!statusModal || !statusConfirmed) {
      setNotice("Tick confirmation and provide a reason.");
      return;
    }
    setBusy(true);
    setNotice("");
    try {
      await adminFetch(statusModal.path, {
        method: "POST",
        body: { is_active: statusModal.nextActive, reason: statusReason.trim(), confirmed: true },
      });
      setNotice(`${statusModal.label} ${statusModal.nextActive ? "enabled" : "disabled"}.`);
      setStatusModal(null);
      setStatusReason("");
      setStatusConfirmed(false);
      await Promise.all([load(), loadTab()]);
    } catch (err) {
      setNotice((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function downloadLogsCsv() {
    setBusy(true);
    try {
      const sp = new URLSearchParams();
      if (logFrom) sp.set("from", logFrom);
      if (logTo) sp.set("to", logTo);
      if (logEvent.trim()) sp.set("event_type", logEvent.trim());
      await downloadAdminCsv(
        `/api/host-admin/salons/${encodeURIComponent(id)}/logs.csv${sp.toString() ? `?${sp}` : ""}`,
        `salon-${id.slice(0, 8)}-logs.csv`
      );
      setNotice("Masked salon logs downloaded as CSV (download recorded in Host Audit Log).");
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  const tabs: { key: Tab; label: string }[] = [
    { key: "overview", label: "Overview" },
    { key: "owners", label: "Owners" },
    { key: "customers", label: "Customers" },
    { key: "visits", label: "Visits" },
    { key: "staff", label: "Service Staff" },
    { key: "rewards", label: "Rewards" },
    { key: "referrals", label: "Referrals" },
    { key: "email", label: "Email Usage" },
    { key: "logs", label: "Activity Logs" },
  ];

  return (
    <main style={{ maxWidth: 1020, margin: "0 auto", padding: 16 }}>
      <p style={{ marginTop: 0 }}><Link href="/" style={{ color: "var(--muted)", fontSize: 13 }}>← Back to salons</Link></p>
      {notice && <p role="status" className="card" style={{ marginBottom: 14, fontSize: 13 }}>{notice}</p>}
      {data && (
        <>
          <section className="card" style={{ marginBottom: 14 }}>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap" }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <h1 style={{ margin: 0, fontSize: 24 }}>{data.salon.name}</h1>
                <span className={`pill ${data.salon.status}`}>{data.salon.status}</span>
                <span className="pill">{data.salon.plan}</span>
                {data.salon.is_active === false && <span className="pill expired">DISABLED</span>}
              </div>
              <button
                type="button"
                className={data.salon.is_active === false ? "btn secondary" : "btn danger"}
                onClick={() => {
                  setStatusReason("");
                  setStatusConfirmed(false);
                  setStatusModal({
                    label: data.salon.name,
                    path: `/api/host-admin/salons/${encodeURIComponent(id)}/status`,
                    nextActive: data.salon.is_active === false,
                  });
                }}
              >
                {data.salon.is_active === false ? "Re-enable salon" : "Disable salon"}
              </button>
            </div>
            <p style={{ color: "var(--muted)", fontSize: 13, margin: "6px 0 0" }}>
              {data.salon.salon_code} · Owner: {data.salon.owner_email || "—"} · Expires: {data.salon.expires_at ? new Date(data.salon.expires_at).toLocaleString() : "—"} · Total paid: {formatInr(data.salon.paid_total_paise)}
            </p>
            {data.salon.revoke_reason && (
              <p style={{ color: "#fca5a5", fontSize: 13, margin: "8px 0 0" }}>Revoke reason: {data.salon.revoke_reason}</p>
            )}
          </section>

          <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginBottom: 14 }}>
            {tabs.map((t) => (
              <button key={t.key} type="button" className={tab === t.key ? "btn" : "btn secondary"} onClick={() => setTab(t.key)}>
                {t.label}
              </button>
            ))}
          </div>

          {tab === "overview" && (
            <>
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
                <button className="btn" disabled={quotaBusy}>{quotaBusy ? "Saving…" : "Save quotas"}</button>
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
                  <input className="field" required minLength={3} maxLength={300} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="e.g. Manual bank transfer confirmed" style={{ marginTop: 4 }} />
                </label>
                <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
                  <input type="checkbox" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
                  I confirm applying <strong>{action}</strong> to <strong>{data.salon.name}</strong>.
                </label>
                <button className={action === "revoke" ? "btn danger" : "btn"} disabled={busy}>{busy ? "Saving…" : `Confirm ${action}`}</button>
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

          {tab === "owners" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Owners &amp; Login Accounts</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No accounts found.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "10px 0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
                  <div>
                    <strong>{String(r.full_name || "Owner")}</strong> · <span className="pill">{String(r.role)}</span> {!r.is_active && <span className="pill expired">Disabled</span>}
                    <div style={{ fontSize: 12, color: "var(--muted)" }}>{String(r.email_masked || "—")}</div>
                  </div>
                  <button
                    type="button"
                    className={r.is_active ? "btn danger" : "btn secondary"}
                    onClick={() => {
                      setStatusReason("");
                      setStatusConfirmed(false);
                      setStatusModal({
                        label: `${String(r.full_name || "account")} (${String(r.role)})`,
                        path: `/api/host-admin/salons/${encodeURIComponent(id)}/owners/${encodeURIComponent(String(r.id))}/status`,
                        nextActive: !r.is_active,
                      });
                    }}
                  >
                    {r.is_active ? "Disable" : "Re-enable"}
                  </button>
                </div>
              ))}
            </section>
          )}

          {tab === "customers" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Customers &amp; Cards (masked contacts)</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No customers yet.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "10px 0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
                  <div>
                    <strong>{String(r.display_name)}</strong> · <span className="pill">{String(r.loyalty_badge)}</span> {!r.is_active && <span className="pill expired">Disabled</span>}
                    <div style={{ fontSize: 12, color: "var(--muted)" }}>
                      {String(r.member_code)} · {String(r.email_masked || "—")} · {String(r.phone_masked || "—")} · Stamps: {String(r.stamps_balance)} (lifetime {String(r.lifetime_stamps)})
                    </div>
                  </div>
                  <button
                    type="button"
                    className={r.is_active ? "btn danger" : "btn secondary"}
                    onClick={() => {
                      setStatusReason("");
                      setStatusConfirmed(false);
                      setStatusModal({
                        label: `Card ${String(r.member_code)}`,
                        path: `/api/host-admin/salons/${encodeURIComponent(id)}/customers/${encodeURIComponent(String(r.id))}/status`,
                        nextActive: !r.is_active,
                      });
                    }}
                  >
                    {r.is_active ? "Disable card" : "Re-enable card"}
                  </button>
                </div>
              ))}
            </section>
          )}

          {tab === "visits" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Visits</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No visits yet.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 13 }}>
                  <strong>{String(r.customer_name)}</strong> ({String(r.member_code)}) · <span className="pill">{String(r.status)}</span>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>
                    {r.stamped_at ? new Date(String(r.stamped_at)).toLocaleString() : "—"} {r.services_summary ? `· ${String(r.services_summary)} (${formatInr(Number(r.listed_value_minor || 0))})` : ""}
                  </div>
                </div>
              ))}
            </section>
          )}

          {tab === "staff" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Service Staff (no login)</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No service staff added.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "10px 0", display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", fontSize: 13 }}>
                  <div>
                    <strong>{String(r.name)}</strong> {!r.is_active && <span className="pill expired">Inactive</span>}
                    <div style={{ fontSize: 12, color: "var(--muted)" }}>{String(r.phone_masked || "No phone")}</div>
                  </div>
                  <button
                    type="button"
                    className={r.is_active ? "btn danger" : "btn secondary"}
                    onClick={() => {
                      setStatusReason("");
                      setStatusConfirmed(false);
                      setStatusModal({
                        label: String(r.name),
                        path: `/api/host-admin/salons/${encodeURIComponent(id)}/service-staff/${encodeURIComponent(String(r.id))}/status`,
                        nextActive: !r.is_active,
                      });
                    }}
                  >
                    {r.is_active ? "Disable" : "Re-enable"}
                  </button>
                </div>
              ))}
            </section>
          )}

          {tab === "rewards" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Rewards</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No rewards yet.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 13 }}>
                  <strong>{String(r.reward_name)}</strong> · <span className="pill">{String(r.status)}</span>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>
                    {String(r.customer_name)} · Code: {String(r.redemption_code)}
                  </div>
                </div>
              ))}
            </section>
          )}

          {tab === "referrals" && (
            <section className="card">
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Referrals</h2>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No referrals yet.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 13 }}>
                  <strong>{String(r.referrer_name)}</strong> → {String(r.referred_name)} · <span className="pill">{String(r.status)}</span>
                  <div style={{ fontSize: 12, color: "var(--muted)" }}>Bonus: {String(r.bonus_stamps)} stamps</div>
                </div>
              ))}
            </section>
          )}

          {tab === "email" && usage && (
            <section className="card" style={{ fontSize: 13 }}>
              <h2 style={{ margin: "0 0 10px", fontSize: 18 }}>Email &amp; SMS Usage</h2>
              {usage.counts.length === 0 && <p style={{ color: "var(--muted)" }}>No messages recorded yet.</p>}
              {usage.counts.map((c, idx) => (
                <div key={idx} style={{ borderTop: "1px solid var(--border)", padding: "6px 0", display: "flex", justifyContent: "space-between" }}>
                  <span>{c.channel.toUpperCase()} · {c.status}</span>
                  <strong>{c.count}</strong>
                </div>
              ))}
              <p style={{ color: "var(--muted)", fontSize: 12, marginTop: 12 }}>
                Global email today: {String(Number(usage.global_email.marketing_sent || 0) + Number(usage.global_email.transactional_sent || 0))}/{String(usage.global_email.daily_cap)} · Global SMS today: {String(Number(usage.global_sms.marketing_sent || 0) + Number(usage.global_sms.transactional_sent || 0))}/{String(usage.global_sms.daily_cap)}
              </p>
            </section>
          )}

          {tab === "logs" && (
            <section className="card">
              <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
                <h2 style={{ margin: 0, fontSize: 18 }}>Owner Activity Logs (masked)</h2>
                <button type="button" className="btn secondary" disabled={busy} onClick={() => void downloadLogsCsv()}>
                  Download CSV
                </button>
              </div>
              <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(150px, 1fr))", gap: 8, marginBottom: 12 }}>
                <input className="field" type="date" value={logFrom} onChange={(e) => setLogFrom(e.target.value)} aria-label="From date" />
                <input className="field" type="date" value={logTo} onChange={(e) => setLogTo(e.target.value)} aria-label="To date" />
                <input className="field" placeholder="Filter action (e.g. login)" value={logEvent} onChange={(e) => setLogEvent(e.target.value)} />
              </div>
              {tabRows.length === 0 && <p style={{ color: "var(--muted)", fontSize: 13 }}>No logs match these filters.</p>}
              {tabRows.map((r) => (
                <div key={String(r.id)} style={{ borderTop: "1px solid var(--border)", padding: "8px 0", fontSize: 12 }}>
                  <strong>{String(r.event_type)}</strong> <span style={{ color: "var(--muted)" }}>({String(r.actor_type)} · {r.created_at ? new Date(String(r.created_at)).toLocaleString() : "—"})</span>
                  {Boolean(r.metadata) && Object.keys(r.metadata as Record<string, unknown>).length > 0 && (
                    <pre style={{ margin: "4px 0 0", fontSize: 11, color: "var(--muted)", whiteSpace: "pre-wrap" }}>
                      {JSON.stringify(r.metadata)}
                    </pre>
                  )}
                </div>
              ))}
            </section>
          )}
        </>
      )}

      {statusModal && (
        <div style={{ position: "fixed", inset: 0, background: "rgba(0,0,0,0.75)", display: "grid", placeItems: "center", padding: 16, zIndex: 90 }}>
          <form className="card" onSubmit={submitStatusChange} style={{ width: "min(420px, 100%)", display: "grid", gap: 10 }}>
            <h2 style={{ margin: 0, fontSize: 18 }}>
              {statusModal.nextActive ? "Re-enable" : "Disable"} {statusModal.label}?
            </h2>
            <p style={{ margin: 0, fontSize: 12, color: "var(--muted)" }}>
              Data is never deleted. This action is logged in the Host Audit Log.
            </p>
            <input className="field" required minLength={3} maxLength={300} placeholder="Reason (required)" value={statusReason} onChange={(e) => setStatusReason(e.target.value)} />
            <label style={{ display: "flex", alignItems: "center", gap: 8, fontSize: 13 }}>
              <input type="checkbox" checked={statusConfirmed} onChange={(e) => setStatusConfirmed(e.target.checked)} />
              I confirm this change.
            </label>
            <div style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 8 }}>
              <button className={statusModal.nextActive ? "btn" : "btn danger"} disabled={busy}>Confirm</button>
              <button type="button" className="btn secondary" onClick={() => setStatusModal(null)}>Cancel</button>
            </div>
          </form>
        </div>
      )}
    </main>
  );
}
