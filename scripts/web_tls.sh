#!/usr/bin/env bash
# SAFYDO — optional HTTPS for the web UI, with the box's own certificate authority.
#
# A public CA can't vouch for a .local name or a private address, so the box
# makes its own CA once and signs its server certificate with it. A device that
# installs the CA certificate (Settings -> System -> HTTPS) shows no warning.
#
#   web_tls.sh status       JSON for the UI
#   web_tls.sh enable | disable
#   web_tls.sh apply        make nginx match https.enabled in player.yaml (install.sh)
#   web_tls.sh refresh      new server certificate when the name or the address
#                           changed or it runs out soon; nothing otherwise
#                           (audio-player-tls.service: daily, and from NetworkManager)
#
# /var/lib/audio-player/tls (0700) holds the keys; they never leave the box.
# The CA may only sign .local names and private IPv4 addresses (critical name
# constraints): a stolen CA key can't impersonate a bank to your phone.
# Turning HTTPS off keeps the CA, so devices don't have to install a new one.
#
# HTTP stays open, except with the web login on: then browsers are sent to
# HTTPS, so the password never travels in clear text. No HSTS and no permanent
# redirect: both would lock browsers out once HTTPS is switched off again.
#
# Locked out? Over SSH: sudo /opt/rpi-audio-player/scripts/web_tls.sh disable
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

NGINX_DIR="${SAFYDO_NGINX_DIR:-/etc/nginx}"
TLS_DIR="${SAFYDO_TLS_DIR:-/var/lib/audio-player/tls}"
INCLUDE="${NGINX_DIR}/safydo-tls.conf"
CA_PUBLIC="${NGINX_DIR}/safydo-ca.crt"   # the public half, readable by nginx's workers
CA_DAYS=3650
CERT_DAYS=397        # Apple refuses more than 825 from an installed CA
RENEW_BEFORE_DAYS=60
HOME_RANGE=192.168  # in one piece the mirror's address check takes it for a real one
# Always the same: the setup hotspot and the USB link.
FIXED_IPS=(192.168.4.1 10.55.0.1)
umask 077

enabled() {
    local v
    v="$(cfg_get https.enabled 2>/dev/null || true)"
    [[ "${v,,}" == "true" ]]
}

box_name() { local n; n="${SAFYDO_TLS_NAME:-$(hostname)}"; echo "${n%%.*}"; }

own_private_ips() {
    if [[ -n "${SAFYDO_TLS_IPS+x}" ]]; then tr ' ' '\n' <<<"$SAFYDO_TLS_IPS"
    else ip -4 -o addr show scope global 2>/dev/null | awk '{split($4,a,"/"); print a[1]}'
    fi | grep -E '^(10\.|192\.168\.|172\.(1[6-9]|2[0-9]|3[01])\.|100\.(6[4-9]|[7-9][0-9]|1[01][0-9]|12[0-7])\.)' || true
}

# What the certificate must cover, one per line, as openssl prints it.
wanted() {
    echo "DNS:$(box_name).local"
    { own_private_ips; printf '%s\n' "${FIXED_IPS[@]}"; } | sort -u | sed 's/^/IP Address:/'
}

covered() {
    openssl x509 -in "${TLS_DIR}/server.crt" -noout -ext subjectAltName 2>/dev/null \
        | tail -n +2 | tr ',' '\n' | sed 's/^ *//; s/ *$//'
}

# A power cut between the two renames would leave a key and a certificate that
# don't belong together.
pair_ok() {
    [[ -s "${TLS_DIR}/$1.key" && -s "${TLS_DIR}/$1.crt" ]] || return 1
    [[ "$(openssl pkey -in "${TLS_DIR}/$1.key" -pubout 2>/dev/null)" \
        == "$(openssl x509 -in "${TLS_DIR}/$1.crt" -noout -pubkey 2>/dev/null)" ]]
}

ca_ok() {
    pair_ok ca \
        && openssl x509 -in "${TLS_DIR}/ca.crt" -noout -checkend $((CERT_DAYS * 86400)) >/dev/null 2>&1
}

cert_ok() {
    local crt="${TLS_DIR}/server.crt" have name
    pair_ok server || return 1
    openssl x509 -in "$crt" -noout -checkend $((RENEW_BEFORE_DAYS * 86400)) >/dev/null 2>&1 || return 1
    openssl verify -CAfile "${TLS_DIR}/ca.crt" "$crt" >/dev/null 2>&1 || return 1
    have="$(covered)"
    while IFS= read -r name; do
        grep -qxF -- "$name" <<<"$have" || return 1
    done < <(wanted)
}

