"use client";
import { useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { AdminApiError, adminFetch, downloadAdminCsv, formatInr } from "../lib/api";

type SalonRow = {
  id: string;
  salon_code: string;
  name: string;
  owner_email: string;
  salon_email: string;
  plan: string;
  status: string;
  expires_at: string | null;
  paid_total_paise: number;
  paid_count: number;
  needs_review_count: number;
  members: number;
  created_at: string | null;
};

type ListRes = {
  items: SalonRow[];
  pagination?: {
    page: number;
    page_size: number;
    total: number;
    total_pages: number;
  };
  summary: {
    total: number;
    active: number;
    free: number;
    expired: number;
    revoked: number;
    needs_review: number;
    total_revenue_paise: number;
  };
  pricing: { amount_paise: number; period_days: number };
};

export default function HostDashboardPage() {
  const [data, setData] = useState<ListRes | null>(null);
  const [q, setQ] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [planFilter, setPlanFilter] = useState("");
  const [page, setPage] = useState(1);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const sp = new URLSearchParams();
      if (q.trim()) sp.set("q", q.trim());
      if (statusFilter) sp.set("status", statusFilter);
      if (planFilter) sp.set("plan", planFilter);
      sp.set("page", String(page));
      sp.set("page_size", "25");
      const res = await adminFetch<ListRes>(`/api/host-admin/salons${sp.toString() ? `?${sp}` : ""}`);
      setData(res);
    } catch (e) {
      if (e instanceof AdminApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setNotice((e as Error).message);
    }
  }, [q, statusFilter, planFilter, page]);

  useEffect(() => {
    void load();
  }, [load]);

  async function doExport(kind: "salons" | "subscriptions" | "payments") {
    setBusy(true);
    setNotice("");
    try {
      await downloadAdminCsv(`/api/host-admin/exports/${kind}.csv`, `${kind}.csv`);
      setNotice(`Downloaded ${kind}.csv`);
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function reconcile() {
    setBusy(true);
    setNotice("");
    try {
      const r = await adminFetch<{ checked: number; activated: number; held_revoked: number; skipped?: boolean }>(
        "/api/host-admin/payments/reconcile",
        { method: "POST", body: {} }
      );
      setNotice(
        r.skipped
          ? "Razorpay keys not configured yet — reconciliation skipped."
          : `Checked ${r.checked} pending order(s): ${r.activated} activated, ${r.held_revoked} held (revoked).`
      );
      await load();
    } catch (e) {
      setNotice((e as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    try {
      await adminFetch("/api/host-admin/auth/logout", { method: "POST", body: {} });
    } catch {}
    window.location.href = "/login";
  }

  return (
    <main style={{ maxWidth: 1120, margin: "0 auto", padding: 16 }}>
      <header style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap", marginBottom: 18 }}>
        <div>
          <p style={{ margin: 0, fontSize: 11, color: "var(--muted)", letterSpacing: "0.14em", textTransform: "uppercase" }}>
            Host Console · Owners Only Billing
          </p>
          <h1 style={{ margin: "4px 0 0", fontSize: 28 }}>Salons &amp; Subscriptions</h1>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          <Link href="/email" className="btn secondary">Email Provider</Link>
          <Link href="/system" className="btn secondary">System Health</Link>
          <Link href="/audit" className="btn secondary">Audit Log</Link>
          <button type="button" className="btn secondary" disabled={busy} onClick={() => void reconcile()}>
            Reconcile Payments
          </button>
          <button type="button" className="btn secondary" onClick={() => void logout()}>Log Out</button>
        </div>
      </header>

      {notice && (
        <p role="status" className="card" style={{ marginBottom: 14, fontSize: 13 }}>
          {notice}
        </p>
      )}

      {data && (
        <>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(140px, 1fr))", gap: 10, marginBottom: 16 }}>
            <div className="card"><div style={{ fontSize: 24, fontWeight: 800 }}>{data.summary.total}</div><div style={{ fontSize: 11, color: "var(--muted)" }}>TOTAL SALONS</div></div>
            <div className="card"><div style={{ fontSize: 24, fontWeight: 800, color: "#6ee7b7" }}>{data.summary.active}</div><div style={{ fontSize: 11, color: "var(--muted)" }}>ACTIVE PREMIUM</div></div>
            <div className="card"><div style={{ fontSize: 24, fontWeight: 800, color: "#fcd34d" }}>{data.summary.expired}</div><div style={{ fontSize: 11, color: "var(--muted)" }}>EXPIRED</div></div>
            <div className="card"><div style={{ fontSize: 24, fontWeight: 800, color: "#fca5a5" }}>{data.summary.revoked}</div><div style={{ fontSize: 11, color: "var(--muted)" }}>REVOKED</div></div>
            <div className="card"><div style={{ fontSize: 24, fontWeight: 800 }}>{formatInr(data.summary.total_revenue_paise)}</div><div style={{ fontSize: 11, color: "var(--muted)" }}>CAPTURED REVENUE</div></div>
          </div>

          <section className="card" style={{ marginBottom: 16, display: "flex", gap: 8, flexWrap: "wrap", alignItems: "center", justifyContent: "space-between" }}>
            <div style={{ fontSize: 13, color: "var(--muted)" }}>
              Current plan price (server-set): <strong style={{ color: "var(--text)" }}>{formatInr(data.pricing.amount_paise)} / {data.pricing.period_days} days</strong> · On-demand DB CSV exports:
            </div>
            <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
              <button type="button" className="btn secondary" disabled={busy} onClick={() => void doExport("salons")}>Salons CSV</button>
              <button type="button" className="btn secondary" disabled={busy} onClick={() => void doExport("subscriptions")}>Subscriptions CSV</button>
              <button type="button" className="btn secondary" disabled={busy} onClick={() => void doExport("payments")}>Payments CSV</button>
            </div>
          </section>
        </>
      )}

      <section className="card" style={{ marginBottom: 16, display: "grid", gridTemplateColumns: "2fr 1fr 1fr", gap: 8 }}>
        <input className="field" placeholder="Search name, code, owner email…" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
        <select className="field" value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setPage(1); }}>
          <option value="">All statuses</option>
          <option value="active">Active</option>
          <option value="free">Free</option>
          <option value="expired">Expired</option>
          <option value="revoked">Revoked</option>
        </select>
        <select className="field" value={planFilter} onChange={(e) => { setPlanFilter(e.target.value); setPage(1); }}>
          <option value="">All plans</option>
          <option value="premium">Premium</option>
          <option value="free">Free</option>
        </select>
      </section>

      <div style={{ display: "grid", gap: 10 }}>
        {data?.items.map((s) => (
          <section key={s.id} className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 12, flexWrap: "wrap" }}>
            <div style={{ minWidth: 220 }}>
              <div style={{ display: "flex", gap: 8, alignItems: "center", flexWrap: "wrap" }}>
                <strong style={{ fontSize: 16 }}>{s.name}</strong>
                <span className={`pill ${s.status}`}>{s.status}</span>
                <span className="pill">{s.plan}</span>
                {s.needs_review_count > 0 && <span className="pill expired">Review ({s.needs_review_count})</span>}
              </div>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 4 }}>
                {s.salon_code} · Owner: {s.owner_email || "—"} · Joined {s.created_at ? new Date(s.created_at).toLocaleDateString() : "—"}
              </div>
              <div style={{ fontSize: 12, color: "var(--muted)", marginTop: 2 }}>
                Expires: {s.expires_at ? new Date(s.expires_at).toLocaleDateString() : "—"} · Payments: {s.paid_count} ({formatInr(s.paid_total_paise)}) · Members: {s.members}
              </div>
            </div>
            <Link href={`/salons/${encodeURIComponent(s.id)}`} className="btn">Manage</Link>
          </section>
        ))}
        {data && data.items.length === 0 && (
          <p className="card" style={{ color: "var(--muted)" }}>No salons match your filter.</p>
        )}
      </div>
      {data?.pagination && data.pagination.total_pages > 1 && (
        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 8, marginTop: 14 }}>
          <button
            type="button"
            className="btn secondary"
            disabled={page <= 1}
            onClick={() => setPage((p) => Math.max(1, p - 1))}
          >
            Previous
          </button>
          <span style={{ fontSize: 12, color: "var(--muted)" }}>
            Page {data.pagination.page} of {data.pagination.total_pages} ({data.pagination.total} salons)
          </span>
          <button
            type="button"
            className="btn secondary"
            disabled={page >= data.pagination.total_pages}
            onClick={() => setPage((p) => p + 1)}
          >
            Next
          </button>
        </div>
      )}
    </main>
  );
}
