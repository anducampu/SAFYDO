#!/usr/bin/env bash
# Build txengine (the FM transmitter, GPL-3.0, https://github.com/miegl/txengine)
# for the boards, on the DEV machine. The boards run 32-bit Raspberry Pi OS, so
# the target is armv7 musl: one static binary, cross-compiled with Rust's own
# linker (no C toolchain). A 512 MB board can't build it itself.
#
#   scripts/build_txengine.sh            # build (or reuse) the pinned commit
#   scripts/build_txengine.sh --path     # print where the binary is
#
# The binary stays out of the repo (and so out of the public mirror): it is
# written to ~/.cache/safydo/txengine/<commit>/txengine, and deploy.sh installs
# it on the board as /usr/local/bin/txengine when it is there. txengine's source
# is upstream; SAFYDO is GPL-3.0 too, so shipping it later is also allowed.
set -euo pipefail

REPO_URL="${TXENGINE_REPO:-https://github.com/miegl/txengine}"
COMMIT="${TXENGINE_COMMIT:-36d0dddb5b745f8f289739f917fccc0275d2e096}"
TARGET="armv7-unknown-linux-musleabihf"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/safydo/txengine"
SRC="${CACHE}/src"
OUT="${CACHE}/${COMMIT:0:12}/txengine"

if [[ "${1:-}" == "--path" ]]; then
    echo "$OUT"
    exit 0
fi

if [[ -x "$OUT" ]]; then
    echo "txengine ${COMMIT:0:12} already built: $OUT"
    exit 0
fi

command -v cargo >/dev/null || { echo "needs Rust (https://rustup.rs)" >&2; exit 1; }
rustup target list --installed 2>/dev/null | grep -qx "$TARGET" || rustup target add "$TARGET"

mkdir -p "$CACHE"
if [[ ! -d "$SRC/.git" ]]; then
    git clone --quiet "$REPO_URL" "$SRC"
fi
git -C "$SRC" fetch --quiet origin
git -C "$SRC" -c advice.detachedHead=false checkout --quiet "$COMMIT"
[[ "$(git -C "$SRC" rev-parse HEAD)" == "$COMMIT" ]] || { echo "could not check out $COMMIT" >&2; exit 1; }

(cd "$SRC" && cargo build --release --locked --target "$TARGET")
mkdir -p "$(dirname "$OUT")"
install -m 755 "$SRC/target/$TARGET/release/txengine" "$OUT"
echo "built $OUT"
file "$OUT" 2>/dev/null || true
