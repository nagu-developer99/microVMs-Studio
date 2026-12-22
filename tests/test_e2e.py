from __future__ import annotations

import asyncio
import json
import subprocess
import time

import httpx
import pytest
import websockets

from app.vm_manager import SSH_PRIVATE_KEY


BASE_URL = "http://127.0.0.1:8019"
WS_BASE_URL = "ws://127.0.0.1:8019"


@pytest.fixture(scope="module")
def live_server():
    proc = subprocess.Popen(
        [
            "uv",
            "run",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            "8019",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    deadline = time.monotonic() + 10.0
    ready = False
    while time.monotonic() < deadline:
        try:
            r = httpx.get(f"{BASE_URL}/api/system", timeout=1.0)
            if r.status_code == 200:
                ready = True
                break
        except Exception:
            pass
        time.sleep(0.15)
    if not ready:
        proc.kill()
        raise RuntimeError("Uvicorn test server failed to start")

    yield BASE_URL

    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()


@pytest.mark.asyncio
async def test_multi_vm_ssh_sizing_and_webconsole(live_server: str):
    created_ids: list[str] = []
    async with httpx.AsyncClient(base_url=live_server, timeout=30.0) as client:
        try:
            # 1. Verify UI HTML and system endpoint
            ui_resp = await client.get("/")
            assert ui_resp.status_code == 200
            assert "Firecracker MicroVM Studio" in ui_resp.text

            sys_resp = await client.get("/api/system")
            assert sys_resp.status_code == 200
            sys_info = sys_resp.json()
            assert "Firecracker" in sys_info["firecracker_version"]

            # 2. Spawn TWO concurrent microVMs simultaneously with distinct Memory & Disk sizes
            r1, r2 = await asyncio.gather(
                client.post(
                    "/api/vms",
                    json={
                        "name": "alpha-vm",
                        "mem_size_mib": 256,
                        "disk_size_mib": 1024,
                        "vcpu_count": 1,
                    },
                ),
                client.post(
                    "/api/vms",
                    json={
                        "name": "beta-vm",
                        "mem_size_mib": 768,
                        "disk_size_mib": 3072,
                        "vcpu_count": 2,
                    },
                ),
            )
            assert r1.status_code == 201, r1.text
            assert r2.status_code == 201, r2.text
            vm1 = r1.json()
            vm2 = r2.json()
            created_ids.extend([vm1["id"], vm2["id"]])

            assert vm1["status"] == "running"
            assert vm2["status"] == "running"
            assert vm1["ssh_port"] != vm2["ssh_port"]
            assert vm1["bridge_ip"] != vm2["bridge_ip"]

            # 3. Direct host SSH test into BOTH microVMs (localhost port & direct bridge IP)
            ssh_res1 = subprocess.run(
                [
                    "ssh",
                    "-i",
                    str(SSH_PRIVATE_KEY),
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=/dev/null",
                    "-o",
                    "LogLevel=ERROR",
                    "-p",
                    str(vm1["ssh_port"]),
                    "root@127.0.0.1",
                    "hostname && nproc && awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo && df -BM --output=size / | tail -1 && echo secret-alpha > /root/marker.txt",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            lines1 = [ln.strip() for ln in ssh_res1.stdout.strip().splitlines()]
            assert lines1[0] == "alpha-vm"
            assert int(lines1[1]) == 1
            assert 200 <= int(lines1[2]) <= 260
            assert 900 <= int(lines1[3].rstrip("M")) <= 1050

            ssh_res2 = subprocess.run(
                [
                    "ssh",
                    "-i",
                    str(SSH_PRIVATE_KEY),
                    "-o",
                    "StrictHostKeyChecking=no",
                    "-o",
                    "UserKnownHostsFile=/dev/null",
                    "-o",
                    "LogLevel=ERROR",
                    f"root@{vm2['bridge_ip']}",
                    "hostname && nproc && awk '/MemTotal/ {print int($2/1024)}' /proc/meminfo && df -BM --output=size / | tail -1 && test ! -f /root/marker.txt && echo isolated-ok",
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            lines2 = [ln.strip() for ln in ssh_res2.stdout.strip().splitlines()]
            assert lines2[0] == "beta-vm"
            assert int(lines2[1]) == 2
            assert 700 <= int(lines2[2]) <= 780
            assert 2800 <= int(lines2[3].rstrip("M")) <= 3150
            assert lines2[4] == "isolated-ok"

            # 4. Interactive WebConsole WebSocket PTY test (SSH PTY mode + terminal resize)
            ws_url = f"{WS_BASE_URL}/ws/vms/{vm1['id']}/console?mode=ssh&cols=110&rows=32"
            async with websockets.connect(ws_url) as ws:
                await ws.send(json.dumps({"type": "resize", "cols": 124, "rows": 38}))
                await ws.send(
                    json.dumps(
                        {
                            "type": "input",
                            "data": "echo WEBCONSOLE_TOKEN_$(hostname)_$(tput cols)_$(cat /root/marker.txt)\n",
                        }
                    )
                )
                collected = ""
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    msg = await asyncio.wait_for(ws.recv(), timeout=3.0)
                    if isinstance(msg, bytes):
                        collected += msg.decode("utf-8", errors="replace")
                    else:
                        collected += msg
                    if "WEBCONSOLE_TOKEN_alpha-vm_124_secret-alpha" in collected:
                        break
                assert "WEBCONSOLE_TOKEN_alpha-vm_124_secret-alpha" in collected

            # 5. Serial Console WebSocket test (replays Linux kernel boot log)
            serial_ws_url = f"{WS_BASE_URL}/ws/vms/{vm2['id']}/console?mode=serial"
            async with websockets.connect(serial_ws_url) as sws:
                serial_buf = ""
                deadline = time.monotonic() + 4.0
                while time.monotonic() < deadline:
                    msg = await asyncio.wait_for(sws.recv(), timeout=2.0)
                    serial_buf += (
                        msg.decode("utf-8", errors="replace")
                        if isinstance(msg, bytes)
                        else msg
                    )
                    if "Linux version" in serial_buf:
                        break
                assert "Linux version" in serial_buf

            # 6. Pause & Resume via Firecracker Unix API socket
            p_resp = await client.post(f"/api/vms/{vm1['id']}/pause")
            assert p_resp.status_code == 200
            assert p_resp.json()["status"] == "paused"

            res_resp = await client.post(f"/api/vms/{vm1['id']}/resume")
            assert res_resp.status_code == 200
            assert res_resp.json()["status"] == "running"

            # 7. Stop & Start persistence check (marker.txt survives reboot)
            stop_resp = await client.post(f"/api/vms/{vm1['id']}/stop")
            assert stop_resp.status_code == 200
            assert stop_resp.json()["status"] == "stopped"

            start_resp = await client.post(f"/api/vms/{vm1['id']}/start")
            assert start_resp.status_code == 200
            assert start_resp.json()["status"] == "running"

            exec_resp = await client.post(
                f"/api/vms/{vm1['id']}/exec",
                json={"command": "cat /root/marker.txt"},
            )
            assert exec_resp.status_code == 200
            assert exec_resp.json()["stdout"].strip() == "secret-alpha"

        finally:
            for vid in created_ids:
                await client.delete(f"/api/vms/{vid}")
