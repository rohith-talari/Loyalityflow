#!/usr/bin/env sh
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "[loyaltyflow] Running database migrations..."
  DATABASE_URL="${MIGRATION_DATABASE_URL:-$DATABASE_URL}" flask --app migrate.py db upgrade
  echo "[loyaltyflow] Ensuring NOBYPASSRLS runtime database role..."
  python /app/scripts/ensure_app_role.py
fi

if [ "${RUN_SEED:-false}" = "true" ]; then
  echo "[loyaltyflow] Running idempotent seed..."
  DATABASE_URL="${MIGRATION_DATABASE_URL:-$DATABASE_URL}" flask --app migrate.py seed
fi

exec "$@"
