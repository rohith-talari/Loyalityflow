"use client";
import { FormEvent, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { customerFetch, readPendingScan, savePendingScan } from "../../lib/api";
import { CustomerShell, friendlyAuthError } from "../../lib/ui";

type Mode = "login" | "claim";

export default function LoginPage() {
  const [mode, setMode] = useState<Mode>("login");
  const [salonId, setSalonId] = useState("");
  const [qrToken, setQrToken] = useState("");
  const [email, setEmail] = useState("");
  const [claimToken, setClaimToken] = useState("");
  const [codeSent, setCodeSent] = useState(false);
  const [maskedEmail, setMaskedEmail] = useState("");
  const [code, setCode] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const submitLockRef = useRef(false);

  useEffect(() => {
    const q = new URLSearchParams(window.location.search);
    const saved = readPendingScan();
    const tok = q.get("claimToken") || "";
    if (tok) {
      setClaimToken(tok);
      setMode("claim");
    } else if (q.get("mode") === "claim") {
      setMode("claim");
    }
    const explicitSalon = q.get("salon") || q.get("salonId") || saved?.salonId || "";
    const explicitQrToken = q.get("token") || saved?.qrToken || "";
    if (explicitQrToken) setQrToken(explicitQrToken);
    if (explicitSalon && explicitQrToken) savePendingScan(explicitSalon, explicitQrToken);

    if (explicitSalon) {
      setSalonId(explicitSalon);
    }
  }, []);

  const joinParams = new URLSearchParams();
  if (salonId) joinParams.set("salon", salonId);
  if (qrToken) joinParams.set("token", qrToken);
  const joinHref = joinParams.toString() ? `/join?${joinParams.toString()}` : "/join";

  async function requestCode(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current) return;
    submitLockRef.current = true;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const res =
        mode === "claim"
          ? await customerFetch<{ email_masked: string; salon_id?: string }>("/api/customer/auth/claim/request-code", {
              skipRefresh: true,
              body: { token: claimToken },
            })
          : await customerFetch<{ email_masked: string; salon_id?: string }>("/api/customer/auth/login/request-code", {
              skipRefresh: true,
              body: salonId ? { salon_id: salonId, email } : { email },
            });
      if (res.salon_id) {
        setSalonId(res.salon_id);
        if (qrToken) savePendingScan(res.salon_id, qrToken);
      }
      setMaskedEmail(res.email_masked);
      setCodeSent(true);
      setNotice(`We sent a 6-digit code to ${res.email_masked}.`);
    } catch (err) {
      setError(friendlyAuthError(err));
    } finally {
      setBusy(false);
      submitLockRef.current = false;
    }
  }

  async function verifyCode(e: FormEvent) {
    e.preventDefault();
    if (submitLockRef.current) return;
    submitLockRef.current = true;
    setBusy(true);
    setError("");
    try {
      const body =
        mode === "claim"
          ? { token: claimToken, code: code.trim(), purpose: "claim" }
          : salonId
            ? { salon_id: salonId, email, code: code.trim(), purpose: "login" }
            : { email, code: code.trim(), purpose: "login" };
      const verified = await customerFetch<{ customer: object | null; salons?: { salon_id: string }[] }>(
        "/api/customer/auth/verify-code",
        { skipRefresh: true, body }
      );
      const saved = readPendingScan();
      const targetSalon = salonId || saved?.salonId || "";
      const targetToken = qrToken || saved?.qrToken || "";
      if (targetSalon && targetToken) {
        savePendingScan(targetSalon, targetToken);
        window.location.href = `/scan?salon=${encodeURIComponent(targetSalon)}&token=${encodeURIComponent(targetToken)}`;
        return;
      }
      if (!verified.customer) {
        window.location.href = "/my-salons";
        return;
      }
      window.location.href = (verified.salons?.length ?? 0) > 1 ? "/my-salons" : "/card";
    } catch (err) {
      setError(friendlyAuthError(err));
    } finally {
      setBusy(false);
      submitLockRef.current = false;
    }
  }

  return (
    <CustomerShell title="SIGN IN" showNav={false}>
      <p className="eyebrow">Member Access</p>
      <h1 className="title">
        {mode === "claim" ? (
          <>
            Claim your <em>old card.</em>
          </>
        ) : (
          <>
            Log in with <em>email.</em>
          </>
        )}
      </h1>
      <p className="subtitle">No password — enter the 6-digit code we email you.</p>

      <div className="grid-2" style={{ marginBottom: 14 }}>
        <button
          type="button"
          className={mode === "login" ? "button" : "button secondary"}
          onClick={() => {
            setMode("login");
            setCodeSent(false);
            setError("");
          }}
        >
          Email login
        </button>
        <button
          type="button"
          className={mode === "claim" ? "button" : "button secondary"}
          onClick={() => {
            setMode("claim");
            setCodeSent(false);
            setError("");
          }}
        >
          Claim old card
        </button>
      </div>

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

      {!codeSent ? (
        <form className="panel" onSubmit={requestCode}>
          {mode === "claim" ? (
            <label htmlFor="l-token">
              Old card link or token
              <input
                id="l-token"
                className="field mono"
                value={claimToken}
                onChange={(e) => setClaimToken(e.target.value)}
                required
                placeholder="Paste /card#<token> or member token"
              />
            </label>
          ) : (
            <label htmlFor="l-email">
              Email
              <input
                id="l-email"
                className="field"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                required
                placeholder="you@example.com"
              />
            </label>
          )}
          <button className="button lg" disabled={busy}>
            {busy ? "Sending code…" : "Send 6-digit code"}
          </button>
          <p className="muted small" style={{ textAlign: "center", marginBottom: 0, marginTop: 14 }}>
            {salonId ? (
              <>
                New here?{" "}
                <Link href={joinHref} className="inline-link">
                  Create account
                </Link>
              </>
            ) : (
              "New customer? Scan your salon's counter QR to join."
            )}
          </p>
        </form>
      ) : (
        <form className="panel" onSubmit={verifyCode}>
          <p className="small muted" style={{ marginTop: 0 }}>
            Enter the code sent to <strong>{maskedEmail}</strong>. Check your Spam or Promotions folder if it does not
            arrive within 1 minute.
          </p>
          <label htmlFor="l-code">
            6-digit code
            <input
              id="l-code"
              className="field mono"
              inputMode="numeric"
              autoComplete="one-time-code"
              pattern="[0-9]{6}"
              maxLength={6}
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))}
              placeholder="123456"
              required
              autoFocus
              style={{ fontSize: 24, letterSpacing: "0.24em", textAlign: "center" }}
            />
          </label>
          <button className="button lg" disabled={busy || code.length !== 6}>
            {busy ? "Verifying…" : qrToken ? "Verify & collect stamp" : "Verify & continue"}
          </button>
          <button
            type="button"
            className="button secondary lg"
            style={{ marginTop: 10 }}
            onClick={() => {
              setCodeSent(false);
              setCode("");
              setError("");
            }}
          >
            Resend / go back
          </button>
        </form>
      )}
    </CustomerShell>
  );
}
