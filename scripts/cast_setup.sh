#!/usr/bin/env bash
# The AirPlay and Spotify Connect receivers (backend/services/cast.py), installed
# when their module is first switched on.
#   cast_setup.sh install airplay|spotify
# airplay: shairport-sync, Debian's package. Its own service stays masked.
# spotify: librespot, from the raspotify package (only the program is taken out
#          of it), a fixed version checked against its SHA-256.
set -euo pipefail

RASPOTIFY="0.48.4"
LIBRESPOT="0.8.0-99b6088"
SHA_armhf="47cc9b1d1e75e583a7eb45c2fa24b38cf6ed92f3231443d37f9b2477e32be59b"
SHA_arm64="4d272678f475ad18961563951b6c36e5395c8a85b8d5607d1e3e9f94671108e2"
DIR=/usr/local/lib/safydo

die() { echo "$*" >&2; exit 1; }
apt_install() {
    export DEBIAN_FRONTEND=noninteractive
    local opts=(-y -qq -o DPkg::Lock::Timeout=300 --no-install-recommends)
    apt-get install "${opts[@]}" "$@" >/dev/null 2>&1 && return 0
    apt-get update -qq || die "The package list could not be loaded. Is the box online?"
    apt-get install "${opts[@]}" "$@" >/dev/null || die "Could not install: $*"
}

[[ "${1:-}" == install && "${2:-}" =~ ^(airplay|spotify)$ ]] || die "usage: cast_setup.sh install airplay|spotify"
[[ $EUID -eq 0 ]] || die "run as root"
if ! id safydo-cast >/dev/null 2>&1; then
    # Both receivers may be installed at the same moment: the second finds it made.
    useradd --system --no-create-home --home-dir /nonexistent --shell /usr/sbin/nologin safydo-cast 2>/dev/null \
        || { sleep 1; id safydo-cast >/dev/null 2>&1; } || die "The user for the receivers could not be created"
fi

if [[ "$2" == airplay ]]; then
    systemctl mask shairport-sync.service >/dev/null 2>&1 || true  # ours runs instead
    command -v shairport-sync >/dev/null || apt_install shairport-sync
    exit 0
fi

arch="$(dpkg --print-architecture)"
sha="SHA_${arch}"
[[ -n "${!sha:-}" ]] || die "There is no Spotify receiver for this processor (${arch})"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
url="https://github.com/dtcooper/raspotify/releases/download/${RASPOTIFY}/raspotify_${RASPOTIFY}.librespot.v${LIBRESPOT}_${arch}.deb"
curl -fsSL --proto '=https' --proto-redir '=https' --retry 3 --max-time 300 -o "$work/r.deb" "$url" || die "The Spotify receiver could not be downloaded"
echo "${!sha}  $work/r.deb" | sha256sum -c --quiet >/dev/null 2>&1 || die "The downloaded Spotify receiver is not the expected file"
dpkg-deb -x "$work/r.deb" "$work/x"
# It is linked against these; a Lite image may lack the first.
[[ -n "$(ldconfig -p | grep 'libpulse-simple.so.0')" ]] || apt_install libpulse0
mkdir -p "$DIR"
install -m 644 "$work/x/usr/share/doc/raspotify/librespot.copyright" "$DIR/librespot.copyright"
install -m 755 "$work/x/usr/bin/librespot" "$DIR/librespot.new"
"$DIR/librespot.new" --version >/dev/null 2>&1 || { rm -f "$DIR/librespot.new"; die "The Spotify receiver does not run on this system"; }
mv "$DIR/librespot.new" "$DIR/librespot"
