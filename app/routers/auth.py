"""
Authentication Router for MyServer Native Backend
Secure Multi-Tier Authentication with Local ZimaOS Password Forwarding
"""

import json
import logging
import os
import threading
import time
import urllib.request
import urllib.error
from typing import Optional, Tuple, Dict, Any, List
import app.config as _app_config
from app.auth import (
    create_access_token,
    create_refresh_token,
    create_stream_token,
    disconnect_realtime_subscribers,
    enforce_rate_limit,
    get_current_user,
    reset_rate_limit_bucket,
    verify_active_jwt_user,
    verify_refresh_token,
    HTTPException,
    status,
)
from app.config import is_admin_username, JWT_EXPIRE_HOURS
try:
    from fastapi import APIRouter, Depends, File, UploadFile, Request
    from fastapi.responses import FileResponse
except ImportError:
    Depends = lambda fn=None: fn
    File = lambda default=None, **kw: default
    UploadFile = object
    Request = object

    class FileResponse:
        def __init__(self, path=None, media_type=None, headers=None, **kw):
            self.path = path
            self.media_type = media_type
            self.headers = headers or {}

    class APIRouter:
        def __init__(self, **kw): pass
        def get(self, *a, **kw): return lambda f: f
        def post(self, *a, **kw): return lambda f: f
        def put(self, *a, **kw): return lambda f: f
        def delete(self, *a, **kw): return lambda f: f
try:
    from app.models import (
        AuthVerifyRequest, AuthResponse, RefreshTokenRequest,
        UserCreateRequest, UserUpdateRequest, UserItemResponse, UserListResponse,
        BootstrapStatusResponse, BootstrapAdminRequest,
        StreamTokenRequest, StreamTokenResponse,
        SelfProfileUpdateRequest, WorkspacePrefsRequest,
    )
except ImportError:
    class _SimpleModel:
        def __init__(self, **kw):
            self.username = kw.get("username", "")
            self.password = kw.get("password")
            self.zimaos_token = kw.get("zimaos_token")
            self.refresh_token = kw.get("refresh_token", "")
            self.role = kw.get("role", "user")
            self.allowed_disks = kw.get("allowed_disks", [])
            self.path = kw.get("path", "")
            self.current_password = kw.get("current_password")
            self.new_password = kw.get("new_password")
            for k, v in kw.items():
                setattr(self, k, v)
    AuthVerifyRequest = AuthResponse = RefreshTokenRequest = UserCreateRequest = UserUpdateRequest = UserItemResponse = UserListResponse = BootstrapStatusResponse = BootstrapAdminRequest = StreamTokenRequest = StreamTokenResponse = SelfProfileUpdateRequest = WorkspacePrefsRequest = _SimpleModel
from app.database import (
    bump_user_token_version,
    get_or_create_user, get_user_by_username, get_user_by_id, list_all_users,
    create_or_update_user, update_user_smb_password, update_user_role, delete_user_by_id,
    update_user_self_profile, set_user_avatar_path, get_user_preference, set_user_preference,
    sanitize_dashboard_layout,
    verify_password, log_activity, has_password_configured_users, decrypt_smb_password,
    normalize_user_role, set_system_setting,
)
from app.services.smb_manager import (
    get_samba_paths,
    is_storage_path_forbidden,
    resolve_safe_storage_target,
    sync_unix_and_samba_user,
    sync_samba_configuration,
    remove_unix_and_samba_user,
    validate_smb_username,
)

logger = logging.getLogger("myserver.auth")
router = APIRouter(prefix="/api/v1/auth", tags=["Authentication"])
_BOOTSTRAP_LOCK = threading.Lock()
_VALID_USER_ROLES = {"admin", "user"}


@router.get("/bootstrap-status", response_model=BootstrapStatusResponse)
def get_bootstrap_status():
    """Memeriksa apakah server memerlukan inisialisasi akun admin pertama (first-run bootstrap)."""
    return BootstrapStatusResponse(
        needs_bootstrap=not has_password_configured_users(),
        total_users=len(list_all_users()),
    )


@router.post("/bootstrap", response_model=AuthResponse)
def bootstrap_admin(req: BootstrapAdminRequest):
    """
    Membuat akun administrator pertama saat database belum memiliki akun ber-password.
    Terkunci atomik (HTTP 403 Forbidden) segera setelah minimal 1 user ber-password terdaftar.
    """
    enforce_rate_limit("auth:bootstrap", max_attempts=10, window_seconds=60.0)
    with _BOOTSTRAP_LOCK:
        if has_password_configured_users():
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Bootstrap admin sudah terkunci karena akun telah terdaftar.",
            )

        try:
            u_clean = validate_smb_username(getattr(req, "username", "") or "")
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            )

        password = getattr(req, "password", None) or ""
        if len(password) < 4:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Kata sandi admin minimal 4 karakter.",
            )

        created = create_or_update_user(
            username=u_clean,
            password=password,
            role="admin",
            allowed_disks=[],
        )
        set_system_setting("bootstrap_locked", "1")
        try:
            sync_unix_and_samba_user(u_clean, password=password, uid_hint=created["id"])
            sync_samba_configuration()
        except Exception as exc:
            logger.warning(f"Sinkronisasi Samba pasca-bootstrap gagal (non-fatal): {exc}")

    latest_rec = get_user_by_id(created["id"]) or created
    token_ver = int(latest_rec.get("token_version") or 1)
    token = create_access_token(u_clean, created["id"], role="admin", token_version=token_ver)
    refresh_tok = create_refresh_token(u_clean, created["id"], role="admin", token_version=token_ver)
    reset_rate_limit_bucket("auth:bootstrap")
    log_activity(
        device_id=None,
        task_id=None,
        action="ADMIN_BOOTSTRAPPED",
        message=f"Akun administrator pertama '{u_clean}' berhasil dibuat via bootstrap.",
        details={"user_id": created["id"], "role": "admin"},
    )
    return AuthResponse(
        success=True,
        access_token=token,
        refresh_token=refresh_tok,
        token_type="bearer",
        user_id=created["id"],
        username=u_clean,
        expires_in_hours=JWT_EXPIRE_HOURS,
        role="admin",
        allowed_disks=[],
    )


