#!/bin/sh
# Usage: sh install.sh [--https]    --https changes the certificate setup
set -eu
cd "$(dirname "$0")"
umask 077
. ./acme-lib.sh
choose=no
case "${1:-}" in
  '') ;;
  --https) choose=yes;;
  *) echo 'Usage: sh install.sh [--https]' >&2; exit 1;;
esac
docker compose version >/dev/null
command -v openssl >/dev/null
mkdir -p secrets private backups
chmod 700 secrets private backups
# PostgreSQL makes database/ private to its own user, so a directory we cannot
# read counts as an existing database.
has_database() {
  [ -d database ] || return 1
  [ -r database ] && [ -x database ] || return 0
  [ -n "$(ls -A database)" ]
}
if [ ! -f .env ]; then
  if has_database; then
    echo "Existing database detected. Restore the original .env first." >&2
    exit 1
  fi
  printf 'DB_PASSWORD=%s\nBIND_IP=%s\nHTTPS_PORT=%s\n' "$(openssl rand -hex 32)" "${BIND_IP:-127.0.0.1}" "${HTTPS_PORT:-8444}" > .env
fi
creds=secrets/def_creds.txt
if [ ! -f "$creds" ] && ! has_database; then
  printf 'Username: admin\nPassword: %s\n' "$(openssl rand -hex 20)" > "$creds"
fi
chmod 600 .env
credsInput=/dev/null
if [ -f "$creds" ]; then chmod 600 "$creds"; credsInput=$creds; fi
acme_enabled() {
  env_value COMPOSE_FILE | grep -q 'compose\.acme\.yaml'
}
# set_env KEY VALUE. An empty value removes the key.
set_env() {
  sed "/^$1=/d" .env > .env.new
  [ -z "$2" ] || printf '%s=%s\n' "$1" "$2" >> .env.new
  chmod 600 .env.new
  mv .env.new .env
}
newcert=
if [ "$choose" = yes ] || { ! acme_enabled && [ ! -e private/server.key ] && [ ! -e private/server.crt ]; }; then
  echo "HTTPS setup"
  echo "1) Use an existing certificate and unencrypted private key"
  echo "2) Generate a self-signed certificate for a hostname"
  echo "3) Get a free Let's Encrypt certificate, renewed automatically"
  echo "   (needs a public hostname and port 80 reachable from the internet)"
  printf 'Select 1, 2 or 3: '
  read -r mode
  case "$mode" in
    1)
      printf 'Full certificate chain path (PEM): '
      read -r cert
      printf 'Private key path (PEM): '
      read -r key
      test -s "$cert" && test -s "$key" || { echo "Missing certificate or key"; exit 1; }
      cp -- "$cert" private/new.crt
      cp -- "$key" private/new.key
      newcert=yes
      ;;
    2)
      printf 'FQDN (e.g. supplies.example.com): '
      read -r host
      valid_host "$host" || { echo 'Enter a full DNS hostname without a port or scheme.'; exit 1; }
      openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -days 365 -subj '/CN=Supplies' -addext "subjectAltName=DNS:$host,DNS:localhost,IP:127.0.0.1" -keyout private/new.key -out private/new.crt
      newcert=yes
      ;;
    3)
      echo "The hostname will be listed in public certificate logs. Continuing accepts the"
      echo "Let's Encrypt terms of service: https://letsencrypt.org/repository/"
      printf 'Public hostname (e.g. supplies.example.com): '
      read -r host
      valid_host "$host" || { echo 'Enter a full DNS hostname without a port or scheme.'; exit 1; }
      httpPort=${HTTP_PORT:-$(env_value HTTP_PORT)}
      if acme_enabled; then
        # The running proxy holds port 80, which the staging test needs.
        docker compose stop https
        trap 'docker compose start https' EXIT
      fi
      # Nothing is changed unless staging succeeds.
      HTTP_PORT=$httpPort sh ./test-letsencrypt.sh "$host" </dev/null || { echo 'HTTPS settings were not changed.' >&2; exit 1; }
      trap - EXIT
      set_env ACME_HOST "$host"
      set_env HTTP_PORT "${httpPort:-80}"
      set_env COMPOSE_FILE compose.yaml:compose.acme.yaml
      ;;
    *) echo 'Choose 1, 2 or 3.'; exit 1;;
  esac
fi
if [ -n "$newcert" ] || ! acme_enabled; then
  if [ -n "$newcert" ]; then
    cert=private/new.crt
    key=private/new.key
  else
    cert=private/server.crt
    key=private/server.key
  fi
  openssl x509 -in "$cert" -checkend 0 -noout
  certpub=$(openssl x509 -in "$cert" -pubkey -noout)
  keypub=$(openssl pkey -in "$key" -passin pass: -pubout)
  [ "$certpub" = "$keypub" ] || { echo 'Certificate and key do not match.'; exit 1; }
  if [ -n "$newcert" ]; then
    mv "$cert" private/server.crt
    mv "$key" private/server.key
    set_env COMPOSE_FILE ''
  fi
  chmod 600 private/server.key
fi
docker compose config -q
docker compose up -d --build --wait db app backup
docker compose exec -T app python -c 'from app import accounts,db; accounts.initialize(db)' < "${credsInput:-/dev/null}"
docker compose up -d --no-deps --force-recreate https
if acme_enabled; then
  host=$(env_value ACME_HOST)
  echo "Waiting for the Let's Encrypt certificate for $host..."
  if ! wait_for_certificate "$host" docker compose; then
    echo "No certificate yet for $host. nginx will keep trying." >&2
    explain_acme_failure docker compose
    exit 1
  fi
  printf '%s\n' "$served" | openssl x509 -noout -issuer -enddate
  if [ "$(env_value BIND_IP)" = 127.0.0.1 ]; then
    echo 'Supplies only accepts connections from this host. To change that, edit BIND_IP in .env and rerun.'
  fi
fi
echo 'Supplies installed. See .env for the address.'
if [ -f "$creds" ]; then
  echo "First sign-in: $creds (only valid until that password is changed)."
else
  echo 'Sign in with your existing account.'
fi