# sign WORKDIR SECTION DAYS CSR OUT [extra openssl ca options]
# "openssl ca" and not "x509 -req": only it can date a certificate a day back
# on every OpenSSL we meet, and a phone whose clock is a minute behind the box
# would refuse one that starts now.
sign() {
    local work="$1" section="$2" days="$3" csr="$4" out="$5"; shift 5
    : > "${work}/index.txt"
    printf '00%s\n' "$(openssl rand -hex 15)" > "${work}/serial"
    openssl ca -batch -notext -config "${work}/ca.cnf" -extensions "$section" \
        -startdate "$(date -u -d '-1 day' +%Y%m%d%H%M%SZ)" -enddate "$(date -u -d "+${days} days" +%Y%m%d%H%M%SZ)" \
        -in "$csr" -out "$out" "$@" 2>"${work}/err" \
        || die "certificate: $(grep -v '^Using' "${work}/err" | tail -1)"
}

# Makes what is missing or stale. Returns 0 when something new was written.
issue() {
    ca_ok && cert_ok && return 1
    # A box without a clock battery starts in the past until it reaches the network.
    (( $(date +%Y) >= 2026 )) || die "the clock isn't set yet; try again when the box has the time"
    mkdir -p "$TLS_DIR"
    chmod 700 "$TLS_DIR"
    local work san
    work="$(mktemp -d "${TLS_DIR}/.work.XXXXXX")"
    # shellcheck disable=SC2064
    trap "rm -rf '$work'" EXIT
    san="$(wanted | sed 's/^IP Address:/IP:/' | paste -sd, -)"
    cat > "${work}/ca.cnf" <<CNF
[ca]
default_ca = box
[box]
database = ${work}/index.txt
new_certs_dir = ${work}
default_md = sha256
policy = any
unique_subject = no
serial = ${work}/serial
[any]
commonName = supplied
[root]
basicConstraints = critical, CA:TRUE, pathlen:0
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
nameConstraints = critical, @only
[only]
permitted;DNS.0 = local
permitted;IP.0 = 10.0.0.0/255.0.0.0
permitted;IP.1 = 172.16.0.0/255.240.0.0
permitted;IP.2 = ${HOME_RANGE}.0.0/255.255.0.0
permitted;IP.3 = 100.64.0.0/255.192.0.0
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature
extendedKeyUsage = serverAuth
subjectKeyIdentifier = hash
authorityKeyIdentifier = keyid
subjectAltName = ${san}
CNF
    if ! ca_ok; then
        # The random part tells two boxes (or two cards) apart in a phone's list.
        openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout "${work}/ca.key" \
            -subj "/CN=SAFYDO $(box_name) $(openssl rand -hex 3)" -out "${work}/ca.csr" 2>/dev/null \
            || die "could not make the certificate authority's key"
        sign "$work" root "$CA_DAYS" "${work}/ca.csr" "${work}/ca.crt" -selfsign -keyfile "${work}/ca.key"
        sync "${work}/ca.key" "${work}/ca.crt"
        mv -f "${work}/ca.key" "${work}/ca.crt" "$TLS_DIR/" || die "could not store the certificate authority"
        log "new certificate authority"
    fi
    openssl req -new -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -keyout "${work}/server.key" \
        -subj "/CN=$(box_name).local" -out "${work}/server.csr" 2>/dev/null || die "could not make the server key"
    sign "$work" server "$CERT_DAYS" "${work}/server.csr" "${work}/server.crt" \
        -keyfile "${TLS_DIR}/ca.key" -cert "${TLS_DIR}/ca.crt"
    openssl verify -CAfile "${TLS_DIR}/ca.crt" "${work}/server.crt" >/dev/null 2>&1 \
        || die "the new certificate doesn't verify"
    sync "${work}/server.key" "${work}/server.crt"
    mv -f "${work}/server.key" "${work}/server.crt" "$TLS_DIR/" || die "could not store the certificate"
    log "new server certificate: ${san}"
}

