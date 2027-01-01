#!/bin/sh
# Requests a throwaway certificate from Let's Encrypt STAGING, using the same
# nginx configuration as production. Staging certificates are not trusted by
# browsers and do not count against production rate limits. An existing
# installation and its certificate are not changed.
#
# Usage: sh test-letsencrypt.sh [hostname]
set -eu
cd "$(dirname "$0")"
. ./acme-lib.sh
docker compose version >/dev/null
command -v openssl >/dev/null

host=${1:-$(env_value ACME_HOST)}
if [ -z "$host" ]; then
  printf 'Public hostname (e.g. supplies.example.com): '
  read -r host
fi
valid_host "$host" || { echo 'Enter a full DNS hostname without a port or scheme.' >&2; exit 1; }

HTTP_PORT=${HTTP_PORT:-$(env_value HTTP_PORT)}
export HTTP_PORT="${HTTP_PORT:-80}"
export ACME_HOST="$host"
export ACME_DIRECTORY="${ACME_TEST_DIRECTORY:-https://acme-staging-v02.api.letsencrypt.org/directory}"
# The test serves HTTPS on a random local port and never starts the database.
export BIND_IP=127.0.0.1 HTTPS_PORT=0 DB_PASSWORD=unused

test_compose() {
  docker compose -p supplies-letsencrypt-test -f compose.yaml -f compose.acme.yaml "$@"
}
cleanup() {
  test_compose down -v --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT TERM
cleanup

echo "Testing $host with Let's Encrypt staging (host port $HTTP_PORT)..."
if ! test_compose up -d --no-deps https; then
  echo "Could not start the test. If port $HTTP_PORT is in use, free it first." >&2
  echo "If this installation already uses Let's Encrypt, run: docker compose stop https" >&2
  echo 'and after the test: docker compose start https' >&2
  exit 1
fi
if ! wait_for_certificate "$host" test_compose; then
  echo "FAILED: no staging certificate was issued for $host." >&2
  explain_acme_failure test_compose
  exit 1
fi
printf '%s\n' "$served" | openssl x509 -noout -issuer -enddate
echo "PASSED: Let's Encrypt can issue a certificate for $host."
