#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
DATA_DIR="${FIRECR_DATA_DIR:-${ROOT_DIR}/data}"
FC_VERSION="${FC_VERSION:-v1.18.0}"
ARCH="$(uname -m)"

echo "==> Checking host prerequisites..."
if [ ! -e /dev/kvm ]; then
    echo "ERROR: /dev/kvm not found. KVM hardware virtualization is required." >&2
    exit 1
fi
for cmd in docker python3 ssh ssh-keygen uv; do
    if ! command -v "$cmd" >/dev/null 2>&1; then
        echo "ERROR: Required command '$cmd' is not installed." >&2
        exit 1
    fi
done

mkdir -p "$DATA_DIR/bin" "$DATA_DIR/cache" "$DATA_DIR/images" "$DATA_DIR/keys" "$DATA_DIR/vms"

echo "==> Building local Firecracker network namespace runner image..."
docker build -t firecr-runner:local -f "$ROOT_DIR/docker/Dockerfile.runner" "$ROOT_DIR/docker"

if [ ! -x "$DATA_DIR/bin/firecracker" ]; then
    echo "==> Downloading Firecracker ${FC_VERSION} (${ARCH})..."
    TGZ="$DATA_DIR/cache/firecracker-${FC_VERSION}-${ARCH}.tgz"
    python3 - "$FC_VERSION" "$ARCH" "$TGZ" <<'PY'
import sys, urllib.request
ver, arch, dest = sys.argv[1], sys.argv[2], sys.argv[3]
url = f"https://github.com/firecracker-microvm/firecracker/releases/download/{ver}/firecracker-{ver}-{arch}.tgz"
urllib.request.urlretrieve(url, dest)
PY
    tar -xzf "$TGZ" -C "$DATA_DIR/cache"
    mv "$DATA_DIR/cache/release-${FC_VERSION}-${ARCH}/firecracker-${FC_VERSION}-${ARCH}" "$DATA_DIR/bin/firecracker"
    mv "$DATA_DIR/cache/release-${FC_VERSION}-${ARCH}/jailer-${FC_VERSION}-${ARCH}" "$DATA_DIR/bin/jailer"
    rm -rf "$DATA_DIR/cache/release-${FC_VERSION}-${ARCH}"
    chmod +x "$DATA_DIR/bin/firecracker" "$DATA_DIR/bin/jailer"
fi

if [ ! -f "$DATA_DIR/images/vmlinux" ] || [ ! -f "$DATA_DIR/cache/ubuntu-24.04.squashfs" ]; then
    echo "==> Downloading official Firecracker CI kernel and Ubuntu 24.04 rootfs..."
    python3 - "$ARCH" "$DATA_DIR/images/vmlinux" "$DATA_DIR/cache/ubuntu-24.04.squashfs" <<'PY'
import re, sys, urllib.request
arch, kernel_dest, rootfs_dest = sys.argv[1], sys.argv[2], sys.argv[3]
s3 = "https://s3.amazonaws.com/spec.ccfc.min"

with urllib.request.urlopen(f"{s3}?list-type=2&prefix=firecracker-ci/&delimiter=/") as r:
    xml = r.read().decode("utf-8")
prefixes = sorted(re.findall(r"<Prefix>(firecracker-ci/[0-9]{8}-[0-9a-f]+-0/)</Prefix>", xml))
if not prefixes:
    raise RuntimeError("Could not find Firecracker CI build prefix")
prefix = prefixes[-1]

with urllib.request.urlopen(f"{s3}?list-type=2&prefix={prefix}{arch}/vmlinux-") as r:
    kxml = r.read().decode("utf-8")
kernels = sorted(re.findall(rf"<Key>({re.escape(prefix)}{arch}/vmlinux-[0-9]+\.[0-9]+\.[0-9]+)</Key>", kxml))
kernel_key = kernels[-1]

with urllib.request.urlopen(f"{s3}?list-type=2&prefix={prefix}{arch}/ubuntu-") as r:
    rxml = r.read().decode("utf-8")
rootfses = sorted(re.findall(rf"<Key>({re.escape(prefix)}{arch}/ubuntu-[0-9]+\.[0-9]+\.squashfs)</Key>", rxml))
rootfs_key = rootfses[-1]

print(f"    Kernel: {kernel_key}")
urllib.request.urlretrieve(f"{s3}/{kernel_key}", kernel_dest)
print(f"    Rootfs: {rootfs_key}")
urllib.request.urlretrieve(f"{s3}/{rootfs_key}", rootfs_dest)
PY
fi

if [ ! -f "$DATA_DIR/keys/vm_key" ]; then
    echo "==> Generating VM SSH keypair..."
    ssh-keygen -q -t ed25519 -f "$DATA_DIR/keys/vm_key" -N "" -C "firecr-ui"
    chmod 600 "$DATA_DIR/keys/vm_key"
fi

if [ ! -f "$DATA_DIR/images/base-rootfs.ext4" ]; then
    echo "==> Building writable Ubuntu 24.04 base ext4 image..."
    docker run --rm -v "$ROOT_DIR:/workspace" firecr-runner:local \
        /workspace/scripts/build_rootfs.sh /workspace/data "$(id -u)" "$(id -g)"
fi

echo "==> Syncing Python environment..."
cd "$ROOT_DIR"
uv sync

echo "==> Setup complete! Start the studio with: ./run.sh"
