# Technical Architecture & Reference

> Back to the overview: **[README.md](./README.md)**

This document covers the internal runtime architecture, network isolation design, storage/disk provisioning, dual-mode WebConsole PTY bridges, REST/WebSocket API reference, project layout, and end-to-end test suite for **Firecracker MicroVM Studio**.

---

## System Architecture

Each spawned microVM executes an authentic **Amazon Firecracker v1.18.0** VMM process backed by `/dev/kvm` inside its own isolated network namespace container (`firecr-runner:local`). Inside each namespace, `scripts/vm_supervisor.py` creates a dedicated `tap0` device (`172.16.0.1/30` host-side <-> `172.16.0.2/30` guest-side), configures kernel NAT (`MASQUERADE`) for outbound internet access, and adds `DNAT` port-forwarding rules so host SSH works seamlessly without modifying host `iptables` or prompting for `sudo`.

```text
Browser UI (xterm.js)
   │  HTTP REST + WebSocket (/ws/vms/{id}/console)
   ▼
FastAPI Backend (app/main.py, app/vm_manager.py, app/console.py)
   ├── Unix Socket (data/vms/{id}/api.sock)     ──► Firecracker v1.18.0 REST API
   ├── Unix Socket (data/vms/{id}/console.sock) ──► Raw Serial Console (ttyS0)
   └── Host SSH PTY (127.0.0.1:<port>)          ──► Isolated NetNS (tap0 <-> Guest sshd)
```

---

## Lifecycle, Storage & Networking Details

### 1. Per-VM Disk Provisioning & Persistence
- `scripts/build_rootfs.sh` unpacks the official Firecracker CI `ubuntu-24.04.squashfs`, injects the generated Ed25519 public key (`data/keys/vm_key.pub`), enables `PermitRootLogin yes` and `PasswordAuthentication yes` (`root` / `firecracker`) in `/etc/ssh/sshd_config.d/99-firecr.conf`, and produces a 512 MiB `data/images/base-rootfs.ext4`.
- On VM creation (`app/vm_manager.py:_prepare_vm_disk_and_config_sync`), `base-rootfs.ext4` is cloned per VM using sparse/reflink copy (`cp --reflink=auto --sparse=always`), expanded with `truncate -s <disk_size_mib>M`, checked via `e2fsck -fp`, and resized with `resize2fs -f` prior to boot.
- On **Stop**, the backend sends `PUT /actions` with `{"action_type": "SendCtrlAltDel"}` over `data/vms/{vm_id}/api.sock` and waits for the guest kernel to flush ext4 dirty pages cleanly before stopping the container—ensuring writes inside a VM survive stop/start cycles.

### 2. Guest Network Auto-Configuration
- Guest eth0 uses MAC address `06:00:AC:10:00:02` (encoding `172.16.0.2`).
- `fcnet.service` executes `/usr/local/bin/fcnet-setup.sh` during boot to configure `172.16.0.2/30`, default gateway `172.16.0.1`, DNS resolvers, and hostname from the kernel boot cmdline (`fc_hostname=<name>`).
- Each VM container receives a unique localhost SSH port mapping (`127.0.0.1:<ssh_port>:22`, starting at `2220`) as well as a direct container bridge IP (`172.17.0.x:22`).

### 3. Dual-Mode WebConsole Bridging (`app/console.py`)
- **Interactive Shell (`?mode=ssh`)**: Opens an independent host PTY (`pty.openpty()`) running `ssh -tt` into `127.0.0.1:<ssh_port>`. Multiple browser tabs and external SSH sessions can run concurrently without contending over `ttyS0`. JSON control frames handle input, `ping`, and terminal resize (`TIOCSWINSZ` + `SIGWINCH`).
- **Serial Console (`?mode=serial`)**: Replays buffered boot output from `data/vms/{vm_id}/serial.log` and attaches interactively to `data/vms/{vm_id}/console.sock` (mode `0666`), providing kernel boot diagnostics and emergency login access even if `sshd` is unavailable.
- **Session Caching (`app/static/app.js`)**: Active `xterm.js` instances and WebSocket streams are cached in memory by `${vmId}:${mode}` so switching between VMs preserves running processes and scrollback.

---

## Prerequisites & Host Utilities

