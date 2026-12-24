#!/usr/bin/env bash
# SAFYDO — slim Raspberry Pi OS Lite down to a headless Bluetooth audio box.
#
#   os_slim.sh status              what is applied, what is still there
#   os_slim.sh apply [--dry-run]   apply every enabled group (idempotent)
#   os_slim.sh undo-boot           put config.txt / cmdline.txt back (reboot after)
#
# Run by install.sh (apply_os_slim) after the codec build, so every tweak here
# ships with the installer. Surveyed on the 3 A+ / Trixie on 2026-11-27; the
# numbers below are from that board.
#
# Groups, each on by default; set the variable to 0 to skip it:
#   SLIM_BOOT       no KMS display driver (its CMA pool was 256 of 472 MiB, which
#                   left the kernel 207 MiB of ordinary memory), no display or
#                   camera auto-detect, no onboard headphone/HDMI audio, no kernel
#                   console on tty1. Needs a reboot.
#   SLIM_MODULES    blacklist the camera / hardware video codec modules
#   SLIM_SERVICES   getty on tty1, cron (no jobs that run under systemd), keyboard
#                   and console setup, binfmt, udisks2, nginx down to 1 worker
#   SLIM_KERNELS    kernel flavours this board cannot boot (v6 = Pi 1/Zero,
#                   v7l = Pi 4, v8/2712 = 64-bit) and the arm64 foreign arch:
#                   ~330 MB, and each kernel update builds one initramfs, not three
#   SLIM_HEADERS    linux-headers (~120 MB; nothing here uses DKMS)
#   SLIM_TOOLCHAIN  the bluez-alsa build toolchain, once the HD build is in place
#                   (~250 MB). build_bluealsa.sh reinstalls it for a rebuild.
#   SLIM_EXTRAS     rpi-connect-lite (remote-access agent), camera apps/libcamera,
#                   v4l-utils, udisks2 (usb_automount.sh mounts directly), and on
#                   the Zero 2W / 3 A+ rpi-eeprom (Pi 4/5 only) and rpi-update
#   SLIM_DOCS       docs / man / info / translations, now and in future packages
#                   (~295 MB, and less to write on every upgrade); purges man-db
#   SLIM_APT        never keep downloaded .debs (/var/cache/apt was 210 MB)
# Off by default:
#   SLIM_DEBUG_TOOLS=1   also purge mkvtoolnix, gdb and strace
# Also honoured: SAFYDO_KEEP_SERVICES="unit ..." and SLIM_SKIP_APT=1 (no package
# work at all, as install.sh --skip-apt).
#
# Deliberately NOT touched: WiFi firmware (any brand of USB dongle must work,
# and brcmfmac's firmware is what the onboard "silent" mode loads), bluez
# firmware, apparmor, the serial console on ttyS0 (the 3 A+ lockout fallback),
# fsck.repair, and everything install.sh already handles (apt timers, swap,
# tmpfs, journald, cloud-init, printing).
#
# Safety: every apt removal is simulated first and skipped, with a warning, when
# it would take anything outside the group's own packages. Shared libraries used
# by what was built or installed outside dpkg (/usr/local, /opt, the bluealsa
# ALSA plugins) are marked manual first, so autoremove cannot take them.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

DRY_RUN=false
REBOOT_FLAG="${RUN_DIR}/os_slim.reboot"
MARK="# SAFYDO os_slim:"
BLOCK_BEGIN="# --- SAFYDO os_slim begin (scripts/os_slim.sh) ---"
BLOCK_END="# --- SAFYDO os_slim end ---"
MODPROBE_CONF=/etc/modprobe.d/safydo-slim.conf
LOGIND_CONF=/etc/systemd/logind.conf.d/90-safydo-novt.conf
DPKG_NODOC=/etc/dpkg/dpkg.cfg.d/90-safydo-nodoc
APT_CONF=/etc/apt/apt.conf.d/90-safydo-slim
KEEP_SERVICES="${SAFYDO_KEEP_SERVICES:-}"
PLANNED=()  # packages the purges took (dry-run: would take)

on() { [[ "${!1:-1}" == "1" ]]; }

run() {
    if $DRY_RUN; then
        log "[dry-run] $*"
        return 0
    fi
    "$@"
}

