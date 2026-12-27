"use client";

import { ownerPath } from "./paths";

export const API = (process.env.NEXT_PUBLIC_API_BASE_URL ?? "").replace(/\/$/, "");
export const CUSTOMER_APP_URL = (process.env.NEXT_PUBLIC_CUSTOMER_APP_URL ?? "").replace(/\/$/, "");
export const DEFAULT_SALON_ID = process.env.NEXT_PUBLIC_DEFAULT_SALON_ID || "";

export class ApiError extends Error {
  status: number;
  code?: string;
  constructor(message: string, status: number, code?: string) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const escaped = name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
  const match = document.cookie.match(new RegExp(`(?:^|; )${escaped}=([^;]*)`));
  return match ? decodeURIComponent(match[1]) : "";
}

let inFlightRefresh: Promise<boolean> | null = null;

async function tryRefreshOwner(): Promise<boolean> {
  if (!inFlightRefresh) {
    inFlightRefresh = fetch(`${API}/api/auth/refresh`, {
      method: "POST",
      credentials: "include",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({}),
    })
      .then(async (r) => {
        if (r.ok) return true;
        try {
          const data = (await r.json()) as { code?: string };
          if (data.code === "reverify_required" && typeof window !== "undefined") {
            const next = encodeURIComponent(window.location.pathname + window.location.search);
            window.location.href = ownerPath(`/login?reason=reverify&next=${next}`);
          }
        } catch {}
        return false;
      })
      .catch(() => false)
      .finally(() => {
        inFlightRefresh = null;
      });
  }
  return inFlightRefresh;
}

export function generateIdempotencyKey(): string {
  if (typeof crypto !== "undefined" && typeof crypto.randomUUID === "function") {
    return crypto.randomUUID();
  }
  return `lf-${Date.now()}-${Math.random().toString(36).slice(2, 12)}`;
}

type FetchOpts = {
  method?: "GET" | "POST" | "PATCH" | "PUT" | "DELETE";
  body?: object;
  idempotencyKey?: string;
  skipRefresh?: boolean;
};

export async function ownerFetch<T = Record<string, unknown>>(path: string, opts: FetchOpts = {}): Promise<T> {
  const method = opts.method ?? (opts.body ? "POST" : "GET");
  const headers: Record<string, string> = {};
  if (opts.body !== undefined) headers["Content-Type"] = "application/json";
  if (method !== "GET") {
    const csrf = readCookie("lf_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
  }
  if (opts.idempotencyKey) headers["Idempotency-Key"] = opts.idempotencyKey;

  const exec = () =>
    fetch(`${API}${path}`, {
      method,
      cache: "no-store",
      credentials: "include",
      headers,
      body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
    });

  let res = await exec();
  if (res.status === 401 && !opts.skipRefresh && !path.startsWith("/api/auth/")) {
    const refreshed = await tryRefreshOwner();
    if (refreshed) {
      const nextCsrf = readCookie("lf_csrf");
      if (method !== "GET" && nextCsrf) headers["X-CSRF-Token"] = nextCsrf;
      res = await exec();
    }
  }

  const ct = res.headers.get("content-type") ?? "";
  const data = ct.includes("application/json") ? await res.json() : {};
  if (!res.ok) {
    throw new ApiError(data.error || "Something went wrong. Please try again.", res.status, data.code);
  }
  return data as T;
}

export async function ownerUpload<T = Record<string, unknown>>(path: string, formData: FormData): Promise<T> {
  const exec = () => {
    const headers: Record<string, string> = {};
    const csrf = readCookie("lf_csrf");
    if (csrf) headers["X-CSRF-Token"] = csrf;
    return fetch(`${API}${path}`, {
      method: "POST",
      cache: "no-store",
      credentials: "include",
      headers,
      body: formData,
    });
  };
  let res = await exec();
  if (res.status === 401) {
    const refreshed = await tryRefreshOwner();
    if (refreshed) res = await exec();
  }
  const ct = res.headers.get("content-type") ?? "";
  const data = ct.includes("application/json") ? await res.json() : {};
  if (!res.ok) {
    throw new ApiError(data.error || "Upload failed. Please try again.", res.status, data.code);
  }
  return data as T;
}