ZIMAOS_LOGIN_CANDIDATES = [
    "http://127.0.0.1:80/v1/users/login",
    "http://localhost:80/v1/users/login",
    "http://172.17.0.1:80/v1/users/login",
]

ZIMAOS_CURRENT_USER_CANDIDATES = [
    "http://127.0.0.1:80/v1/users/current",
    "http://localhost:80/v1/users/current",
    "http://172.17.0.1:80/v1/users/current",
]

_ZIMAOS_ENDPOINT_CACHE = {"base_url": "", "ts": 0.0}
_ZIMAOS_CACHE_TTL_SEC = 300.0


def _ordered_zimaos_urls(candidates: List[str]) -> List[str]:
    cached_base = _ZIMAOS_ENDPOINT_CACHE.get("base_url", "")
    cached_ts = float(_ZIMAOS_ENDPOINT_CACHE.get("ts") or 0.0)
    if cached_base and (time.monotonic() - cached_ts) < _ZIMAOS_CACHE_TTL_SEC:
        suffix = "/v1/users/login" if candidates and candidates[0].endswith("/login") else "/v1/users/current"
        prioritized = f"{cached_base}{suffix}"
        if prioritized in candidates:
            return [prioritized] + [c for c in candidates if c != prioritized]
    return list(candidates)


def _remember_zimaos_url(url: str) -> None:
    for suffix in ("/v1/users/login", "/v1/users/current"):
        if url.endswith(suffix):
            _ZIMAOS_ENDPOINT_CACHE["base_url"] = url[: -len(suffix)]
            _ZIMAOS_ENDPOINT_CACHE["ts"] = time.monotonic()
            break