# Write $2 to file $1 unless it already holds exactly that. 0 = changed.
put_file() {
    local dst="$1" want="$2"
    [[ -f "$dst" && "$(cat "$dst")" == "$want" ]] && return 1
    if $DRY_RUN; then
        log "[dry-run] write ${dst}"
        return 0
    fi
    mkdir -p "$(dirname "$dst")"
    printf '%s\n' "$want" > "$dst"
    chmod 644 "$dst"
    return 0
}

board_ok() {
    case "$(platform_board)" in
        zero2w|pi3aplus) return 0 ;;
        *) return 1 ;;
    esac
}

# rpi-v7 from 6.18.60+rpt-rpi-v7
kernel_flavour() { local r; r="$(uname -r)"; echo "rpi-${r##*-rpi-}"; }

# No "| grep -q" anywhere here: under pipefail, grep quitting early SIGPIPEs the
# writer and the whole test reads false. Capture first, then match.
pkg_installed() {
    [[ "$(dpkg-query -W -f='${Status}' "$1" 2>/dev/null || true)" == "install ok installed" ]]
}

# True if any installed package matches the dpkg-query pattern(s).
any_installed() {
    local out
    out="$(dpkg-query -W -f='${Status}\n' "$@" 2>/dev/null || true)"
    [[ "$out" == *"install ok installed"* ]]
}

need_reboot() {
    $DRY_RUN && return 0
    mkdir -p "$RUN_DIR"
    : > "$REBOOT_FLAG"
}

# ---------------------------------------------------------------- boot --------

cmdline_path() { echo "$(dirname "$(boot_config_path)")/cmdline.txt"; }

slim_boot() {
    local cfg cmdline changed=false pat
    cfg="$(boot_config_path)"
    [[ -n "$cfg" ]] || { warn "boot: no config.txt — skipped"; return 0; }
    cmdline="$(cmdline_path)"

    if [[ ! -e "${cfg}.pre-slim" ]]; then
        run cp -p "$cfg" "${cfg}.pre-slim"
        [[ -f "$cmdline" ]] && run cp -p "$cmdline" "${cmdline}.pre-slim"
    fi

    # Comment the stock lines out rather than delete them, so undo-boot (or a
    # person reading the file) sees exactly what was there.
    for pat in 'dtoverlay=vc4-kms-v3d' 'dtoverlay=vc4-fkms-v3d' \
               'display_auto_detect=1' 'camera_auto_detect=1' 'dtparam=audio=on'; do
        if grep -qE "^${pat}" "$cfg"; then
            run sed -i -E "s|^(${pat}.*)$|${MARK} \\1|" "$cfg"
            log "boot: commented out ${pat}"
            changed=true
        fi
    done

    if ! grep -qF "$BLOCK_BEGIN" "$cfg"; then
        if $DRY_RUN; then
            log "[dry-run] append the os_slim block to ${cfg}"
        else
            printf '%s\n%s\n%s\n%s\n%s\n%s\n' "$BLOCK_BEGIN" "[all]" \
                "display_auto_detect=0" "camera_auto_detect=0" "dtparam=audio=off" \
                "$BLOCK_END" >> "$cfg"
        fi
        log "boot: display/camera auto-detect off, onboard audio off"
        changed=true
    fi

    # No display, so no kernel console on tty1. console=serial0 stays: on the
    # 3 A+ the GPIO serial console is the way back in.
    if [[ -f "$cmdline" ]] && grep -qE '(^| )console=tty1( |$)' "$cmdline"; then
        run sed -i -E 's/(^| )console=tty1( |$)/\1/; s/  +/ /g; s/ +$//' "$cmdline"
        log "boot: console=tty1 dropped from cmdline.txt"
        changed=true
    fi

    if $changed; then
        need_reboot
        log "boot: changes take effect at the next reboot"
    else
        log "boot: already slim"
    fi
}

undo_boot() {
    local cfg cmdline
    cfg="$(boot_config_path)"
    [[ -n "$cfg" ]] || die "no config.txt"
    cmdline="$(cmdline_path)"
    run sed -i "s|^${MARK} ||" "$cfg"
    run sed -i "/^${BLOCK_BEGIN//\//\\/}\$/,/^${BLOCK_END//\//\\/}\$/d" "$cfg"
    if [[ -f "$cmdline" ]] && ! grep -q 'console=tty1' "$cmdline"; then
        run sed -i -E 's/(console=serial0,[0-9]+)/\1 console=tty1/' "$cmdline"
    fi
    need_reboot
    log "boot: restored — reboot to apply (backups: ${cfg}.pre-slim, ${cmdline}.pre-slim)"
}

