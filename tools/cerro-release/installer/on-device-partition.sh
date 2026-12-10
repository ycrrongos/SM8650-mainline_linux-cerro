#!/sbin/sh
# Cerro repartition — runs inside OrangeFox / TWRP as root.
#
#   sh on-device-partition.sh /path/to/config.json
#
# config.json: {"linux_gib": 200}
# Shrinks userdata (#12) to linux_gib and gives the rest of the disk to a new
# ext4 partition #13 named cerro_linux. Never deletes other partitions.
set -eu
export PATH=/sbin:/system/bin:/system/xbin:/usr/sbin:/usr/bin:/bin
CONF="${1:-/tmp/cerro-stage.json}"
LINUX_GIB=$(python3 - "$CONF" <<'PY'
import json, sys
try:
    print(int(json.load(open(sys.argv[1], encoding='utf-8')).get('linux_gib', 0)))
except Exception:
    print(0)
PY
)
SDA=/dev/block/sda
SECTOR=4096
fail() { echo "FAIL: $*" >&2; exit 1; }
say() { echo "== $*"; }

[ "$LINUX_GIB" -ge 16 ] || fail "linux_gib must be >= 16"
command -v sgdisk >/dev/null || fail "sgdisk missing in this recovery"
RESIZE=/tmp/resize.f2fs
[ -x "$RESIZE" ] || RESIZE=$(command -v resize.f2fs || true)
[ -x "$RESIZE" ] || fail "resize.f2fs missing (bundle recovery-tools/resize.f2fs)"
command -v mke2fs >/dev/null || fail "mke2fs missing in this recovery"

say "unmount userdata"
umount /data 2>/dev/null || true
for mp in /sdcard /storage/emulated /mnt/media_rw /mnt/data /external_sd; do
    umount -l "$mp" 2>/dev/null || true
done
i=0
while grep -qE 'userdata|sda12' /proc/mounts 2>/dev/null && [ "$i" -lt 12 ]; do
    mp=$(awk '/userdata|sda12/{print $2; exit}' /proc/mounts)
    [ -n "$mp" ] || break
    umount -l "$mp" 2>/dev/null || umount -f "$mp" 2>/dev/null || true
    i=$((i + 1))
done
grep -qE 'userdata|sda12' /proc/mounts 2>/dev/null && {
    grep -E 'userdata|sda12' /proc/mounts; fail "userdata busy; reboot recovery and retry"; }

GPT=$(sgdisk -p "$SDA")
LAST=$(echo "$GPT" | awk '/last usable sector is/{print $NF; exit}')
START=$(echo "$GPT" | awk '$1==12{print $2; exit}')
[ -n "$LAST" ] && [ -n "$START" ] || fail "cannot read GPT of $SDA"
echo "gpt: userdata_start=$START last_usable=$LAST"

UD_SECTORS=$((LINUX_GIB * 1073741824 / SECTOR))
UD_END=$((START + UD_SECTORS - 1))
UD_END=$(( (UD_END + 1) / 2 * 2 ))
LNX_START=$(( (UD_END + 2) / 2 * 2 ))
[ "$LNX_START" -lt "$LAST" ] || fail "disk too small for ${LINUX_GIB}GiB userdata"
LNX_GIB=$(awk -v s=$((LAST - LNX_START + 1)) -v b=$SECTOR 'BEGIN{printf "%.1f", s*b/1073741824}')
say "plan: userdata=$START..$UD_END  cerro_linux=$LNX_START..$LAST (~${LNX_GIB}GiB)"

BACKUP=/tmp/cerro-gpt-$(date +%Y%m%d%H%M%S).bin
sgdisk --backup="$BACKUP" "$SDA" || fail "GPT backup failed"
echo "gpt backup: $BACKUP"
fsck.f2fs -f /dev/block/by-name/userdata || true
"$RESIZE" -t $((UD_END - START + 1)) /dev/block/by-name/userdata || fail "resize.f2fs failed"
sgdisk "$SDA" --delete=12 || true
sgdisk "$SDA" --new=12:$START:$UD_END --change-name=12:userdata --typecode=12:A03A || fail "sgdisk userdata failed"
sgdisk "$SDA" --new=13:$LNX_START:$LAST --change-name=13:cerro_linux --typecode=13:8300 || fail "sgdisk cerro_linux failed"
partprobe "$SDA" 2>/dev/null || blockdev --rereadpt "$SDA" 2>/dev/null || true
sleep 2
DEV=""
[ -b /dev/block/sda13 ] && DEV=/dev/block/sda13
[ -b /dev/block/by-name/cerro_linux ] && DEV=/dev/block/by-name/cerro_linux
if [ -z "$DEV" ]; then
    echo "REBOOT_REQUIRED: partition table changed; reboot recovery and run stage 2"
    exit 42
fi
mke2fs -t ext4 -F -L cerro_linux "$DEV" || fail "mkfs cerro_linux failed"
sync
echo "PARTITION_OK: $DEV (${LNX_GIB}GiB)"