def verify_zimaos_token(zimaos_token: Optional[str]) -> Tuple[bool, Optional[str]]:
    """
    Verifikasi zimaos_token langsung ke endpoint /v1/users/current daemon ZimaOS lokal (Port 80).
    Tidak pernah mempercayai token mentah secara buta, termasuk saat MYSERVER_DEV_MODE aktif.
    Returns: (is_valid, active_zimaos_username)
    """
    tok = str(zimaos_token or "").strip()
    if tok.lower().startswith("bearer "):
        tok = tok[7:].strip()
    if not tok:
        return False, None

    headers = {
        "Authorization": f"Bearer {tok}",
        "User-Agent": "MyServer-Backend-Gateway/2.5.1",
    }
    for url in _ordered_zimaos_urls(ZIMAOS_CURRENT_USER_CANDIDATES):
        req = urllib.request.Request(url, headers=headers, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                _remember_zimaos_url(url)
                if resp.status in (200, 201):
                    res_data = json.loads(resp.read().decode("utf-8"))
                    if isinstance(res_data, dict):
                        succ = res_data.get("success")
                        if succ is not None and succ not in (200, True):
                            return False, None
                        c_data = res_data.get("data", res_data)
                        if isinstance(c_data, dict):
                            z_user = str(c_data.get("username") or "").strip().lower()
                            if z_user:
                                return True, z_user
                    return False, None
        except urllib.error.HTTPError as e:
            _remember_zimaos_url(url)
            logger.warning(f"ZimaOS menolak zimaos_token (HTTP {e.code})")
            return False, None
        except Exception:
            continue
    return False, None


def verify_with_zimaos(username: str, password: str) -> Tuple[bool, Optional[str], Optional[Dict[str, Any]]]:
    """
    Verifikasi username & password langsung ke daemon ZimaOS lokal (Port 80).
    Returns: (is_valid, error_detail, user_info)
    """
    payload = json.dumps({"username": username, "password": password}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "User-Agent": "MyServer-Backend-Gateway/2.0.0"
    }

    connected_at_least_once = False
    for url in _ordered_zimaos_urls(ZIMAOS_LOGIN_CANDIDATES):
        req = urllib.request.Request(url, data=payload, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                _remember_zimaos_url(url)
                connected_at_least_once = True
                if resp.status in (200, 201):
                    res_data = json.loads(resp.read().decode("utf-8"))
                    return True, None, res_data
        except urllib.error.HTTPError as e:
            _remember_zimaos_url(url)
            connected_at_least_once = True
            err_body = e.read().decode("utf-8", errors="ignore")
            logger.warning(f"ZimaOS menolak login pengguna '{username}' (HTTP {e.code}): {err_body}")
            return False, "Nama pengguna atau kata sandi tidak valid.", None
        except Exception:
            continue

    if not connected_at_least_once:
        if os.getenv("MYSERVER_DEV_MODE", "").lower() in ("1", "true", "yes"):
            logger.info("Host ZimaOS port 80 tidak dapat dihubungi (MYSERVER_DEV_MODE aktif). Mengizinkan login dev.")
            return True, None, {"dev_mode": True}
        return False, "Daemon ZimaOS lokal (port 80) tidak dapat dihubungi untuk verifikasi kata sandi.", None

    return False, "Gagal memverifikasi akun ke daemon ZimaOS.", None


@router.post("/verify", response_model=AuthResponse)
@router.post("/login-app", response_model=AuthResponse)
def verify_auth(req: AuthVerifyRequest, request: Request = None):
    """
    Verifikasi autentikasi multi-tier mandiri:
    1. Cek database SQLite lokal (mendukung unlimited user mandiri).
    2. Fallback verifikasi ke daemon ZimaOS lokal (port 80) jika belum terdaftar lokal.
    """
    if not req.username or not req.username.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Username tidak boleh kosong"
        )

    username = req.username.strip().lower()
    enforce_rate_limit(f"auth:verify:{username}", max_attempts=15, window_seconds=60.0)
    user_rec = get_user_by_username(username)
    role = "user"
    allowed_disks = []

    # 1. Cek apakah pengguna memiliki kredensial lokal di database SQLite MyServer
    if user_rec and user_rec.get("password_hash"):
        if req.password and verify_password(req.password, user_rec["password_hash"]):
            role = normalize_user_role(user_rec.get("role"))
            try:
                allowed_disks = json.loads(user_rec.get("allowed_disks", "[]"))
            except Exception:
                allowed_disks = []
        else:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Nama pengguna atau kata sandi tidak valid."
            )
    else:
        # 2. Fallback: Verifikasi kata sandi atau token ZimaOS terverifikasi ke backend ZimaOS lokal (port 80)
        if req.password:
            is_valid, err_msg, z_info = verify_with_zimaos(username, req.password)
            if not is_valid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=err_msg or "Nama pengguna atau kata sandi tidak valid."
                )
            if is_admin_username(username):
                role = "admin"
        elif req.zimaos_token:
            z_ok, z_user = verify_zimaos_token(req.zimaos_token)
            if not z_ok or not z_user or z_user.strip().lower() != username:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Token ZimaOS tidak valid atau tidak sesuai dengan pengguna."
                )
            if is_admin_username(username):
                role = "admin"
        else:
            logger.warning(f"Request verify ditolak: tanpa password/token untuk pengguna '{username}'")
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Kata sandi atau token autentikasi wajib diisi."
            )

    eff_default_role = "admin" if is_admin_username(username) else "user"
    user_id = user_rec["id"] if user_rec else get_or_create_user(username, default_role=eff_default_role)
    if user_rec and not user_rec.get("password_hash"):
        db_role = normalize_user_role(user_rec.get("role"))
        if is_admin_username(username) and db_role != "admin":
            update_user_role(user_rec["id"], "admin")
            role = "admin"
        elif user_rec.get("role"):
            role = "admin" if (db_role in ("admin", "root") or is_admin_username(username)) else db_role
        try:
            allowed_disks = json.loads(user_rec.get("allowed_disks", "[]"))
        except Exception:
            allowed_disks = []
    elif user_rec and is_admin_username(username) and role not in ("admin", "root"):
        update_user_role(user_rec["id"], "admin")
        role = "admin"

    if req.password:
        try:
            is_new_user = user_rec is None
            existing_enc = user_rec.get("smb_password_enc", "") if user_rec else ""
            pw_changed = (not existing_enc) or (decrypt_smb_password(existing_enc) != req.password)
            conf_missing = not os.path.isfile(get_samba_paths()["conf"])
            if pw_changed:
                update_user_smb_password(username, req.password)
            if is_new_user or pw_changed:
                sync_unix_and_samba_user(username, password=req.password, uid_hint=user_id)
            if is_new_user or pw_changed or conf_missing:
                sync_samba_configuration(force_reload=False)
        except Exception as exc:
            logger.warning(f"Sinkronisasi Samba saat login '{username}' gagal (non-fatal): {exc}")

    set_system_setting("bootstrap_locked", "1")
    latest_rec = get_user_by_id(user_id) or user_rec or {}
    token_ver = int(latest_rec.get("token_version") or 1)
    token = create_access_token(username, user_id, role=role, token_version=token_ver)
    refresh_tok = create_refresh_token(username, user_id, role=role, token_version=token_ver)
    reset_rate_limit_bucket(f"auth:verify:{username}")

    log_activity(
        device_id=None,
        task_id=None,
        action="USER_AUTHENTICATED",
        message=f"Pengguna '{username}' (role: {role}) berhasil diautentikasi.",
        details={"user_id": user_id, "role": role}
    )

    if request is not None:
        try:
            from app.routers.devices import record_authenticated_client_device
            record_authenticated_client_device(int(user_id), username, request)
        except Exception:
            pass

    has_avatar, avatar_url = _avatar_meta(latest_rec)
    disp_name = str((latest_rec or {}).get("display_name") or "").strip() or username
    return AuthResponse(
        success=True,
        access_token=token,
        refresh_token=refresh_tok,
        token_type="bearer",
        user_id=user_id,
        username=username,
        display_name=disp_name,
        expires_in_hours=JWT_EXPIRE_HOURS,
        role=role,
        allowed_disks=allowed_disks,
        has_avatar=has_avatar,
        avatar_url=avatar_url,
    )


