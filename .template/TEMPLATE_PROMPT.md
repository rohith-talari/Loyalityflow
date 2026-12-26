Restyle the LoyaltyFlow Next.js (App Router, TypeScript, Tailwind) frontend to match a dark-luxury barber lounge editorial template ("Sharp Studio • Barber & Lounge") inspired by classic dark-wood apothecary/whiskey lounge aesthetics.

### Visual Design System (Strict)
- Background: Deep espresso `#1b1410` with warm dark overlays (`rgba(27,20,16,0.72)` -> `rgba(27,20,16,0.88)`).
- Surface cards/inputs: `#241b15` with thin hairline borders `rgba(244,237,226,0.18)`.
- Primary accent: Burnished amber `#a86b2d` (hover `#bd7a35`), crisp square/subtle corners (`rounded-none` or `rounded-sm`).
- Typography: Display serif `Cormorant Garamond` (400/500/600, normal + italic) for logo, hero headlines, and section titles; clean sans `Inter` (300/400/500/600) for tracked uppercase eyebrows (`tracking-[0.22em]`), UI labels, and body copy.
- Primary text: Warm ivory `#f4ede2`; secondary/muted text: `#c9bfb0`.

### Layout & Header Rules
- Sticky top header (`h-20`, `#1b1410/95` with `backdrop-blur-sm` and subtle bottom hairline).
- Left: Two-line wordmark (`Sharp Studio.` in serif + `LOYALTYFLOW • BARBER & LOUNGE` tracked uppercase sublabel).
- Right: Customer card/bag icon, full-height amber primary CTA block (`Join loyalty ↗`), and minimalist 3-line hamburger menu toggling a slide-down drawer linking to `/join?salon=<id>`, `/display?salonId=<id>`, `/login`, and `/dashboard?salonId=<id>`.
- Full-bleed hero with dark warm gradient scrim, centered tracked eyebrow, two-line serif headline with italic second line, concise subcopy, stacked full-width amber primary CTA + bordered ghost secondary CTA, and minimal bottom location/action strip.

### Functional Preservation
- Do NOT break any existing LoyaltyFlow API calls, HttpOnly cookie/CSRF handling, QR generation/scanning, 60s challenge countdown, 20h cooldown display, reward redemption, reversal/void modals, card reissue, or `STOP`/opt-out logic.
- Default salon ID: `process.env.NEXT_PUBLIC_DEFAULT_SALON_ID || "83e174d3-1501-40c6-ac9c-3f3f1657c057"`.
