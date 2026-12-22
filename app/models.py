from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field

VMStatus = Literal["starting", "running", "paused", "stopped", "error"]


class VMCreateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=48)
    mem_size_mib: int = Field(default=512, ge=128, le=8192)
    disk_size_mib: int = Field(default=2048, ge=512, le=65536)
    vcpu_count: int = Field(default=2, ge=1, le=12)


class VMExecRequest(BaseModel):
    command: str = Field(..., min_length=1, max_length=8192)
    timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)


class VMExecResponse(BaseModel):
    stdout: str
    stderr: str
    exit_code: int


class VMRecord(BaseModel):
    id: str
    name: str
    vcpu_count: int
    mem_size_mib: int
    disk_size_mib: int
    status: VMStatus
    ssh_port: int
    bridge_ip: str | None = None
    guest_ip: str = "172.16.0.2"
    ssh_user: str = "root"
    ssh_password: str = "firecracker"
    ssh_key_path: str
    boot_time_ms: int | None = None
    created_at: float
    started_at: float | None = None
    error: str | None = None


class VMResponse(VMRecord):
    ssh_command_local: str
    ssh_command_ip: str | None = None
    ssh_password_command: str
    uptime_seconds: int | None = None


class SystemInfoResponse(BaseModel):
    firecracker_version: str
    guest_kernel: str
    guest_os: str
    host_cpus: int
    host_mem_total_mib: int
    host_mem_avail_mib: int
    ssh_key_path: str
    ssh_public_key: str
    active_vms: int
    total_vms: int
