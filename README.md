# Firecracker MicroVM Studio

**Real KVM microVMs at your fingertips — dial in Memory, Disk, and vCPUs, hit Play, and drop into a live Linux shell in ~2 seconds.**

Firecracker MicroVM Studio turns **Amazon Firecracker v1.18.0** into an effortless browser workstation. Launch multiple hardware-isolated Ubuntu 24.04 microVMs side by side, watch Linux boot over serial, SSH in straight from your terminal, or click any session card to open a full-color **WebConsole** inside your browser — all with **zero `sudo` prompts** at runtime.

> **Looking for the deep-dive?** All internals, network diagrams, REST/WebSocket API specs, and test suites live in **[ARCHITECTURE.md](./ARCHITECTURE.md)**.

---

## Why Firecracker MicroVM Studio?

Containers share a kernel. Heavy hypervisors take half a minute to boot. **MicroVMs give you true KVM hardware isolation at container speed.**

Whether you are testing untrusted code, running isolated AI agent sandboxes, spinning up disposable dev environments, or experimenting with multi-node Linux setups, Firecracker MicroVM Studio replaces brittle CLI boilerplate with a crisp, click-and-run control plane:

- **Configure & Launch in One Click** — Pick `128 MiB–8 GiB` RAM, `512 MiB–32 GiB` ext4 root disk, and `1–8` vCPUs, then hit **Launch microVM**.
- **True Multi-VM Concurrency** — Run multiple independent Firecracker instances simultaneously, each with its own kernel, rootfs, private network namespace, and outbound internet access.
- **Click-to-Console Experience** — Select any active session on the left to open its live `xterm.js` terminal on the right — switch between VMs without losing running commands or scrollback.
- **Dual Console Modes** — Work inside a full `xterm-256color` **Interactive Shell (SSH PTY)** or flip to **Serial Console (`ttyS0`)** to inspect live kernel boot logs and rescue shells.
- **Host SSH Out of the Box** — Every VM exposes a one-click copyable SSH command (`127.0.0.1:<port>` and direct bridge IP) with an auto-generated Ed25519 keypair.
- **Instant Lifecycle Controls** — **Pause / Resume** vCPUs in sub-milliseconds, **Stop / Start** cleanly without losing filesystem changes, or **Destroy** in one click.

---

## Snapshots

### Multi-VM Launcher & Interactive WebConsole
Configure resources on the left, manage multiple running microVMs in real time, copy SSH commands, and execute commands inside the right-hand `xterm.js` terminal.

![Firecracker MicroVM Studio - Multi-VM Launcher and Interactive WebConsole](./docs/images/studio-webconsole.png)

### Live Kernel & Serial Console (`ttyS0`)
Switch to the **Serial Console** tab at any time to inspect full Linux 6.18 boot output, systemd initialization, and direct `ttyS0` console access.

![Firecracker MicroVM Studio - Live Serial Console ttyS0](./docs/images/serial-console.png)

---

## Quick Start

### Prerequisites

- **Linux (`x86_64`)** with KVM enabled (`/dev/kvm` accessible by your user)
- **Docker** (your user in the `docker` group)
- **Python 3.11+** and **[uv](https://docs.astral.sh/uv/)**

### 1. Bootstrap Assets & Dependencies

One script fetches Firecracker `v1.18.0`, the official Firecracker CI kernel (`Linux 6.18.65+`), builds the writable Ubuntu 24.04 ext4 base image, generates SSH keys, and syncs Python dependencies:

```bash
./scripts/setup.sh
```

### 2. Launch the Studio

```bash
./run.sh
```

Open **[http://127.0.0.1:8998](http://127.0.0.1:8998)** in your browser, pick your memory & disk size, and press **Launch microVM**.

*(Need a custom port or bind address? Run `PORT=9000 HOST=127.0.0.1 ./run.sh`.)*

---

## Connect via SSH from Your Terminal

Every running VM card displays ready-to-paste SSH commands, or download the private key directly from the top-right **SSH Key** button:

```bash
ssh -i data/keys/vm_key -o StrictHostKeyChecking=no -p 2220 root@127.0.0.1
```

---

## Technical Documentation

Want to see how per-VM TAP/NAT network namespaces work without `sudo`, inspect the REST & WebSocket API endpoints, or run the end-to-end test suite?

Read **[ARCHITECTURE.md](./ARCHITECTURE.md)**.

---

## License

[MIT](./LICENSE)
