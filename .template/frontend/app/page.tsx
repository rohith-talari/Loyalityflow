"use client";

import { useState } from "react";
import Link from "next/link";

const DEFAULT_SALON_ID =
  process.env.NEXT_PUBLIC_DEFAULT_SALON_ID ||
  "83e174d3-1501-40c6-ac9c-3f3f1657c057";

export default function HomePage() {
  const [menuOpen, setMenuOpen] = useState(false);

  return (
    <div className="relative min-h-screen flex flex-col bg-[#1b1410] text-[#f4ede2]">
      {/* Sticky Top Header */}
      <header className="sticky top-0 z-40 h-20 flex items-center justify-between bg-[#1b1410]/95 backdrop-blur-sm border-b border-[#f4ede2]/10 pl-5 md:pl-10">
        <Link href="/" className="flex flex-col leading-none">
          <span className="font-serif-display text-2xl md:text-3xl tracking-tight text-[#f4ede2]">
            Sharp Studio.
          </span>
          <span className="mt-1 text-[9px] md:text-[10px] tracking-[0.22em] uppercase text-[#c9bfb0]">
            LoyaltyFlow • Barber &amp; Lounge
          </span>
        </Link>

        <div className="flex items-center h-full">
          <Link
            href={`/join?salon=${DEFAULT_SALON_ID}`}
            aria-label="My Loyalty Card"
            className="px-4 h-full flex items-center justify-center text-[#f4ede2]/90 hover:text-[#f4ede2] transition"
          >
            <svg
              width="20"
              height="20"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.5"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <path d="M6 2 3 6v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2V6l-3-4Z" />
              <path d="M3 6h18" />
              <path d="M16 10a4 4 0 0 1-8 0" />
            </svg>
          </Link>

          <Link
            href={`/join?salon=${DEFAULT_SALON_ID}`}
            className="h-full px-5 md:px-7 bg-[#a86b2d] hover:bg-[#bd7a35] text-[#f4ede2] text-xs md:text-sm font-medium tracking-wide flex items-center gap-2 transition"
          >
            <span>Join loyalty</span>
            <span aria-hidden="true">↗</span>
          </Link>

          <button
            type="button"
            onClick={() => setMenuOpen((v) => !v)}
            aria-label="Toggle Menu"
            className="px-5 h-full flex flex-col items-center justify-center gap-1.5 text-[#f4ede2] hover:bg-[#f4ede2]/5 transition"
          >
            <span className="w-6 h-[1.5px] bg-[#f4ede2]" />
            <span className="w-6 h-[1.5px] bg-[#f4ede2]" />
            <span className="w-6 h-[1.5px] bg-[#f4ede2]" />
          </button>
        </div>
      </header>

      {/* Slide-down Navigation Drawer */}
      {menuOpen && (
        <nav className="fixed inset-x-0 top-20 z-50 bg-[#1b1410] border-b border-[#f4ede2]/15 px-6 py-6 flex flex-col gap-4 shadow-2xl">
          <Link
            href={`/join?salon=${DEFAULT_SALON_ID}`}
            onClick={() => setMenuOpen(false)}
            className="text-lg font-serif-display tracking-wide hover:text-[#a86b2d]"
          >
            Join Stamp Card (Customer)
          </Link>
          <Link
            href={`/display?salonId=${DEFAULT_SALON_ID}`}
            onClick={() => setMenuOpen(false)}
            className="text-lg font-serif-display tracking-wide hover:text-[#a86b2d]"
          >
            Daily Check-In QR Kiosk
          </Link>
          <Link
            href="/login"
            onClick={() => setMenuOpen(false)}
            className="text-lg font-serif-display tracking-wide hover:text-[#a86b2d]"
          >
            Staff &amp; Owner Login
          </Link>
          <Link
            href={`/dashboard?salonId=${DEFAULT_SALON_ID}`}
            onClick={() => setMenuOpen(false)}
            className="text-lg font-serif-display tracking-wide hover:text-[#a86b2d]"
          >
            Staff Dashboard
          </Link>
        </nav>
      )}

      {/* Full-Bleed Hero Section */}
      <main className="relative flex-1 flex flex-col justify-between min-h-[calc(100vh-5rem)]">
        <div
          className="absolute inset-0 bg-cover bg-center"
          style={{
            backgroundImage:
              "url('https://images.unsplash.com/photo-1585747860715-2ba37e788b70?auto=format&fit=crop&w=1600&q=85')",
          }}
        />
        <div
          className="absolute inset-0"
          style={{
            background:
              "linear-gradient(180deg, rgba(27,20,16,0.72) 0%, rgba(27,20,16,0.48) 45%, rgba(27,20,16,0.88) 100%)",
          }}
        />

        <div className="relative z-10 flex-1 flex flex-col items-center justify-center text-center px-6 py-16 md:py-24 max-w-2xl mx-auto w-full">
          <p className="text-[11px] md:text-xs tracking-[0.28em] uppercase text-[#e4d9c8]/90 mb-5">
            The Sharp Studio Barber &amp; Loyalty Lounge
          </p>

          <h1 className="hero-title font-serif-display text-5xl md:text-7xl leading-[1.03] font-normal text-[#f4ede2]">
            A finer cut.
            <br />
            <em className="italic font-normal text-[#f4ede2]">A better ritual.</em>
          </h1>

          <p className="mt-6 text-sm md:text-base text-[#e4d9c8] leading-relaxed max-w-md font-light">
            Precision grooming. Daily QR stamps.
            <br />
            8 visits unlock a reward that&apos;s entirely yours.
          </p>

          <div className="mt-10 flex flex-col items-center gap-4 w-full max-w-xs">
            <Link
              href={`/join?salon=${DEFAULT_SALON_ID}`}
              className="w-full h-14 bg-[#a86b2d] hover:bg-[#bd7a35] text-[#f4ede2] text-sm font-medium tracking-wide px-6 flex items-center justify-between transition shadow-lg"
            >
              <span>Claim your stamp card</span>
              <span aria-hidden="true">↗</span>
            </Link>

            <Link
              href={`/display?salonId=${DEFAULT_SALON_ID}`}
              className="w-full h-14 border border-[#f4ede2]/40 hover:border-[#f4ede2] hover:bg-[#f4ede2]/5 text-[#f4ede2] text-sm font-normal tracking-wide px-6 flex items-center justify-between transition"
            >
              <span>Open daily QR kiosk</span>
              <span aria-hidden="true">↓</span>
            </Link>
          </div>
        </div>

        <footer className="relative z-10 flex items-center justify-between px-5 md:px-10 py-6 text-[10px] md:text-xs tracking-[0.2em] uppercase text-[#e4d9c8]/85">
          <div className="flex items-center gap-2">
            <svg
              width="14"
              height="14"
              viewBox="0 0 24 24"
              fill="none"
              stroke="currentColor"
              strokeWidth="1.6"
            >
              <path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0z" />
              <circle cx="12" cy="10" r="3" />
            </svg>
            <span>Sharp Studio • India</span>
          </div>

          <Link
            href="/login"
            className="flex items-center gap-2 hover:text-[#f4ede2] transition"
          >
            <span>Staff portal</span>
            <span aria-hidden="true">↓</span>
          </Link>
        </footer>
      </main>
    </div>
  );
}