@router.post("/refresh", response_model=AuthResponse)
def refresh_auth_session(req: RefreshTokenRequest, request: Request = None):
    """Memperbarui access_token menggunakan refresh_token aktif yang belum dicabut."""
    client_host = getattr(getattr(request, "client", None), "host", None)
    rl_key = f"auth:refresh:{str(client_host or 'local').strip().lower()}"
    enforce_rate_limit(rl_key, max_attempts=30, window_seconds=60.0)
    payload = verify_refresh_token(getattr(req, "refresh_token", "") or "")
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Refresh token tidak valid atau telah kedaluwarsa.",
        )
    sub = str(payload.get("sub") or "").strip().lower()
    user_rec = get_user_by_username(sub) if sub else None
    if not user_rec or int(payload.get("uid") or -1) != int(user_rec["id"]):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Akun pengguna tidak lagi valid.",
        )
    raw_tv = payload.get("tv")
    try:
        token_tv = int(raw_tv) if raw_tv is not None else 1
    except (TypeError, ValueError):
        token_tv = -1
    if token_tv != int(user_rec.get("token_version") or 1):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesi refresh token telah dicabut.",
        )
    db_role = normalize_user_role(user_rec.get("role"))
    if is_admin_username(sub) and db_role not in ("admin", "root"):
        update_user_role(int(user_rec["id"]), "admin")
    role = "admin" if (db_role in ("admin", "root") or is_admin_username(sub)) else db_role
    allowed_disks = _parse_user_allowed_disks(user_rec.get("allowed_disks", "[]"))
    tv = int(user_rec.get("token_version") or 1)
    has_avatar, avatar_url = _avatar_meta(user_rec)
    disp_name = str((user_rec or {}).get("display_name") or "").strip() or sub
    return AuthResponse(
        success=True,
        access_token=create_access_token(sub, int(user_rec["id"]), role=role, token_version=tv),
        refresh_token=create_refresh_token(sub, int(user_rec["id"]), role=role, token_version=tv),
        token_type="bearer",
        user_id=int(user_rec["id"]),
        username=sub,
        display_name=disp_name,
        expires_in_hours=JWT_EXPIRE_HOURS,
        role=role,
        allowed_disks=allowed_disks,
        has_avatar=has_avatar,
        avatar_url=avatar_url,
    )


@router.post("/logout-all")
def revoke_all_my_sessions(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mencabut seluruh JWT & refresh token pengguna yang sedang login."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    new_ver = bump_user_token_version(int(user_rec["id"]))
    uname = str(user_rec.get("username") or "").strip().lower()
    if uname:
        try:
            disconnect_realtime_subscribers(uname)
        except Exception:
            pass
        try:
            from app.routers.remote import disconnect_remote_agent
            disconnect_remote_agent(uname)
        except Exception:
            pass
        try:
            from app.routers.screen_stream import disconnect_screen_stream_user
            disconnect_screen_stream_user(uname, reason="logout_all")
        except Exception:
            pass
    return {"status": "ok", "token_version": new_ver, "message": "Seluruh sesi aktif telah dicabut."}


def _require_admin_user(current_user: Any, error_detail: str) -> str:
    caller_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    sub = str(caller_rec.get("username") or "").strip().lower()
    eff_role = normalize_user_role(caller_rec.get("role"))
    if eff_role not in ("admin", "root") and not is_admin_username(sub):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=error_detail,
        )
    return sub


def _parse_user_allowed_disks(raw: Any) -> List[str]:
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            pass
    return []


def _resolve_avatar_file(user_rec: Dict[str, Any]) -> Optional[str]:
    raw_path = str(user_rec.get("avatar_path") or "").strip()
    if raw_path and os.path.isfile(raw_path):
        return raw_path
    uid = user_rec.get("id")
    if uid is not None:
        data_dir = str(getattr(_app_config, "DATA_DIR", _app_config.DATA_DIR))
        fallback_path = os.path.join(data_dir, "avatars", f"user_{int(uid)}.jpg")
        if os.path.isfile(fallback_path):
            return fallback_path
    return None


