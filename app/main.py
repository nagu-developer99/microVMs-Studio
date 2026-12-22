from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, WebSocket
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles

from app.console import bridge_serial_console, bridge_ssh_pty
from app.models import (
    SystemInfoResponse,
    VMCreateRequest,
    VMExecRequest,
    VMExecResponse,
    VMResponse,
)
from app.vm_manager import FirecrackerVMManager, SSH_PRIVATE_KEY

STATIC_DIR = Path(__file__).resolve().parent / "static"

app = FastAPI(
    title="Firecracker MicroVM Studio",
    version="0.1.0",
    description="Launch and manage multiple Firecracker microVMs with SSH & WebConsole",
)

manager = FirecrackerVMManager()

app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/api/system", response_model=SystemInfoResponse)
async def get_system_info() -> SystemInfoResponse:
    return await manager.get_system_info()


@app.get("/api/vms", response_model=list[VMResponse])
async def list_vms() -> list[VMResponse]:
    return await manager.list_vms()


@app.post("/api/vms", response_model=VMResponse, status_code=201)
async def create_vm(req: VMCreateRequest) -> VMResponse:
    try:
        return await manager.create_vm(req)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/vms/{vm_id}", response_model=VMResponse)
async def get_vm(vm_id: str) -> VMResponse:
    try:
        return await manager.get_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/vms/{vm_id}/start", response_model=VMResponse)
async def start_vm(vm_id: str) -> VMResponse:
    try:
        return await manager.start_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/vms/{vm_id}/stop", response_model=VMResponse)
async def stop_vm(vm_id: str) -> VMResponse:
    try:
        return await manager.stop_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/vms/{vm_id}/pause", response_model=VMResponse)
async def pause_vm(vm_id: str) -> VMResponse:
    try:
        return await manager.pause_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/vms/{vm_id}/resume", response_model=VMResponse)
async def resume_vm(vm_id: str) -> VMResponse:
    try:
        return await manager.resume_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.delete("/api/vms/{vm_id}", status_code=204)
async def delete_vm(vm_id: str) -> None:
    try:
        await manager.delete_vm(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.post("/api/vms/{vm_id}/exec", response_model=VMExecResponse)
async def exec_in_vm(vm_id: str, req: VMExecRequest) -> VMExecResponse:
    try:
        return await manager.exec_command(vm_id, req.command, req.timeout_seconds)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/vms/{vm_id}/serial-log", response_class=PlainTextResponse)
async def get_serial_log(vm_id: str) -> str:
    try:
        return manager.read_serial_log(vm_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/ssh-key")
async def download_ssh_key() -> FileResponse:
    if not SSH_PRIVATE_KEY.exists():
        raise HTTPException(status_code=404, detail="SSH key not found")
    return FileResponse(
        path=SSH_PRIVATE_KEY,
        filename="firecr_vm_key",
        media_type="application/octet-stream",
    )


@app.websocket("/ws/vms/{vm_id}/console")
async def vm_console_ws(
    websocket: WebSocket,
    vm_id: str,
    mode: Literal["ssh", "serial"] = Query(default="ssh"),
    cols: int = Query(default=100, ge=10, le=500),
    rows: int = Query(default=30, ge=2, le=300),
) -> None:
    await websocket.accept()
    if mode == "serial":
        await bridge_serial_console(websocket, manager, vm_id)
    else:
        await bridge_ssh_pty(websocket, manager, vm_id, initial_cols=cols, initial_rows=rows)
