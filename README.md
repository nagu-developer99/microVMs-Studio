# Firecracker MicroVM Studio

A web-based orchestrator and interactive console for spawning and managing multiple hardware-isolated **Amazon Firecracker v1.18.0** microVMs on Linux/KVM. Configure **Memory**, **Root Disk**, and **vCPU** sizing per instance, boot Ubuntu 24.04 microVMs in ~1 second, SSH directly into any VM from your host terminal, and run commands inside active sessions through an embedded right-hand **WebConsole**.

---

## Features

- **Configurable MicroVM Resources**:
  - **Memory**: `128 MiB` to `8 GiB` via quick presets (`256 MB`, `512 MB`, `1 GB`, `2 GB`, `4 GB`) or custom slider.
  - **Root Disk (ext4)**: `512 MiB` to `32 GiB` sparse copy-on-write per-VM disk dynamically resized before boot (`truncate` + `resize2fs`).
  - **vCPUs**: `1`, `2`, `4`, or `8` vCPUs.
- **Multi-VM Concurrency**: Launch and run multiple isolated Firecracker microVMs simultaneously without root/sudo prompts at runtime.
- **Direct Host SSH Access**:
  - Unique localhost port mapping per VM (`127.0.0.1:<ssh_port>`, starting at `2220`).
  - Direct Linux bridge IP access (`172.17.0.x:22`).
  - Pre-configured Ed25519 SSH keypair (`data/keys/vm_key`, downloadable from the UI) plus fallback password login (`root` / `firecracker`).
- **Right-Hand Interactive WebConsole**:
  - Click any active microVM session card on the left to open its live `xterm.js` terminal on the right.
  - **Interactive Shell (`SSH PTY`)**: Full-color `xterm-256color` pseudo-terminal with live window resize (`TIOCSWINSZ` / `SIGWINCH`) support.
  - **Serial Console (`ttyS0`)**: View Linux kernel boot output and interact directly with the raw serial console.
  - **Persistent Session Switching**: Switching between active VMs preserves each VM's open terminal state and scrollback buffer.
- **Full Lifecycle Control**:
  - **Pause / Resume**: Sub-millisecond vCPU pause/resume directly over Firecracker's Unix domain REST API socket (`api.sock`).
  - **Stop / Start**: Graceful guest shutdown (`SendCtrlAltDel`) preserving the VM's writable `rootfs.ext4` across reboots.
  - **Destroy**: Terminates the microVM and removes its disk directory.

---

## Architecture

Each spawned microVM runs an authentic `firecracker` VMM process backed by `/dev/kvm` inside its own isolated network namespace (`firecr-runner:local`) containing a dedicated `tap0` (`172.16.0.1/30` <-> guest `172.16.0.2/30`), kernel NAT (`MASQUERADE`) for outbound internet access, and `DNAT` port forwarding so SSH works seamlessly from the host without modifying host `iptables` or requiring `sudo`.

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

## Prerequisites

- **Linux x86_64** host with KVM enabled (`/dev/kvm` readable/writable by your user)
- **Docker** (user in the `docker` group, used for unprivileged per-VM TAP/NAT network namespaces)
- **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**
- Standard Linux utilities: `openssh-client` (`ssh`, `ssh-keygen`), `e2fsprogs` (`resize2fs`, `e2fsck`), `coreutils` (`cp`, `truncate`)

---

## Quick Start

### 1. Bootstrap Artifacts & Dependencies

Downloads Firecracker `v1.18.0`, the official Firecracker CI guest kernel (`Linux 6.18.65+`), builds the writable Ubuntu 24.04 `base-rootfs.ext4`, generates the VM SSH keypair in `data/keys/vm_key`, and installs Python packages:

```bash
./scripts/setup.sh
```

### 2. Start the Web UI & Server

```bash
./run.sh
```

Open **http://127.0.0.1:8998** in your browser.  
*(To override the port or bind address: `PORT=9000 HOST=127.0.0.1 ./run.sh`)*

---

## SSH Into a Running MicroVM

Every running session card (and the WebConsole top bar) provides one-click copyable SSH commands:

```bash
# Via localhost mapped port (using auto-generated Ed25519 key)
ssh -i data/keys/vm_key -o StrictHostKeyChecking=no -p 2220 root@127.0.0.1

# Via direct bridge IP on standard port 22
ssh -i data/keys/vm_key -o StrictHostKeyChecking=no root@172.17.0.2

# Or using password authentication (default password: firecracker)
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
├── scripts/
│   ├── setup.sh            # Idempotent downloader & rootfs/key bootstrap script
│   ├── build_rootfs.sh     # Builds writable Ubuntu 24.04 ext4 image from squashfs
│   └── vm_supervisor.py    # Per-VM TAP/NAT setup, PTY multiplexer & Firecracker runner
├── tests/
│   └── test_e2e.py         # End-to-end multi-VM, sizing, SSH, and WebConsole tests
├── pyproject.toml
└── run.sh                  # Starts the server on port 8998
```

---

## Testing

Run the end-to-end test suite (spawns concurrent microVMs with distinct memory and disk sizes, verifies SSH isolation, tests interactive WebSocket PTY commands & terminal resize, pause/resume, and reboot disk persistence):

```bash
uv run pytest -v
```

---

## License

MIT
