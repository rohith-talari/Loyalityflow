import path from "path";
import type { NextConfig } from "next";

const onVercel = process.env.VERCEL === "1";
const OWNER_BASE_PATH = (process.env.NEXT_PUBLIC_BASE_PATH ?? (onVercel ? "/owner" : "")).replace(/\/$/, "");

const nextConfig: NextConfig = {
  ...(onVercel ? {} : { output: "standalone" as const }),
  ...(OWNER_BASE_PATH ? { basePath: OWNER_BASE_PATH } : {}),
  outputFileTracingRoot: path.join(__dirname),
  reactStrictMode: true,
  poweredByHeader: false,
  env: {
    NEXT_PUBLIC_BASE_PATH: OWNER_BASE_PATH,
    NEXT_PUBLIC_ON_VERCEL: onVercel ? "1" : "",
  },
  async rewrites() {
    // On Vercel Services, top-level vercel.json routes /api/* directly to the backend service.
    if (onVercel) return [];
    const api = process.env.API_PROXY_URL?.replace(/\/$/, "");
    if (!api) return [];
    // Strict allowlist: never proxy customer-account endpoints through the owner origin.
    return [
      { source: "/api/public/:path*", destination: `${api}/api/public/:path*` },
      { source: "/api/auth/:path*", destination: `${api}/api/auth/:path*` },
      { source: "/api/owner/:path*", destination: `${api}/api/owner/:path*` },
      { source: "/api/kiosk/:path*", destination: `${api}/api/kiosk/:path*` },
      { source: "/api/salons/:path*", destination: `${api}/api/salons/:path*` },
      { source: "/api/admin/:path*", destination: `${api}/api/admin/:path*` },
    ];
  },
  async headers() {
    return [
      {
        source: "/(.*)",
        headers: [
          { key: "Permissions-Policy", value: "geolocation=(self), camera=(), microphone=()" },
          { key: "X-Content-Type-Options", value: "nosniff" },
          { key: "Referrer-Policy", value: "no-referrer" },
        ],
      },
      {
        source: "/sw.js",
        headers: [
          { key: "Cache-Control", value: "no-cache, no-store, must-revalidate" },
          { key: "Service-Worker-Allowed", value: OWNER_BASE_PATH || "/" },
        ],
      },
    ];
  },
};

export default nextConfig;
