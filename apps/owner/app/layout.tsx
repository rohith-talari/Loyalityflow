import type { Metadata, Viewport } from "next";
import { PwaRegister } from "../components/PwaRegister";
import "./globals.css";

export const metadata: Metadata = {
  title: "Sharp Studio — Owner Portal",
  description: "Live check-in feed, rotating QR display, customers, rewards, and salon settings.",
  appleWebApp: { capable: true, title: "SalonOwner", statusBarStyle: "black-translucent" },
  icons: { icon: "/icons/icon-192.png", apple: "/icons/apple-touch-icon.png" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#140e0b",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en">
      <body>
        <PwaRegister />
        {children}
      </body>
    </html>
  );
}
