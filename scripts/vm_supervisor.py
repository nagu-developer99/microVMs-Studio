#!/usr/bin/env python3
"""Supervisor running inside a dedicated network namespace for one Firecracker microVM.

Sets up tap0 (172.16.0.1/30 <-> guest 172.16.0.2/30), NAT + port forwarding,
spawns Firecracker attached to a real PTY for ttyS0, logs serial output to
/vm/serial.log, exposes /vm/console.sock (raw serial PTY) and chmods /vm/api.sock
so the unprivileged host UI backend can control Firecracker directly.
"""

from __future__ import annotations

import os
import pty
import selectors
import signal
import socket
import subprocess
import sys
import termios
import time
import tty


def run_cmd(cmd: list[str], check: bool = True) -> None:
    subprocess.run(cmd, check=check)


def setup_network() -> None:
    run_cmd(["ip", "link", "del", "tap0"], check=False)
    run_cmd(["ip", "tuntap", "add", "dev", "tap0", "mode", "tap"])
    run_cmd(["ip", "addr", "add", "172.16.0.1/30", "dev", "tap0"])
    run_cmd(["ip", "link", "set", "dev", "tap0", "up"])

    with open("/proc/sys/net/ipv4/ip_forward", "r", encoding="utf-8") as f:
        cur = f.read().strip()
    if cur != "1":
        with open("/proc/sys/net/ipv4/ip_forward", "w", encoding="utf-8") as f:
            f.write("1\n")

    run_cmd(["iptables", "-P", "FORWARD", "ACCEPT"])
    run_cmd([
        "iptables", "-t", "nat", "-A", "POSTROUTING",
        "-s", "172.16.0.0/30", "-o", "eth0", "-j", "MASQUERADE",
    ])
    run_cmd([
        "iptables", "-t", "nat", "-A", "PREROUTING",
        "-i", "eth0", "-p", "tcp", "--dport", "22",
        "-j", "DNAT", "--to-destination", "172.16.0.2:22",
    ])
    # Forward extra user ports (e.g. web servers started inside guest: 80, 3000-9999)
    run_cmd([
        "iptables", "-t", "nat", "-A", "PREROUTING",
        "-i", "eth0", "-p", "tcp", "--dport", "80:9999",
        "-j", "DNAT", "--to-destination", "172.16.0.2",
    ])
    run_cmd([
        "iptables", "-t", "nat", "-A", "POSTROUTING",
        "-o", "tap0", "-j", "MASQUERADE",
    ])


def main() -> int:
    vm_dir = os.environ.get("VM_DIR", "/vm")
    fc_bin = os.environ.get("FC_BIN", "/fc/bin/firecracker")
    host_uid = int(os.environ.get("HOST_UID", "1000"))
    host_gid = int(os.environ.get("HOST_GID", "1000"))

    api_sock = os.path.join(vm_dir, "api.sock")
    console_sock_path = os.path.join(vm_dir, "console.sock")
    serial_log_path = os.path.join(vm_dir, "serial.log")
    config_path = os.path.join(vm_dir, "vm_config.json")

    for stale in (api_sock, console_sock_path):
        try:
            os.unlink(stale)
        except FileNotFoundError:
            pass

    setup_network()

    master_fd, slave_fd = pty.openpty()
    tty.setraw(master_fd, termios.TCSANOW)
    os.set_blocking(master_fd, False)

    proc = subprocess.Popen(
        [fc_bin, "--api-sock", api_sock, "--config-file", config_path],
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        close_fds=True,
        start_new_session=True,
    )
    os.close(slave_fd)

    # Wait briefly for api.sock and relax permissions for host user
    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        if os.path.exists(api_sock):
            os.chmod(api_sock, 0o666)
            try:
                os.chown(api_sock, host_uid, host_gid)
            except OSError:
                pass
            break
        if proc.poll() is not None:
            break
        time.sleep(0.02)

    srv = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    srv.bind(console_sock_path)
    os.chmod(console_sock_path, 0o666)
    try:
        os.chown(console_sock_path, host_uid, host_gid)
    except OSError:
        pass
    srv.listen(8)
    srv.setblocking(False)

    serial_log = open(serial_log_path, "ab", buffering=0)
    try:
        os.chown(serial_log_path, host_uid, host_gid)
    except OSError:
        pass

    sel = selectors.DefaultSelector()
    sel.register(master_fd, selectors.EVENT_READ, data="pty")
    sel.register(srv, selectors.EVENT_READ, data="accept")
    clients: set[socket.socket] = set()

    stopping = False

    def handle_signal(signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True
        if proc.poll() is None:
            proc.terminate()

    signal.signal(signal.SIGTERM, handle_signal)
    signal.signal(signal.SIGINT, handle_signal)

    try:
        while True:
            if proc.poll() is not None:
                break
            events = sel.select(timeout=0.2)
            for key, _ in events:
                if key.data == "pty":
                    try:
                        chunk = os.read(master_fd, 8192)
                    except BlockingIOError:
                        continue
                    except OSError:
                        chunk = b""
                    if not chunk:
                        continue
                    serial_log.write(chunk)
                    dead: list[socket.socket] = []
                    for c in clients:
                        try:
                            c.sendall(chunk)
                        except OSError:
                            dead.append(c)
                    for c in dead:
                        sel.unregister(c)
                        clients.discard(c)
                        c.close()
                elif key.data == "accept":
                    conn, _ = srv.accept()
                    conn.setblocking(False)
                    clients.add(conn)
                    sel.register(conn, selectors.EVENT_READ, data=conn)
                else:
                    conn = key.data
                    try:
                        data = conn.recv(4096)
                    except BlockingIOError:
                        continue
                    except OSError:
                        data = b""
                    if not data:
                        sel.unregister(conn)
                        clients.discard(conn)
                        conn.close()
                    else:
                        try:
                            os.write(master_fd, data)
                        except OSError:
                            pass
    finally:
        for c in list(clients):
            try:
                sel.unregister(c)
            except Exception:
                pass
            c.close()
        srv.close()
        serial_log.close()
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)
        for stale in (api_sock, console_sock_path):
            try:
                os.unlink(stale)
            except FileNotFoundError:
                pass

    return proc.returncode or 0


if __name__ == "__main__":
    sys.exit(main())
