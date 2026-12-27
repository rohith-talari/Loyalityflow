"use client";
import { useState } from "react";
import { ownerFetch } from "../lib/api";

type LocationPickerProps = {
  latitude: string;
  longitude: string;
  radiusMeters?: number;
  disabled?: boolean;
  onChange: (lat: string, lng: string) => void;
  onAddressDetected?: (address: string) => void;
};

function hasSavedCoords(latStr: string, lngStr: string): boolean {
  if (latStr.trim() === "" || lngStr.trim() === "") return false;
  const lat = Number(latStr);
  const lng = Number(lngStr);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return false;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return false;
  return !(Math.abs(lat) < 1e-6 && Math.abs(lng) < 1e-6);
}

export function LocationPicker({
  latitude,
  longitude,
  disabled = false,
  onChange,
  onAddressDetected,
}: LocationPickerProps) {
  const [busy, setBusy] = useState(false);
  const [note, setNote] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  const saved = hasSavedCoords(latitude, longitude);

  function detectLocation() {
    if (disabled) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setNote({ kind: "error", text: "Location is not supported in this browser. Type your address above." });
      return;
    }
    setBusy(true);
    setNote(null);
    navigator.geolocation.getCurrentPosition(
      async (pos) => {
        const nextLat = pos.coords.latitude.toFixed(6);
        const nextLng = pos.coords.longitude.toFixed(6);
        onChange(nextLat, nextLng);
        try {
          if (onAddressDetected) {
            const res = await ownerFetch<{ address: string }>(
              `/api/public/reverse-geocode?lat=${encodeURIComponent(nextLat)}&lng=${encodeURIComponent(nextLng)}`,
              { skipRefresh: true }
            );
            if (res.address) {
              onAddressDetected(res.address);
              setNote({ kind: "ok", text: "Salon address updated from your current location." });
            } else {
              setNote({ kind: "ok", text: "Location saved. Please confirm your street address above." });
            }
          } else {
            setNote({ kind: "ok", text: "Location saved." });
          }
        } catch {
          setNote({ kind: "ok", text: "Location saved. Address lookup unavailable — confirm your address above." });
        } finally {
          setBusy(false);
        }
      },
      (err) => {
        setBusy(false);
        if (err.code === 1) {
          setNote({ kind: "error", text: "Location permission denied. Allow location in your browser or type your address above." });
        } else {
          setNote({ kind: "error", text: "Couldn't read your current location. Type your address above or try again." });
        }
      },
      { enableHighAccuracy: true, timeout: 12000, maximumAge: 0 }
    );
  }

  return (
    <div style={{ margin: "6px 0 14px" }}>
      <div className="row" style={{ gap: 8, flexWrap: "wrap", alignItems: "center" }}>
        {!disabled && (
          <button type="button" className="button secondary" disabled={busy} onClick={detectLocation}>
            {busy ? "Detecting address…" : "Use my current location"}
          </button>
        )}
        {saved && <span className="pill ok">✓ Salon location saved</span>}
      </div>
      {note && (
        <p
          className={note.kind === "error" ? "toast error" : "muted small"}
          role="status"
          style={{ marginTop: 8, marginBottom: 0 }}
        >
          {note.text}
        </p>
      )}
    </div>
  );
}
