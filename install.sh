#!/bin/sh
set -eu
cd "$(dirname "$0")"
umask 077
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
# Encrypts authenticator secrets, so database backups do not reveal them.
grep -q '^TOTP_KEY=' .env || printf '\nTOTP_KEY=%s\n' "$(openssl rand -hex 32)" >> .env
chmod 600 .env
credsInput=/dev/null
if [ -f "$creds" ]; then chmod 600 "$creds"; credsInput=$creds; fi
if [ ! -e private/server.key ] && [ ! -e private/server.crt ]; then
  echo "HTTPS setup"
  echo "1) Use an existing certificate and unencrypted private key"
  echo "2) Generate a self-signed certificate for a hostname"
  printf 'Select 1 or 2: '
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
      ;;
    2)
      printf 'FQDN (e.g. supplies.example.com): '
      read -r host
      printf '%s\n' "$host" | grep -Eq '^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$' || { echo 'Enter a full DNS hostname without a port or scheme.'; exit 1; }
      [ "${#host}" -le 253 ] || exit 1
      openssl req -x509 -nodes -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -days 365 -subj '/CN=Supplies' -addext "subjectAltName=DNS:$host,DNS:localhost,IP:127.0.0.1" -keyout private/new.key -out private/new.crt
      ;;
    *) echo 'Choose 1 or 2.'; exit 1;;
  esac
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
if [ "$cert" = private/new.crt ]; then
  mv "$cert" private/server.crt
  mv "$key" private/server.key
fi
chmod 600 private/server.key
docker compose config -q
docker compose up -d --build --wait db app backup
docker compose exec -T app python -c 'from app import accounts,db; accounts.initialize(db)' < "${credsInput:-/dev/null}"
docker compose up -d --no-deps --force-recreate https
echo 'Supplies installed. See .env for the address.'
if [ -f "$creds" ]; then
  echo "First sign-in: $creds (only valid until that password is changed)."
else
  echo 'Sign in with your existing account.'
fi
