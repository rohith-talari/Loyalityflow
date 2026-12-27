import type { Metadata, Viewport } from "next";
import { Inter, Oswald } from "next/font/google";
import { PwaRegister } from "../components/PwaRegister";
import "./globals.css";

const inter = Inter({
  subsets: ["latin"],
  weight: ["300", "400", "500", "600"],
  variable: "--font-inter",
  display: "swap",
});

const oswald = Oswald({
  subsets: ["latin"],
  weight: ["500", "600", "700"],
  variable: "--font-oswald",
  display: "swap",
});

export const metadata: Metadata = {
  title: "LoyaltyFlow — Stamp Card",
  description: "Collect digital salon stamps, unlock permanent badges, and claim rewards.",
  appleWebApp: { capable: true, title: "LoyaltyCard", statusBarStyle: "black-translucent" },
  icons: { icon: "/icons/icon-192.png", apple: "/icons/apple-touch-icon.png" },
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  viewportFit: "cover",
  themeColor: "#080808",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${inter.variable} ${oswald.variable}`}>
      <body>
        <PwaRegister />
        {children}
      </body>
    </html>
  );
}
