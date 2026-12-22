#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${1:-/workspace/data}"
HOST_UID="${2:-1000}"
HOST_GID="${3:-1000}"

WORKDIR="/tmp/fc-rootfs-build"
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"

echo "[1/4] Unpacking Ubuntu 24.04 squashfs..."
unsquashfs -q -no-progress -d "$WORKDIR/rootfs" "$DATA_DIR/cache/ubuntu-24.04.squashfs"

echo "[2/4] Configuring SSH keys, root password, and sshd..."
mkdir -p "$WORKDIR/rootfs/root/.ssh"
cp "$DATA_DIR/keys/vm_key.pub" "$WORKDIR/rootfs/root/.ssh/authorized_keys"
chmod 700 "$WORKDIR/rootfs/root/.ssh"
chmod 600 "$WORKDIR/rootfs/root/.ssh/authorized_keys"
chown -R 0:0 "$WORKDIR/rootfs/root/.ssh"

mkdir -p "$WORKDIR/rootfs/etc/ssh/sshd_config.d"
cat > "$WORKDIR/rootfs/etc/ssh/sshd_config.d/99-firecr.conf" <<'EOF'
PermitRootLogin yes
PasswordAuthentication yes
PubkeyAuthentication yes
UseDNS no
EOF

chroot "$WORKDIR/rootfs" sh -c 'echo "root:firecracker" | chpasswd'

echo "[3/4] Configuring guest networking, DNS, hostname & terminal..."
cat > "$WORKDIR/rootfs/usr/local/bin/fcnet-setup.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail

# Set hostname from kernel boot_args (fc_hostname=...)
for arg in $(cat /proc/cmdline); do
    case "$arg" in
        fc_hostname=*)
            hn="${arg#fc_hostname=}"
            if [ -n "$hn" ]; then
                echo "$hn" > /etc/hostname
                hostname "$hn" || true
                if ! grep -q "127.0.1.1" /etc/hosts 2>/dev/null; then
                    echo "127.0.1.1 $hn" >> /etc/hosts
                fi
            fi
            ;;
    esac
done

devs=$(ls /sys/class/net | grep -v '^lo$' || true)
for dev in $devs; do
    mac=$(cat "/sys/class/net/$dev/address" 2>/dev/null || true)
    case "$mac" in
        06:00:*|06:00:*)
            IFS=':' read -r _ _ b1 b2 b3 b4 <<< "$mac"
            o1=$((16#$b1))
            o2=$((16#$b2))
            o3=$((16#$b3))
            o4=$((16#$b4))
            gw_o4=$((o4 - 1))
            ip_addr="${o1}.${o2}.${o3}.${o4}"
            gw_addr="${o1}.${o2}.${o3}.${gw_o4}"
            ip addr flush dev "$dev" || true
            ip addr add "${ip_addr}/30" dev "$dev"
            ip link set "$dev" up
            ip route replace default via "${gw_addr}" dev "$dev"
            ;;
    esac
done

rm -f /etc/resolv.conf
cat > /etc/resolv.conf <<'DNS'
nameserver 1.1.1.1
nameserver 8.8.8.8
DNS
EOF
chmod +x "$WORKDIR/rootfs/usr/local/bin/fcnet-setup.sh"

mkdir -p "$WORKDIR/rootfs/etc/systemd/system/serial-getty@ttyS0.service.d"
cat > "$WORKDIR/rootfs/etc/systemd/system/serial-getty@ttyS0.service.d/override.conf" <<'EOF'
[Service]
ExecStart=
ExecStart=-/sbin/agetty --autologin root -o '-p -- \\u' --keep-baud 115200,38400,9600 %I xterm-256color
EOF

cat > "$WORKDIR/rootfs/etc/motd" <<'EOF'
Welcome to Firecracker microVM (Ubuntu 24.04 LTS)
EOF

echo "[4/4] Building writable 512 MiB base ext4 image..."
OUT_IMG="$DATA_DIR/images/base-rootfs.ext4"
rm -f "$OUT_IMG"
truncate -s 512M "$OUT_IMG"
mkfs.ext4 -q -F -L firecr-rootfs -d "$WORKDIR/rootfs" "$OUT_IMG"
chown "${HOST_UID}:${HOST_GID}" "$OUT_IMG"
rm -rf "$WORKDIR"
echo "Done: $(ls -lh "$OUT_IMG")"
