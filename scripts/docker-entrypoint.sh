#!/bin/sh
# Prepare secrets, wait for MySQL, optionally run migrations, then exec CMD.
set -e

# Generated app secrets: persisted in the shared secrets volume so sessions and
# signed links survive redeploys. JWT_SECRET / SUCCESS_URL_SIGNING_KEY env vars,
# when set, still win (pydantic reads env before SECRETS_DIR files).
if [ -n "${SECRETS_DIR:-}" ] && [ -d "$SECRETS_DIR" ] && [ -w "$SECRETS_DIR" ]; then
  for name in jwt_secret success_url_signing_key; do
    file="$SECRETS_DIR/$name"
    if [ ! -s "$file" ]; then
      python -c "import secrets; print(secrets.token_urlsafe(48), end='')" > "$file"
      echo "Generated $name in $SECRETS_DIR"
    fi
  done
fi

host="${DB_HOST:-mysql}"
port="${DB_PORT:-3306}"
retries="${DB_WAIT_RETRIES:-60}"

echo "Waiting for MySQL at ${host}:${port} ..."
i=0
while [ "$i" -lt "$retries" ]; do
  if python -c "import socket; s=socket.create_connection(('${host}', int('${port}')), 2); s.close()" 2>/dev/null; then
    echo "MySQL is reachable"
    break
  fi
  i=$((i + 1))
  sleep 2
done

if [ "$i" -ge "$retries" ]; then
  echo "ERROR: MySQL not reachable at ${host}:${port} after ${retries} attempts" >&2
  exit 1
fi

# Coolify-safe: run migrations inside api (no one-shot migrate service).
if [ "${RUN_MIGRATIONS:-0}" = "1" ]; then
  echo "Running alembic upgrade head ..."
  alembic upgrade head
fi

exec "$@"
