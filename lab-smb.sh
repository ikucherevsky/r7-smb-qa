#!/bin/bash
set -euo pipefail

# Standalone instance, independent of the system smbd and its account database.
state=/var/lib/r7-smb-qa
account=r7smbqa
config=$state/smb.conf
case "${1:-cifs}" in
    cifs) port=1445; min_protocol=SMB3_00; max_protocol=SMB3; signing=default; case_sensitive=auto ;;
    gvfs) port=445; min_protocol=SMB2_02; max_protocol=SMB2_10; signing=mandatory; case_sensitive=yes ;;
    *) echo "Использование: $0 [cifs|gvfs]" >&2; exit 2 ;;
esac

if [[ $EUID != 0 ]]; then
    echo 'Запустите через sudo' >&2
    exit 1
fi

if ! id "$account" >/dev/null 2>&1; then
    useradd --system --no-create-home --shell /usr/sbin/nologin "$account"
fi

install -d -m 0755 "$state" "$state/lock" "$state/cache"
for directory in private run; do
    install -d -m 0700 "$state/$directory"
done
install -d -m 0700 -o "$account" "$state/share"

cat > "$config" <<EOF
[global]
    server role = standalone server
    workgroup = WORKGROUP
    interfaces = 127.0.0.1/8
    bind interfaces only = yes
    smb ports = $port
    disable netbios = yes
    server min protocol = $min_protocol
    server max protocol = $max_protocol
    server signing = $signing
    map to guest = Never
    private dir = $state/private
    lock directory = $state/lock
    state directory = $state
    cache directory = $state/cache
    pid directory = $state/run
    ncalrpc dir = $state/run/ncalrpc
    log file = $state/smb.log
    log level = 2
    load printers = no
    disable spoolss = yes

[r7qa]
    path = $state/share
    read only = no
    guest ok = no
    valid users = $account
    case sensitive = $case_sensitive
EOF

testparm -s "$config" >/dev/null
if [[ -t 0 ]]; then
    smbpasswd -c "$config" -a "$account"
else
    smbpasswd -s -c "$config" -a "$account"
fi
exec smbd --configfile="$config" --foreground --no-process-group < /dev/null
