from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import time
from pathlib import Path

import httpx

from app.models import (
    SystemInfoResponse,
    VMCreateRequest,
    VMExecResponse,
    VMRecord,
    VMResponse,
)


PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get("FIRECR_DATA_DIR", str(PROJECT_ROOT / "data"))).resolve()
BIN_DIR = DATA_DIR / "bin"
IMAGES_DIR = DATA_DIR / "images"
KEYS_DIR = DATA_DIR / "keys"
VMS_DIR = DATA_DIR / "vms"
SCRIPTS_DIR = PROJECT_ROOT / "scripts"

FIRECRACKER_BIN = BIN_DIR / "firecracker"
KERNEL_IMAGE = IMAGES_DIR / "vmlinux"
BASE_ROOTFS = IMAGES_DIR / "base-rootfs.ext4"
SSH_PRIVATE_KEY = KEYS_DIR / "vm_key"
SSH_PUBLIC_KEY = KEYS_DIR / "vm_key.pub"
SUPERVISOR_SCRIPT = SCRIPTS_DIR / "vm_supervisor.py"
REGISTRY_PATH = VMS_DIR / "registry.json"

RUNNER_IMAGE = os.environ.get("FIRECR_RUNNER_IMAGE", "firecr-runner:local")
CONTAINER_PREFIX = "fc-uivm-"
BASE_SSH_PORT = 2220
MAX_SSH_PORT = 2599


def _sanitize_hostname(raw: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9-]+", "-", raw.strip()).strip("-").lower()
    return (cleaned[:32] or "microvm").strip("-") or "microvm"


def _is_port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind(("0.0.0.0", port))
            return True
        except OSError:
            return False


