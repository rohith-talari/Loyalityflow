"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, ownerFetch, ownerLoginUrl, setTabSessionSlot } from "../../lib/api";
import { COMMON_TIMEZONES, LoadingPanel, OwnerShell } from "../../lib/ui";

type MeResponse = {
  user: { id: string; email: string; role: string; salon_id: string | null };
  salons: { id: string; name: string; timezone: string }[];
};

type SettingsData = {
  salon: {
    id: string;
    salon_code?: string;
    name: string;
    address: string;
    email: string;
    email_verified: boolean;
    email_verified_at: string | null;
    kiosk_link_enabled: boolean;
    kiosk_token_created_at: string | null;
    timezone: string;
    cooldown_hours: number;
    latitude: number | null;
    longitude: number | null;
    geofence_radius_meters: number;
    birthday_emails_enabled: boolean;
    winback_emails_enabled: boolean;
    service_reminders_enabled: boolean;
    sms_reminders_enabled: boolean;
    winback_days: number;
    email_from_name: string;
    reply_to_email: string;
    google_review_url?: string;
    google_review_supported?: boolean;
  };
  program: {
    stamps_required: number;
    reward_name: string;
    reward_validity_days: number;
    referral_bonus_stamps: number;
  };
  email_stats: {
    opted_in: number;
    opted_out: number;
    smtp_configured: boolean;
    provider?: string;
    provider_configured?: boolean;
    from_email?: string | null;
    daily_limit?: number;
    sent_today?: number;
    global_marketing_remaining?: number;
    otp_reserved_daily?: number;
  };
  sms_stats?: { opted_in: number; provider_configured: boolean; provider: string };
  staff: { id: string; email: string; full_name: string; role: string; active: boolean }[];
};

