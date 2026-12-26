"use client";
import { FormEvent, useCallback, useEffect, useState } from "react";
import Link from "next/link";
import { ApiError, customerFetch, generateIdempotencyKey } from "../../lib/api";
import { CustomerShell, LoadingPanel } from "../../lib/ui";

type ProfileData = {
  member_code: string;
  salon: string;
  name: string;
  email: string | null;
  email_verified: boolean;
  phone: string | null;
  birthday: string | null;
  marketing_ok: boolean;
};

export default function ProfilePage() {
  const [profile, setProfile] = useState<ProfileData | null>(null);
  const [name, setName] = useState("");
  const [phone, setPhone] = useState("");
  const [birthday, setBirthday] = useState("");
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
        body: { name, phone, birthday: birthday || null },
      });
      setNotice("Profile saved.");
      await load();
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function toggleMarketing() {
    if (!profile) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const next = !profile.marketing_ok;
      await customerFetch("/api/customer/preferences", { body: { marketing_ok: next } });
      setNotice(next ? "Promotional emails enabled." : "Opted out of promotional emails (STOP).");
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
              Phone (optional)
              <input id="p-phone" className="field" type="tel" value={phone} onChange={(e) => setPhone(e.target.value)} />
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
            <button className="button lg" disabled={busy}>
              Save profile
            </button>
          </form>

          <section className="panel">
            <h3 style={{ marginTop: 0 }}>Preferences &amp; links</h3>
            <div className="item">
              <div>
                <strong>Promotional emails</strong>
                <div className="muted small">{profile.marketing_ok ? "Subscribed" : "Opted out (STOP)"}</div>
              </div>
              <button type="button" className="button secondary" disabled={busy} onClick={toggleMarketing}>
                {profile.marketing_ok ? "Opt out" : "Opt in"}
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
              <Link className="button secondary" href="/badges" style={{ flex: 1 }}>
                Badge shelf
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
