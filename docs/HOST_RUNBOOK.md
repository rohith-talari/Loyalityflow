# LoyaltyFlow Host Operations Runbook

> **Rule:** Never reset, overwrite, or switch production databases with a one-click web action. Keep existing data untouched and rehearse every risky change on a test copy first.

## 1. Recovery Objectives (RPO & RTO)
- **RPO (max recent data lost):** Up to **6 hours** from scheduled encrypted off-server backups (`.github/workflows/db-backup.yml`); **minutes** when combined with Neon's point-in-time restore window.
- **RTO (estimated recovery time):** **15–45 minutes** (decrypt → restore into fresh DB → verify row counts & RLS → update Render `DATABASE_URL` / `MIGRATION_DATABASE_URL` → check `/ready`).

## 2. Switching Email Provider (Brevo ↔ Amazon SES ↔ SMTP)
1. Set provider credentials strictly as **Render environment variables** (never in the database or chat):
   - Brevo: `BREVO_API_KEY`
   - Amazon SES: `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, optional `AWS_SESSION_TOKEN`, `AWS_SES_REGION` (default `ap-south-1`)
2. Verify your sender domain (SPF, DKIM, DMARC) inside the new provider dashboard.
3. Open the isolated **Host Admin Portal → Email Provider**.
4. Select the new provider + verified sender address → click **Send test email** and confirm it arrives.
5. Enter a reason, tick confirmation, and click **Switch**.
   - Queued messages stay in PostgreSQL with an atomic `'sending'` claim lease so nothing is lost or sent twice during cutover.
6. To roll back, repeat steps 4–5 selecting the previous provider.

## 3. Encrypted Backups & Restore Drill
Set these secrets in GitHub Actions (for scheduled backups) or your local terminal:
- `BACKUP_DATABASE_URL` (owner/read-only Postgres URL)
- `BACKUP_ENCRYPTION_KEY` (generate once: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`, store in a password manager!)
- `BACKUP_S3_ENDPOINT`, `BACKUP_S3_BUCKET`, `BACKUP_S3_ACCESS_KEY`, `BACKUP_S3_SECRET_KEY`, `BACKUP_S3_REGION` (Cloudflare R2, Backblaze B2, or AWS S3)

Run manually:
```bash
python backend/scripts/db_backup.py --out lf.dump.enc --upload
```

Monthly restore drill (scratch DB **only** — script refuses production URLs):
```bash
SCRATCH_DATABASE_URL=... PRODUCTION_DATABASE_URL=... BACKUP_ENCRYPTION_KEY=... \
  python backend/scripts/db_restore_test.py --backup lf.dump.enc --manifest lf.dump.enc.manifest.json
```

## 4. Safe Additive Migrations
1. Take a Neon backup branch (or run `db_backup.py`).
2. Rehearse on a Neon test branch first.
3. Run:
   ```bash
   MIGRATION_DATABASE_URL=... python backend/scripts/db_migrate_safe.py --confirm-backup
   ```
4. Verify `missing_rls: []` and `/ready` returns `200`.

## 5. Switching Database Hosts (Deliberate Terminal Procedure Only)
1. Provision the new PostgreSQL database and create the `loyalty_app` (`NOBYPASSRLS`) role.
2. Take a fresh encrypted backup of the old DB and restore it into the **new** DB.
3. Pause writes briefly (maintenance mode / scale down API briefly if zero drift is required).
4. Compare old vs. new row counts, schema version, and RLS:
   ```bash
   SOURCE_DATABASE_URL=... TARGET_DATABASE_URL=... python backend/scripts/db_switch_checklist.py
   ```
5. Only when `ok: true`, update `DATABASE_URL` (using `loyalty_app` pooled URL) and `MIGRATION_DATABASE_URL` on Render and redeploy.
6. Smoke test `/ready`, owner login, customer login, and QR scan.
7. **Keep the old database untouched** for at least 7 days before retiring it.

## 6. Owner Log Retention & Masked Exports
- Logs are retained according to **System Health → Log Retention Policy** (default `365` days).
- Download each salon's masked CSV from **Salons → [Salon] → Activity Logs → Download CSV**. Every download is recorded in the Host Audit Log.
- Never delete logs automatically before archiving encrypted exports off-server.
