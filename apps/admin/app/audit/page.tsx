"use client";
import { useEffect, useState } from "react";
import Link from "next/link";
import { AdminApiError, adminFetch } from "../../lib/api";

type AuditRow = { id: string; action: string; target_salon_id: string | null; metadata: Record<string, unknown>; created_at: string };

export default function HostAuditPage() {
  const [items, setItems] = useState<AuditRow[]>([]);
  const [error, setError] = useState("");

  useEffect(() => {
    adminFetch<{ items: AuditRow[] }>("/api/host-admin/audit")
      .then((res) => setItems(res.items || []))
      .catch((e) => {
        if (e instanceof AdminApiError && e.status === 401) {
          window.location.href = "/login";
          return;
        }
        setError((e as Error).message);
      });
  }, []);

  return (
    <main style={{ maxWidth: 960, margin: "0 auto", padding: 16 }}>
      <p style={{ marginTop: 0 }}><Link href="/" style={{ color: "var(--muted)", fontSize: 13 }}>← Back to salons</Link></p>
      <h1 style={{ fontSize: 26, margin: "0 0 14px" }}>Host Audit Log</h1>
      {error && <p className="card" style={{ color: "#fca5a5" }}>{error}</p>}
      <div style={{ display: "grid", gap: 8 }}>
        {items.map((a) => (
          <div key={a.id} className="card" style={{ fontSize: 13 }}>
            <strong>{a.action}</strong>{" "}
            <span style={{ color: "var(--muted)" }}>{new Date(a.created_at).toLocaleString()}</span>
            {a.target_salon_id && <div style={{ color: "var(--muted)", fontSize: 12 }}>Salon: {a.target_salon_id}</div>}
            {a.metadata && Object.keys(a.metadata).length > 0 && (
              <pre style={{ margin: "6px 0 0", fontSize: 11, color: "var(--muted)", whiteSpace: "pre-wrap" }}>
                {JSON.stringify(a.metadata)}
              </pre>
            )}
          </div>
        ))}
      </div>
    </main>
  );
}
