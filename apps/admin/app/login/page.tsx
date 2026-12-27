"use client";
import { FormEvent, useState } from "react";
import { adminFetch } from "../../lib/api";

type LoginRes = {
  mfa_required?: boolean;
  mfa_setup_required?: boolean;
  challenge_token?: string;
};

type SetupRes = { secret: string; otpauth_uri: string };
type VerifyRes = { ok: boolean; recovery_codes?: string[] };

export default function AdminLoginPage() {
  const [step, setStep] = useState<"pw" | "setup" | "verify" | "recovery_show">("pw");
  const [challenge, setChallenge] = useState("");
  const [totpSecret, setTotpSecret] = useState("");
  const [otpauthUri, setOtpauthUri] = useState("");
  const [useRecovery, setUseRecovery] = useState(false);
  const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  async function submitPassword(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    try {
      const res = await adminFetch<LoginRes>("/api/host-admin/auth/login", {
        body: { email: String(f.get("email") || "").trim(), password: String(f.get("password") || "") },
        skipRefresh: true,
      });
      const tok = res.challenge_token || "";
      setChallenge(tok);
      if (res.mfa_setup_required) {
        const s = await adminFetch<SetupRes>("/api/host-admin/auth/totp/setup", {
          body: { challenge_token: tok },
          skipRefresh: true,
        });
        setTotpSecret(s.secret);
        setOtpauthUri(s.otpauth_uri);
        setStep("setup");
      } else {
        setStep("verify");
      }
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function confirmSetup(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    try {
      const res = await adminFetch<VerifyRes>("/api/host-admin/auth/totp/confirm", {
        body: { challenge_token: challenge, code: String(f.get("code") || "").trim() },
        skipRefresh: true,
      });
      setRecoveryCodes(res.recovery_codes || []);
      setStep("recovery_show");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  async function submit2fa(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError("");
    const f = new FormData(e.currentTarget);
    const val = String(f.get("code") || "").trim();
    try {
      await adminFetch<VerifyRes>("/api/host-admin/auth/verify-2fa", {
        body: useRecovery ? { challenge_token: challenge, recovery_code: val } : { challenge_token: challenge, code: val },
        skipRefresh: true,
      });
      window.location.href = "/";
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <main style={{ minHeight: "100vh", display: "grid", placeItems: "center", padding: 16 }}>
      <div className="card" style={{ width: "100%", maxWidth: 420 }}>
        <p style={{ fontSize: 11, letterSpacing: "0.14em", color: "var(--muted)", margin: 0, textTransform: "uppercase" }}>
          Host Admin
        </p>
        <h1 style={{ fontSize: 26, margin: "6px 0 14px" }}>Host Admin Sign In</h1>
        {error && (
          <p role="alert" style={{ background: "#3b0d0d", border: "1px solid #991b1b", color: "#fca5a5", padding: "10px 12px", borderRadius: 8, fontSize: 13 }}>
            {error}
          </p>
        )}

        {step === "pw" && (
          <form onSubmit={submitPassword} style={{ display: "grid", gap: 12 }}>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Host email
              <input className="field" name="email" type="email" required autoComplete="username" style={{ marginTop: 4 }} />
            </label>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              Password
              <input className="field" name="password" type="password" required autoComplete="current-password" style={{ marginTop: 4 }} />
            </label>
            <button className="btn" disabled={busy}>
              {busy ? "Checking…" : "Continue to 2FA"}
            </button>
          </form>
        )}

        {step === "setup" && (
          <form onSubmit={confirmSetup} style={{ display: "grid", gap: 12 }}>
            <p style={{ fontSize: 13, color: "var(--muted)", margin: 0 }}>
              Add this setup key to your authenticator app (Google Authenticator, Authy, 1Password), then enter the 6-digit code.
            </p>
            <div style={{ background: "#0a0a0a", border: "1px solid var(--border)", borderRadius: 8, padding: 10 }}>
              <div style={{ fontSize: 11, color: "var(--muted)", marginBottom: 4 }}>Setup key (paste into Google Authenticator or Authy)</div>
              <code style={{ fontSize: 13, wordBreak: "break-all" }}>{totpSecret}</code>
              {otpauthUri && (
                <details style={{ marginTop: 8, fontSize: 11, color: "var(--muted)" }}>
                  <summary style={{ cursor: "pointer" }}>Advanced setup URI</summary>
                  <code style={{ display: "block", marginTop: 4, wordBreak: "break-all" }}>{otpauthUri}</code>
                </details>
              )}
            </div>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              6-digit authenticator code
              <input className="field" name="code" inputMode="numeric" maxLength={6} required style={{ marginTop: 4, letterSpacing: "0.2em" }} />
            </label>
            <button className="btn" disabled={busy}>
              {busy ? "Verifying…" : "Enable 2FA & Sign In"}
            </button>
          </form>
        )}

        {step === "verify" && (
          <form onSubmit={submit2fa} style={{ display: "grid", gap: 12 }}>
            <label style={{ fontSize: 12, color: "var(--muted)" }}>
              {useRecovery ? "Single-use recovery code" : "6-digit authenticator code"}
              <input
                className="field"
                name="code"
                required
                placeholder={useRecovery ? "XXXX-XXXX" : "123456"}
                autoComplete="one-time-code"
                style={{ marginTop: 4, letterSpacing: useRecovery ? "0.08em" : "0.2em" }}
              />
            </label>
            <button className="btn" disabled={busy}>
              {busy ? "Verifying…" : "Verify & Enter Console"}
            </button>
            <button type="button" className="btn secondary" onClick={() => { setUseRecovery(!useRecovery); setError(""); }}>
              {useRecovery ? "Use authenticator code instead" : "Use a recovery code"}
            </button>
          </form>
        )}

        {step === "recovery_show" && (
          <div style={{ display: "grid", gap: 12 }}>
            <p style={{ fontSize: 13, color: "#fcd34d", margin: 0 }}>
              Save these 10 single-use recovery codes now. They will never be shown again.
            </p>
            <pre style={{ background: "#0a0a0a", border: "1px solid var(--border)", borderRadius: 8, padding: 12, fontSize: 13, margin: 0, overflowX: "auto" }}>
              {recoveryCodes.join("\n")}
            </pre>
            <button className="btn" onClick={() => { window.location.href = "/"; }}>
              I have saved them — Open Console
            </button>
          </div>
        )}
      </div>
    </main>
  );
}
