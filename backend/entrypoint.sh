#!/usr/bin/env sh
set -eu

if [ "${RUN_MIGRATIONS:-false}" = "true" ]; then
  echo "[loyaltyflow] Running database migrations..."
  flask --app run.py db upgrade
fi

if [ "${RUN_SEED:-false}" = "true" ]; then
  echo "[loyaltyflow] Running idempotent seed..."
  flask --app run.py seed
fi

exec "$@"
