-- LoyaltyFlow canonical PostgreSQL schema reference (matches app/models.py & migrations/versions/0001_initial_schema.py).
-- Prefer running `flask --app run.py db upgrade` for schema deployments.
CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE salons (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  name varchar(160) NOT NULL,
  timezone varchar(64) NOT NULL DEFAULT 'Asia/Kolkata',
  cooldown_hours integer NOT NULL DEFAULT 20 CHECK (cooldown_hours >= 0 AND cooldown_hours <= 168),
  latitude double precision,
  longitude double precision,
  geofence_radius_meters integer NOT NULL DEFAULT 100 CHECK (geofence_radius_meters >= 10 AND geofence_radius_meters <= 5000),
  birthday_emails_enabled boolean NOT NULL DEFAULT true,
  winback_emails_enabled boolean NOT NULL DEFAULT true,
  winback_days integer NOT NULL DEFAULT 45 CHECK (winback_days >= 1 AND winback_days <= 365),
  email_from_name varchar(120),
  reply_to_email varchar(255),
  privacy_policy_version varchar(32) NOT NULL DEFAULT '2026-01',
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE staff (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid REFERENCES salons(id) ON DELETE CASCADE,
  email varchar(255) NOT NULL UNIQUE,
  full_name varchar(160) NOT NULL DEFAULT '',
  role varchar(24) NOT NULL DEFAULT 'staff' CHECK (role IN ('platform_admin','owner','manager','receptionist','staff')),
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_staff_salon_scope CHECK (
    (role = 'platform_admin' AND salon_id IS NULL) OR (role <> 'platform_admin' AND salon_id IS NOT NULL)
  )
);
CREATE INDEX ix_staff_salon_id ON staff(salon_id);

CREATE TABLE staff_credentials (
  staff_id uuid PRIMARY KEY REFERENCES staff(id) ON DELETE CASCADE,
  email varchar(255) NOT NULL UNIQUE,
  password_hash varchar(255) NOT NULL,
  password_changed_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE refresh_tokens (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  staff_id uuid NOT NULL REFERENCES staff(id) ON DELETE CASCADE,
  jti varchar(64) NOT NULL UNIQUE,
  family_id uuid NOT NULL,
  token_hash varchar(64) NOT NULL UNIQUE,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  replaced_by_jti varchar(64),
  user_agent varchar(255),
  ip_hash varchar(64),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_refresh_tokens_staff_id ON refresh_tokens(staff_id);
CREATE INDEX ix_refresh_tokens_family_id ON refresh_tokens(family_id);
CREATE INDEX ix_refresh_tokens_expires_at ON refresh_tokens(expires_at);

CREATE TABLE customers (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  member_code varchar(40) NOT NULL UNIQUE,
  display_name varchar(160) NOT NULL,
  member_token_hash varchar(64) NOT NULL UNIQUE,
  token_version integer NOT NULL DEFAULT 1 CHECK (token_version >= 1),
  stamps_balance integer NOT NULL DEFAULT 0 CHECK (stamps_balance >= 0),
  lifetime_stamps integer NOT NULL DEFAULT 0 CHECK (lifetime_stamps >= 0),
  loyalty_badge varchar(32) NOT NULL DEFAULT 'Bronze',
  is_active boolean NOT NULL DEFAULT true,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_customers_salon_id ON customers(salon_id);
CREATE INDEX ix_customers_member_code ON customers(member_code);

CREATE TABLE member_token_history (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  token_hash varchar(64) NOT NULL UNIQUE,
  token_version integer NOT NULL,
  revoked_reason varchar(160) NOT NULL DEFAULT 'reissued',
  reissued_by_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
  revoked_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_member_token_history_salon_id ON member_token_history(salon_id);
CREATE INDEX ix_member_token_history_customer_id ON member_token_history(customer_id);

CREATE TABLE customer_profiles (
  customer_id uuid PRIMARY KEY REFERENCES customers(id) ON DELETE CASCADE,
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  email varchar(255) NOT NULL,
  phone varchar(32),
  birthday date,
  marketing_ok boolean NOT NULL DEFAULT false,
  opted_out_at timestamptz,
  opt_out_reason varchar(160),
  terms_accepted_at timestamptz,
  email_verified_at timestamptz,
  privacy_version varchar(32) NOT NULL DEFAULT '2026-01',
  referral_code varchar(16) NOT NULL UNIQUE,
  referred_by uuid REFERENCES customers(id) ON DELETE SET NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_customer_profile_salon_email UNIQUE (salon_id, email),
  CONSTRAINT ck_no_self_referral CHECK (referred_by IS NULL OR referred_by <> customer_id)
);
CREATE INDEX ix_customer_profiles_salon_id ON customer_profiles(salon_id);
CREATE INDEX ix_customer_profiles_phone ON customer_profiles(phone);

CREATE TABLE customer_badges (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  badge varchar(16) NOT NULL CHECK (badge IN ('Bronze','Silver','Gold','VIP')),
  source_visit_id uuid REFERENCES visits(id) ON DELETE SET NULL,
  unlocked_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_customer_badges_customer_badge UNIQUE (customer_id, badge)
);
CREATE INDEX ix_customer_badges_customer_id ON customer_badges(customer_id);
CREATE INDEX ix_customer_badges_salon_id ON customer_badges(salon_id);
CREATE INDEX ix_customer_badges_salon_badge ON customer_badges(salon_id, badge);

CREATE TABLE customer_auth_codes (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  email varchar(255) NOT NULL,
  purpose varchar(16) NOT NULL CHECK (purpose IN ('signup','login','claim')),
  code_hash varchar(64) NOT NULL,
  pending_name varchar(160),
  pending_phone varchar(32),
  pending_birthday date,
  pending_ref_code varchar(16),
  pending_marketing_ok boolean NOT NULL DEFAULT false,
  pending_terms_accepted boolean NOT NULL DEFAULT false,
  claim_customer_id uuid REFERENCES customers(id) ON DELETE CASCADE,
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts >= 0),
  expires_at timestamptz NOT NULL,
  consumed_at timestamptz,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_customer_auth_codes_salon_id ON customer_auth_codes(salon_id);
CREATE INDEX ix_customer_auth_codes_email ON customer_auth_codes(email);
CREATE INDEX ix_customer_auth_codes_expires_at ON customer_auth_codes(expires_at);
CREATE INDEX ix_customer_auth_codes_lookup ON customer_auth_codes(salon_id, email, purpose, created_at);

CREATE TABLE customer_refresh_tokens (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  jti varchar(64) NOT NULL UNIQUE,
  family_id uuid NOT NULL,
  token_hash varchar(64) NOT NULL UNIQUE,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  replaced_by_jti varchar(64),
  user_agent varchar(255),
  ip_hash varchar(64),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_customer_refresh_tokens_customer_id ON customer_refresh_tokens(customer_id);
CREATE INDEX ix_customer_refresh_tokens_jti ON customer_refresh_tokens(jti);
CREATE INDEX ix_customer_refresh_tokens_family_id ON customer_refresh_tokens(family_id);
CREATE INDEX ix_customer_refresh_tokens_expires_at ON customer_refresh_tokens(expires_at);

CREATE TABLE consent_records (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  channel varchar(16) NOT NULL CHECK (channel IN ('email','sms','terms')),
  purpose varchar(32) NOT NULL,
  action varchar(16) NOT NULL CHECK (action IN ('opt_in','opt_out','accepted')),
  source varchar(32) NOT NULL,
  policy_version varchar(32) NOT NULL DEFAULT '2026-01',
  note varchar(255),
  ip_hash varchar(64),
  user_agent varchar(255),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_consent_records_salon_id ON consent_records(salon_id);
CREATE INDEX ix_consent_records_customer_id ON consent_records(customer_id);

CREATE TABLE loyalty_programs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL UNIQUE REFERENCES salons(id) ON DELETE CASCADE,
  stamps_required integer NOT NULL DEFAULT 8 CHECK (stamps_required >= 2 AND stamps_required <= 50),
  reward_name varchar(160) NOT NULL DEFAULT 'Free service',
  reward_validity_days integer NOT NULL DEFAULT 30 CHECK (reward_validity_days >= 1 AND reward_validity_days <= 365),
  referral_bonus_stamps integer NOT NULL DEFAULT 1 CHECK (referral_bonus_stamps >= 0 AND referral_bonus_stamps <= 10),
  is_active boolean NOT NULL DEFAULT true,
  updated_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE daily_qrs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  local_date date NOT NULL,
  window_start timestamptz,
  expires_at timestamptz,
  token_hash varchar(64) NOT NULL UNIQUE,
  status varchar(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active','expired')),
  created_at timestamptz NOT NULL DEFAULT now(),
  rotated_at timestamptz,
  CONSTRAINT uq_daily_qr_salon_window UNIQUE (salon_id, window_start)
);
CREATE INDEX ix_daily_qrs_salon_id ON daily_qrs(salon_id);
CREATE INDEX ix_daily_qrs_expires_at ON daily_qrs(expires_at);
CREATE INDEX ix_daily_qrs_salon_status_expires ON daily_qrs(salon_id, status, expires_at);

CREATE TABLE visits (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  daily_qr_id uuid NOT NULL REFERENCES daily_qrs(id),
  source varchar(16) NOT NULL DEFAULT 'qr_scan' CHECK (source IN ('qr_scan')),
  status varchar(16) NOT NULL DEFAULT 'stamped' CHECK (status IN ('stamped','voided')),
  latitude double precision,
  longitude double precision,
  accuracy_meters double precision,
  distance_meters double precision,
  stamped_at timestamptz NOT NULL DEFAULT now(),
  voided_at timestamptz,
  voided_by_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
  void_reason varchar(255),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_visits_salon_id ON visits(salon_id);
CREATE INDEX ix_visits_customer_id ON visits(customer_id);
CREATE INDEX ix_visit_customer_salon_status_stamped ON visits(customer_id, salon_id, status, stamped_at);
CREATE INDEX ix_visit_customer_salon_created ON visits(customer_id, salon_id, created_at);
CREATE UNIQUE INDEX uq_visits_customer_qr_stamped ON visits(customer_id, daily_qr_id) WHERE status = 'stamped';

CREATE TABLE stamp_ledger (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  visit_id uuid REFERENCES visits(id),
  entry_type varchar(24) NOT NULL DEFAULT 'visit_stamp' CHECK (entry_type IN ('visit_stamp','referral_bonus','reward_unlock','adjustment')),
  delta integer NOT NULL,
  balance_after integer NOT NULL CHECK (balance_after >= 0),
  metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_ledger_customer_visit_type UNIQUE (customer_id, visit_id, entry_type)
);
CREATE INDEX ix_stamp_ledger_salon_id ON stamp_ledger(salon_id);
CREATE INDEX ix_stamp_ledger_customer_id ON stamp_ledger(customer_id);
CREATE INDEX ix_stamp_ledger_visit_id ON stamp_ledger(visit_id);

CREATE TABLE referral_awards (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  referrer_customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  referred_customer_id uuid NOT NULL UNIQUE REFERENCES customers(id) ON DELETE CASCADE,
  source_visit_id uuid NOT NULL UNIQUE REFERENCES visits(id),
  bonus_stamps integer NOT NULL DEFAULT 1 CHECK (bonus_stamps >= 1),
  awarded_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT ck_referral_not_self CHECK (referrer_customer_id <> referred_customer_id)
);
CREATE INDEX ix_referral_awards_salon_id ON referral_awards(salon_id);
CREATE INDEX ix_referral_awards_referrer_customer_id ON referral_awards(referrer_customer_id);

CREATE TABLE rewards (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  source_visit_id uuid REFERENCES visits(id),
  source_type varchar(24) NOT NULL DEFAULT 'visit' CHECK (source_type IN ('visit','referral_bonus','manual')),
  reward_name varchar(160) NOT NULL,
  redemption_code varchar(24) NOT NULL UNIQUE,
  redemption_token_hash varchar(64) NOT NULL UNIQUE,
  status varchar(16) NOT NULL DEFAULT 'available' CHECK (status IN ('available','redeemed','voided','expired')),
  expires_at timestamptz NOT NULL,
  redeemed_at timestamptz,
  redeemed_by_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
  voided_at timestamptz,
  voided_by_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
  void_reason varchar(255),
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_rewards_salon_id ON rewards(salon_id);
CREATE INDEX ix_rewards_customer_id ON rewards(customer_id);
CREATE INDEX ix_rewards_source_visit_id ON rewards(source_visit_id);
CREATE INDEX ix_rewards_salon_status_expires ON rewards(salon_id, status, expires_at);

CREATE TABLE messages (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid NOT NULL REFERENCES salons(id) ON DELETE CASCADE,
  customer_id uuid NOT NULL REFERENCES customers(id) ON DELETE CASCADE,
  kind varchar(16) NOT NULL CHECK (kind IN ('birthday','winback')),
  key varchar(64) NOT NULL,
  subject varchar(200) NOT NULL DEFAULT 'A note from your salon',
  text text NOT NULL,
  status varchar(16) NOT NULL DEFAULT 'queued' CHECK (status IN ('queued','sent','suppressed','failed')),
  attempts integer NOT NULL DEFAULT 0,
  last_error varchar(255),
  sent_at timestamptz,
  suppressed_at timestamptz,
  suppression_reason varchar(120),
  created_at timestamptz NOT NULL DEFAULT now(),
  CONSTRAINT uq_messages_customer_key UNIQUE (customer_id, key)
);
CREATE INDEX ix_messages_salon_id ON messages(salon_id);
CREATE INDEX ix_messages_customer_id ON messages(customer_id);

CREATE TABLE idempotency_keys (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid REFERENCES salons(id) ON DELETE CASCADE,
  scope varchar(64) NOT NULL,
  key varchar(128) NOT NULL,
  request_hash varchar(64) NOT NULL,
  response_status integer NOT NULL,
  response_body jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now(),
  expires_at timestamptz NOT NULL,
  CONSTRAINT uq_idempotency_salon_scope_key UNIQUE (salon_id, scope, key)
);
CREATE INDEX ix_idempotency_keys_salon_id ON idempotency_keys(salon_id);
CREATE INDEX ix_idempotency_keys_expires_at ON idempotency_keys(expires_at);

CREATE TABLE audit_logs (
  id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
  salon_id uuid REFERENCES salons(id) ON DELETE SET NULL,
  actor_staff_id uuid REFERENCES staff(id) ON DELETE SET NULL,
  actor_type varchar(16) NOT NULL DEFAULT 'system' CHECK (actor_type IN ('staff','customer','system','webhook')),
  event_type varchar(64) NOT NULL,
  entity_type varchar(48),
  entity_id uuid,
  request_id varchar(64),
  metadata_json jsonb NOT NULL DEFAULT '{}'::jsonb,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_audit_logs_salon_id ON audit_logs(salon_id);
CREATE INDEX ix_audit_logs_event_type ON audit_logs(event_type);
CREATE INDEX ix_audit_logs_created_at ON audit_logs(created_at);

-- Database-level immutability triggers for append-only tables.
CREATE OR REPLACE FUNCTION prevent_immutable_mutation()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'Table % is append-only and cannot be modified via %', TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE TRIGGER trg_audit_logs_immutable
  BEFORE UPDATE OR DELETE ON audit_logs
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();

CREATE TRIGGER trg_stamp_ledger_immutable
  BEFORE UPDATE OR DELETE ON stamp_ledger
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();

CREATE TRIGGER trg_consent_records_immutable
  BEFORE UPDATE OR DELETE ON consent_records
  FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
