# Shared by install.sh and test-letsencrypt.sh.

valid_host() {
  [ "${#1}" -le 253 ] && printf '%s\n' "$1" | grep -Eq '^([A-Za-z0-9]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+[A-Za-z]([A-Za-z0-9-]{0,61}[A-Za-z0-9])?$'
}

env_value() {
  [ ! -f .env ] || sed -n "s/^$1=//p" .env | tail -n 1
}

# wait_for_certificate HOST COMPOSE-COMMAND...
# Waits up to ACME_WAIT seconds for nginx to serve a certificate for HOST, and
# leaves it in $served. nginx refuses TLS connections until it has one.
wait_for_certificate() {
  wanted=$1
  shift
  deadline=$(($(date +%s) + ${ACME_WAIT:-120}))
  while [ "$(date +%s)" -lt "$deadline" ]; do
    address=$("$@" port https 8444 2>/dev/null | sed 's/^0\.0\.0\.0:/127.0.0.1:/') || address=
    if [ -n "$address" ]; then
      served=$(openssl s_client -connect "$address" -servername "$wanted" </dev/null 2>/dev/null | openssl x509 2>/dev/null) || served=
      if [ -n "$served" ] && printf '%s\n' "$served" | openssl x509 -noout -checkhost "$wanted" | grep -q 'does match'; then
        return 0
      fi
    fi
    sleep 2
  done
  return 1
}

explain_acme_failure() {
  echo 'Messages from nginx:' >&2
  "$@" logs --no-log-prefix https 2>&1 | grep -E '\[(warn|error|emerg)\]' | grep -v 'cannot load certificate' | tail -n 8 >&2 || true
  cat >&2 <<'EOF'

Check that:
 - the hostname has a public DNS record pointing to your public IP address
   (remove any AAAA record that does not reach this host)
 - TCP port 80 on that address is forwarded to this host and not blocked by a
   firewall or your internet provider
 - no other web server or proxy answers port 80 for this hostname
EOF
}