# ---------------------------------------------------------------- modules -----

slim_modules() {
    local want
    want="# SAFYDO os_slim: no camera and no hardware video codec on a headless audio box.
# These are vchiq services the GPU firmware offers at every boot.
blacklist bcm2835_codec
blacklist bcm2835_isp
blacklist bcm2835_v4l2
blacklist bcm2835_unicam
blacklist bcm2835_mmal_vchiq
blacklist vc_sm_cma
# Without the KMS overlay these still load with nothing to drive: drm with no
# user, snd_bcm2835 with no card (dtparam=audio=off). ~660 KB of kernel memory.
blacklist drm
blacklist snd_bcm2835"
    if put_file "$MODPROBE_CONF" "$want"; then
        log "modules: camera/codec blacklisted (${MODPROBE_CONF}) — unloads at the next reboot"
        need_reboot
    else
        log "modules: already blacklisted"
    fi
}

# ---------------------------------------------------------------- services ----

keep() { [[ " ${KEEP_SERVICES} " == *" $1 "* ]]; }

# is-enabled, not list-unit-files: template instances (getty@tty1) are not
# listed there. Empty / not-found = not installed.
unit_state() { systemctl is-enabled "$1" 2>/dev/null || true; }

disable_svc() {
    local svc="$1" why="$2" st
    st="$(unit_state "$svc")"
    [[ -z "$st" || "$st" == not-found ]] && return 0
    keep "$svc" && { log "  keep    ${svc} (SAFYDO_KEEP_SERVICES)"; return 0; }
    [[ "$st" =~ ^(disabled|masked|static)$ ]] && return 0
    run systemctl disable --now "$svc" >/dev/null 2>&1 || true
    log "  disable ${svc} — ${why}"
}

# Static units cannot be disabled; mask, reversible with systemctl unmask.
mask_svc() {
    local svc="$1" why="$2" st
    st="$(unit_state "$svc")"
    [[ -z "$st" || "$st" == not-found ]] && return 0
    keep "$svc" && { log "  keep    ${svc} (SAFYDO_KEEP_SERVICES)"; return 0; }
    [[ "$st" == masked ]] && return 0
    run systemctl mask "$svc" >/dev/null 2>&1 || true
    log "  mask    ${svc} — ${why}"
}

slim_services() {
    log "services:"
    disable_svc getty@tty1.service "no display"
    # No getty either when something switches VTs.
    put_file "$LOGIND_CONF" "# SAFYDO os_slim: headless, no virtual-terminal logins.
[Login]
NAutoVTs=0
ReserveVT=0" && log "  logind: no autovt gettys (next boot)"

    disable_svc keyboard-setup.service "headless"
    disable_svc console-setup.service  "headless"

    # Its jobs are e2scrub (LVM only) and cron.daily scripts that exit when
    # systemd is running. Kept when anyone has a crontab.
    if compgen -G "/var/spool/cron/crontabs/*" >/dev/null; then
        log "  keep    cron.service (a user crontab exists)"
    elif ls /etc/cron.d 2>/dev/null | grep -qvx "e2scrub_all"; then
        log "  keep    cron.service (jobs in /etc/cron.d)"
    else
        disable_svc cron.service "no jobs that run under systemd"
    fi

    # The only registration is python3's .pyc handler; nothing runs .pyc files
    # directly. Kept when anything else (qemu-user, wine...) registers one.
    local other
    other="$(ls /etc/binfmt.d /usr/lib/binfmt.d /run/binfmt.d 2>/dev/null | grep -vE '^(/.*:|python3.*\.conf|)$' || true)"
    if [[ -n "$other" ]]; then
        log "  keep    systemd-binfmt (registered: ${other//$'\n'/ })"
    else
        mask_svc systemd-binfmt.service "only python3 .pyc registered"
        mask_svc proc-sys-fs-binfmt_misc.automount "only python3 .pyc registered"
    fi

    disable_svc udisks2.service "usb_automount.sh mounts directly"

    # One worker serves a LAN UI for a handful of browsers; auto = 4 here.
    local ngx=/etc/nginx/nginx.conf
    if [[ -f "$ngx" ]] && grep -qE '^worker_processes[[:space:]]+auto;' "$ngx"; then
        run sed -i -E 's/^worker_processes[[:space:]]+auto;/worker_processes 1; # SAFYDO os_slim (was auto)/' "$ngx"
        if $DRY_RUN || nginx -t >/dev/null 2>&1; then
            systemctl is-active -q nginx && run systemctl reload nginx
            log "  nginx: worker_processes 1"
        else
            run sed -i -E 's/^worker_processes 1; # SAFYDO os_slim \(was auto\)/worker_processes auto;/' "$ngx"
            warn "  nginx -t failed with 1 worker — put back"
        fi
    fi
}

