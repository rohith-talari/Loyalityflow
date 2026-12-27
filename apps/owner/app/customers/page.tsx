"use client";
import { useCallback, useEffect, useState } from "react";
import { ApiError, generateIdempotencyKey, ownerFetch } from "../../lib/api";
import { ownerPath } from "../../lib/paths";
import { LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = {
  user: { role: string; salon_id: string | null };
  salons: { id: string; name: string }[];
};

type CustomerRow = {
  id: string;
  member_code: string;
  name: string;
  email: string | null;
  phone: string | null;
  stamps: number;
  stamps_required: number;
  lifetime_stamps: number;
  loyalty_badge: string;
  badge_display: string;
  reward_ready: boolean;
  available_rewards: number;
  latest_visit_status: string;
  marketing_ok: boolean;
  opted_out_at: string | null;
};

export default function CustomersPage() {
  const [salonId, setSalonId] = useState("");
  const [query, setQuery] = useState("");
  const [items, setItems] = useState<CustomerRow[] | null>(null);
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [reissuedUrl, setReissuedUrl] = useState("");

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setSalonId(res.user.role === "platform_admin" ? req || res.salons[0]?.id || "" : res.user.salon_id || "");
      })
      .catch(() => {
        window.location.href = ownerPath("/login");
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const qs = query.trim() ? `?q=${encodeURIComponent(query.trim())}` : "";
      const res = await ownerFetch<{ items: CustomerRow[] }>(`/api/salons/${encodeURIComponent(salonId)}/customers${qs}`);
      setItems(res.items);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerPath("/login");
        return;
      }
      setError((e as Error).message);
    }
  }, [salonId, query]);

  useEffect(() => {
    if (salonId) void load();
  }, [salonId, load]);

  async function reissue(c: CustomerRow) {
    setError("");
    setNotice("");
    try {
      const d = await ownerFetch<{ card_url: string; token_version: number }>(
        `/api/salons/${encodeURIComponent(salonId)}/customers/${c.id}/reissue`,
        { idempotencyKey: generateIdempotencyKey(), body: { reason: "owner_counter_reissue" } }
      );
      setReissuedUrl(d.card_url);
      setNotice(`Rotated legacy card token for ${c.name} (v${d.token_version}).`);
    } catch (e) {
      setError((e as Error).message);
    }
  }

  async function optOut(c: CustomerRow) {
    setError("");
    setNotice("");
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/customers/${c.id}/opt-out`, {
        body: { reason: "owner_stop_request" },
      });
      setNotice(`Opted out ${c.name} from promotional emails.`);
      await load();
    } catch (e) {
      setError((e as Error).message);
    }
  }

  return (
    <OwnerShell title="CUSTOMERS" salonId={salonId}>
      <p className="eyebrow">Directory</p>
      <h1 className="title">
        Your <em>members.</em>
      </h1>

      <form
        className="panel"
        onSubmit={(e) => {
          e.preventDefault();
          void load();
        }}
      >
        <label htmlFor="c-search" style={{ marginBottom: 10 }}>
          Search by name, CUST- code, email, or phone
          <input
            id="c-search"
            className="field"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="CUST-SHAR-..., Priya, email…"
          />
        </label>
        <button className="button lg">Search members</button>
      </form>

      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {reissuedUrl && (
        <section className="panel" style={{ borderColor: "var(--accent-amber)" }}>
          <strong>New card URL (shown once):</strong>
          <p className="mono">{reissuedUrl}</p>
          <button type="button" className="button secondary" onClick={() => setReissuedUrl("")}>
            Dismiss
          </button>
        </section>
      )}

      {!items && !error && <LoadingPanel text="Loading customers…" />}
      {items && items.length === 0 && (
        <section className="panel empty-state">
          <p className="muted">No matching members found.</p>
        </section>
      )}

      <div className="grid-cards">
        {items?.map((c) => (
          <article className="panel" key={c.id} style={{ margin: 0 }}>
            <div className="row between" style={{ marginBottom: 6 }}>
              <strong style={{ fontSize: 18 }}>{c.name}</strong>
              <span className={c.reward_ready ? "pill ok" : "pill"}>★ {c.badge_display}</span>
            </div>
            <p className="mono muted small" style={{ margin: "0 0 6px" }}>
              {c.member_code}
            </p>
            <div className="row" style={{ gap: 6, marginBottom: 8 }}>
              <span className="pill">
                {c.stamps}/{c.stamps_required} stamps
              </span>
              <span className="pill">{c.lifetime_stamps} lifetime</span>
              {c.available_rewards > 0 && <span className="pill ok">{c.available_rewards} reward(s)</span>}
            </div>
            <p className="muted small" style={{ margin: "0 0 12px" }}>
              {c.email ?? "—"} {c.opted_out_at ? "• Opted out" : c.marketing_ok ? "• Promo OK" : "• No promo"}
            </p>
            <div className="grid-2">
              <button type="button" className="button secondary" onClick={() => void reissue(c)}>
                Rotate token
              </button>
              {!c.opted_out_at && (
                <button type="button" className="button danger" onClick={() => void optOut(c)}>
                  STOP email
                </button>
              )}
            </div>
          </article>
        ))}
      </div>
    </OwnerShell>
  );
}
