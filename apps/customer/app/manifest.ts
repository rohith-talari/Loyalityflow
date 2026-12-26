import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Sharp Studio — Loyalty Card",
    short_name: "LoyaltyCard",
    description: "Scan to collect salon stamps, unlock permanent badges, and redeem rewards.",
    start_url: "/card",
    scope: "/",
    display: "standalone",
    orientation: "portrait",
    background_color: "#1b1410",
    theme_color: "#1b1410",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
