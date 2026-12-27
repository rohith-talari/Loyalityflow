"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import "leaflet/dist/leaflet.css";
import type { Circle, Map as LeafletMap, Marker } from "leaflet";
import { ownerFetch } from "../lib/api";

type LocationPickerProps = {
  latitude: string;
  longitude: string;
  radiusMeters: number;
  disabled?: boolean;
  onChange: (lat: string, lng: string) => void;
  onAddressDetected?: (address: string) => void;
};

type GeoStatus = {
  kind: "ok" | "warn" | "error";
  text: string;
  showSteps?: boolean;
};

const DEFAULT_CENTER: [number, number] = [17.385, 78.4867];

function validCoords(latStr: string, lngStr: string): [number, number] | null {
  if (latStr.trim() === "" || lngStr.trim() === "") return null;
  const lat = Number(latStr);
  const lng = Number(lngStr);
  if (!Number.isFinite(lat) || !Number.isFinite(lng)) return null;
  if (lat < -90 || lat > 90 || lng < -180 || lng > 180) return null;
  if (Math.abs(lat) < 1e-6 && Math.abs(lng) < 1e-6) return null;
  return [lat, lng];
}

function getFreshPosition(timeoutMs = 15000): Promise<GeolocationPosition> {
  return new Promise((resolve, reject) => {
    navigator.geolocation.getCurrentPosition(resolve, reject, {
      enableHighAccuracy: true,
      timeout: timeoutMs,
      maximumAge: 0,
    });
  });
}