- **Linux `x86_64`** with KVM enabled (`/dev/kvm` readable/writable by your user)
- **Docker** (user in the `docker` group, used for unprivileged per-VM TAP/NAT network namespaces)
- **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**
- Standard Linux utilities: `openssh-client` (`ssh`, `ssh-keygen`), `e2fsprogs` (`resize2fs`, `e2fsck`), `coreutils` (`cp`, `truncate`)

### Environment Variables (`run.sh`)

| Variable | Default | Description |
| :--- | :--- | :--- |
| `HOST` | `0.0.0.0` | Interface address for `uvicorn` to bind |
| `PORT` | `8998` | HTTP/WebSocket listening port |

---

## SSH Connection Methods

```bash
# 1. Via localhost mapped port (using auto-generated Ed25519 key)
ssh -i data/keys/vm_key -o StrictHostKeyChecking=no -p 2220 root@127.0.0.1

# 2. Via direct Docker bridge IP on standard port 22
ssh -i data/keys/vm_key -o StrictHostKeyChecking=no root@172.17.0.2

# 3. Via fallback password authentication (default password: firecracker)
ssh -o StrictHostKeyChecking=no -p 2220 root@127.0.0.1
```

---

## API Reference

| Method | Path | Description |
| :--- | :--- | :--- |
| `GET` | `/api/system` | Host CPU/RAM telemetry, Firecracker & guest kernel versions |
| `GET` | `/api/vms` | List all microVM sessions and reconciled statuses |
| `POST` | `/api/vms` | Spawn a new microVM (`name`, `mem_size_mib`, `disk_size_mib`, `vcpu_count`) |
| `GET` | `/api/vms/{vm_id}` | Get details and SSH commands for a microVM |
| `POST` | `/api/vms/{vm_id}/start` | Boot a stopped microVM using its persistent disk |
| `POST` | `/api/vms/{vm_id}/stop` | Gracefully shut down a running microVM (`SendCtrlAltDel`) |
| `POST` | `/api/vms/{vm_id}/pause` | Pause microVM vCPUs via Firecracker API socket |
| `POST` | `/api/vms/{vm_id}/resume` | Resume paused microVM vCPUs |
| `DELETE` | `/api/vms/{vm_id}` | Destroy microVM and delete its disk |
| `POST` | `/api/vms/{vm_id}/exec` | Execute a one-shot command inside the microVM via SSH |
| `GET` | `/api/vms/{vm_id}/serial-log` | Retrieve buffered `ttyS0` kernel/serial log |
| `GET` | `/api/ssh-key` | Download the private SSH key (`vm_key`) |
| `WS` | `/ws/vms/{vm_id}/console` | Interactive PTY WebSocket (`?mode=ssh` or `?mode=serial`) |

---

## Project Structure

```text
.
├── app/
│   ├── console.py          # Async WebSocket <-> SSH PTY & serial ttyS0 bridges
│   ├── main.py             # FastAPI routes and WebSocket entrypoint
│   ├── models.py           # Pydantic request/response schemas
│   ├── vm_manager.py       # Multi-VM lifecycle, disk resizing, Firecracker API client
│   └── static/
│       ├── index.html      # Web workstation UI
│       ├── styles.css      # Dark workstation theme
│       ├── app.js          # Launcher, session switcher, xterm.js manager
│       └── vendor/         # Locally bundled xterm.js & addon-fit
├── docker/
│   └── Dockerfile.runner   # Minimal per-VM TAP/NAT network namespace image
├── docs/
│   └── images/             # README snapshots
├── scripts/
│   ├── setup.sh            # Idempotent downloader & rootfs/key bootstrap script
│   ├── build_rootfs.sh     # Builds writable Ubuntu 24.04 ext4 image from squashfs
│   └── vm_supervisor.py    # Per-VM TAP/NAT setup, PTY multiplexer & Firecracker runner
├── tests/
│   └── test_e2e.py         # End-to-end multi-VM, sizing, SSH, and WebConsole tests
├── ARCHITECTURE.md         # Deep-dive technical documentation (this file)
├── pyproject.toml
├── README.md               # Project overview & quick start
└── run.sh                  # Starts the server on port 8998
```

---

## Testing

Run the end-to-end test suite (spawns concurrent microVMs with distinct memory and disk sizes, verifies SSH isolation, tests interactive WebSocket PTY commands & terminal resize, pause/resume, and reboot disk persistence):

```bash
uv run pytest -v
```
