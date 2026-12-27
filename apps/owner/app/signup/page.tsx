"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch, setTabSessionSlot } from "../../lib/api";
import { COMMON_TIMEZONES, OwnerShell } from "../../lib/ui";

export default function SignupPage() {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [configError, setConfigError] = useState("");
  const [address, setAddress] = useState("");
  const [lat, setLat] = useState("");
  const [lng, setLng] = useState("");
  const [locBusy, setLocBusy] = useState(false);
  const [locNote, setLocNote] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const loadConfig = useCallback(() => {
    setConfigError("");
    setAllowed(null);
    ownerFetch<{ public_signup_enabled: boolean }>("/api/auth/config", { skipRefresh: true })
      .then((c) => setAllowed(Boolean(c.public_signup_enabled)))
      .catch(() => setConfigError("Cannot reach the server right now. Please try again in a moment."));
  }, []);

  useEffect(() => {
    loadConfig();
  }, [loadConfig]);

  function detectLocation() {
    if (!navigator.geolocation) {
      setLocNote("Location is not supported in this browser.");
      return;
    }
    setLocBusy(true);
    setLocNote("Detecting salon address…");
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const nextLat = pos.coords.latitude.toFixed(6);
        const nextLng = pos.coords.longitude.toFixed(6);
        setLat(nextLat);
        setLng(nextLng);
        try {
          const res = await ownerFetch<{ address: string }>(
            `/api/public/reverse-geocode?lat=${encodeURIComponent(nextLat)}&lng=${encodeURIComponent(nextLng)}`,
            { skipRefresh: true }
          );
          if (res.address) {
            setAddress(res.address);
            setLocNote("Current location captured and address filled.");
          } else {
            setLocNote("Location captured. Please confirm your street address above.");
          }
        } catch {
          setLocNote("Location captured. Address lookup unavailable — type your street address above.");
        } finally {
          setLocBusy(false);
        }
      },
      () => {
        setLocBusy(false);
        setLocNote("Could not access location. Allow location permission in your browser and try again.");
      },
      { enableHighAccuracy: true, timeout: 10000 }
    );
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    if (!lat.trim() || !lng.trim()) {
      setError("Tap 'Use my current location' so customers can stamp inside your salon.");
      setBusy(false);
      return;
    }
    try {
      const res = await ownerFetch<{ salon_id: string | null; session_slot?: string }>("/api/auth/register", {
        skipRefresh: true,
        body: {
          salon_name: f.get("salon_name"),
          address: address.trim(),
          full_name: f.get("full_name"),
          timezone: f.get("timezone"),
          latitude: Number(lat),
          longitude: Number(lng),
          email: f.get("email"),
          password: f.get("password"),
        },
      });
      setTabSessionSlot(res.session_slot || res.salon_id || "");
      window.location.href = res.salon_id
        ? `/verify-email?from=signup&salonId=${encodeURIComponent(res.salon_id)}`
        : "/verify-email?from=signup";
    } catch (err) {
      setError((err as Error).message);
      setBusy(false);
    }
  }

  return (
    <OwnerShell title="SIGN UP" showNav={false}>
      <p className="eyebrow">New Lounge</p>
      <h1 className="title">
        Register your <em>salon.</em>
      </h1>
      <p className="subtitle">Get your own rotating QR, menu, rewards, and customer dashboard.</p>
      {configError && (
        <div className="panel">
          <p className="toast error" role="alert" style={{ marginTop: 0 }}>
            {configError}
          </p>
          <button type="button" className="button secondary lg" onClick={loadConfig}>
            Try again
          </button>
        </div>
      )}
      {allowed === false && !configError && (
        <p className="toast error" role="alert">
          Public salon registration is disabled on this server. Ask a platform administrator to provision your salon.
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}
      {allowed !== false && !configError && (
        <form className="panel" onSubmit={submit}>
          <label htmlFor="s-name">
            Salon name
            <input id="s-name" className="field" name="salon_name" maxLength={160} required placeholder="Trend Studio" />
          </label>
          <label htmlFor="s-address">
            Salon address
            <textarea
              id="s-address"
              className="field"
              name="address"
              rows={2}
              maxLength={300}
              required
              value={address}
              onChange={(e) => setAddress(e.target.value)}
              placeholder="Tap 'Use my current location' to fill automatically"
            />
          </label>
          <div className="row between" style={{ marginBottom: 8, gap: 8 }}>
            <button type="button" className="button secondary lg" disabled={locBusy} onClick={detectLocation}>
              {locBusy ? "Detecting location…" : "Use my current location"}
            </button>
          </div>
          {lat && lng && (
            <p style={{ margin: "0 0 8px" }}>
              <span className="pill ok">✓ Salon location saved</span>
            </p>
          )}
          {locNote && (
            <p className="muted small" role="status" style={{ marginTop: 0 }}>
              {locNote}
            </p>
          )}
          <label htmlFor="s-owner">
            Your name
            <input id="s-owner" className="field" name="full_name" maxLength={160} defaultValue="Owner" />
          </label>
          <label htmlFor="s-tz">
            IANA timezone
            <input id="s-tz" className="field mono" name="timezone" list="tz-list" defaultValue="Asia/Kolkata" required />
            <datalist id="tz-list">
              {COMMON_TIMEZONES.map((tz) => (
                <option key={tz} value={tz} />
              ))}
            </datalist>
          </label>
          <label htmlFor="s-email">
            Owner email
            <input id="s-email" className="field" name="email" type="email" required autoComplete="email" />
          </label>
          <label htmlFor="s-pass">
            Password (10+ characters)
            <input id="s-pass" className="field" name="password" type="password" minLength={10} required autoComplete="new-password" />
          </label>
          <button className="button lg" disabled={busy}>
            {busy ? "Creating salon…" : "Create salon account"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            Already have an account? <Link href="/login">Sign in</Link>
          </p>
        </form>
      )}
    </OwnerShell>
  );
}
