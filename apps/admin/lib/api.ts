"use client";

export const API = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");

export class AdminApiError extends Error {
  status: number;
  constructor(message: string, status: number) {
    super(message);
    this.status = status;
  }
}

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const m = document.cookie.match(new RegExp(`(?:^|; )${escaped}=([^;]*)`));
  return m ? decodeURIComponent(m[1]) : "";
}

let refreshPromise: Promise<boolean> | null = null;

async function tryRefresh(): Promise<boolean> {
  if (refreshPromise) return refreshPromise;
  refreshPromise = fetch(`${API}/api/host-admin/auth/refresh`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": readCookie("lfh_csrf") },
    body: "{}",
  })
    .then((r) => r.ok)
    .catch(() => false)
    .finally(() => {
      refreshPromise = null;
    });
  return refreshPromise;
}

export async function adminFetch<T>(
  path: string,
  opts: { method?: "GET" | "POST" | "PATCH" | "DELETE"; body?: object; skipRefresh?: boolean } = {}
): Promise<T> {
  const method = opts.method || (opts.body ? "POST" : "GET");
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const csrf = readCookie("lfh_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  const doReq = () =>
    fetch(`${API}${path}`, {
      method,
      credentials: "include",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
      cache: "no-store",
    });

  let res = await doReq();
  if (res.status === 401 && !opts.skipRefresh && !path.startsWith("/api/host-admin/auth/")) {
    if (await tryRefresh()) {
      const csrf = readCookie("lfh_csrf");
      if (method !== "GET" && csrf) headers["X-CSRF-Token"] = csrf;
      res = await doReq();
    }
  }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new AdminApiError(data.error || `Request failed (${res.status})`, res.status);
  }
  return data as T;
}

export async function downloadAdminCsv(path: string, filename: string): Promise<void> {
  const res = await fetch(`${API}${path}`, { credentials: "include", cache: "no-store" });
  if (!res.ok) throw new AdminApiError(`CSV export failed (${res.status})`, res.status);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

export function formatInr(paise: number): string {
  return new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", maximumFractionDigits: 2, minimumFractionDigits: 0 }).format(
    (paise || 0) / 100
  );
}