export default function SettingsPage() {
  const [me, setMe] = useState<MeResponse | null>(null);
  const [salonId, setSalonId] = useState("");
  const [data, setData] = useState<SettingsData | null>(null);
  const [addressInput, setAddressInput] = useState("");
  const [latInput, setLatInput] = useState("");
  const [lngInput, setLngInput] = useState("");
  const [locBusy, setLocBusy] = useState(false);
  const [kioskUrlOnce, setKioskUrlOnce] = useState("");
  const [kioskCopied, setKioskCopied] = useState(false);
  const [notice, setNotice] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

  useEffect(() => {
    const req = new URLSearchParams(window.location.search).get("salonId") ?? "";
    const curNext = window.location.pathname + window.location.search;
    ownerFetch<MeResponse>("/api/auth/me")
      .then((res) => {
        setMe(res);
        const isAdmin = res.user.role === "platform_admin";
        if (!isAdmin && req && res.user.salon_id !== req) {
          window.location.href = ownerLoginUrl(curNext, { add: true });
          return;
        }
        const chosen = isAdmin ? req || res.salons[0]?.id || "" : res.user.salon_id || "";
        if (!isAdmin && chosen) setTabSessionSlot(chosen);
        setSalonId(chosen);
      })
      .catch(() => {
        window.location.href = ownerLoginUrl(curNext);
      });
  }, []);

  const load = useCallback(async () => {
    if (!salonId) return;
    try {
      const d = await ownerFetch<SettingsData>(`/api/salons/${encodeURIComponent(salonId)}/settings`);
      setData(d);
      setAddressInput(d.salon.address || "");
      setLatInput(d.salon.latitude !== null ? String(d.salon.latitude) : "");
      setLngInput(d.salon.longitude !== null ? String(d.salon.longitude) : "");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = ownerLoginUrl(window.location.pathname + window.location.search);
        return;
      }
      setNotice({ kind: "error", text: (e as Error).message });
    }
  }, [salonId]);

  useEffect(() => {
    void load();
  }, [load]);

  const isOwner = me && ["owner", "platform_admin"].includes(me.user.role);
  const isAdmin = me?.user.role === "platform_admin";

  async function saveSettings(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const f = new FormData(e.currentTarget);
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/settings`, {
        method: "PATCH",
        body: {
          name: f.get("name"),
          address: addressInput.trim(),
          timezone: f.get("timezone"),
          cooldown_hours: Number(f.get("cooldown_hours")),
          geofence_radius_meters: Number(f.get("geofence_radius_meters")),
          latitude: latInput.trim() === "" ? null : Number(latInput),
          longitude: lngInput.trim() === "" ? null : Number(lngInput),
          stamps_required: Number(f.get("stamps_required")),
          reward_name: f.get("reward_name"),
          reward_validity_days: Number(f.get("reward_validity_days")),
          referral_bonus_stamps: Number(f.get("referral_bonus_stamps")),
          birthday_emails_enabled: f.get("birthday_emails_enabled") === "on",
          winback_emails_enabled: f.get("winback_emails_enabled") === "on",
          service_reminders_enabled: f.get("service_reminders_enabled") === "on",
          sms_reminders_enabled: f.get("sms_reminders_enabled") === "on",
          winback_days: Number(f.get("winback_days")),
          email_from_name: f.get("email_from_name"),
          reply_to_email: f.get("reply_to_email"),
          ...(data?.salon.google_review_supported ? { google_review_url: String(f.get("google_review_url") || "").trim() } : {}),
        },
      });
      setNotice({ kind: "ok", text: "Settings saved." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function addStaff(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      await ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/staff`, {
        body: {
          full_name: f.get("full_name"),
          email: f.get("email"),
          password: f.get("password"),
          role: f.get("role"),
        },
      });
      form.reset();
      setNotice({ kind: "ok", text: "Team member added." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function changePassword(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      await ownerFetch("/api/auth/change-password", {
        body: { current_password: f.get("current_password"), new_password: f.get("new_password") },
      });
      form.reset();
      setNotice({ kind: "ok", text: "Password updated and other sessions revoked." });
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function createSalon(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const form = e.currentTarget;
    const f = new FormData(form);
    try {
      const res = await ownerFetch<{ id: string; name: string }>("/api/admin/salons", {
        body: {
          name: f.get("name"),
          timezone: f.get("timezone"),
          owner_email: f.get("owner_email") || undefined,
          owner_password: f.get("owner_password") || undefined,
        },
      });
      form.reset();
      setNotice({ kind: "ok", text: `Provisioned salon "${res.name}" (${res.id})` });
      const refreshed = await ownerFetch<MeResponse>("/api/auth/me");
      setMe(refreshed);
      setSalonId(res.id);
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function generateKioskLink() {
    setNotice(null);
    setKioskCopied(false);
    try {
      const url = isAdmin
        ? `/api/salons/${encodeURIComponent(salonId)}/kiosk-link`
        : "/api/owner/kiosk-link";
      const res = await ownerFetch<{ kiosk_url: string; kiosk_path: string }>(url, { body: {} });
      const resolved = res.kiosk_url.startsWith("http")
        ? res.kiosk_url
        : `${window.location.origin}${res.kiosk_path}`;
      setKioskUrlOnce(resolved);
      setNotice({ kind: "ok", text: "New reception kiosk link generated. Copy it now — it is stored hashed and shown only once." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  async function revokeKioskLink() {
    setNotice(null);
    setKioskUrlOnce("");
    try {
      const url = isAdmin
        ? `/api/salons/${encodeURIComponent(salonId)}/kiosk-link`
        : "/api/owner/kiosk-link";
      await ownerFetch(url, { method: "DELETE" });
      setNotice({ kind: "ok", text: "Kiosk link revoked. Any tablet using it must be updated." });
      await load();
    } catch (err) {
      setNotice({ kind: "error", text: (err as Error).message });
    }
  }

  return (
    <OwnerShell title="SETTINGS" brandName={data?.salon.name} salonId={salonId}>
      <div className="row between" style={{ gap: 8, flexWrap: "wrap" }}>
        <div>
          <p className="eyebrow">Configuration</p>
          <h1 className="title" style={{ marginTop: 0 }}>
            Salon <em>settings.</em>
          </h1>
        </div>
        {isAdmin && (
          <Link href="/salons" className="button secondary">
            ← All Salons
          </Link>
        )}
      </div>

      {notice && (
        <p className={`toast ${notice.kind === "error" ? "error" : "ok"}`} role="status">
          {notice.text}
        </p>
      )}
      {!data && !notice && <LoadingPanel text="Loading settings…" />}

      {data && (
        <>
          {!data.salon.email_verified && isOwner && (
            <p className="toast" role="status" style={{ borderColor: "var(--accent-amber)" }}>
              Salon email ({data.salon.email || "not set"}) is not verified yet. Your QR keeps working.{" "}
              <Link href="/verify-email">Verify email →</Link>
            </p>
          )}

          <form className="panel" onSubmit={saveSettings}>
            <h2 style={{ marginTop: 0 }}>Location &amp; check-in rules</h2>
            <label htmlFor="st-name">
              Salon name
              <input id="st-name" className="field" name="name" defaultValue={data.salon.name} key={`n-${data.salon.id}`} required disabled={!isOwner} />
            </label>
            <label htmlFor="st-addr">
              Salon address
              <textarea
                id="st-addr"
                className="field"
                name="address"
                rows={2}
                maxLength={300}
                value={addressInput}
                onChange={(e) => setAddressInput(e.target.value)}
                disabled={!isOwner}
              />
            </label>
            <label htmlFor="st-review">
              Google review link (optional)
              <input
                id="st-review"
                className="field mono"
                name="google_review_url"
                type="url"
                maxLength={500}
                placeholder="https://g.page/r/.../review"
                defaultValue={data.salon.google_review_url || ""}
                key={`grv-${data.salon.id}`}
                disabled={!isOwner || data.salon.google_review_supported === false}
              />
            </label>
            <p className="muted small" style={{ margin: "-8px 0 14px" }}>
              {data.salon.google_review_supported === false
                ? "Run migrations 0011 and 0012 on the database to enable direct Google review prompts & 1/4-badge rewards."
                : "When set, customers are automatically prompted to review your salon after earning a badge (1 review per customer; +1 stamp / 1/4 badge after you verify it)."}
            </p>
            <p className="muted small" style={{ marginTop: 0 }}>
              {data.salon.salon_code && (
                <>
                  Salon Code: <strong className="mono">{data.salon.salon_code}</strong> •{" "}
                </>
              )}
              Email: <strong>{data.salon.email || "—"}</strong>{" "}
              <span className={data.salon.email_verified ? "pill ok" : "pill warn"}>
                {data.salon.email_verified ? "Verified" : "Unverified"}
              </span>
            </p>
            <label htmlFor="st-tz">
              IANA timezone
              <input id="st-tz" className="field mono" name="timezone" list="iana-tz-list" defaultValue={data.salon.timezone} key={`tz-${data.salon.id}`} required disabled={!isOwner} />
              <datalist id="iana-tz-list">
                {COMMON_TIMEZONES.map((tz) => (
                  <option key={tz} value={tz} />
                ))}
              </datalist>
            </label>
            <p style={{ margin: "0 0 10px" }}>
              <span className={latInput && lngInput ? "pill ok" : "pill warn"}>
                {latInput && lngInput ? "✓ Salon location set for check-ins" : "Location not set yet"}
              </span>
            </p>
            {isOwner && (
              <button
                type="button"
                className="button secondary lg"
                style={{ marginBottom: 14 }}
                disabled={locBusy}
                onClick={() => {
                  if (!navigator.geolocation) {
                    setNotice({ kind: "error", text: "Geolocation is not supported in this browser." });
                    return;
                  }
                  setLocBusy(true);
                  navigator.geolocation.getCurrentPosition(
                    async (pos) => {
                      const nextLat = pos.coords.latitude.toFixed(6);
                      const nextLng = pos.coords.longitude.toFixed(6);
                      setLatInput(nextLat);
                      setLngInput(nextLng);
                      try {
                        const res = await ownerFetch<{ address: string }>(
                          `/api/public/reverse-geocode?lat=${encodeURIComponent(nextLat)}&lng=${encodeURIComponent(nextLng)}`,
                          { skipRefresh: true }
                        );
                        if (res.address) {
                          setAddressInput(res.address);
                          setNotice({ kind: "ok", text: "Current location captured and salon address updated — tap Save settings to apply." });
                        } else {
                          setNotice({ kind: "ok", text: "Current location captured — tap Save settings to apply." });
                        }
                      } catch {
                        setNotice({ kind: "ok", text: "Current location captured — address lookup unavailable, update address text if needed and tap Save settings." });
                      } finally {
                        setLocBusy(false);
                      }
                    },
                    () => {
                      setLocBusy(false);
                      setNotice({ kind: "error", text: "Location permission denied. Allow location access in your browser and try again." });
                    },
                    { enableHighAccuracy: true, timeout: 10000 }
                  );
                }}
              >
                {locBusy ? "Detecting location…" : "Use my current location"}
              </button>
            )}
            <div className="grid-2">
              <label htmlFor="st-rad">
                Radius (meters)
                <input id="st-rad" className="field" name="geofence_radius_meters" type="number" min={10} max={5000} defaultValue={data.salon.geofence_radius_meters} key={`gr-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-cd">
                Cooldown (hours)
                <input id="st-cd" className="field" name="cooldown_hours" type="number" min={0} max={168} defaultValue={data.salon.cooldown_hours} key={`cd-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>

            <h3>Reward rules</h3>
            <label htmlFor="st-rn">
              Reward name
              <input id="st-rn" className="field" name="reward_name" defaultValue={data.program.reward_name} key={`rn-${data.salon.id}`} required disabled={!isOwner} />
            </label>
            <div className="grid-2">
              <label htmlFor="st-sr">
                Stamps required
                <input id="st-sr" className="field" name="stamps_required" type="number" min={2} max={50} defaultValue={data.program.stamps_required} key={`sr-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rv">
                Validity (days)
                <input id="st-rv" className="field" name="reward_validity_days" type="number" min={1} max={365} defaultValue={data.program.reward_validity_days} key={`rv-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rb">
                Referral bonus
                <input id="st-rb" className="field" name="referral_bonus_stamps" type="number" min={0} max={10} defaultValue={data.program.referral_bonus_stamps} key={`rb-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-wb">
                Win-back (days)
                <input id="st-wb" className="field" name="winback_days" type="number" min={1} max={365} defaultValue={data.salon.winback_days} key={`wb-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>

            <h3>Email campaigns</h3>
            <div className="grid-2">
              <label htmlFor="st-ef">
                From name
                <input id="st-ef" className="field" name="email_from_name" defaultValue={data.salon.email_from_name} key={`ef-${data.salon.id}`} disabled={!isOwner} />
              </label>
              <label htmlFor="st-rt">
                Reply-to email
                <input id="st-rt" className="field" name="reply_to_email" type="email" defaultValue={data.salon.reply_to_email} key={`rt-${data.salon.id}`} disabled={!isOwner} />
              </label>
            </div>
            <label className="check">
              <input type="checkbox" name="birthday_emails_enabled" defaultChecked={data.salon.birthday_emails_enabled} key={`be-${data.salon.id}`} disabled={!isOwner} />
              <span>Send birthday emails to opted-in clients</span>
            </label>
            <label className="check">
              <input type="checkbox" name="winback_emails_enabled" defaultChecked={data.salon.winback_emails_enabled} key={`we-${data.salon.id}`} disabled={!isOwner} />
              <span>Send win-back emails after inactivity window</span>
            </label>
            <label className="check">
              <input type="checkbox" name="service_reminders_enabled" defaultChecked={data.salon.service_reminders_enabled} key={`sr-rem-${data.salon.id}`} disabled={!isOwner} />
              <span>Send haircut &amp; treatment reminders (per service schedule)</span>
            </label>
            <label className="check">
              <input type="checkbox" name="sms_reminders_enabled" defaultChecked={data.salon.sms_reminders_enabled} key={`sms-rem-${data.salon.id}`} disabled={!isOwner} />
              <span>Send reminders by SMS to opted-in clients</span>
            </label>
            <div className="row between muted small" style={{ margin: "10px 0 6px" }}>
              <span>Email opt-in: {data.email_stats.opted_in}</span>
              <span>Opted out: {data.email_stats.opted_out}</span>
              <span>
                Email: {data.email_stats.provider || "none"}{" "}
                {data.email_stats.provider_configured ? "(ready)" : "(not set)"}
              </span>
            </div>
            {data.email_stats.daily_limit !== undefined && (
              <div className="row between muted small" style={{ margin: "0 0 6px" }}>
                <span>
                  Sent today: {data.email_stats.sent_today ?? 0}/{data.email_stats.daily_limit}
                </span>
                <span>
                  Shared left: {data.email_stats.global_marketing_remaining ?? 0} ({data.email_stats.otp_reserved_daily ?? 0} OTP reserved)
                </span>
              </div>
            )}
            {data.sms_stats && (
              <div style={{ margin: "0 0 14px" }}>
                <div className="row between muted small">
                  <span>SMS opt-in: {data.sms_stats.opted_in}</span>
                  <span>SMS: {data.sms_stats.provider_configured ? data.sms_stats.provider : "not set"}</span>
                </div>
                {!data.sms_stats.provider_configured && (
                  <p className="small" style={{ color: "var(--danger-text)", margin: "4px 0 0" }}>
                    To send real SMS, set BREVO_SMS_ENABLED=true (reuses BREVO_API_KEY), Twilio credentials (TWILIO_ACCOUNT_SID, TWILIO_AUTH_TOKEN, TWILIO_FROM_NUMBER), or SMS_WEBHOOK_URL on Render.
                  </p>
                )}
              </div>
            )}
            {isOwner && <button className="button lg">Save settings</button>}
          </form>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Reception tablet kiosk link</h2>
            <p className="muted small" style={{ marginTop: 0 }}>
              Open your rotating QR on a reception tablet without logging in. This link can only view this salon&apos;s QR and is stored hashed.
            </p>
            <p className="small" style={{ margin: "0 0 10px" }}>
              Status:{" "}
              <span className={data.salon.kiosk_link_enabled ? "pill ok" : "pill"}>
                {data.salon.kiosk_link_enabled ? "Active" : "Not generated"}
              </span>
            </p>
            {kioskUrlOnce && (
              <div className="panel" style={{ borderColor: "var(--accent-amber)", marginBottom: 12 }}>
                <strong className="small">Copy this link now (shown once):</strong>
                <p className="mono small" style={{ wordBreak: "break-all" }}>
                  {kioskUrlOnce}
                </p>
                <div className="grid-2">
                  <button
                    type="button"
                    className="button secondary"
                    onClick={() => {
                      navigator.clipboard?.writeText(kioskUrlOnce).then(() => setKioskCopied(true)).catch(() => {});
                    }}
                  >
                    {kioskCopied ? "Copied!" : "Copy link"}
                  </button>
                  <a href={kioskUrlOnce} className="button" target="_blank" rel="noreferrer">
                    Open kiosk
                  </a>
                </div>
              </div>
            )}
            {isOwner && (
              <div className="grid-2">
                <button type="button" className="button lg" onClick={() => void generateKioskLink()}>
                  {data.salon.kiosk_link_enabled ? "Regenerate link" : "Generate kiosk link"}
                </button>
                {data.salon.kiosk_link_enabled && (
                  <button type="button" className="button danger lg" onClick={() => void revokeKioskLink()}>
                    Revoke link
                  </button>
                )}
              </div>
            )}
          </section>

          <section className="panel">
            <h2 style={{ marginTop: 0 }}>Team members</h2>
            {data.staff.map((m) => (
              <div className="item" key={m.id}>
                <div>
                  <strong>{m.email}</strong>
                  <div className="muted small">
                    {m.role} {!m.active && "• deactivated"}
                  </div>
                </div>
                {isOwner && m.active && (m.role !== "owner" || isAdmin) && m.id !== me?.user.id && (
                  <button
                    type="button"
                    className="button danger"
                    onClick={() =>
                      ownerFetch(`/api/salons/${encodeURIComponent(salonId)}/staff/${m.id}/deactivate`, { body: {} })
                        .then(() => {
                          setNotice({ kind: "ok", text: `Deactivated ${m.email}` });
                          return load();
                        })
                        .catch((err) => setNotice({ kind: "error", text: (err as Error).message }))
                    }
                  >
                    Deactivate
                  </button>
                )}
              </div>
            ))}
            {isOwner && (
              <form onSubmit={addStaff} style={{ marginTop: 18, paddingTop: 14, borderTop: "1px solid var(--border-hairline)" }}>
                <h3 style={{ marginTop: 0 }}>Add team member</h3>
                <label>
                  Full name
                  <input className="field" name="full_name" />
                </label>
                <label>
                  Email
                  <input className="field" name="email" type="email" required />
                </label>
                <label>
                  Temporary password (10+ chars)
                  <input className="field" name="password" type="password" minLength={10} required />
                </label>
                <label>
                  Role
                  <select className="field" name="role">
                    <option value="staff">Staff</option>
                    <option value="manager">Manager</option>
                    {isAdmin && <option value="owner">Owner</option>}
                  </select>
                </label>
                <button className="button lg">Add team member</button>
              </form>
            )}
          </section>

          <form className="panel" onSubmit={changePassword}>
            <h2 style={{ marginTop: 0 }}>Change my password</h2>
            <label htmlFor="pw-cur">
              Current password
              <input id="pw-cur" className="field" name="current_password" type="password" required />
            </label>
            <label htmlFor="pw-new">
              New password (10+ chars)
              <input id="pw-new" className="field" name="new_password" type="password" minLength={10} required />
            </label>
            <button className="button secondary lg">Update password</button>
          </form>

          {isAdmin && (
            <form className="panel" onSubmit={createSalon}>
              <h2 style={{ marginTop: 0 }}>Platform admin • Provision salon</h2>
              <label htmlFor="ad-name">
                Salon name
                <input id="ad-name" className="field" name="name" required />
              </label>
              <label htmlFor="ad-tz">
                Timezone
                <input id="ad-tz" className="field mono" name="timezone" list="iana-tz-list" defaultValue="Asia/Kolkata" required />
              </label>
              <label htmlFor="ad-email">
                Owner email (optional)
                <input id="ad-email" className="field" name="owner_email" type="email" />
              </label>
              <label htmlFor="ad-pass">
                Owner password (optional, 10+ chars)
                <input id="ad-pass" className="field" name="owner_password" type="password" minLength={10} />
              </label>
              <button className="button lg">Create salon</button>
            </form>
          )}
        </>
      )}
    </OwnerShell>
  );
}
