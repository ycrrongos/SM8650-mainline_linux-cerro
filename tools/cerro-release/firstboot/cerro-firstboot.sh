#!/bin/sh
# Cerro first-boot configuration.
#
# Runs once, before the display manager, from /etc/cerro/firstboot.json:
#   {"hostname": "...", "username": "...", "password_hash": "$6$...",
#    "timezone": "Asia/Shanghai", "locale": "zh_CN.UTF-8"}
#
# The installer writes this file into the rootfs before flashing. Users who
# flash the raw payload with TWRP without a config get a fallback account
# "cerro"/"cerro" whose password must be changed at first login.
set -eu
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
CONF=/etc/cerro/firstboot.json
ENV=/run/cerro-firstboot.env
DONE=/etc/cerro/firstboot.done
[ -e "$DONE" ] && exit 0

fallback=0
if [ -f "$CONF" ]; then
    python3 - "$CONF" >"$ENV" <<'PY'
import json, shlex, sys
d = json.load(open(sys.argv[1], encoding='utf-8'))
for key in ('hostname', 'username', 'password_hash', 'password', 'timezone', 'locale'):
    print('%s=%s' % (key.upper(), shlex.quote(str(d.get(key, '')))))
PY
else
    fallback=1
    cat >"$ENV" <<'EOF'
HOSTNAME='cerro'
USERNAME='cerro'
PASSWORD_HASH=''
TIMEZONE='Asia/Shanghai'
LOCALE='zh_CN.UTF-8'
EOF
fi
# shellcheck disable=SC1090
. "$ENV"

[ -n "${HOSTNAME:-}" ] || HOSTNAME=cerro
[ -n "${USERNAME:-}" ] || USERNAME=cerro
case "$HOSTNAME" in *[!A-Za-z0-9.-]*) HOSTNAME=cerro;; esac
case "$USERNAME" in *[!a-z0-9_-]*|'') USERNAME=cerro;; esac

echo "cerro-firstboot: host=$HOSTNAME user=$USERNAME fallback=$fallback"
hostnamectl set-hostname "$HOSTNAME" || true
if ! grep -q "[[:space:]]$HOSTNAME\$" /etc/hosts 2>/dev/null; then
    printf '127.0.1.1 %s\n' "$HOSTNAME" >>/etc/hosts
fi

if ! id "$USERNAME" >/dev/null 2>&1; then
    useradd -m -s /bin/bash "$USERNAME"
fi
for group in wheel video render input audio network; do
    getent group "$group" >/dev/null 2>&1 && usermod -aG "$group" "$USERNAME" || true
done
if [ -n "${PASSWORD_HASH:-}" ]; then
    printf '%s:%s\n' "$USERNAME" "$PASSWORD_HASH" | chpasswd -e
elif [ -n "${PASSWORD:-}" ]; then
    printf '%s:%s\n' "$USERNAME" "$PASSWORD" | chpasswd
elif [ "$fallback" = 1 ]; then
    printf '%s:cerro\n' "$USERNAME" | chpasswd
    chage -d 0 "$USERNAME" || true
fi
passwd -l root >/dev/null 2>&1 || true

[ -n "${TIMEZONE:-}" ] && timedatectl set-timezone "$TIMEZONE" >/dev/null 2>&1 || true
[ -n "${LOCALE:-}" ] && localectl set-locale "LANG=$LOCALE" >/dev/null 2>&1 || true

for unit in sshd bluetooth NetworkManager ModemManager; do
    systemctl enable "$unit" >/dev/null 2>&1 || true
done

date -u +%FT%TZ >"$DONE"
rm -f "$CONF"
systemctl disable cerro-firstboot.service >/dev/null 2>&1 || true
echo "cerro-firstboot: done"
