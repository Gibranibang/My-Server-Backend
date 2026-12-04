"""
SMB Management Router for MyServer Native Backend
Provides /api/v1/smb/status, /mode, /sync, and /shares with JWT enforcement.
"""

import hmac
import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from app.auth import HTTPException, get_current_user, status, verify_active_jwt_user
from app.config import is_admin_username
from app.database import (
    decrypt_smb_password,
    log_activity,
    normalize_user_role,
    update_user_smb_password,
    verify_password,
)
from app.models import SmbModeRequest, SmbShareItem, SmbSharesResponse, SmbStatusResponse
from app.services.smb_manager import (
    get_smb_shares_for_user,
    get_smb_status,
    set_smb_mode,
    sync_samba_configuration,
    sync_unix_and_samba_user,
)

try:
    from fastapi import APIRouter, Depends
except ImportError:
    Depends = lambda fn=None: fn

    class APIRouter:
        def __init__(self, **kw):
            pass

        def get(self, *a, **kw):
            return lambda f: f

        def post(self, *a, **kw):
            return lambda f: f

        def put(self, *a, **kw):
            return lambda f: f

        def delete(self, *a, **kw):
            return lambda f: f


logger = logging.getLogger("myserver.smb")
router = APIRouter(prefix="/api/v1/smb", tags=["SMB Management"])


def _resolve_caller_identity(
    current_user: Any,
) -> Tuple[str, str, bool, List[str], Dict[str, Any]]:
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    jwt_user = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(role in ("admin", "root") or is_admin_username(jwt_user))
    allowed_disks: List[str] = []
    if user_rec.get("allowed_disks"):
        raw = user_rec.get("allowed_disks")
        if isinstance(raw, list):
            allowed_disks = [str(d).strip() for d in raw if str(d).strip()]
        else:
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, list):
                    allowed_disks = [str(d).strip() for d in parsed if str(d).strip()]
            except Exception:
                allowed_disks = []
    return jwt_user, role, is_admin, allowed_disks, user_rec


@router.get("/status", response_model=SmbStatusResponse)
def get_smb_service_status(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil status terkini layanan SMB (ZimaOS vs Backend) dan daftar share."""
    _resolve_caller_identity(current_user)
    st = get_smb_status()
    return SmbStatusResponse(**st)


@router.get("/shares", response_model=SmbSharesResponse)
def get_smb_user_shares(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil daftar share SMB yang diizinkan untuk akun JWT yang sedang login."""
    jwt_user, role, is_admin, allowed_disks, _ = _resolve_caller_identity(current_user)
    shares_raw = get_smb_shares_for_user(
        jwt_user, role=role, allowed_disks=allowed_disks
    )
    st = get_smb_status()
    return SmbSharesResponse(
        mode=st["mode"],
        shares=[SmbShareItem(**s) for s in shares_raw],
        username=jwt_user,
        is_admin=is_admin,
    )


def _verify_user_smb_mode_password(
    jwt_user: str, user_rec: Dict[str, Any], raw_pass: str
) -> bool:
    """Verify password against SQLite hash or ZimaOS-passthrough encrypted SMB secret."""
    if not raw_pass:
        return False
    p_hash = str(user_rec.get("password_hash") or "").strip()
    if p_hash:
        return bool(verify_password(raw_pass, p_hash))
    smb_enc = str(user_rec.get("smb_password_enc") or "").strip()
    if smb_enc:
        stored_plain = decrypt_smb_password(smb_enc)
        if stored_plain and hmac.compare_digest(stored_plain, raw_pass):
            return True
    try:
        from app.routers.auth import verify_with_zimaos

        z_ok, _, _ = verify_with_zimaos(jwt_user, raw_pass)
        return bool(z_ok)
    except Exception:
        return False


@router.post("/mode", response_model=SmbStatusResponse)
def switch_smb_mode(
    req: SmbModeRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """
    Mengubah pemilik port 445 secara mutual-exclusive antara 'zimaos' dan 'backend' (Hanya Administrator).
    """
    jwt_user, role, is_admin, allowed_disks, user_rec = _resolve_caller_identity(current_user)
    if not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Hanya administrator yang diizinkan mengubah mode SMB server.",
        )

    mode = str(getattr(req, "mode", "") or "").strip().lower()
    if mode not in ("zimaos", "backend"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Mode SMB harus 'zimaos' atau 'backend'.",
        )

    req_user = str(getattr(req, "username", None) or "").strip().lower()
    req_pass = getattr(req, "password", None)

    if req_user or req_pass:
        if req_user and req_user != jwt_user:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Username permintaan tidak sesuai dengan akun yang sedang login.",
            )
        if req_pass:
            if user_rec.get("password_hash") and not verify_password(
                req_pass, user_rec["password_hash"]
            ):
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Kata sandi akun tidak valid.",
                )
            if mode == "backend":
                update_user_smb_password(jwt_user, req_pass)
                sync_unix_and_samba_user(
                    jwt_user, password=req_pass, uid_hint=user_rec["id"]
                )

    try:
        res = set_smb_mode(mode)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc))

    log_activity(
        device_id=None,
        task_id=None,
        action="SMB_MODE_CHANGED",
        message=f"Pengguna '{jwt_user}' mengubah mode SMB ke '{mode}'.",
        details={"mode": mode, "username": jwt_user},
    )
    try:
        from app.auth import publish_realtime_event
        publish_realtime_event("smb_mode_changed", {"mode": mode, "running": res.get("running")})
    except Exception:
        pass
    return SmbStatusResponse(**res)


@router.post("/sync")
def trigger_smb_sync(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Menyinkronkan ulang seluruh akun Samba dan smb.conf (Hanya Administrator)."""
    jwt_user, _, is_admin, _, _ = _resolve_caller_identity(current_user)
    if not is_admin:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Hanya administrator yang diizinkan menyinkronkan konfigurasi SMB.",
        )
    res = sync_samba_configuration(force_reload=True)
    log_activity(
        device_id=None,
        task_id=None,
        action="SMB_SYNCED",
        message=f"Administrator '{jwt_user}' menyinkronkan konfigurasi Samba ({res.get('users_count', 0)} user, {res.get('shares_count', 0)} share).",
        details={"users_count": res.get("users_count", 0), "shares_count": res.get("shares_count", 0)},
    )
    try:
        from app.auth import publish_realtime_event
        publish_realtime_event("smb_synced", {"shares_count": res.get("shares_count", 0)})
    except Exception:
        pass
    return res
