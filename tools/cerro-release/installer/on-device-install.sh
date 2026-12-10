#!/sbin/sh
# Cerro Linux system installer — runs inside OrangeFox / TWRP as root.
#
#   sh on-device-install.sh [/path/to/payload]
#
# Payload directory must contain:
#   config.json            {"replace_existing": true, "hostname": "...",
#                           "username": "...", "password_hash": "$6$...",
#                           "timezone": "...", "locale": "..."}
#   rootfs/part-00 ..      split zstd tar of the Fedora root
#   SHA256SUMS             sha256 of every part
#   firstboot/cerro-firstboot.sh, firstboot/cerro-firstboot.service
#
# Writes the system to <cerro_linux>/fedora-kde-root and never touches
# <cerro_linux>/debian-root. Run on-device-partition.sh first when the
# cerro_linux partition does not exist yet.
set -eu
export PATH=/sbin:/system/bin:/system/xbin:/usr/sbin:/usr/bin:/bin
PAYLOAD="${1:-/sdcard/cerro-payload}"
[ -d "$PAYLOAD" ] || PAYLOAD=/tmp/cerro-payload
CONF="$PAYLOAD/config.json"
TARGET=fedora-kde-root
MNT=/mnt/cerro_linux

fail() { echo "FAIL: $*" >&2; exit 1; }
say() { echo "== $*"; }

json() {
    python3 - "$CONF" "$1" "${2:-}" 2>/dev/null <<'PY'
import json, sys
try:
    d = json.load(open(sys.argv[1], encoding='utf-8'))
except Exception:
    print(sys.argv[3] if len(sys.argv) > 3 else ''); raise SystemExit
v = d.get(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else '')
print(str(v).lower() if isinstance(v, bool) else v)
PY
}

[ -d "$PAYLOAD/rootfs" ] || fail "missing $PAYLOAD/rootfs"
[ -f "$PAYLOAD/SHA256SUMS" ] || fail "missing $PAYLOAD/SHA256SUMS"
[ -f "$PAYLOAD/firstboot/cerro-firstboot.sh" ] || fail "missing firstboot payload"
REPLACE=$(json replace_existing false)
[ -n "$REPLACE" ] || REPLACE=false

say "payload=$PAYLOAD replace=$REPLACE"
say "verify payload checksums"
( cd "$PAYLOAD" && sha256sum -c SHA256SUMS ) || fail "payload checksum mismatch"

DEV=""
[ -e /dev/block/by-name/cerro_linux ] && DEV=/dev/block/by-name/cerro_linux
[ -z "$DEV" ] && [ -e /dev/block/sda13 ] && DEV=/dev/block/sda13
[ -n "$DEV" ] || fail "cerro_linux partition missing; run on-device-partition.sh first"
say "cerro_linux=$DEV"

mkdir -p "$MNT"
mount -t ext4 -o rw "$DEV" "$MNT" || fail "mount $DEV failed"
cleanup() { sync; umount "$MNT" 2>/dev/null || true; }
trap cleanup EXIT INT TERM

if [ -e "$MNT/$TARGET" ]; then
    if [ "$REPLACE" = "true" ]; then
        say "remove existing $TARGET"
        rm -rf "$MNT/$TARGET"
    else
        fail "$MNT/$TARGET already exists; set replace_existing=true"
    fi
fi
[ -d "$MNT/debian-root" ] && say "keeping existing debian-root"

say "extract rootfs"
mkdir -p "$MNT/$TARGET"
(
    cd "$PAYLOAD/rootfs"
    for part in part-*; do
        [ -f "$part" ] || continue
        zstd -dc "$part"
    done
) | tar -x -C "$MNT/$TARGET" -f - || fail "rootfs extraction failed"

mkdir -p "$MNT/$TARGET/etc/cerro" "$MNT/$TARGET/usr/local/sbin"
cp "$PAYLOAD/firstboot/cerro-firstboot.sh" "$MNT/$TARGET/usr/local/sbin/cerro-firstboot"
chmod 755 "$MNT/$TARGET/usr/local/sbin/cerro-firstboot"
mkdir -p "$MNT/$TARGET/etc/systemd/system/multi-user.target.wants"
cp "$PAYLOAD/firstboot/cerro-firstboot.service" \
   "$MNT/$TARGET/etc/systemd/system/cerro-firstboot.service"
ln -sf /etc/systemd/system/cerro-firstboot.service \
   "$MNT/$TARGET/etc/systemd/system/multi-user.target.wants/cerro-firstboot.service"

if [ "$(json username '')" != "" ]; then
    python3 - "$CONF" "$MNT/$TARGET/etc/cerro/firstboot.json" <<'PY'
import json, sys
src = json.load(open(sys.argv[1], encoding='utf-8'))
keep = {k: src.get(k) for k in ('hostname', 'username', 'password_hash', 'password', 'timezone', 'locale')}
json.dump({k: v for k, v in keep.items() if v}, open(sys.argv[2], 'w', encoding='utf-8'), ensure_ascii=False)
PY
    chmod 600 "$MNT/$TARGET/etc/cerro/firstboot.json"
elif [ -f "$PAYLOAD/firstboot.json" ]; then
    cp "$PAYLOAD/firstboot.json" "$MNT/$TARGET/etc/cerro/firstboot.json"
    chmod 600 "$MNT/$TARGET/etc/cerro/firstboot.json"
else
    say "no account config; first boot creates cerro/cerro and forces a password change"
fi

touch "$MNT/$TARGET/.cerro-native-fedora"
sync
say "INSTALL_OK: system written to $DEV:/$TARGET"
