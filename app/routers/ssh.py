"""
Admin SSH Terminal Router (MyServer Backend v2.5.2)
Provides Desktop-parity SSH connection testing, profile storage, and bounded
command execution exclusively for authenticated administrators.
"""

import asyncio
import json
import os
import shutil
import subprocess
import time
from typing import Any, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.auth import require_control_plane_admin, verify_active_jwt_user
from app.config import DATA_DIR, is_admin_username
from app.database import normalize_user_role

router = APIRouter(prefix="/api/v1/admin/ssh", tags=["admin-ssh"])

_SSH_PROFILE_PATH = os.path.join(DATA_DIR, "ssh_profile.json")


def _require_admin(current_user: Dict[str, Any]) -> Dict[str, Any]:
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    db_role = normalize_user_role(user_rec.get("role"))
    uname = str(user_rec.get("username") or "").strip().lower()
    if db_role not in ("admin", "root") and not is_admin_username(uname):
        raise HTTPException(status_code=403, detail="Administrator access required.")
    return user_rec


def _load_profile() -> Dict[str, Any]:
    if os.path.isfile(_SSH_PROFILE_PATH):
        try:
            with open(_SSH_PROFILE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, dict):
                    return {
                        "host": str(data.get("host") or "127.0.0.1"),
                        "port": int(data.get("port") or 22),
                        "username": str(data.get("username") or "root"),
                    }
        except Exception:
            pass
    return {"host": "127.0.0.1", "port": 22, "username": "root"}


def _save_profile(host: str, port: int, username: str) -> Dict[str, Any]:
    prof = {"host": host.strip() or "127.0.0.1", "port": max(1, min(65535, int(port or 22))), "username": username.strip() or "root"}
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(_SSH_PROFILE_PATH, "w", encoding="utf-8") as f:
        json.dump(prof, f, indent=2)
    return prof


class SshConfigRequest(BaseModel):
    host: str = Field(default="127.0.0.1")
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="root")


class SshExecRequest(BaseModel):
    host: Optional[str] = None
    port: Optional[int] = Field(default=None, ge=1, le=65535)
    username: Optional[str] = None
    password: Optional[str] = None
    command: str = Field(..., min_length=1, max_length=4000)
    timeout_sec: int = Field(default=25, ge=2, le=60)


def _run_ssh_command(
    host: str,
    port: int,
    username: str,
    password: Optional[str],
    command: str,
    timeout_sec: int = 25,
) -> Dict[str, Any]:
    t0 = time.monotonic()
    clean_host = (host or "127.0.0.1").strip()
    clean_port = max(1, min(65535, int(port or 22)))
    clean_user = (username or "root").strip()

    # 1. Prefer paramiko if installed (matches MyServer Desktop SSH engine)
    try:
        import paramiko  # type: ignore

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        try:
            client.connect(
                hostname=clean_host,
                port=clean_port,
                username=clean_user,
                password=password or None,
                timeout=min(10, timeout_sec),
                allow_agent=True,
                look_for_keys=True,
            )
            _, stdout, stderr = client.exec_command(command, timeout=timeout_sec)
            out_text = stdout.read().decode("utf-8", errors="replace")
            err_text = stderr.read().decode("utf-8", errors="replace")
            exit_code = stdout.channel.recv_exit_status()
            return {
                "ok": exit_code == 0,
                "stdout": out_text,
                "stderr": err_text,
                "exit_code": exit_code,
                "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "transport": "paramiko",
            }
        finally:
            client.close()
    except ImportError:
        pass
    except Exception as exc:
        return {
            "ok": False,
            "stdout": "",
            "stderr": str(exc),
            "exit_code": -1,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "transport": "paramiko",
        }

    # 2. Local shell fallback when targeting localhost/127.0.0.1 without sshpass
    if clean_host in ("127.0.0.1", "localhost") and not password:
        try:
            proc = subprocess.run(
                ["/bin/sh", "-c", command],
                capture_output=True,
                text=True,
                timeout=timeout_sec,
            )
            return {
                "ok": proc.returncode == 0,
                "stdout": proc.stdout,
                "stderr": proc.stderr,
                "exit_code": proc.returncode,
                "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "transport": "local",
            }
        except subprocess.TimeoutExpired:
            return {
                "ok": False,
                "stdout": "",
                "stderr": f"Command timed out after {timeout_sec}s.",
                "exit_code": 124,
                "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "transport": "local",
            }

    # 3. OpenSSH CLI fallback (with sshpass if password provided)
    ssh_bin = shutil.which("ssh")
    if not ssh_bin:
        return {
            "ok": False,
            "stdout": "",
            "stderr": "Neither paramiko nor OpenSSH client is installed on this server.",
            "exit_code": -1,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "transport": "ssh-cli",
        }

    cmd_args = [
        ssh_bin,
        "-o", "StrictHostKeyChecking=no",
        "-o", "UserKnownHostsFile=/dev/null",
        "-o", "ConnectTimeout=8",
        "-p", str(clean_port),
        f"{clean_user}@{clean_host}",
        command,
    ]
    env = os.environ.copy()
    if password:
        sshpass_bin = shutil.which("sshpass")
        if sshpass_bin:
            cmd_args = [sshpass_bin, "-e"] + cmd_args
            env["SSHPASS"] = password
        else:
            return {
                "ok": False,
                "stdout": "",
                "stderr": "Password SSH requires paramiko or sshpass on the backend server.",
                "exit_code": -1,
                "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
                "transport": "ssh-cli",
            }

    try:
        proc = subprocess.run(
            cmd_args,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            env=env,
        )
        return {
            "ok": proc.returncode == 0,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
            "exit_code": proc.returncode,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "transport": "ssh-cli",
        }
    except subprocess.TimeoutExpired:
        return {
            "ok": False,
            "stdout": "",
            "stderr": f"SSH command timed out after {timeout_sec}s.",
            "exit_code": 124,
            "duration_ms": round((time.monotonic() - t0) * 1000.0, 1),
            "transport": "ssh-cli",
        }


@router.get("/config")
async def get_ssh_config(current_user: Dict[str, Any] = Depends(require_control_plane_admin)):
    _require_admin(current_user)
    return {"status": "ok", "config": _load_profile()}


@router.post("/config")
async def save_ssh_config(
    payload: SshConfigRequest,
    current_user: Dict[str, Any] = Depends(require_control_plane_admin),
):
    _require_admin(current_user)
    prof = _save_profile(payload.host, payload.port, payload.username)
    return {"status": "ok", "config": prof}


@router.post("/test")
async def test_ssh_connection(
    payload: SshExecRequest,
    current_user: Dict[str, Any] = Depends(require_control_plane_admin),
):
    _require_admin(current_user)
    prof = _load_profile()
    res = await asyncio.to_thread(
        _run_ssh_command,
        host=payload.host or prof["host"],
        port=payload.port or prof["port"],
        username=payload.username or prof["username"],
        password=payload.password,
        command="hostname && uname -sr",
        timeout_sec=10,
    )
    return res


@router.post("/exec")
async def exec_ssh_command(
    payload: SshExecRequest,
    current_user: Dict[str, Any] = Depends(require_control_plane_admin),
):
    _require_admin(current_user)
    prof = _load_profile()
    return await asyncio.to_thread(
        _run_ssh_command,
        host=payload.host or prof["host"],
        port=payload.port or prof["port"],
        username=payload.username or prof["username"],
        password=payload.password,
        command=payload.command,
        timeout_sec=payload.timeout_sec,
    )
