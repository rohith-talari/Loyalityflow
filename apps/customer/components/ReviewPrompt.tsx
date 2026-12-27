"use client";
import { FormEvent, useState } from "react";
import { customerFetch } from "../lib/api";

export type ReviewStatus = "pending" | "approved" | "rejected" | null | undefined;

export function ReviewPrompt({
  salonName,
  reviewUrl,
  status,
  supported = true,
  eyebrow,
  title,
  subtitle,
  onStatusChange,
  onDismiss,
}: {
  salonName?: string | null;
  reviewUrl?: string | null;
  status?: ReviewStatus;
  supported?: boolean;
  eyebrow: string;
  title: string;
  subtitle: string;
  onStatusChange?: (next: ReviewStatus) => void;
  onDismiss?: () => void;
}) {
  const [reviewerName, setReviewerName] = useState("");
  const [opened, setOpened] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [localStatus, setLocalStatus] = useState<ReviewStatus>(status);

  const effectiveStatus = status && status !== localStatus ? status : localStatus ?? status;
  const label = salonName || "this salon";

  if (!reviewUrl) return null;

  if (effectiveStatus === "rejected") {
    return null;
  }

  if (effectiveStatus === "approved") {
    return (
      <section className="toast ok" role="status" style={{ textAlign: "center" }}>
        <strong>Google review verified!</strong> You earned <strong>1/4 badge (+1 stamp)</strong> for reviewing {label}.
      </section>
    );
  }

  if (effectiveStatus === "pending") {
    return (
      <section className="panel" role="status" style={{ textAlign: "center" }}>
        <p className="eyebrow" style={{ marginBottom: 4 }}>
          Review submitted
        </p>
        <p className="small" style={{ margin: 0, color: "var(--text-warm)" }}>
          Waiting for {label} to verify your genuine Google review to award your <strong>1/4 badge (+1 stamp)</strong>.
        </p>
      </section>
    );
  }

  async function submitClaim(e: FormEvent<HTMLFormElement>) {
    e.preventDefault();
    const clean = reviewerName.trim();
    if (clean.length < 2) {
      setError("Enter the display name shown on your Google review.");
      return;
    }
    setBusy(true);
    setError("");
    try {
      await customerFetch("/api/customer/reviews/claim", { body: { reviewer_name: clean } });
      setLocalStatus("pending");
      onStatusChange?.("pending");
    } catch (err) {
      setError((err as Error).message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="review-notice" role="status" aria-live="polite" aria-label="Google review notification">
      <p className="eyebrow" style={{ margin: 0, color: "#f0cf7b" }}>
        {eyebrow}
      </p>
      <h3 className="review-notice-title">{title}</h3>
      <p className="muted small" style={{ margin: "0 0 14px" }}>
        {subtitle}
      </p>

      <a
        className="button lg"
        href={reviewUrl}
        target="_blank"
        rel="noopener noreferrer"
        onClick={() => setOpened(true)}
      >
        Review {label} on Google ↗
      </a>

      {supported && (
        <form onSubmit={submitClaim} style={{ marginTop: 14, textAlign: "left" }}>
          <p className="small" style={{ margin: "0 0 8px", color: "var(--text-warm)" }}>
            {opened
              ? "Posted your review? Enter your Google name below to claim 1/4 badge (+1 stamp) after verification (once per salon):"
              : "Reward: 1/4 badge (+1 stamp) once the salon verifies your genuine review (limit: 1 per customer)."}
          </p>
          <label htmlFor={`rev-name-${label.replace(/\s+/g, "-")}`} style={{ marginBottom: 8 }}>
            Your Google review name
            <input
              id={`rev-name-${label.replace(/\s+/g, "-")}`}
              type="text"
              className="field"
              placeholder="Name shown on Google"
              maxLength={120}
              value={reviewerName}
              onChange={(e) => setReviewerName(e.target.value)}
              required
            />
          </label>
          {error && (
            <p className="toast error" role="alert" style={{ marginBottom: 8 }}>
              {error}
            </p>
          )}
          <button type="submit" className="button secondary lg" disabled={busy}>
            {busy ? "Submitting…" : "I posted my review — claim 1/4 badge"}
          </button>
        </form>
      )}

      {onDismiss && (
        <button type="button" className="link-dismiss" onClick={onDismiss}>
          Maybe later
        </button>
      )}
    </section>
  );
}