def _avatar_meta(user_rec: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
    path = _resolve_avatar_file(user_rec)
    if not path:
        return False, None
    try:
        mtime = int(os.path.getmtime(path))
    except OSError:
        mtime = int(user_rec.get("token_version") or 1)
    return True, f"/api/v1/auth/me/avatar?v={mtime}"


@router.get("/me")
def get_my_profile(
    current_user: Dict[str, Any] = Depends(get_current_user),
    request: Request = None,
):
    """Mengambil informasi profil akun yang sedang login (fail-closed terhadap akun terhapus)."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    username = str(user_rec.get("username") or "").strip().lower()
    db_role = normalize_user_role(user_rec.get("role"))
    if is_admin_username(username) and db_role not in ("admin", "root"):
        update_user_role(int(user_rec["id"]), "admin")
    role = "admin" if (db_role in ("admin", "root") or is_admin_username(username)) else db_role
    allowed_disks = _parse_user_allowed_disks(user_rec.get("allowed_disks", "[]"))
    has_avatar, avatar_url = _avatar_meta(user_rec)
    try:
        from app.routers.devices import record_authenticated_client_device
        record_authenticated_client_device(int(user_rec["id"]), username, request)
    except Exception:
        pass

    return {
        "status": "ok",
        "username": username,
        "display_name": str((user_rec or {}).get("display_name") or "").strip() or username,
        "user_id": user_rec["id"],
        "role": role,
        "is_admin": role in ("admin", "root") or is_admin_username(username),
        "allowed_disks": allowed_disks,
        "has_avatar": has_avatar,
        "avatar_url": avatar_url,
    }


@router.put("/me")
def update_my_profile(
    req: SelfProfileUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Memperbarui username dan/atau kata sandi akun yang sedang login."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    old_username = str(user_rec.get("username") or "").strip().lower()
    req_username = getattr(req, "username", None)
    new_username: Optional[str] = None
    if req_username is not None and str(req_username).strip():
        try:
            cand_u = validate_smb_username(str(req_username).strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))
        if cand_u != old_username:
            if is_admin_username(old_username):
                raise HTTPException(
                    status_code=400,
                    detail="Username akun administrator sistem bawaan tidak dapat diubah.",
                )
            new_username = cand_u

    new_password = getattr(req, "new_password", None)
    if new_password is not None and new_password != "":
        if len(new_password) < 4:
            raise HTTPException(status_code=400, detail="Kata sandi baru minimal 4 karakter.")
    else:
        new_password = None

    raw_dn = getattr(req, "display_name", None)
    new_display_name: Optional[str] = str(raw_dn).strip()[:64] if raw_dn is not None else None

    if new_username is None and new_password is None and new_display_name is None:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan profil yang dikirim.")

    if (new_username is not None or new_password is not None) and user_rec.get("password_hash"):
        cur_pw = getattr(req, "current_password", None) or ""
        if not cur_pw or not verify_password(cur_pw, user_rec["password_hash"]):
            raise HTTPException(status_code=401, detail="Kata sandi saat ini tidak valid.")

    try:
        updated = update_user_self_profile(
            user_id=uid,
            new_username=new_username,
            new_password=new_password,
            new_display_name=new_display_name,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    eff_username = str(updated.get("username") or old_username).strip().lower()
    eff_display_name = str(updated.get("display_name") or "").strip() or eff_username
    if eff_username != old_username:
        try:
            disconnect_realtime_subscribers(old_username)
        except Exception as exc:
            logger.warning(f"Gagal memutus sesi SSE username lama '{old_username}': {exc}")
        try:
            from app.routers.remote import disconnect_remote_agent
            disconnect_remote_agent(old_username)
        except Exception as exc:
            logger.warning(f"Gagal memutus remote agent username lama '{old_username}': {exc}")
        try:
            from app.routers.screen_stream import disconnect_screen_stream_user
            disconnect_screen_stream_user(old_username, reason="username_changed")
        except Exception as exc:
            logger.warning(f"Gagal memutus screen stream username lama '{old_username}': {exc}")
        try:
            from app.routers.mobile_share import migrate_mobile_share_username
            migrate_mobile_share_username(old_username, eff_username)
        except Exception as exc:
            logger.warning(f"Gagal memigrasikan antrean mobile_share '{old_username}' -> '{eff_username}': {exc}")
    if new_password:
        try:
            from app.routers.screen_stream import disconnect_screen_stream_user
            disconnect_screen_stream_user(eff_username, reason="password_changed")
        except Exception as exc:
            logger.warning(f"Gagal memutus screen stream setelah ubah kata sandi '{eff_username}': {exc}")
    if new_username or new_password:
        try:
            if new_username and new_username != old_username:
                remove_unix_and_samba_user(old_username)
            pw_for_smb = new_password or decrypt_smb_password(updated.get("smb_password_enc") or "")
            sync_unix_and_samba_user(eff_username, password=pw_for_smb or None, uid_hint=uid)
            sync_samba_configuration()
        except Exception as exc:
            logger.warning(f"Sinkronisasi Samba setelah update profil '{eff_username}' gagal: {exc}")

    db_role = normalize_user_role(updated.get("role"))
    role = "admin" if (db_role in ("admin", "root") or is_admin_username(eff_username)) else db_role
    tv = int(updated.get("token_version") or 1)
    access_tok = create_access_token(eff_username, uid, role=role, token_version=tv)
    refresh_tok = create_refresh_token(eff_username, uid, role=role, token_version=tv)
    has_avatar = _resolve_avatar_file(updated) is not None

    log_activity(
        device_id=None,
        task_id=None,
        action="USER_PROFILE_UPDATED",
        message=f"Pengguna '{old_username}' memperbarui profil akunnya menjadi '{eff_username}'.",
        details={"user_id": uid, "username_changed": bool(new_username), "password_changed": bool(new_password)},
    )

    return {
        "status": "ok",
        "user_id": uid,
        "username": eff_username,
        "display_name": eff_display_name,
        "role": role,
        "is_admin": role in ("admin", "root") or is_admin_username(eff_username),
        "allowed_disks": updated.get("allowed_disks", []),
        "has_avatar": has_avatar,
        "avatar_url": f"/api/v1/auth/me/avatar?v={tv}" if has_avatar else None,
        "access_token": access_tok,
        "refresh_token": refresh_tok,
    }


@router.get("/me/avatar")
def get_my_avatar(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil foto profil akun yang sedang login."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    avatar_file = _resolve_avatar_file(user_rec)
    if not avatar_file:
        raise HTTPException(status_code=404, detail="Foto profil belum diatur.")
    return FileResponse(
        avatar_file,
        media_type="image/jpeg",
        headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "no-cache"},
    )


@router.post("/me/avatar")
async def upload_my_avatar(
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mengunggah dan mengompresi foto profil (256x256 JPEG) ke direktori avatars."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    max_bytes = 5 * 1024 * 1024
    raw_chunks = []
    total = 0
    while True:
        part = await file.read(128 * 1024)
        if not part:
            break
        total += len(part)
        if total > max_bytes:
            raise HTTPException(status_code=413, detail="Ukuran foto profil maksimal 5 MB.")
        raw_chunks.append(part)
    raw_bytes = b"".join(raw_chunks)
    if not raw_bytes:
        raise HTTPException(status_code=400, detail="Berkas gambar kosong.")

    data_dir = str(getattr(_app_config, "DATA_DIR", _app_config.DATA_DIR))
    avatar_dir = os.path.join(data_dir, "avatars")
    os.makedirs(avatar_dir, exist_ok=True)
    target_path = os.path.join(avatar_dir, f"user_{uid}.jpg")
    tmp_path = f"{target_path}.tmp.{int(time.time())}"

    try:
        import io
        from PIL import Image, ImageOps
        Image.MAX_IMAGE_PIXELS = 40_000_000
        with Image.open(io.BytesIO(raw_bytes)) as im:
            im = ImageOps.exif_transpose(im)
            if im.mode in ("RGBA", "LA", "P"):
                bg = Image.new("RGB", im.size, (255, 255, 255))
                if im.mode == "P":
                    im = im.convert("RGBA")
                if im.mode in ("RGBA", "LA"):
                    bg.paste(im, mask=im.split()[-1])
                else:
                    bg.paste(im)
                im = bg
            elif im.mode != "RGB":
                im = im.convert("RGB")
            w, h = im.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            im = im.crop((left, top, left + side, top + side))
            resample_filter = getattr(getattr(Image, "Resampling", Image), "LANCZOS", Image.BICUBIC)
            im = im.resize((256, 256), resample=resample_filter)
            im.save(tmp_path, format="JPEG", quality=85, optimize=True)
        os.replace(tmp_path, target_path)
    except Exception as exc:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass
        raise HTTPException(status_code=400, detail=f"Berkas bukan gambar yang valid: {exc}")

    set_user_avatar_path(uid, target_path)
    return {
        "status": "ok",
        "has_avatar": True,
        "avatar_url": f"/api/v1/auth/me/avatar?t={int(time.time())}",
    }


@router.delete("/me/avatar")
def delete_my_avatar(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Menghapus foto profil akun yang sedang login."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    old_path = _resolve_avatar_file(user_rec)
    if old_path:
        try:
            os.remove(old_path)
        except OSError:
            pass
    set_user_avatar_path(uid, "")
    return {"status": "ok", "has_avatar": False}


def _sanitize_recent_files_list(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    seen = set()
    for it in raw[:12]:
        if not isinstance(it, dict):
            continue
        p = str(it.get("path") or "").strip().replace("\\", "/").strip("/")
        if not p or p in seen:
            continue
        seen.add(p)
        cleaned.append({
            "name": str(it.get("name") or p.split("/")[-1])[:255],
            "path": p,
            "size": max(0, int(it.get("size") or 0)),
            "extension": str(it.get("extension") or "")[:32],
            "openedAt": int(it.get("openedAt") or int(time.time() * 1000)),
        })
    return cleaned[:6]


def _sanitize_favorite_folders_list(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    cleaned: List[Dict[str, Any]] = []
    seen = set()
    for it in raw[:8]:
        if not isinstance(it, dict):
            continue
        p = str(it.get("path") or "").strip().replace("\\", "/").strip("/")
        if not p or p in seen:
            continue
        seen.add(p)
        cnt = it.get("itemCount")
        cleaned.append({
            "path": p,
            "name": str(it.get("name") or p.split("/")[-1])[:255],
            "itemCount": int(cnt) if isinstance(cnt, (int, float)) else None,
        })
    return cleaned[:8]


@router.get("/me/workspace-prefs")
def get_my_workspace_prefs(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil sinkronisasi Recently Opened, Favorite Folders & Dashboard Layout lintas perangkat per akun."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    username = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(role in ("admin", "root") or is_admin_username(username))

    recent_raw = get_user_preference(uid, "recent_files", "[]")
    fav_raw = get_user_preference(uid, "favorite_folders", "[]")
    layout_raw = get_user_preference(uid, "dashboard_layout", "")
    try:
        recent_list = _sanitize_recent_files_list(json.loads(recent_raw or "[]"))
    except Exception:
        recent_list = []
    try:
        fav_list = _sanitize_favorite_folders_list(json.loads(fav_raw or "[]"))
    except Exception:
        fav_list = []
    try:
        layout_out = sanitize_dashboard_layout(json.loads(layout_raw), is_admin=is_admin) if layout_raw else None
    except Exception:
        layout_out = None
    return {
        "status": "ok",
        "recent_files": recent_list,
        "favorite_folders": fav_list,
        "dashboard_layout": layout_out,
    }


@router.put("/me/workspace-prefs")
def update_my_workspace_prefs(
    req: WorkspacePrefsRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menyimpan sinkronisasi Recently Opened, Favorite Folders & Dashboard Layout ke database akun."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    username = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(role in ("admin", "root") or is_admin_username(username))
    fields_set = getattr(req, "model_fields_set", None) or getattr(req, "__fields_set__", None)

    if getattr(req, "recent_files", None) is not None or (fields_set and "recent_files" in fields_set):
        recent_out = _sanitize_recent_files_list(req.recent_files or [])
        set_user_preference(uid, "recent_files", json.dumps(recent_out))
    else:
        try:
            recent_out = _sanitize_recent_files_list(json.loads(get_user_preference(uid, "recent_files", "[]") or "[]"))
        except Exception:
            recent_out = []

    if getattr(req, "favorite_folders", None) is not None or (fields_set and "favorite_folders" in fields_set):
        fav_out = _sanitize_favorite_folders_list(req.favorite_folders or [])
        set_user_preference(uid, "favorite_folders", json.dumps(fav_out))
    else:
        try:
            fav_out = _sanitize_favorite_folders_list(json.loads(get_user_preference(uid, "favorite_folders", "[]") or "[]"))
        except Exception:
            fav_out = []

    if getattr(req, "dashboard_layout", None) is not None or (fields_set and "dashboard_layout" in fields_set):
        if req.dashboard_layout is None:
            layout_out = None
            set_user_preference(uid, "dashboard_layout", "")
        else:
            layout_out = sanitize_dashboard_layout(req.dashboard_layout, is_admin=is_admin)
            set_user_preference(uid, "dashboard_layout", json.dumps(layout_out) if layout_out is not None else "")
    else:
        try:
            layout_raw = get_user_preference(uid, "dashboard_layout", "")
            layout_out = sanitize_dashboard_layout(json.loads(layout_raw), is_admin=is_admin) if layout_raw else None
        except Exception:
            layout_out = None

    return {
        "status": "ok",
        "recent_files": recent_out,
        "favorite_folders": fav_out,
        "dashboard_layout": layout_out,
    }


@router.post("/stream-token", response_model=StreamTokenResponse)
def issue_scoped_stream_token(
    req: StreamTokenRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Menerbitkan token streaming jangka pendek (300 detik) yang terikat hanya pada satu path berkas."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    username = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(role in ("admin", "root") or is_admin_username(username))
    allowed_disks = None if is_admin else _parse_user_allowed_disks(user_rec.get("allowed_disks", "[]"))

    storage_root = str(getattr(_app_config, "STORAGE_DIR", _app_config.STORAGE_DIR))
    try:
        canonical_rel, _ = resolve_safe_storage_target(storage_root, getattr(req, "path", ""))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    if not canonical_rel:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Path berkas tidak boleh kosong.")

    if not is_admin and is_storage_path_forbidden(canonical_rel, username, allowed_disks, is_admin=is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan membuat tautan streaming untuk berkas di luar otorisasi Anda.",
        )

    stream_tok = create_stream_token(
        username=username,
        user_id=int(user_rec["id"]),
        path=canonical_rel,
        ttl_seconds=300,
        token_version=int(user_rec.get("token_version") or 1),
    )
    return StreamTokenResponse(
        success=True,
        stream_token=stream_tok,
        token_type="stream",
        path=canonical_rel,
        expires_in=300,
    )


# ==============================================================================
# ADMIN USER MANAGEMENT ENDPOINTS
# ==============================================================================

def _count_other_admins(exclude_user_id: int, db_path: Optional[str] = None) -> int:
    users = list_all_users(db_path) if db_path else list_all_users()
    count = 0
    for u in users:
        if u["id"] == exclude_user_id:
            continue
        r = normalize_user_role(u.get("role"))
        if r in ("admin", "root") or is_admin_username(u.get("username")):
            count += 1
    return count


@router.get("/users", response_model=UserListResponse)
def get_users_list(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil seluruh daftar akun pengguna (Hanya Administrator)."""
    _require_admin_user(current_user, "Hanya administrator yang diizinkan mengelola daftar pengguna.")

    users = list_all_users()
    items = []
    for u in users:
        items.append(UserItemResponse(
            id=u["id"],
            username=u["username"],
            role=normalize_user_role(u.get("role")),
            allowed_disks=u["allowed_disks"],
            created_at=str(u.get("created_at") or "")
        ))

    return UserListResponse(users=items, total=len(items))


@router.post("/users", response_model=UserItemResponse)
def create_new_user(req: UserCreateRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Membuat akun pengguna baru dengan filter allowed_disks (Hanya Administrator)."""
    admin_sub = _require_admin_user(current_user, "Hanya administrator yang diizinkan membuat pengguna baru.")

    try:
        u_clean = validate_smb_username(req.username or "")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    raw_password = getattr(req, "password", None) or ""
    if len(raw_password) < 4:
        raise HTTPException(status_code=400, detail="Kata sandi akun minimal 4 karakter.")

    role_val = str(getattr(req, "role", None) or "user").strip().lower()
    if role_val == "staff":
        role_val = "user"
    if role_val not in _VALID_USER_ROLES:
        raise HTTPException(status_code=400, detail="Peran pengguna harus 'admin' atau 'user'.")

    existing = get_user_by_username(u_clean)
    if existing and existing.get("password_hash"):
        raise HTTPException(status_code=400, detail=f"Pengguna '{u_clean}' sudah terdaftar.")

    created = create_or_update_user(
        username=u_clean,
        password=raw_password,
        role=role_val,
        allowed_disks=req.allowed_disks or []
    )
    try:
        sync_unix_and_samba_user(u_clean, password=raw_password, uid_hint=created["id"])
        sync_samba_configuration()
    except Exception as exc:
        logger.warning(f"Sinkronisasi Samba setelah membuat user '{u_clean}' gagal: {exc}")

    log_activity(
        device_id=None,
        task_id=None,
        action="USER_CREATED",
        message=f"Administrator '{admin_sub}' membuat akun '{u_clean}' (role: {role_val}).",
        details={"created_user": u_clean, "allowed_disks": req.allowed_disks}
    )

    return UserItemResponse(
        id=created["id"],
        username=created["username"],
        role=normalize_user_role(created.get("role")),
        allowed_disks=created["allowed_disks"],
        created_at=str(created.get("created_at") or "")
    )


@router.put("/users/{user_id}", response_model=UserItemResponse)
def update_user_details(user_id: int, req: UserUpdateRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Memperbarui role, allowed_disks, atau password akun pengguna (Hanya Administrator)."""
    _require_admin_user(current_user, "Hanya administrator yang diizinkan mengedit pengguna.")

    user_rec = get_user_by_id(user_id)
    if not user_rec:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan.")

    if req.role is not None:
        role_to_set = str(req.role).strip().lower()
        if role_to_set == "staff":
            role_to_set = "user"
        if role_to_set not in _VALID_USER_ROLES:
            raise HTTPException(status_code=400, detail="Peran pengguna harus 'admin' atau 'user'.")
    else:
        role_to_set = normalize_user_role(user_rec.get("role"))

    cur_role = normalize_user_role(user_rec.get("role"))
    if (cur_role in ("admin", "root") or is_admin_username(user_rec["username"])) and role_to_set != "admin":
        if is_admin_username(user_rec["username"]) or _count_other_admins(user_id) == 0:
            raise HTTPException(
                status_code=400,
                detail="Tidak dapat menurunkan peran akun administrator utama atau administrator terakhir.",
            )

    new_password = req.password if req.password else None
    if new_password is not None and len(new_password) < 4:
        raise HTTPException(status_code=400, detail="Kata sandi akun minimal 4 karakter.")

    disks_to_set = req.allowed_disks
    if disks_to_set is None:
        disks_to_set = _parse_user_allowed_disks(user_rec.get("allowed_disks", "[]"))

    updated = create_or_update_user(
        username=user_rec["username"],
        password=new_password,
        role=role_to_set,
        allowed_disks=disks_to_set
    )
    try:
        if new_password:
            sync_unix_and_samba_user(updated["username"], password=new_password, uid_hint=updated["id"])
        sync_samba_configuration()
    except Exception as exc:
        logger.warning(f"Sinkronisasi Samba setelah memperbarui user '{updated['username']}' gagal: {exc}")

    return UserItemResponse(
        id=updated["id"],
        username=updated["username"],
        role=normalize_user_role(updated.get("role")),
        allowed_disks=updated["allowed_disks"],
        created_at=str(updated.get("created_at") or "")
    )


@router.delete("/users/{user_id}")
def delete_user_account(user_id: int, current_user: Dict[str, Any] = Depends(get_current_user)):
    """Menghapus akun pengguna dari database (Hanya Administrator)."""
    _require_admin_user(current_user, "Hanya administrator yang diizinkan menghapus pengguna.")

    user_rec = get_user_by_id(user_id)
    if not user_rec:
        raise HTTPException(status_code=404, detail="Pengguna tidak ditemukan.")

    if is_admin_username(user_rec["username"]):
        raise HTTPException(status_code=400, detail="Akun administrator utama tidak dapat dihapus.")

    target_role = normalize_user_role(user_rec.get("role"))
    if target_role in ("admin", "root") and _count_other_admins(user_id) == 0:
        raise HTTPException(
            status_code=400,
            detail="Administrator terakhir tidak dapat dihapus untuk mencegah penguncian sistem.",
        )

    success = delete_user_by_id(user_id)
    if success:
        uname_del = str(user_rec.get("username") or "").strip().lower()
        if uname_del:
            try:
                disconnect_realtime_subscribers(uname_del)
            except Exception:
                pass
            try:
                from app.routers.remote import disconnect_remote_agent
                disconnect_remote_agent(uname_del)
            except Exception:
                pass
            try:
                from app.routers.screen_stream import disconnect_screen_stream_user
                disconnect_screen_stream_user(uname_del, reason="user_deleted")
            except Exception:
                pass
        try:
            remove_unix_and_samba_user(user_rec["username"])
            sync_samba_configuration()
        except Exception as exc:
            logger.warning(f"Sinkronisasi Samba setelah menghapus user '{user_rec['username']}' gagal: {exc}")
    return {"status": "ok", "message": f"Pengguna '{user_rec['username']}' berhasil dihapus."}


def authorize_system_update_request(
    current_user: Any = None,
    username: Optional[str] = None,
    password: Optional[str] = None,
    zimaos_token: Optional[str] = None,
    db_path: Optional[str] = None,
) -> str:
    """
    Otorisasi administrator fail-closed untuk OTA POST /api/v1/system/update:
    (a) Bearer JWT aktif milik administrator di SQLite (uid cocok, bukan scope='stream'), ATAU
    (b) Form username + password terverifikasi (SQLite PBKDF2 atau daemon ZimaOS) milik administrator, ATAU
    (c) Form username + zimaos_token terverifikasi melalui ZimaOS /v1/users/current milik administrator.
    """
    if isinstance(current_user, dict):
        user_rec = verify_active_jwt_user(
            current_user,
            allow_stream_scope=False,
            db_path=db_path,
        )
        eff_user = str(user_rec.get("username") or "").strip().lower()
        eff_role = normalize_user_role(user_rec.get("role"))
        if eff_role not in ("admin", "root") and not is_admin_username(eff_user):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Hanya pengguna administrator yang diizinkan memperbarui sistem backend.",
            )
        return eff_user

    u_clean = str(username or "").strip().lower()
    if not u_clean:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autentikasi administrator diperlukan untuk memperbarui sistem backend.",
        )

    user_rec = get_user_by_username(u_clean, db_path=db_path) if db_path else get_user_by_username(u_clean)

    if password:
        if user_rec and user_rec.get("password_hash"):
            if not verify_password(password, user_rec["password_hash"]):
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Kredensial administrator tidak valid untuk pembaruan OTA.",
                )
            eff_role = normalize_user_role(user_rec.get("role"))
        else:
            is_valid, err_msg, _ = verify_with_zimaos(u_clean, password)
            if not is_valid:
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail=err_msg or "Kredensial tidak valid untuk pembaruan OTA.",
                )
            eff_role = normalize_user_role(
                (user_rec.get("role") if user_rec else None)
                or ("admin" if is_admin_username(u_clean) else "user")
            )

        if eff_role not in ("admin", "root") and not is_admin_username(u_clean):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Hanya pengguna administrator yang diizinkan memperbarui sistem backend.",
            )
        return u_clean

    if zimaos_token:
        z_ok, z_user = verify_zimaos_token(zimaos_token)
        if not z_ok or not z_user or z_user.strip().lower() != u_clean:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Token ZimaOS tidak valid atau tidak sesuai dengan akun administrator.",
            )
        eff_role = normalize_user_role(
            (user_rec.get("role") if user_rec else None)
            or ("admin" if is_admin_username(u_clean) else "user")
        )
        if eff_role not in ("admin", "root") and not is_admin_username(u_clean):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Hanya pengguna administrator yang diizinkan memperbarui sistem backend.",
            )
        return u_clean

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Autentikasi administrator (Bearer JWT atau kata sandi/token ZimaOS) wajib disertakan.",
    )

