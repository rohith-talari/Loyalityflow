import path from "path";
import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  output: "standalone",
  outputFileTracingRoot: path.join(__dirname),
  reactStrictMode: true,
  poweredByHeader: false,
  async rewrites() {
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
          { key: "Service-Worker-Allowed", value: "/" },
        ],
      },
    ];
  },
};

export default nextConfig;