write_include() {
    local tmp
    tmp="$(mktemp "${INCLUDE}.XXXXXX")"
    cat > "$tmp" <<EOF2
# Managed by scripts/web_tls.sh — do not edit; Settings -> System -> HTTPS.
listen 443 ssl default_server;
listen [::]:443 ssl default_server;
ssl_certificate ${TLS_DIR}/server.crt;
ssl_certificate_key ${TLS_DIR}/server.key;
ssl_protocols TLSv1.2 TLSv1.3;
ssl_session_cache shared:safydo:1m;
ssl_session_tickets off;

# With the web login on (its include exists), browsers go to HTTPS before they
# are asked for the password. Not the board itself, not the setup hotspot (a
# phone's sign-in window can't get past a certificate warning), and not the
# certificate, which is what makes HTTPS trusted in the first place.
set \$safydo_secure "";
if (\$scheme = http) { set \$safydo_secure "1"; }
if (!-f ${NGINX_DIR}/safydo-auth.conf) { set \$safydo_secure ""; }
if (\$remote_addr ~ "^(127\.0\.0\.1|::1)\$") { set \$safydo_secure ""; }
if (\$server_addr = "192.168.4.1") { set \$safydo_secure ""; }
if (\$uri = /safydo-ca.crt) { set \$safydo_secure ""; }
if (\$safydo_secure) { return 307 https://\$host\$request_uri; }

location = /safydo-ca.crt {
    alias ${CA_PUBLIC};
    allow all;
    auth_basic off;
    types { }
    default_type application/x-x509-ca-cert;
    add_header Cache-Control "no-store";
}
EOF2
    chmod 0644 "$tmp"
    sync "$tmp"  # a power cut must not leave nginx an empty file
    mv -f "$tmp" "$INCLUDE"
    install -m 0644 "${TLS_DIR}/ca.crt" "${CA_PUBLIC}.new"
    sync "${CA_PUBLIC}.new"
    mv -f "${CA_PUBLIC}.new" "$CA_PUBLIC"
}

reload_nginx() {
    command -v nginx >/dev/null 2>&1 || return 0
    nginx -t >/dev/null 2>&1 || return 1
    systemctl reload nginx.service 2>/dev/null || systemctl restart nginx.service
}

timer() {
    command -v systemctl >/dev/null 2>&1 || return 0
    systemctl "$1" --now audio-player-tls.timer >/dev/null 2>&1 || true
}

turn_on() {
    issue || true
    write_include
    if ! reload_nginx; then
        rm -f "$INCLUDE"
        reload_nginx || true
        die "nginx rejected the configuration — HTTPS left off"
    fi
    timer enable
}

turn_off() {
    timer disable
    rm -f "$INCLUDE" "$CA_PUBLIC"
    reload_nginx || die "nginx could not be reloaded"
}

cmd_status() {
    local on=false login=false fp="" until="" name=""
    [[ -f "$INCLUDE" && -s "${TLS_DIR}/server.crt" ]] && on=true
    [[ -f "${NGINX_DIR}/safydo-auth.conf" ]] && login=true
    if $on; then
        fp="$(openssl x509 -in "${TLS_DIR}/ca.crt" -noout -fingerprint -sha256 | cut -d= -f2)"
        name="$(openssl x509 -in "${TLS_DIR}/ca.crt" -noout -subject -nameopt multiline | sed -n 's/^ *commonName *= //p')"
        until="$(date -u -d "$(openssl x509 -in "${TLS_DIR}/server.crt" -noout -enddate | cut -d= -f2)" +%F)"
    fi
    printf '{"enabled": %s, "login": %s, "host": "%s.local", "ca_name": "%s", "ca_fingerprint": "%s", "valid_until": "%s"}\n' \
        "$on" "$login" "$(box_name)" "$name" "$fp" "$until"
}

need_root() { [[ $EUID -eq 0 || -n "${SAFYDO_TLS_DIR:-}" ]] || die "run as root"; }
lock() {
    mkdir -p "$(dirname "$TLS_DIR")"
    exec 9>"${TLS_DIR}.lock"
    flock -w 30 9 || die "busy: another certificate change is running"
}

case "${1:-status}" in
    status) cmd_status ;;
    enable)
        need_root; lock
        turn_on
        cfg_set https.enabled true
        log "HTTPS on"
        cmd_status ;;
    disable)
        need_root; lock
        cfg_set https.enabled false
        turn_off
        log "HTTPS off (the certificate authority is kept for next time)"
        cmd_status ;;
    apply)
        need_root; lock
        if enabled; then turn_on; log "HTTPS is on"
        elif [[ -f "$INCLUDE" ]]; then turn_off
        fi ;;
    refresh)
        need_root
        [[ -f "$INCLUDE" ]] || exit 0
        lock
        if issue; then
            write_include
            reload_nginx || die "nginx could not be reloaded"
        fi ;;
    *) die "usage: web_tls.sh status|enable|disable|apply|refresh" ;;
esac
