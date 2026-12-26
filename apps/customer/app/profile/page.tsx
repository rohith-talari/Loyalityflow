"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch, generateIdempotencyKey } from "../../lib/api";
import { CustomerShell, LoadingPanel } from "../../lib/ui";

type ServiceOption = { id: string; name: string; reminder_days: number | null };

type ProfileData = {
  member_code: string;
  salon_id: string;
  salon: string;
  name: string;
  email: string | null;
  email_verified: boolean;
  phone: string | null;
  birthday: string | null;
  marketing_ok: boolean;
  sms_ok: boolean;
  preferred_service_id: string | null;
  services: ServiceOption[];
};

export default function ProfilePage() {
  const [profile, setProfile] = useState<ProfileData | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [birthday, setBirthday] = useState("");
  const [preferredServiceId, setPreferredServiceId] = useState("");
  const [notice, setNotice] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    try {
      const d = await customerFetch<ProfileData>("/api/customer/card");
      setProfile(d);
      setName(d.name);
      setPhone(d.phone ?? "");
      setBirthday(d.birthday ?? "");
      setPreferredServiceId(d.preferred_service_id ?? "");
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        window.location.href = "/login";
        return;
      }
      setError((e as Error).message);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function save(e: FormEvent) {
    e.preventDefault();
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await customerFetch("/api/customer/profile", {
        method: "PATCH",
        body: {
          name,
          phone,
          birthday: birthday || null,
          preferred_service_id: preferredServiceId || null,
        },
      });
      setNotice("Profile saved.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleEmail() {
    if (!profile) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = !profile.marketing_ok;
      await customerFetch("/api/customer/preferences", {
        body: { marketing_ok: next, sms_ok: profile.sms_ok },
      });
      setNotice(next ? "Email reminders & updates enabled." : "Opted out of email reminders & updates.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleSms() {
    if (!profile) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = !profile.sms_ok;
      await customerFetch("/api/customer/preferences", {
        body: { marketing_ok: profile.marketing_ok, sms_ok: next },
      });
      setNotice(next ? "SMS reminders & updates enabled." : "Opted out of SMS reminders & updates.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function reissue() {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res = await customerFetch<{ token_version: number }>("/api/customer/reissue", {
        idempotencyKey: generateIdempotencyKey(),
        body: { reason: "customer_profile_reissue" },
      });
      setNotice(`Legacy card token rotated to v${res.token_version}. All stamps & badges preserved.`);
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function logout() {
    await customerFetch("/api/customer/auth/logout", { body: {}, skipRefresh: true }).catch(() => {});
    window.location.href = "/login";
  }

  return (
    <CustomerShell title="PROFILE" brandName={profile?.salon}>
      <p className="eyebrow">Account</p>
      <h1 className="title">
        Your <em>profile.</em>
      </h1>

      {!profile && !error && <LoadingPanel text="Loading profile…" />}
      {notice && (
        <p className="toast ok" role="status">
          {notice}
        </p>
      )}
      {error && (
        <p className="toast error" role="alert">
          {error}
        </p>
      )}

      {profile && (
        <>
          <form className="panel" onSubmit={save}>
            <div className="row between" style={{ marginBottom: 12 }}>
              <span className="pill mono">{profile.member_code}</span>
              <span className="pill ok">{profile.email_verified ? "Email verified" : "Unverified"}</span>
            </div>
            <p className="small muted" style={{ marginTop: 0 }}>
              {profile.email}
            </p>
            <label htmlFor="p-name">
              Display name
              <input id="p-name" className="field" value={name} onChange={(e) => setName(e.target.value)} required />
            </label>
            <label htmlFor="p-phone">
              Phone (needed for SMS reminders)
              <input id="p-phone" className="field" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} placeholder="+91 98765 43210" />
            </label>
            <label htmlFor="p-bday">
              Birthday (optional)
              <input
                id="p-bday"
                className="field"
                type="date"
                value={birthday}
                onChange={(e) => setBirthday(e.target.value)}
              />
            </label>
            {profile.services && profile.services.length > 0 && (
              <label htmlFor="p-svc">
                Usual haircut / treatment (for reminders)
                <select
                  id="p-svc"
                  className="field"
                  value={preferredServiceId}
                  onChange={(e) => setPreferredServiceId(e.target.value)}
                >
                  <option value="">Automatic (default haircut schedule)</option>
                  {profile.services.map((s) => (
                    <option key={s.id} value={s.id}>
                      {s.name}
                      {s.reminder_days ? ` (every ${s.reminder_days}d)` : ""}
                    </option>
                  ))}
                </select>
              </label>
            )}
            <button className="button lg" disabled={busy}>
              Save profile
            </button>
          </form>

          <section className="panel">
            <h3 style={{ marginTop: 0 }}>Reminders &amp; salon updates</h3>
            <div className="item">
              <div>
                <strong>Email reminders &amp; updates</strong>
                <div className="muted small">{profile.marketing_ok ? "Subscribed" : "Off"}</div>
              </div>
              <button type="button" className="button secondary" disabled={busy} onClick={toggleEmail}>
                {profile.marketing_ok ? "Turn off" : "Turn on"}
              </button>
            </div>
            <div className="item">
              <div>
                <strong>SMS reminders &amp; updates</strong>
                <div className="muted small">
                  {profile.phone ? (profile.sms_ok ? "Subscribed" : "Off") : "Save a phone number first"}
                </div>
              </div>
              <button
                type="button"
                className="button secondary"
                disabled={busy || (!profile.sms_ok && !profile.phone)}
                onClick={toggleSms}
              >
                {profile.sms_ok ? "Turn off" : "Turn on"}
              </button>
            </div>
            <div className="item">
              <div>
                <strong>Legacy card token</strong>
                <div className="muted small">Rotate if you shared an old screenshot.</div>
              </div>
              <button type="button" className="button secondary" disabled={busy} onClick={reissue}>
                Rotate token
              </button>
            </div>
            <div className="row" style={{ marginTop: 14 }}>
              <Link className="button secondary" href="/my-salons" style={{ flex: 1 }}>
                My Salons
              </Link>
              <Link className="button secondary" href="/history" style={{ flex: 1 }}>
                History
              </Link>
            </div>
            <button type="button" className="button danger lg" style={{ marginTop: 14 }} onClick={logout}>
              Log out
            </button>
          </section>
        </>
      )}
    </CustomerShell>
  );
}