class FirecrackerVMManager:
    def __init__(self) -> None:
        VMS_DIR.mkdir(parents=True, exist_ok=True)
        self._lock = asyncio.Lock()
        self._vms: dict[str, VMRecord] = {}
        self._counter = 0
        self._load_registry()

    def _container_name(self, vm_id: str) -> str:
        return f"{CONTAINER_PREFIX}{vm_id}"

    def _vm_dir(self, vm_id: str) -> Path:
        return VMS_DIR / vm_id

    def _api_sock(self, vm_id: str) -> Path:
        return self._vm_dir(vm_id) / "api.sock"

    def console_sock(self, vm_id: str) -> Path:
        return self._vm_dir(vm_id) / "console.sock"

    def serial_log_path(self, vm_id: str) -> Path:
        return self._vm_dir(vm_id) / "serial.log"

    def _load_registry(self) -> None:
        if not REGISTRY_PATH.exists():
            return
        try:
            raw = json.loads(REGISTRY_PATH.read_text(encoding="utf-8"))
            for item in raw.get("vms", []):
                rec = VMRecord.model_validate(item)
                if self._vm_dir(rec.id).exists():
                    self._vms[rec.id] = rec
            self._counter = int(raw.get("counter", len(self._vms)))
        except Exception:
            self._vms = {}

    def _save_registry(self) -> None:
        VMS_DIR.mkdir(parents=True, exist_ok=True)
        payload = {
            "counter": self._counter,
            "vms": [v.model_dump() for v in self._vms.values()],
        }
        tmp = REGISTRY_PATH.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(REGISTRY_PATH)

    def _allocate_ssh_port(self, exclude_vm_id: str | None = None) -> int:
        used = {
            v.ssh_port
            for vid, v in self._vms.items()
            if vid != exclude_vm_id and v.status in ("starting", "running", "paused")
        }
        for port in range(BASE_SSH_PORT, MAX_SSH_PORT + 1):
            if port not in used and _is_port_free(port):
                return port
        raise RuntimeError("No free SSH ports available in range 2220-2599")

    def _to_response(self, rec: VMRecord) -> VMResponse:
        key_str = str(SSH_PRIVATE_KEY)
        ssh_local = (
            f"ssh -i {key_str} -o StrictHostKeyChecking=no "
            f"-o UserKnownHostsFile=/dev/null -p {rec.ssh_port} {rec.ssh_user}@127.0.0.1"
        )
        ssh_ip = (
            f"ssh -i {key_str} -o StrictHostKeyChecking=no "
            f"-o UserKnownHostsFile=/dev/null {rec.ssh_user}@{rec.bridge_ip}"
            if rec.bridge_ip
            else None
        )
        ssh_pw = (
            f"ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null "
            f"-p {rec.ssh_port} {rec.ssh_user}@127.0.0.1"
        )
        uptime: int | None = None
        if rec.status in ("running", "paused") and rec.started_at:
            uptime = max(0, int(time.time() - rec.started_at))

        return VMResponse(
            **rec.model_dump(),
            ssh_command_local=ssh_local,
            ssh_command_ip=ssh_ip,
            ssh_password_command=ssh_pw,
            uptime_seconds=uptime,
        )

    def _inspect_containers_sync(self) -> dict[str, tuple[bool, str | None]]:
        """Return mapping of container_name -> (is_running, bridge_ip)."""
        res = subprocess.run(
            [
                "docker",
                "ps",
                "-a",
                "--filter",
                f"name=^{CONTAINER_PREFIX}",
                "--format",
                "{{.Names}}|{{.State}}",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            return {}

        states: dict[str, tuple[bool, str | None]] = {}
        running_names: list[str] = []
        for line in res.stdout.strip().splitlines():
            if "|" not in line:
                continue
            cname, cstate = line.split("|", 1)
            is_run = cstate.strip().lower() == "running"
            states[cname] = (is_run, None)
            if is_run:
                running_names.append(cname)

        if running_names:
            insp = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "-f",
                    "{{.Name}}|{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                    *running_names,
                ],
                capture_output=True,
                text=True,
                check=False,
            )
            if insp.returncode == 0:
                for line in insp.stdout.strip().splitlines():
                    if "|" not in line:
                        continue
                    raw_name, ip_addr = line.split("|", 1)
                    cname = raw_name.lstrip("/")
                    states[cname] = (True, ip_addr.strip() or None)
        return states

    async def reconcile(self) -> None:
        states = await asyncio.to_thread(self._inspect_containers_sync)
        changed = False
        async with self._lock:
            for vm_id, rec in self._vms.items():
                cname = self._container_name(vm_id)
                info = states.get(cname)
                if info and info[0]:
                    if rec.bridge_ip != info[1]:
                        rec.bridge_ip = info[1]
                        changed = True
                    if rec.status == "stopped":
                        rec.status = "running"
                        changed = True
                else:
                    if rec.status in ("running", "paused"):
                        rec.status = "stopped"
                        rec.bridge_ip = None
                        rec.started_at = None
                        changed = True
            if changed:
                self._save_registry()

    async def list_vms(self) -> list[VMResponse]:
        await self.reconcile()
        records = sorted(self._vms.values(), key=lambda r: r.created_at, reverse=True)
        return [self._to_response(r) for r in records]

    async def get_vm(self, vm_id: str) -> VMResponse:
        await self.reconcile()
        rec = self._vms.get(vm_id)
        if not rec:
            raise KeyError(f"VM '{vm_id}' not found")
        return self._to_response(rec)

    def _prepare_vm_disk_and_config_sync(
        self,
        vm_dir: Path,
        hostname: str,
        vcpu_count: int,
        mem_size_mib: int,
        disk_size_mib: int,
        fresh_disk: bool,
    ) -> None:
        if not FIRECRACKER_BIN.exists() or not KERNEL_IMAGE.exists() or not BASE_ROOTFS.exists():
            raise RuntimeError(
                "Firecracker artifacts missing in data/. Run scripts/build_rootfs.sh first."
            )

        vm_dir.mkdir(parents=True, exist_ok=True)
        disk_path = vm_dir / "rootfs.ext4"

        if fresh_disk or not disk_path.exists():
            subprocess.run(
                ["/bin/cp", "--reflink=auto", "--sparse=always", str(BASE_ROOTFS), str(disk_path)],
                check=True,
            )
            subprocess.run(
                ["/usr/bin/truncate", "-s", f"{disk_size_mib}M", str(disk_path)],
                check=True,
            )
            if disk_size_mib > 512:
                subprocess.run(
                    ["/usr/sbin/e2fsck", "-fp", str(disk_path)],
                    capture_output=True,
                    check=False,
                )
                subprocess.run(
                    ["/usr/sbin/resize2fs", "-f", str(disk_path)],
                    capture_output=True,
                    check=True,
                )

        config = {
            "boot-source": {
                "kernel_image_path": "/fc/images/vmlinux",
                "boot_args": f"console=ttyS0 reboot=k panic=1 pci=off fc_hostname={hostname}",
            },
            "drives": [
                {
                    "drive_id": "rootfs",
                    "path_on_host": "/vm/rootfs.ext4",
                    "is_root_device": True,
                    "is_read_only": False,
                }
            ],
            "machine-config": {
                "vcpu_count": vcpu_count,
                "mem_size_mib": mem_size_mib,
            },
            "network-interfaces": [
                {
                    "iface_id": "eth0",
                    "guest_mac": "06:00:AC:10:00:02",
                    "host_dev_name": "tap0",
                }
            ],
        }
        (vm_dir / "vm_config.json").write_text(json.dumps(config, indent=2), encoding="utf-8")

    def _start_runner_container_sync(self, vm_id: str, ssh_port: int) -> str | None:
        cname = self._container_name(vm_id)
        vm_dir = self._vm_dir(vm_id)

        subprocess.run(["docker", "rm", "-f", cname], capture_output=True, check=False)

        cmd = [
            "docker",
            "run",
            "-d",
            "--rm",
            "--name",
            cname,
            "--label",
            "app=firecr-ui",
            "--label",
            f"vm_id={vm_id}",
            "--device",
            "/dev/kvm",
            "--device",
            "/dev/net/tun",
            "--cap-add",
            "NET_ADMIN",
            "--sysctl",
            "net.ipv4.ip_forward=1",
            "-e",
            f"HOST_UID={os.getuid()}",
            "-e",
            f"HOST_GID={os.getgid()}",
            "-p",
            f"0.0.0.0:{ssh_port}:22",
            "-v",
            f"{DATA_DIR}:/fc:ro",
            "-v",
            f"{vm_dir}:/vm",
            "-v",
            f"{SUPERVISOR_SCRIPT}:/supervisor.py:ro",
            RUNNER_IMAGE,
            "python3",
            "/supervisor.py",
        ]
        res = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if res.returncode != 0:
            raise RuntimeError(f"Failed to start Firecracker runner: {res.stderr.strip()}")

        insp = subprocess.run(
            [
                "docker",
                "inspect",
                "-f",
                "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                cname,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        return insp.stdout.strip() or None

    async def _wait_for_ssh_banner(self, port: int, timeout: float = 12.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                reader, writer = await asyncio.wait_for(
                    asyncio.open_connection("127.0.0.1", port),
                    timeout=0.6,
                )
                try:
                    banner = await asyncio.wait_for(reader.readline(), timeout=0.8)
                    if banner.startswith(b"SSH-"):
                        writer.close()
                        await writer.wait_closed()
                        return True
                finally:
                    writer.close()
            except Exception:
                pass
            await asyncio.sleep(0.1)
        return False

    async def create_vm(self, req: VMCreateRequest) -> VMResponse:
        async with self._lock:
            self._counter += 1
            vm_id = f"vm-{secrets.token_hex(3)}"
            while vm_id in self._vms:
                vm_id = f"vm-{secrets.token_hex(3)}"
            raw_name = (req.name or "").strip() or f"fc-micro-{self._counter:02d}"
            hostname = _sanitize_hostname(raw_name)
            ssh_port = self._allocate_ssh_port()

            rec = VMRecord(
                id=vm_id,
                name=raw_name,
                vcpu_count=req.vcpu_count,
                mem_size_mib=req.mem_size_mib,
                disk_size_mib=req.disk_size_mib,
                status="starting",
                ssh_port=ssh_port,
                ssh_key_path=str(SSH_PRIVATE_KEY),
                created_at=time.time(),
            )
            self._vms[vm_id] = rec
            self._save_registry()

        vm_dir = self._vm_dir(vm_id)
        t0 = time.monotonic()
        try:
            await asyncio.to_thread(
                self._prepare_vm_disk_and_config_sync,
                vm_dir,
                hostname,
                req.vcpu_count,
                req.mem_size_mib,
                req.disk_size_mib,
                True,
            )
            t_boot_start = time.monotonic()
            bridge_ip = await asyncio.to_thread(self._start_runner_container_sync, vm_id, ssh_port)
            ssh_ok = await self._wait_for_ssh_banner(ssh_port, timeout=14.0)
            boot_ms = int((time.monotonic() - t_boot_start) * 1000)

            async with self._lock:
                if vm_id in self._vms:
                    rec = self._vms[vm_id]
                    rec.bridge_ip = bridge_ip
                    rec.boot_time_ms = boot_ms
                    rec.started_at = time.time()
                    if ssh_ok:
                        rec.status = "running"
                        rec.error = None
                    else:
                        rec.status = "error"
                        rec.error = "MicroVM started, but SSH daemon did not respond within timeout"
                    self._save_registry()
        except Exception as exc:
            async with self._lock:
                if vm_id in self._vms:
                    self._vms[vm_id].status = "error"
                    self._vms[vm_id].error = str(exc)
                    self._save_registry()
            raise

        _ = t0
        return self._to_response(self._vms[vm_id])

    async def start_vm(self, vm_id: str) -> VMResponse:
        await self.reconcile()
        async with self._lock:
            rec = self._vms.get(vm_id)
            if not rec:
                raise KeyError(f"VM '{vm_id}' not found")
            if rec.status in ("running", "starting"):
                return self._to_response(rec)
            if not _is_port_free(rec.ssh_port):
                rec.ssh_port = self._allocate_ssh_port(exclude_vm_id=vm_id)
            rec.status = "starting"
            rec.error = None
            ssh_port = rec.ssh_port
            hostname = _sanitize_hostname(rec.name)
            self._save_registry()

        vm_dir = self._vm_dir(vm_id)
        await asyncio.to_thread(
            self._prepare_vm_disk_and_config_sync,
            vm_dir,
            hostname,
            rec.vcpu_count,
            rec.mem_size_mib,
            rec.disk_size_mib,
            False,
        )
        t_boot_start = time.monotonic()
        bridge_ip = await asyncio.to_thread(self._start_runner_container_sync, vm_id, ssh_port)
        ssh_ok = await self._wait_for_ssh_banner(ssh_port, timeout=14.0)
        boot_ms = int((time.monotonic() - t_boot_start) * 1000)

        async with self._lock:
            rec = self._vms[vm_id]
            rec.bridge_ip = bridge_ip
            rec.boot_time_ms = boot_ms
            rec.started_at = time.time()
            rec.status = "running" if ssh_ok else "error"
            if not ssh_ok:
                rec.error = "SSH daemon did not respond within timeout"
            self._save_registry()
            return self._to_response(rec)

    async def stop_vm(self, vm_id: str) -> VMResponse:
        async with self._lock:
            rec = self._vms.get(vm_id)
            if not rec:
                raise KeyError(f"VM '{vm_id}' not found")
            cur_status = rec.status

        sock_path = self._api_sock(vm_id)
        if sock_path.exists():
            try:
                if cur_status == "paused":
                    await self._fc_api_patch_vm_state(vm_id, "Resumed")
                transport = httpx.AsyncHTTPTransport(uds=str(sock_path))
                async with httpx.AsyncClient(
                    transport=transport, base_url="http://localhost"
                ) as client:
                    await client.put(
                        "/actions",
                        json={"action_type": "SendCtrlAltDel"},
                        timeout=3.0,
                    )
                deadline = time.monotonic() + 3.5
                while time.monotonic() < deadline and sock_path.exists():
                    await asyncio.sleep(0.08)
            except Exception:
                pass

        cname = self._container_name(vm_id)
        await asyncio.to_thread(
            subprocess.run,
            ["docker", "stop", "-t", "2", cname],
            capture_output=True,
            check=False,
        )
        async with self._lock:
            rec = self._vms[vm_id]
            rec.status = "stopped"
            rec.bridge_ip = None
            rec.started_at = None
            self._save_registry()
            return self._to_response(rec)

    async def _fc_api_patch_vm_state(self, vm_id: str, target_state: str) -> None:
        sock_path = self._api_sock(vm_id)
        if not sock_path.exists():
            raise RuntimeError("Firecracker API socket is not available for this VM")
        transport = httpx.AsyncHTTPTransport(uds=str(sock_path))
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost") as client:
            resp = await client.patch("/vm", json={"state": target_state}, timeout=5.0)
            if resp.status_code >= 300:
                raise RuntimeError(f"Firecracker API error ({resp.status_code}): {resp.text}")

    async def pause_vm(self, vm_id: str) -> VMResponse:
        await self.reconcile()
        rec = self._vms.get(vm_id)
        if not rec:
            raise KeyError(f"VM '{vm_id}' not found")
        if rec.status != "running":
            raise ValueError("Only a running microVM can be paused")

        await self._fc_api_patch_vm_state(vm_id, "Paused")
        async with self._lock:
            rec.status = "paused"
            self._save_registry()
            return self._to_response(rec)

    async def resume_vm(self, vm_id: str) -> VMResponse:
        await self.reconcile()
        rec = self._vms.get(vm_id)
        if not rec:
            raise KeyError(f"VM '{vm_id}' not found")
        if rec.status != "paused":
            raise ValueError("Only a paused microVM can be resumed")

        await self._fc_api_patch_vm_state(vm_id, "Resumed")
        async with self._lock:
            rec.status = "running"
            self._save_registry()
            return self._to_response(rec)

    async def delete_vm(self, vm_id: str) -> None:
        async with self._lock:
            if vm_id not in self._vms:
                raise KeyError(f"VM '{vm_id}' not found")

        cname = self._container_name(vm_id)
        await asyncio.to_thread(
            subprocess.run,
            ["docker", "rm", "-f", cname],
            capture_output=True,
            check=False,
        )
        vm_dir = self._vm_dir(vm_id)
        await asyncio.to_thread(shutil.rmtree, vm_dir, True)

        async with self._lock:
            self._vms.pop(vm_id, None)
            self._save_registry()

    async def exec_command(
        self, vm_id: str, command: str, timeout_seconds: float = 15.0
    ) -> VMExecResponse:
        vm = await self.get_vm(vm_id)
        if vm.status != "running":
            raise ValueError(f"MicroVM '{vm.name}' is currently {vm.status}")

        proc = await asyncio.create_subprocess_exec(
            "ssh",
            "-i",
            str(SSH_PRIVATE_KEY),
            "-o",
            "StrictHostKeyChecking=no",
            "-o",
            "UserKnownHostsFile=/dev/null",
            "-o",
            "LogLevel=ERROR",
            "-o",
            "ConnectTimeout=3",
            "-p",
            str(vm.ssh_port),
            f"{vm.ssh_user}@127.0.0.1",
            command,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            out_b, err_b = await asyncio.wait_for(proc.communicate(), timeout=timeout_seconds)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            raise RuntimeError(f"Command timed out after {timeout_seconds}s")

        return VMExecResponse(
            stdout=out_b.decode("utf-8", errors="replace"),
            stderr=err_b.decode("utf-8", errors="replace"),
            exit_code=proc.returncode or 0,
        )

    def read_serial_log(self, vm_id: str, max_bytes: int = 65536) -> str:
        if vm_id not in self._vms:
            raise KeyError(f"VM '{vm_id}' not found")
        path = self.serial_log_path(vm_id)
        if not path.exists():
            return ""
        data = path.read_bytes()
        if len(data) > max_bytes:
            data = data[-max_bytes:]
        return data.decode("utf-8", errors="replace")

    async def get_system_info(self) -> SystemInfoResponse:
        await self.reconcile()
        fc_ver = "Firecracker v1.18.0"
        if FIRECRACKER_BIN.exists():
            res = await asyncio.to_thread(
                subprocess.run,
                [str(FIRECRACKER_BIN), "--version"],
                capture_output=True,
                text=True,
                check=False,
            )
            first_line = (res.stdout or "").splitlines()
            if first_line:
                fc_ver = first_line[0].strip()

        mem_total = 0
        mem_avail = 0
        try:
            for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
                if line.startswith("MemTotal:"):
                    mem_total = int(line.split()[1]) // 1024
                elif line.startswith("MemAvailable:"):
                    mem_avail = int(line.split()[1]) // 1024
        except OSError:
            pass

        pub_key = (
            SSH_PUBLIC_KEY.read_text(encoding="utf-8").strip()
            if SSH_PUBLIC_KEY.exists()
            else ""
        )
        active = sum(1 for v in self._vms.values() if v.status in ("running", "paused", "starting"))

        return SystemInfoResponse(
            firecracker_version=fc_ver,
            guest_kernel="Linux 6.18.65+ (x86_64)",
            guest_os="Ubuntu 24.04 LTS",
            host_cpus=os.cpu_count() or 1,
            host_mem_total_mib=mem_total,
            host_mem_avail_mib=mem_avail,
            ssh_key_path=str(SSH_PRIVATE_KEY),
            ssh_public_key=pub_key,
            active_vms=active,
            total_vms=len(self._vms),
        )
