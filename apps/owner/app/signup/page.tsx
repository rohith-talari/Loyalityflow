"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ownerFetch } from "../../lib/api";
import { COMMON_TIMEZONES, OwnerShell } from "../../lib/ui";

export default function SignupPage() {
  const [allowed, setAllowed] = useState<boolean | null>(null);
  const [configError, setConfigError] = useState("");
  const [lat, setLat] = useState("");
  const [lng, setLng] = useState("");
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
      setLocNote("Location is not supported in this browser. Enter coordinates manually.");
      return;
    }
    setLocNote("Detecting salon location…");
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        setLat(pos.coords.latitude.toFixed(6));
        setLng(pos.coords.longitude.toFixed(6));
        setLocNote("Salon GPS coordinates captured.");
      },
      () => setLocNote("Could not get location. Allow access or enter latitude and longitude manually."),
      { enableHighAccuracy: true, timeout: 10000 }
    );
  }

  async function submit(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    if (!lat.trim() || !lng.trim()) {
      setError("Add your salon's GPS location so customers can stamp at the counter.");
      setBusy(false);
      return;
    }
    try {
      await ownerFetch<{ salon_id: string | null }>("/api/auth/register", {
        skipRefresh: true,
        body: {
          salon_name: f.get("salon_name"),
          address: f.get("address"),
          full_name: f.get("full_name"),
          timezone: f.get("timezone"),
          latitude: Number(lat),
          longitude: Number(lng),
          email: f.get("email"),
          password: f.get("password"),
        },
      });
      window.location.href = "/verify-email?from=signup";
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
            <input id="s-name" className="field" name="salon_name" maxLength={160} required placeholder="Sharp Studio" />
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
              placeholder="12 MG Road, Indiranagar, Bengaluru"
            />
          </label>
          <div className="grid-2">
            <label htmlFor="s-lat">
              Latitude
              <input
                id="s-lat"
                className="field mono"
                type="number"
                step="any"
                required
                value={lat}
                onChange={(e) => setLat(e.target.value)}
                placeholder="12.9716"
              />
            </label>
            <label htmlFor="s-lng">
              Longitude
              <input
                id="s-lng"
                className="field mono"
                type="number"
                step="any"
                required
                value={lng}
                onChange={(e) => setLng(e.target.value)}
                placeholder="77.5946"
              />
            </label>
          </div>
          <button type="button" className="button secondary lg" style={{ marginBottom: 8 }} onClick={detectLocation}>
            Use my current location
          </button>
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