export function LocationPicker({
  latitude,
  longitude,
  radiusMeters,
  disabled = false,
  onChange,
  onAddressDetected,
}: LocationPickerProps) {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const mapRef = useRef<LeafletMap | null>(null);
  const markerRef = useRef<Marker | null>(null);
  const radiusCircleRef = useRef<Circle | null>(null);
  const accuracyCircleRef = useRef<Circle | null>(null);
  const onChangeRef = useRef(onChange);
  onChangeRef.current = onChange;

  const [busy, setBusy] = useState(false);
  const [accuracy, setAccuracy] = useState<number | null>(null);
  const [status, setStatus] = useState<GeoStatus | null>(null);
  const [mapReady, setMapReady] = useState(false);

  const parsed = validCoords(latitude, longitude);
  const safeRadius = Number.isFinite(radiusMeters) && radiusMeters >= 10 ? Math.min(radiusMeters, 5000) : 100;

  const lookupAddress = useCallback(
    async (latStr: string, lngStr: string) => {
      if (!onAddressDetected) return false;
      try {
        const res = await ownerFetch<{ address: string }>(
          `/api/public/reverse-geocode?lat=${encodeURIComponent(latStr)}&lng=${encodeURIComponent(lngStr)}`,
          { skipRefresh: true }
        );
        if (res.address) {
          onAddressDetected(res.address);
          return true;
        }
      } catch {}
      return false;
    },
    [onAddressDetected]
  );

  // Initialize Leaflet map once (client-only dynamic import).
  useEffect(() => {
    let cancelled = false;
    if (!containerRef.current || mapRef.current) return;

    import("leaflet").then((L) => {
      if (cancelled || !containerRef.current || mapRef.current) return;
      const start = validCoords(latitude, longitude) ?? DEFAULT_CENTER;
      const zoom = validCoords(latitude, longitude) ? 17 : 12;

      const map = L.map(containerRef.current, {
        center: start,
        zoom,
        scrollWheelZoom: false,
      });

      L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
        maxZoom: 19,
        attribution: "&copy; OpenStreetMap contributors",
      }).addTo(map);

      const pinIcon = L.divIcon({
        className: "lf-map-pin",
        html: '<div style="width:22px;height:22px;border-radius:50% 50% 50% 0;background:#d98a3f;border:2px solid #fff;transform:rotate(-45deg);box-shadow:0 2px 8px rgba(0,0,0,0.5);"></div>',
        iconSize: [22, 22],
        iconAnchor: [11, 22],
      });

      const marker = L.marker(start, {
        draggable: !disabled,
        icon: pinIcon,
      }).addTo(map);

      const radCircle = L.circle(start, {
        radius: safeRadius,
        color: "#d98a3f",
        fillColor: "#d98a3f",
        fillOpacity: 0.16,
        weight: 2,
      }).addTo(map);

      marker.on("dragend", () => {
        const pos = marker.getLatLng();
        setAccuracy(null);
        onChangeRef.current(pos.lat.toFixed(6), pos.lng.toFixed(6));
        setStatus({
          kind: "ok",
          text: "Pin moved. Confirm the street address or tap 'Fill address from pin', then save.",
        });
      });

      if (!disabled) {
        map.on("click", (evt) => {
          const { lat, lng } = evt.latlng;
          marker.setLatLng([lat, lng]);
          radCircle.setLatLng([lat, lng]);
          setAccuracy(null);
          onChangeRef.current(lat.toFixed(6), lng.toFixed(6));
          setStatus({
            kind: "ok",
            text: "Pin moved. Confirm the street address or tap 'Fill address from pin', then save.",
          });
        });
      }

      mapRef.current = map;
      markerRef.current = marker;
      radiusCircleRef.current = radCircle;
      setMapReady(true);
      setTimeout(() => map.invalidateSize(), 150);
    });

    return () => {
      cancelled = true;
      if (mapRef.current) {
        mapRef.current.remove();
        mapRef.current = null;
        markerRef.current = null;
        radiusCircleRef.current = null;
        accuracyCircleRef.current = null;
      }
    };
    // Intentionally initialize map once on mount; updates sync in the effect below.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Sync pin, allowed radius circle, and GPS accuracy circle whenever coordinates/radius/accuracy change.
  useEffect(() => {
    const map = mapRef.current;
    const marker = markerRef.current;
    const radCircle = radiusCircleRef.current;
    if (!mapReady || !map || !marker || !radCircle) return;

    const coords = validCoords(latitude, longitude);
    radCircle.setRadius(safeRadius);
    if (coords) {
      marker.setLatLng(coords);
      radCircle.setLatLng(coords);
      map.panTo(coords, { animate: true });
    }
    if (disabled) {
      marker.dragging?.disable();
    } else {
      marker.dragging?.enable();
    }

    import("leaflet").then((L) => {
      if (!mapRef.current) return;
      if (accuracyCircleRef.current) {
        accuracyCircleRef.current.remove();
        accuracyCircleRef.current = null;
      }
      if (coords && accuracy !== null && accuracy > 0) {
        accuracyCircleRef.current = L.circle(coords, {
          radius: accuracy,
          color: accuracy > 50 ? "#ef4444" : "#38bdf8",
          fillColor: accuracy > 50 ? "#ef4444" : "#38bdf8",
          fillOpacity: 0.12,
          dashArray: "5, 5",
          weight: 1.5,
        }).addTo(mapRef.current);
      }
    });
  }, [mapReady, latitude, longitude, safeRadius, accuracy, disabled]);

  async function detectLocation() {
    if (disabled) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setStatus({
        kind: "error",
        text: "Location is not supported in this browser. Drag the pin on the map or enter latitude/longitude manually.",
      });
      return;
    }
    setBusy(true);
    setStatus({ kind: "ok", text: "Getting a fresh high-accuracy GPS reading…" });
    let pos: GeolocationPosition | null = null;
    let lastErr: GeolocationPositionError | null = null;

    for (let attempt = 0; attempt < 2; attempt++) {
      try {
        pos = await getFreshPosition(15000);
        break;
      } catch (err) {
        lastErr = err as GeolocationPositionError;
        if (lastErr.code === 1) break; // Permission denied: don't retry automatically.
      }
    }

    if (!pos) {
      setBusy(false);
      if (lastErr?.code === 1) {
        setStatus({
          kind: "error",
          text: "Location permission is blocked. Allow location access in your browser, then retry — or drag the pin on the map.",
          showSteps: true,
        });
      } else if (lastErr?.code === 2) {
        setStatus({
          kind: "error",
          text: "GPS / location services appear to be off or unavailable. Turn on location, move near a window, and retry — or drag the pin.",
          showSteps: true,
        });
      } else if (lastErr?.code === 3) {
        setStatus({
          kind: "error",
          text: "Location timed out after retrying. Step closer to a window and retry — or drag the pin / enter coordinates manually.",
        });
      } else {
        setStatus({
          kind: "error",
          text: "Could not read your location. Retry, drag the pin on the map, or enter latitude/longitude manually.",
        });
      }
      return;
    }

    const nextLat = pos.coords.latitude.toFixed(6);
    const nextLng = pos.coords.longitude.toFixed(6);
    const acc = Number.isFinite(pos.coords.accuracy) ? Math.round(pos.coords.accuracy) : null;
    setAccuracy(acc);
    onChange(nextLat, nextLng);
    mapRef.current?.setView([pos.coords.latitude, pos.coords.longitude], 18);

    const addrOk = await lookupAddress(nextLat, nextLng);
    setBusy(false);

    if (acc !== null && acc > 50) {
      setStatus({
        kind: "warn",
        text: `Weak GPS accuracy (±${acc} m — over 50 m). Retry near a window or drag the pin directly onto your salon entrance before saving.${addrOk ? " Address updated from reading." : ""}`,
      });
    } else {
      setStatus({
        kind: "ok",
        text: `Location captured${acc !== null ? ` (±${acc} m accuracy)` : ""}${addrOk ? " and address filled" : ""}. Check the pin on the map, then save.`,
      });
    }
  }

  return (
    <div style={{ margin: "10px 0 14px" }}>
      <div className="row between" style={{ gap: 8, flexWrap: "wrap", marginBottom: 8 }}>
        <span className={parsed ? "pill ok" : "pill warn"}>
          {parsed ? "✓ Salon coordinates set" : "Location not set yet"}
        </span>
        <span className="muted small">
          Allowed radius: <strong>{safeRadius} m</strong>
          {accuracy !== null ? (
            <>
              {" · "}GPS accuracy:{" "}
              <strong style={{ color: accuracy > 50 ? "var(--danger-text)" : undefined }}>
                ±{accuracy} m
              </strong>
            </>
          ) : null}
        </span>
      </div>

      {!disabled && (
        <div className="row" style={{ gap: 8, flexWrap: "wrap", marginBottom: 10 }}>
          <button
            type="button"
            className="button secondary"
            disabled={busy}
            onClick={() => void detectLocation()}
          >
            {busy ? "Getting GPS…" : "Use my current location"}
          </button>
          {parsed && onAddressDetected && (
            <button
              type="button"
              className="button secondary"
              disabled={busy}
              onClick={async () => {
                setBusy(true);
                const ok = await lookupAddress(parsed[0].toFixed(6), parsed[1].toFixed(6));
                setBusy(false);
                setStatus(
                  ok
                    ? { kind: "ok", text: "Street address filled from the pin location." }
                    : { kind: "warn", text: "Could not look up an address for this pin. Type it above." }
                );
              }}
            >
              Fill address from pin
            </button>
          )}
        </div>
      )}

      {status && (
        <div
          className={`toast ${status.kind === "error" ? "error" : status.kind === "warn" ? "" : "ok"}`}
          role="status"
          style={status.kind === "warn" ? { borderColor: "var(--accent-amber)", marginBottom: 10 } : { marginBottom: 10 }}
        >
          <p style={{ margin: 0 }}>{status.text}</p>
          {status.showSteps && (
            <p className="muted small" style={{ margin: "6px 0 0" }}>
              Android Chrome: lock/tune icon → Permissions → Location → Allow. iPhone Safari: Settings → Privacy &amp;
              Security → Location Services → Safari Websites → While Using.
            </p>
          )}
        </div>
      )}

      <div
        ref={containerRef}
        aria-label="Salon location map with draggable pin"
        style={{
          width: "100%",
          height: 260,
          borderRadius: 10,
          overflow: "hidden",
          border: "1px solid var(--border-hairline, #2a241f)",
          background: "#111",
          marginBottom: 10,
          zIndex: 1,
        }}
      />
      <p className="muted small" style={{ margin: "-4px 0 10px" }}>
        Amber circle = customer check-in radius ({safeRadius} m). Dashed circle = last GPS accuracy. Drag the pin or tap
        the map to fine-tune.
      </p>

      <div className="grid-2">
        <label htmlFor="lp-lat">
          Latitude
          <input
            id="lp-lat"
            className="field mono"
            type="number"
            step="0.000001"
            min={-90}
            max={90}
            value={latitude}
            disabled={disabled}
            onChange={(e) => {
              setAccuracy(null);
              onChange(e.target.value, longitude);
            }}
            placeholder="17.432600"
          />
        </label>
        <label htmlFor="lp-lng">
          Longitude
          <input
            id="lp-lng"
            className="field mono"
            type="number"
            step="0.000001"
            min={-180}
            max={180}
            value={longitude}
            disabled={disabled}
            onChange={(e) => {
              setAccuracy(null);
              onChange(latitude, e.target.value);
            }}
            placeholder="78.407100"
          />
        </label>
      </div>
    </div>
  );
}
