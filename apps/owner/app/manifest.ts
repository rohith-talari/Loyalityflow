import type { MetadataRoute } from "next";

export default function manifest(): MetadataRoute.Manifest {
  return {
    name: "Sharp Studio — Owner Portal",
    short_name: "SalonOwner",
    description: "Live check-in feed, 60-minute rotating QR kiosk, rewards, customers, and salon settings.",
    start_url: "/dashboard",
    scope: "/",
    display: "standalone",
    background_color: "#140e0b",
    theme_color: "#140e0b",
    icons: [
      { src: "/icons/icon-192.png", sizes: "192x192", type: "image/png" },
      { src: "/icons/icon-512.png", sizes: "512x512", type: "image/png" },
      { src: "/icons/maskable-512.png", sizes: "512x512", type: "image/png", purpose: "maskable" },
    ],
  };
}
