from __future__ import annotations

import asyncio
import fcntl
import json
import os
import pty
import signal
import struct
import subprocess
import termios

from fastapi import WebSocket, WebSocketDisconnect

from app.vm_manager import FirecrackerVMManager, SSH_PRIVATE_KEY


def _resize_pty(fd: int, rows: int, cols: int) -> None:
    rows = max(2, min(rows, 500))
    cols = max(10, min(cols, 1000))
    winsize = struct.pack("HHHH", rows, cols, 0, 0)
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ, winsize)
    except OSError:
        pass


async def bridge_ssh_pty(
    websocket: WebSocket,
    manager: FirecrackerVMManager,
    vm_id: str,
    initial_cols: int = 100,
    initial_rows: int = 30,
) -> None:
    try:
        vm = await manager.get_vm(vm_id)
    except KeyError:
        await websocket.send_text("\r\n\x1b[31m[Error] MicroVM not found.\x1b[0m\r\n")
        await websocket.close(code=1008)
        return

    if vm.status not in ("running", "starting", "paused"):
        await websocket.send_text(
            f"\r\n\x1b[33m[MicroVM '{vm.name}' is currently {vm.status}. Start it to open an interactive shell.]\x1b[0m\r\n"
        )
        await websocket.close(code=1000)
        return

    master_fd, slave_fd = pty.openpty()
    _resize_pty(master_fd, initial_rows, initial_cols)
    os.set_blocking(master_fd, False)

    env = os.environ.copy()
    env["TERM"] = "xterm-256color"
    env["COLORTERM"] = "truecolor"

    cmd = [
        "ssh",
        "-tt",
        "-i",
        str(SSH_PRIVATE_KEY),
        "-o",
        "StrictHostKeyChecking=no",
        "-o",
        "UserKnownHostsFile=/dev/null",
        "-o",
        "LogLevel=ERROR",
        "-o",
        "ServerAliveInterval=15",
        "-o",
        "ServerAliveCountMax=3",
        "-o",
        "ConnectTimeout=5",
        "-p",
        str(vm.ssh_port),
        f"{vm.ssh_user}@127.0.0.1",
    ]

    proc = subprocess.Popen(
        cmd,
        stdin=slave_fd,
        stdout=slave_fd,
        stderr=slave_fd,
        env=env,
        close_fds=True,
        start_new_session=True,
    )
    os.close(slave_fd)

    loop = asyncio.get_running_loop()
    out_queue: asyncio.Queue[bytes | None] = asyncio.Queue()

    def _on_pty_readable() -> None:
        try:
            chunk = os.read(master_fd, 16384)
            if chunk:
                out_queue.put_nowait(chunk)
            else:
                loop.remove_reader(master_fd)
                out_queue.put_nowait(None)
        except BlockingIOError:
            pass
        except OSError:
            try:
                loop.remove_reader(master_fd)
            except Exception:
                pass
            out_queue.put_nowait(None)

    loop.add_reader(master_fd, _on_pty_readable)

    async def _pty_to_ws() -> None:
        while True:
            chunk = await out_queue.get()
            if chunk is None:
                break
            await websocket.send_bytes(chunk)

    async def _ws_to_pty() -> None:
        while True:
            msg = await websocket.receive()
            msg_type = msg.get("type")
            if msg_type == "websocket.disconnect":
                break
            raw_bytes = msg.get("bytes")
            raw_text = msg.get("text")
            if raw_bytes is not None:
                await asyncio.to_thread(os.write, master_fd, raw_bytes)
            elif raw_text is not None:
                handled = False
                if raw_text.startswith("{"):
                    try:
                        payload = json.loads(raw_text)
                        ptype = payload.get("type")
                        if ptype == "input":
                            data = payload.get("data", "")
                            if data:
                                await asyncio.to_thread(
                                    os.write, master_fd, data.encode("utf-8")
                                )
                            handled = True
                        elif ptype == "resize":
                            cols = int(payload.get("cols", 100))
                            rows = int(payload.get("rows", 30))
                            _resize_pty(master_fd, rows, cols)
                            if proc.poll() is None:
                                try:
                                    os.killpg(proc.pid, signal.SIGWINCH)
                                except OSError:
                                    pass
                            handled = True
                        elif ptype == "ping":
                            await websocket.send_text(json.dumps({"type": "pong"}))
                            handled = True
                    except (ValueError, TypeError):
                        pass
                if not handled:
                    await asyncio.to_thread(os.write, master_fd, raw_text.encode("utf-8"))

    sender = asyncio.create_task(_pty_to_ws())
    receiver = asyncio.create_task(_ws_to_pty())
    try:
        done, pending = await asyncio.wait(
            {sender, receiver},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            try:
                task.result()
            except (WebSocketDisconnect, asyncio.CancelledError):
                pass
            except Exception:
                pass
    finally:
        try:
            loop.remove_reader(master_fd)
        except Exception:
            pass
        try:
            os.close(master_fd)
        except OSError:
            pass
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                await asyncio.to_thread(proc.wait, 1.5)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            await websocket.close()
        except Exception:
            pass


async def bridge_serial_console(
    websocket: WebSocket,
    manager: FirecrackerVMManager,
    vm_id: str,
) -> None:
    try:
        vm = await manager.get_vm(vm_id)
    except KeyError:
        await websocket.send_text("\r\n\x1b[31m[Error] MicroVM not found.\x1b[0m\r\n")
        await websocket.close(code=1008)
        return

    # Replay buffered serial boot output first
    history = manager.read_serial_log(vm_id, max_bytes=65536)
    if history:
        normalized = history.replace("\r\n", "\n").replace("\n", "\r\n")
        await websocket.send_bytes(normalized.encode("utf-8", errors="replace"))

    sock_path = manager.console_sock(vm_id)
    if vm.status not in ("running", "paused") or not sock_path.exists():
        await websocket.send_text(
            f"\r\n\x1b[90m--- End of serial log (VM status: {vm.status}) ---\x1b[0m\r\n"
        )
        await websocket.close(code=1000)
        return

    reader, writer = await asyncio.open_unix_connection(str(sock_path))

    async def _sock_to_ws() -> None:
        while True:
            chunk = await reader.read(8192)
            if not chunk:
                break
            await websocket.send_bytes(chunk)

    async def _ws_to_sock() -> None:
        while True:
            msg = await websocket.receive()
            if msg.get("type") == "websocket.disconnect":
                break
            raw_bytes = msg.get("bytes")
            raw_text = msg.get("text")
            if raw_bytes is not None:
                writer.write(raw_bytes)
                await writer.drain()
            elif raw_text is not None:
                if raw_text.startswith("{"):
                    try:
                        payload = json.loads(raw_text)
                        if payload.get("type") == "input":
                            data = payload.get("data", "")
                            if data:
                                writer.write(data.encode("utf-8"))
                                await writer.drain()
                        continue
                    except (ValueError, TypeError):
                        pass
                writer.write(raw_text.encode("utf-8"))
                await writer.drain()

    t1 = asyncio.create_task(_sock_to_ws())
    t2 = asyncio.create_task(_ws_to_sock())
    try:
        _, pending = await asyncio.wait({t1, t2}, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass
        try:
            await websocket.close()
        except Exception:
            pass