# ---------------------------------------------------------------- packages ----

# safe_purge ALLOW_REGEX PKG...: purge the installed ones, but only if apt's
# simulation removes nothing outside ALLOW_REGEX (names as apt prints them,
# e.g. linux-image-rpi-v8:arm64 or libsbc-dev). Never fails the caller.
safe_purge() {
    local allow="$1" what="$2"; shift 2
    local present=() p sim bad
    for p in "$@"; do pkg_installed "$p" && present+=("$p"); done
    if [[ ${#present[@]} -eq 0 ]]; then
        log "${what}: nothing to remove"
        return 0
    fi
    if ! sim="$(apt-get -s -y --purge remove "${present[@]}" 2>&1)"; then
        warn "${what}: apt refused the simulation — skipped"
        return 0
    fi
    bad="$(awk '/^(Purg|Remv) /{print $2}' <<<"$sim" | grep -Ev "$allow" || true)"
    if [[ -n "$bad" ]]; then
        warn "${what}: skipped — it would also remove: ${bad//$'\n'/ }"
        return 0
    fi
    PLANNED+=("${present[@]}")
    log "${what}: purging ${#present[@]} package(s): ${present[*]}"
    run env DEBIAN_FRONTEND=noninteractive apt-get -y -qq --purge remove "${present[@]}" \
        || warn "${what}: apt failed"
}

# Mark manual every package that owns a library used by binaries apt does not
# know about. Otherwise purging the -dev packages lets autoremove take e.g.
# libsbc1 or libfreeaptx0 out from under /usr/local/bin/bluealsa.
protect_local_libs() {
    local f lib owner
    local -A libs=() owners=()
    while IFS= read -r -d '' f; do
        [[ "$(LC_ALL=C head -c 4 "$f" 2>/dev/null)" == $'\x7fELF' ]] || continue
        while read -r lib; do libs["$lib"]=1; done < <(ldd "$f" 2>/dev/null | awk '/=> \//{print $3}')
    done < <(find /usr/local /opt -xdev -type f \( -perm -u+x -o -name '*.so*' \) -print0 2>/dev/null;
             find /usr/lib/*/alsa-lib -name '*bluealsa*.so' -print0 2>/dev/null)
    for lib in "${!libs[@]}"; do
        owner="$(owner_of "$lib")"
        [[ -n "$owner" ]] && owners["$owner"]=1
    done
    [[ ${#owners[@]} -eq 0 ]] && return 0
    run apt-mark manual "${!owners[@]}" >/dev/null
    log "packages: ${#owners[@]} libraries used outside dpkg kept (apt-mark manual)"
}

slim_kernels() {
    local flav cfg
    flav="$(kernel_flavour)"
    cfg="$(boot_config_path)"
    if ! board_ok || [[ "$flav" != rpi-v7 ]]; then
        log "kernels: running ${flav} on $(platform_board) — left alone"
        return 0
    fi
    if [[ -n "$cfg" ]] && grep -qE '^[[:space:]]*arm_64bit=1' "$cfg"; then
        log "kernels: arm_64bit=1 set — left alone"
        return 0
    fi
    local pkgs=()
    mapfile -t pkgs < <(dpkg-query -W -f='${Package}:${Architecture} ${Status}\n' 'linux-image-*' 'linux-headers-*' 'linux-base-*' 2>/dev/null \
        | awk '/install ok installed/{print $1}' \
        | grep -E -- '-rpi-(v6|v7l|v8|2712)(:|$)' | sed 's/:armhf$//')
    safe_purge '^linux-(image|headers|base|kbuild)-' "kernels (not ${flav})" "${pkgs[@]}"

    # Superseded rpi-v7 kernels: only the newest one's kernel7.img is in /boot,
    # so an older package can never boot again (about 40 MB each, modules and
    # image). Kept: the running kernel and the newest installed one, so a box
    # with an upgrade waiting for its reboot keeps both.
    local running newest old=() v
    running="$(uname -r)"
    newest="$(dpkg-query -W -f='${Package} ${Status}\n' 'linux-image-*-rpi-v7' 2>/dev/null \
        | awk '/install ok installed/{sub(/^linux-image-/, "", $1); print $1}' | sort -V | tail -1)"
    while read -r v; do
        [[ -n "$v" && "$v" != "$running" && "$v" != "$newest" ]] && old+=("linux-image-${v}")
    done < <(dpkg-query -W -f='${Package} ${Status}\n' 'linux-image-*-rpi-v7' 2>/dev/null \
        | awk '/install ok installed/{sub(/^linux-image-/, "", $1); print $1}')
    safe_purge '^linux-(image|headers|base|kbuild)-' "kernels (superseded ${flav})" "${old[@]}"

    # The boot files of the flavours that are gone. raspi-firmware only writes
    # them; nothing removes them, and the firmware never loads them on a v7 board.
    local f img flv
    for f in kernel.img:v6 initramfs:v6 kernel7l.img:v7l initramfs7l:v7l \
             kernel8.img:v8 initramfs8:v8 kernel_2712.img:2712 initramfs_2712:2712; do
        img="$(dirname "$cfg")/${f%%:*}"; flv="${f##*:}"
        [[ -e "$img" ]] || continue
        any_installed "linux-image-*-rpi-${flv}" && continue
        run rm -f "$img"
        log "kernels: removed $(basename "$img") (no rpi-${flv} kernel installed)"
    done

    # Module trees of kernels no longer installed. dpkg leaves a tree behind
    # when something it did not ship sits in it (modules.* files from depmod).
    local d ver
    for d in /usr/lib/modules/*; do
        [[ -d "$d" ]] || continue
        ver="$(basename "$d")"
        [[ "$ver" == "$(uname -r)" ]] && continue
        pkg_installed "linux-image-${ver}" && continue
        run rm -rf "$d"
        log "kernels: removed the orphaned module tree ${d}"
    done

    if [[ " $(dpkg --print-foreign-architectures | tr '\n' ' ') " == *" arm64 "* ]]; then
        local arm64
        arm64="$(dpkg-query -W -f='${Architecture} ${Status}\n' 2>/dev/null | awk '$1=="arm64" && /install ok installed/' | wc -l)"
        if $DRY_RUN; then
            log "[dry-run] arm64 foreign architecture goes once its ${arm64} package(s) are purged"
        elif [[ "$arm64" -gt 0 ]]; then
            log "kernels: ${arm64} arm64 package(s) remain — foreign architecture kept"
        else
            run dpkg --remove-architecture arm64
            log "kernels: arm64 foreign architecture removed (smaller apt lists)"
        fi
    fi
}

slim_headers() {
    if command -v dkms >/dev/null 2>&1 || compgen -G "/lib/modules/*/updates/dkms" >/dev/null; then
        log "headers: DKMS in use — kept"
        return 0
    fi
    local pkgs=()
    mapfile -t pkgs < <(dpkg-query -W -f='${Package} ${Status}\n' 'linux-headers-*' 2>/dev/null \
        | awk '/install ok installed/{print $1}')
    safe_purge '^linux-(headers|kbuild)-' "headers" "${pkgs[@]}"
}

slim_toolchain() {
    # Only once the HD build exists (apply_bluealsa_hd_build has run). The ALSA
    # plugin check matters too: it is what mpv actually loads.
    local help
    help="$(/usr/local/bin/bluealsa --help 2>&1 || true)"
    if [[ "$help" != *AAC* ]] || \
       ! compgen -G "/usr/lib/*/alsa-lib/libasound_module_pcm_bluealsa.so" >/dev/null; then
        log "toolchain: no HD bluez-alsa build yet — kept"
        return 0
    fi
    # build_bluealsa.sh's own list (install_build_deps, minus curl and
    # ca-certificates) plus the compilers build-essential brought, which would
    # otherwise stay behind. binutils goes in the autoremove after it, once
    # rpi-eeprom/rpi-update (slim_extras) no longer hold it.
    safe_purge '(-dev|-dev-bin|-dev-tools)(:[a-z0-9]+)?$|^(build-essential|autoconf|automake|autotools-dev|libtool|libtool-bin|pkg-config|pkgconf|pkgconf-bin|manpages-dev|dpkg-dev|libdpkg-perl|make|gcc[a-z0-9.+-]*|g\+\+[a-z0-9.+-]*|cpp[a-z0-9.+-]*|fakeroot|libfakeroot|patch|m4|x11-xserver-utils|libalgorithm-[a-z-]+-perl|libfile-fcntllock-perl|rpcsvc-proto|girepository-tools|libgirepository-2\.0-0|libglib2\.0-bin|python3-packaging|libpcre2-(32-0|posix3)|native-architecture)(:[a-z0-9]+)?$' \
        "toolchain" \
        build-essential autoconf automake libtool pkg-config manpages-dev \
        libasound2-dev libbluetooth-dev libdbus-1-dev libglib2.0-dev \
        libsbc-dev libldacbt-enc-dev libldacbt-abr-dev libfreeaptx-dev libfdk-aac-dev \
        gcc g++ cpp make dpkg-dev
}

slim_extras() {
    local pkgs=(rpi-connect-lite rpicam-apps-lite rpicam-apps-core libcamera-ipa libcamera-tools
                v4l-utils udisks2)
    # rpi-eeprom flashes the SPI bootloader of a Pi 4/5 (these boards boot from
    # SoC ROM); rpi-update installs bleeding-edge firmware, not for an appliance.
    # Both also hold binutils, and with it the compiler.
    board_ok && pkgs+=(rpi-eeprom rpi-update)
    safe_purge '^(rpi-connect-lite|rpicam-apps[a-z-]*|librpicam-app[0-9]*|libcamera[a-z0-9.:-]*|v4l-utils|udisks2|libudisks2-0|libblockdev[a-z0-9-]*|rpi-eeprom|rpieepromab|librpieepromab[0-9]*|rpi-update|flashrom)(:[a-z0-9]+)?$' \
        "extras" "${pkgs[@]}"
}

slim_debug_tools() {
    safe_purge '^(mkvtoolnix|gdb|strace)(:[a-z0-9]+)?$' "debug tools" mkvtoolnix gdb strace
}

slim_docs() {
    local want
    want="# SAFYDO os_slim: no docs, man pages or translations on a headless box.
path-exclude=/usr/share/doc/*
path-include=/usr/share/doc/*/copyright
path-exclude=/usr/share/man/*
path-exclude=/usr/share/info/*
path-exclude=/usr/share/help/*
path-exclude=/usr/share/lintian/*
path-exclude=/usr/share/locale/*
path-include=/usr/share/locale/locale.alias
path-include=/usr/share/locale/en*"
    put_file "$DPKG_NODOC" "$want" && log "docs: future packages install without docs (${DPKG_NODOC})"

    # man-db's trigger re-indexes on every apt run; nothing left to index.
    safe_purge '^(man-db|manpages|manpages-dev)(:[a-z0-9]+)?$' "docs" man-db manpages

    local before after
    before="$(du -sm /usr/share/doc /usr/share/man /usr/share/info /usr/share/locale 2>/dev/null | awk '{s+=$1}END{print s+0}')"
    if $DRY_RUN; then
        log "[dry-run] delete docs/man/info/translations already on disk (${before} MB)"
        return 0
    fi
    find /usr/share/doc -depth -type f ! -name copyright -delete 2>/dev/null || true
    find /usr/share/doc -depth -mindepth 1 -type d -empty -delete 2>/dev/null || true
    find /usr/share/man /usr/share/info /usr/share/help /usr/share/lintian -mindepth 1 -delete 2>/dev/null || true
    find /usr/share/locale -mindepth 1 -maxdepth 1 ! -name 'en*' ! -name locale.alias -exec rm -rf {} + 2>/dev/null || true
    after="$(du -sm /usr/share/doc /usr/share/man /usr/share/info /usr/share/locale 2>/dev/null | awk '{s+=$1}END{print s+0}')"
    log "docs: ${before} MB -> ${after} MB"
}

slim_apt() {
    put_file "$APT_CONF" '# SAFYDO os_slim: no .deb cache on the SD card, no translated indexes.
APT::Keep-Downloaded-Packages "false";
Acquire::Languages "none";' && log "apt: no package cache kept (${APT_CONF})"
    run apt-get clean
}

# The package that owns PATH (usrmerge: dpkg may know it as /lib or /usr/lib).
owner_of() {
    local path="$1" p owner
    for p in "$path" "$(readlink -f "$path")" "/usr${path#/usr}" "${path#/usr}"; do
        owner="$(dpkg -S "$p" 2>/dev/null | head -1 | cut -d: -f1 || true)"
        [[ -n "$owner" ]] && { echo "$owner"; return 0; }
    done
    return 0
}

# Commands the SAFYDO scripts and backend call (grep of scripts/, backend/,
# install.sh). The autoremove at the end is skipped if it would take the
# package behind any of them, or one of the core packages below.
REQUIRED_CMDS=(mpv ffmpeg python3 bluetoothctl btmgmt btmon hciconfig hcitool busctl
    dbus-send nmcli iw rfkill wpa_supplicant hostapd dnsmasq nginx avahi-daemon
    avahi-resolve curl openssl jq rsync file flock findmnt blkid tune2fs udevadm
    hostnamectl timedatectl aplay arecord ntfs-3g mount.cifs mount.nfs vcgencmd
    vcmailbox pinctrl gpioinfo gpioget lsusb htpasswd)
CORE='bluez|bluez-alsa-utils|libbluetooth3|mpv|libmpv[0-9]*|ffmpeg|python3|python3\.[0-9]+|libpython3\.[0-9]+[a-z0-9-]*|systemd|udev|dbus|network-manager|openssh-server|raspi-[a-z-]+|raspberrypi-[a-z-]+|firmware-[a-z0-9-]+|bluez-firmware|libasound2[a-z0-9]*|libsbc1|libfreeaptx0|libldacbt-[a-z]+2|libfdk-aac2|libjemalloc2|ca-certificates|linux-image-rpi-v7'

protected_regex() {
    local cmd path owners=()
    for cmd in "${REQUIRED_CMDS[@]}"; do
        path="$(command -v "$cmd" 2>/dev/null || true)"
        [[ "$path" == /* ]] || continue
        owners+=("$(owner_of "$path")")
    done
    local list
    list="$(printf '%s\n' "${owners[@]}" | grep . | sort -u | sed 's/[.+]/\\&/g' | paste -sd'|' || true)"
    echo "^(${CORE}${list:+|$list}|linux-image-$(uname -r | sed 's/[.+]/\\&/g'))(:[a-z0-9]+)?\$"
}

autoremove_guarded() {
    local sim bad
    if $DRY_RUN && [[ ${#PLANNED[@]} -gt 0 ]]; then
        # Nothing was purged, so a plain autoremove would see nothing to do:
        # simulate the purges and the autoremove they lead to in one go.
        sim="$(apt-get -s -y --purge --autoremove remove "${PLANNED[@]}" 2>&1)" \
            || { warn "autoremove: simulation failed"; return 0; }
        local all extra
        all="$(awk '/^Purg /{print $2}' <<<"$sim" | sort -u)"
        extra="$(comm -23 <(echo "$all") <(printf '%s\n' "${PLANNED[@]}" | sed 's/:armhf$//' | sort -u))"
        bad="$(grep -E "$(protected_regex)" <<<"$extra" || true)"
        log "[dry-run] autoremove after the purges: $(grep -c . <<<"$extra" || true) more package(s): ${extra//$'\n'/ }"
        [[ -n "$bad" ]] && warn "autoremove would be SKIPPED — it would remove ${bad//$'\n'/ }"
        return 0
    fi
    sim="$(apt-get -s -y --purge autoremove 2>&1)" || { warn "autoremove: simulation failed — skipped"; return 0; }
    bad="$(awk '/^(Purg|Remv) /{print $2}' <<<"$sim" | grep -E "$(protected_regex)" || true)"
    if [[ -n "$bad" ]]; then
        warn "autoremove: skipped — it would remove ${bad//$'\n'/ }"
        return 0
    fi
    local n
    n="$(grep -c '^Purg \|^Remv ' <<<"$sim" || true)"
    [[ "$n" -gt 0 ]] || { log "autoremove: nothing to do"; return 0; }
    log "autoremove: ${n} package(s) no longer needed"
    run env DEBIAN_FRONTEND=noninteractive apt-get -y -qq --purge autoremove || warn "autoremove failed"
}

# ---------------------------------------------------------------- status ------

status() {
    local cfg; cfg="$(boot_config_path)"
    echo "board $(platform_board)  os $(platform_os)  kernel $(uname -r)"
    echo "CMA $(awk '/CmaTotal/{print int($2/1024)}' /proc/meminfo) MiB  MemTotal $(awk '/MemTotal/{print int($2/1024)}' /proc/meminfo) MiB  MemAvailable $(awk '/MemAvailable/{print int($2/1024)}' /proc/meminfo) MiB"
    printf 'boot block      %s\n' "$(grep -qF "$BLOCK_BEGIN" "$cfg" 2>/dev/null && echo applied || echo -)"
    printf 'KMS overlay     %s\n' "$(grep -qE '^dtoverlay=vc4-(f)?kms-v3d' "$cfg" 2>/dev/null && echo ACTIVE || echo off)"
    printf 'console=tty1    %s\n' "$(grep -q 'console=tty1' "$(cmdline_path)" 2>/dev/null && echo present || echo dropped)"
    printf 'loaded modules  %s\n' "$(lsmod | awk 'NR>1{print $1}' | grep -xE 'vc4|drm|snd_bcm2835|bcm2835_codec|bcm2835_isp|bcm2835_v4l2|vc_sm_cma|videodev' | tr '\n' ' ')"
    local u
    for u in getty@tty1.service cron.service keyboard-setup.service console-setup.service \
             systemd-binfmt.service udisks2.service; do
        printf '%-24s %s\n' "$u" "$(unit_state "$u")"
    done
    printf 'nginx workers   %s\n' "$(grep -E '^worker_processes' /etc/nginx/nginx.conf 2>/dev/null | awk '{print $2}')"
    printf 'kernel pkgs     %s\n' "$(dpkg-query -W -f='${Package}:${Architecture} ${Status}\n' 'linux-image-*' 2>/dev/null | awk '/install ok installed/{print $1}' | tr '\n' ' ')"
    printf 'foreign arch    %s\n' "$(dpkg --print-foreign-architectures | tr '\n' ' ')"
    printf 'headers         %s\n' "$(dpkg-query -W -f='${Status}\n' 'linux-headers-*' 2>/dev/null | grep -c 'install ok installed')"
    printf 'toolchain       %s\n' "$(pkg_installed build-essential && echo installed || echo -)"
    local p
    for p in rpi-connect-lite rpicam-apps-lite udisks2 man-db mkvtoolnix gdb strace; do
        printf '%-16s%s\n' "$p" "$(pkg_installed "$p" && echo installed || echo -)"
    done
    echo "disk: $(df -h --output=used,avail / | tail -1 | awk '{print $1" used, "$2" free"}') on /; /boot: $(df -h --output=used / /boot/firmware 2>/dev/null | tail -1 | tr -d ' ')"
    echo "docs+man+locale $(du -sm /usr/share/doc /usr/share/man /usr/share/locale 2>/dev/null | awk '{s+=$1}END{print s+0}') MB   apt cache $(du -sm /var/cache/apt 2>/dev/null | cut -f1) MB"
    [[ -e "$REBOOT_FLAG" ]] && echo "REBOOT PENDING for os_slim changes"
    return 0
}

# ---------------------------------------------------------------- main --------

apply() {
    log "os_slim on $(platform_board)/$(platform_os) (dry_run=${DRY_RUN})"
    on SLIM_SERVICES && slim_services
    if board_ok; then
        on SLIM_MODULES && slim_modules
        on SLIM_BOOT && slim_boot
    else
        log "boot/modules: not a Zero 2W or 3 A+ — left alone"
    fi
    if [[ "${SLIM_SKIP_APT:-0}" == "1" ]]; then
        log "packages: skipped (SLIM_SKIP_APT=1)"
    else
        protect_local_libs
        on SLIM_KERNELS && slim_kernels
        on SLIM_HEADERS && slim_headers
        on SLIM_EXTRAS && slim_extras
        on SLIM_TOOLCHAIN && slim_toolchain
        [[ "${SLIM_DEBUG_TOOLS:-0}" == "1" ]] && slim_debug_tools
        on SLIM_DOCS && slim_docs
        autoremove_guarded
        on SLIM_APT && slim_apt
    fi
    if [[ -e "$REBOOT_FLAG" ]] || { $DRY_RUN && on SLIM_BOOT; }; then
        log "done — reboot to apply the boot and module changes"
    else
        log "done"
    fi
}

main() {
    local cmd="${1:-status}"; shift || true
    [[ "${1:-}" == "--dry-run" ]] && DRY_RUN=true
    case "$cmd" in
        status) status ;;
        apply)
            $DRY_RUN || [[ $EUID -eq 0 ]] || die "apply needs root (or --dry-run)"
            apply ;;
        undo-boot)
            [[ $EUID -eq 0 ]] || die "undo-boot needs root"
            undo_boot ;;
        -h|--help) sed -n '2,46p' "$0" ;;
        *) die "usage: os_slim.sh status | apply [--dry-run] | undo-boot" ;;
    esac
}

main "$@"
