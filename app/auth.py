"""
Authentication & Token Verification Module
Uses secure HMAC-SHA256 tokens with support for ZimaOS pass-through authentication.
"""

import hmac
import hashlib
import json
import base64
import os
import threading
import time
from collections import deque
from typing import Optional, Dict, Any, Tuple
from app.config import JWT_SECRET, JWT_EXPIRE_HOURS, is_admin_username

_RATE_LIMIT_LOCK = threading.Lock()
_RATE_LIMIT_BUCKETS: Dict[str, deque] = {}


def base64url_encode(data: bytes) -> str:
    """Encode bytes ke format Base64URL tanpa padding."""
    return base64.urlsafe_b64encode(data).decode("utf-8").rstrip("=")


def base64url_decode(data: str) -> bytes:
    """Decode string Base64URL dengan penyesuaian padding otomatis."""
    rem = len(data) % 4
    if rem > 0:
        data += "=" * (4 - rem)
    return base64.urlsafe_b64decode(data.encode("utf-8"))


def create_access_token(
    username: str,
    user_id: int,
    role: str = "user",
    token_version: Optional[int] = None,
) -> str:
    """Membuat token akses sesi aman bertanda tangan HMAC-SHA256."""
    role_norm = str(role or "").strip().lower()
    if role_norm not in ("admin", "root"):
        role_norm = "user"
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    payload = {
        "sub": username,
        "uid": user_id,
        "role": role_norm,
        "iat": now,
        "exp": now + (JWT_EXPIRE_HOURS * 3600)
    }
    if token_version is not None:
        payload["tv"] = int(token_version)
    
    header_b64 = base64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = base64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    sig_b64 = base64url_encode(signature)
    
    return f"{header_b64}.{payload_b64}.{sig_b64}"


def create_refresh_token(
    username: str,
    user_id: int,
    role: str = "user",
    token_version: int = 1,
    ttl_hours: Optional[int] = None,
) -> str:
    """Membuat refresh token berumur panjang untuk rotasi sesi tanpa login ulang."""
    role_norm = str(role or "").strip().lower()
    if role_norm not in ("admin", "root"):
        role_norm = "user"
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    exp_hours = int(ttl_hours) if ttl_hours is not None else max(JWT_EXPIRE_HOURS * 3, 24 * 90)
    payload = {
        "sub": username,
        "uid": user_id,
        "role": role_norm,
        "scope": "refresh",
        "tv": int(token_version or 1),
        "iat": now,
        "exp": now + (exp_hours * 3600),
    }
    header_b64 = base64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = base64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return f"{header_b64}.{payload_b64}.{base64url_encode(signature)}"


def verify_refresh_token(token: str) -> Optional[Dict[str, Any]]:
    """Memvalidasi refresh token dan memastikan scope == 'refresh'."""
    payload = verify_access_token(token)
    if not payload or str(payload.get("scope") or "").strip().lower() != "refresh":
        return None
    return payload


def create_stream_token(
    username: str,
    user_id: int,
    path: str,
    ttl_seconds: int = 300,
    token_version: int = 1,
) -> str:
    """Membuat token streaming jangka pendek yang terikat ke satu berkas (scope='stream')."""
    header = {"alg": "HS256", "typ": "JWT"}
    now = int(time.time())
    clean_path = (path or "").strip().replace("\\", "/").strip("/")
    payload = {
        "sub": username,
        "uid": user_id,
        "scope": "stream",
        "path": clean_path,
        "tv": max(1, int(token_version or 1)),
        "iat": now,
        "exp": now + max(1, int(ttl_seconds)),
    }

    header_b64 = base64url_encode(json.dumps(header, separators=(",", ":")).encode("utf-8"))
    payload_b64 = base64url_encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))

    signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
    signature = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()
    sig_b64 = base64url_encode(signature)

    return f"{header_b64}.{payload_b64}.{sig_b64}"


def verify_access_token(token: str) -> Optional[Dict[str, Any]]:
    """Memverifikasi keabsahan token dan masa berlakunya."""
    try:
        parts = token.split(".")
        if len(parts) != 3:
            return None

        header_b64, payload_b64, sig_b64 = parts
        signing_input = f"{header_b64}.{payload_b64}".encode("utf-8")
        expected_sig = hmac.new(JWT_SECRET.encode("utf-8"), signing_input, hashlib.sha256).digest()

        actual_sig = base64url_decode(sig_b64)
        if not hmac.compare_digest(expected_sig, actual_sig):
            return None

        payload = json.loads(base64url_decode(payload_b64).decode("utf-8"))
        exp_val = payload.get("exp")
        if not isinstance(exp_val, (int, float)) or int(exp_val) < int(time.time()):
            return None  # Token kadaluarsa

        return payload
    except Exception:
        return None


try:
    from fastapi import Depends, Header, Query, HTTPException, status
except ImportError:
    Depends = lambda fn=None: fn
    Header = lambda default=None, **kw: default
    Query = lambda default=None, **kw: default

    class HTTPException(Exception):
        def __init__(self, status_code: int = 400, detail: str = ""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class status:
        HTTP_400_BAD_REQUEST = 400
        HTTP_401_UNAUTHORIZED = 401
        HTTP_403_FORBIDDEN = 403
        HTTP_404_NOT_FOUND = 404


def _extract_raw_token(authorization: Optional[str], token: Optional[str]) -> Optional[str]:
    if authorization and authorization.lower().startswith("bearer "):
        raw = authorization[7:].strip()
        if raw:
            return raw
    if token:
        raw = token.strip()
        if raw:
            return raw
    return None


def get_optional_current_user(
    authorization: Optional[str] = Header(None),
    token: Optional[str] = Query(None),
) -> Optional[Dict[str, Any]]:
    """
    Memvalidasi JWT Bearer/query bila disertakan, atau mengembalikan None jika request tanpa token.
    Tetap menolak token tidak valid/kedaluwarsa dengan HTTP 401.
    """
    raw_token = _extract_raw_token(authorization, token)
    if not raw_token:
        return None

    payload = verify_access_token(raw_token)
    if not payload:
        if os.getenv("MYSERVER_ALLOW_DEV_TOKENS") == "1" and raw_token.startswith("auth_verified_"):
            uname = raw_token.replace("auth_verified_", "")
            return {"sub": uname, "uid": 1, "role": "admin"}
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token autentikasi tidak valid atau telah kedaluwarsa.",
        )
    return payload


def get_current_user(
    authorization: Optional[str] = Header(None),
    token: Optional[str] = Query(None)
) -> Dict[str, Any]:
    """
    FastAPI dependency untuk memvalidasi token akses Bearer atau token query parameter.
    Menolak request tanpa token valid dengan status HTTP 401 Unauthorized.
    """
    payload = get_optional_current_user(authorization=authorization, token=token)
    if not payload:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Token autentikasi tidak ditemukan. Harap sertakan Authorization: Bearer <token>."
        )
    return payload


def verify_active_jwt_user(
    current_user: Any,
    allow_stream_scope: bool = False,
    target_path: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Validasi fail-closed atas payload JWT terhadap database SQLite aktif:
    - Menolak akun yang sudah dihapus atau memiliki uid tidak cocok (HTTP 401)
    - Menolak token scope='stream' di luar endpoint stream/download atau jalur berbeda (HTTP 403)
    """
    if not isinstance(current_user, dict):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Autentikasi JWT diperlukan.",
        )

    token_scope = str(current_user.get("scope") or "").strip().lower()
    if token_scope == "stream":
        if not allow_stream_scope:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token streaming terbatas tidak diizinkan untuk operasi ini.",
            )
        token_path = str(current_user.get("path") or "").strip().replace("\\", "/").strip("/")
        req_norm = ("" if target_path is None else str(target_path)).strip().replace("\\", "/").strip("/")
        if not token_path or not req_norm or token_path != req_norm:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Token streaming tidak cocok dengan berkas yang diminta.",
            )
    elif token_scope:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cakupan token autentikasi tidak dikenali.",
        )

    jwt_user = str(current_user.get("sub") or "").strip().lower()
    if not jwt_user:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Identitas token JWT tidak valid.",
        )

    from app.database import get_user_by_username

    user_rec = get_user_by_username(jwt_user, db_path=db_path) if db_path else get_user_by_username(jwt_user)
    jwt_uid = current_user.get("uid")
    try:
        uid_matches = (jwt_uid is None) or (
            user_rec is not None and int(jwt_uid) == int(user_rec["id"])
        )
    except (TypeError, ValueError):
        uid_matches = False

    if not user_rec or not uid_matches:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Akun pengguna tidak lagi terdaftar atau telah dicabut.",
        )

    raw_tv = current_user.get("tv")
    try:
        token_tv = int(raw_tv) if raw_tv is not None else 1
        db_tv = int(user_rec.get("token_version") or 1)
    except (TypeError, ValueError):
        token_tv = -1
        db_tv = 0
    if token_tv != db_tv:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Sesi token telah dicabut (kata sandi diubah atau logout semua sesi).",
        )

    return user_rec


def get_control_plane_user(
    authorization: Optional[str] = Header(None),
    token: Optional[str] = Query(None),
) -> Dict[str, Any]:
    """
    Dependency autentikasi fail-closed untuk control-plane (/api/v1/vms, /devices, /tasks).
    Selalu menegakkan JWT valid + validasi DB aktif dan mengembalikan identitas DB otoritatif.
    """
    payload = get_current_user(authorization=authorization, token=token)
    user_rec = verify_active_jwt_user(payload, allow_stream_scope=False)

    from app.database import normalize_user_role

    username = str(user_rec.get("username") or "").strip().lower()
    db_role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(db_role in ("admin", "root") or is_admin_username(username))
    eff_role = "admin" if is_admin else db_role

    raw_disks = user_rec.get("allowed_disks", "[]")
    if isinstance(raw_disks, list):
        allowed_disks = [str(d).strip() for d in raw_disks if str(d).strip()]
    elif isinstance(raw_disks, str):
        try:
            parsed_disks = json.loads(raw_disks)
            allowed_disks = [str(d).strip() for d in parsed_disks if str(d).strip()] if isinstance(parsed_disks, list) else []
        except Exception:
            allowed_disks = []
    else:
        allowed_disks = []

    uid = int(user_rec["id"])
    return {
        "sub": username,
        "username": username,
        "uid": uid,
        "user_id": uid,
        "role": eff_role,
        "is_admin": is_admin,
        "allowed_disks": allowed_disks,
        "tv": int(user_rec.get("token_version") or 1),
    }


def require_control_plane_admin(
    identity: Dict[str, Any] = Depends(get_control_plane_user),
) -> Dict[str, Any]:
    """Dependency otorisasi administrator untuk endpoint control-plane sensitif."""
    if not isinstance(identity, dict) or not identity.get("is_admin"):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Hanya administrator yang diizinkan mengakses endpoint ini.",
        )
    return identity


def record_rate_limit_attempt(key: str, max_attempts: int = 15, window_seconds: float = 60.0) -> Tuple[bool, int]:
    """Mencatat percobaan pada jendela waktu geser; mengembalikan (allowed, retry_after_sec)."""
    now = time.monotonic()
    cutoff = now - max(1.0, float(window_seconds))
    with _RATE_LIMIT_LOCK:
        bucket = _RATE_LIMIT_BUCKETS.get(key)
        if bucket is None:
            bucket = deque()
            _RATE_LIMIT_BUCKETS[key] = bucket
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max_attempts:
            retry_after = max(1, int(bucket[0] + window_seconds - now) + 1)
            return False, retry_after
        bucket.append(now)
        if len(_RATE_LIMIT_BUCKETS) > 4096:
            stale = [k for k, dq in _RATE_LIMIT_BUCKETS.items() if not dq or dq[-1] < cutoff]
            for k in stale:
                _RATE_LIMIT_BUCKETS.pop(k, None)
    return True, 0


def reset_rate_limit_bucket(key: str) -> None:
    """Mengosongkan bucket rate limit setelah autentikasi berhasil."""
    with _RATE_LIMIT_LOCK:
        _RATE_LIMIT_BUCKETS.pop(key, None)


def enforce_rate_limit(key: str, max_attempts: int = 15, window_seconds: float = 60.0) -> None:
    """Memblokir dengan HTTP 429 Too Many Requests jika batas percobaan terlampaui."""
    allowed, retry_after = record_rate_limit_attempt(key, max_attempts=max_attempts, window_seconds=window_seconds)
    if not allowed:
        raise HTTPException(
            status_code=getattr(status, "HTTP_429_TOO_MANY_REQUESTS", 429),
            detail=f"Terlalu banyak percobaan gagal. Coba lagi dalam {retry_after} detik.",
        )


_SSE_LOCK = threading.Lock()
_SSE_SUBSCRIBERS: Dict[str, Any] = {}


def _signal_sse_queue(q_obj: Any, loop: Any, item: Any) -> bool:
    """Push an event payload or shutdown sentinel (None) safely onto an SSE queue."""
    try:
        if loop is not None and not loop.is_closed():
            def _put_safe(q=q_obj, payload=item):
                try:
                    if q.full():
                        q.get_nowait()
                    q.put_nowait(payload)
                except Exception:
                    pass
            loop.call_soon_threadsafe(_put_safe)
        else:
            if hasattr(q_obj, "full") and q_obj.full():
                q_obj.get_nowait()
            q_obj.put_nowait(item)
        return True
    except Exception:
        return False


def subscribe_realtime_events(
    sub_id: str,
    queue_obj: Any,
    loop: Any = None,
    meta: Optional[Dict[str, Any]] = None,
) -> None:
    meta_dict = dict(meta or {})
    new_ch = str(meta_dict.get("channel") or "").strip().lower()
    new_user = str(meta_dict.get("username") or "").strip().lower()
    new_dev = str(meta_dict.get("device_id") or "").strip()
    stale_entries = []
    with _SSE_LOCK:
        # Evict stale half-open agent SSE streams (desktop_agent / mobile_agent) for the exact same (username, device_id)
        if new_ch in ("desktop_agent", "mobile_agent") and new_user and new_dev:
            for old_id, old_entry in list(_SSE_SUBSCRIBERS.items()):
                if old_id == sub_id:
                    continue
                old_meta = old_entry[2] if len(old_entry) >= 3 and isinstance(old_entry[2], dict) else {}
                if (
                    str(old_meta.get("channel") or "").strip().lower() == new_ch
                    and str(old_meta.get("username") or "").strip().lower() == new_user
                    and str(old_meta.get("device_id") or "").strip() == new_dev
                ):
                    stale_entries.append(_SSE_SUBSCRIBERS.pop(old_id))
        _SSE_SUBSCRIBERS[sub_id] = (queue_obj, loop, meta_dict)
    for old_entry in stale_entries:
        old_q = old_entry[0]
        old_loop = old_entry[1] if len(old_entry) >= 2 else None
        _signal_sse_queue(old_q, old_loop, None)


def unsubscribe_realtime_events(sub_id: str) -> None:
    with _SSE_LOCK:
        _SSE_SUBSCRIBERS.pop(sub_id, None)


def disconnect_realtime_subscribers(
    username: str,
    device_id: Optional[str] = None,
    channel: Optional[str] = None,
) -> int:
    """Immediately close and remove active SSE subscribers owned by username (optionally scoped by device/channel)."""
    want_user = str(username or "").strip().lower()
    want_dev = str(device_id or "").strip() or None
    want_ch = str(channel or "").strip().lower() or None
    if not want_user:
        return 0
    removed = []
    with _SSE_LOCK:
        for sub_id, entry in list(_SSE_SUBSCRIBERS.items()):
            meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
            if str(meta.get("username") or "").strip().lower() != want_user:
                continue
            if want_dev and str(meta.get("device_id") or "").strip() != want_dev:
                continue
            if want_ch and str(meta.get("channel") or "").strip().lower() != want_ch:
                continue
            removed.append(_SSE_SUBSCRIBERS.pop(sub_id))
    for entry in removed:
        q_obj = entry[0]
        loop = entry[1] if len(entry) >= 2 else None
        _signal_sse_queue(q_obj, loop, None)
    return len(removed)


def list_active_sse_desktop_targets(
    username: str,
    include_cross_account: bool = False,
    *,
    include_mobile: bool = False,
    exclude_device_id: str = "",
) -> list:
    """Mengembalikan daftar Agent SSE yang sedang online (desktop_agent, dan opsional mobile_agent)."""
    target_u = str(username or "").strip().lower()
    if not target_u:
        return []
    excl_dev = str(exclude_device_id or "").strip()
    allowed_channels = ("desktop_agent", "mobile_agent") if include_mobile else ("desktop_agent",)
    with _SSE_LOCK:
        entries = list(_SSE_SUBSCRIBERS.values())
    seen = {}
    for entry in entries:
        meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
        ch = str(meta.get("channel") or "").strip().lower()
        if ch not in allowed_channels:
            continue
        meta_user = str(meta.get("username") or "").strip().lower()
        if not meta_user:
            continue
        is_own = meta_user == target_u
        allow_cross = bool(meta.get("allow_cross_open", False))
        if not is_own:
            if ch != "desktop_agent" or not include_cross_account or not allow_cross:
                continue
        dev_id = str(meta.get("device_id") or "").strip()
        if not dev_id:
            continue
        if is_own and excl_dev and dev_id == excl_dev:
            continue
        plat = str(meta.get("platform") or ("android" if ch == "mobile_agent" else "desktop")).strip().lower()
        if plat not in ("desktop", "android", "ios"):
            plat = "android" if ch == "mobile_agent" else "desktop"
        seen[(meta_user, dev_id)] = {
            "device_id": dev_id,
            "device_name": str(meta.get("device_name") or dev_id).strip() or dev_id,
            "platform": plat,
            "channel": ch,
            "connected_at": int(meta.get("connected_at") or 0),
            "owner_username": meta_user,
            "is_own_account": is_own,
            "requires_approval": not is_own,
            "allow_cross_open": allow_cross,
        }
    return sorted(seen.values(), key=lambda x: (not x["is_own_account"], x["platform"] != "desktop", x["device_name"].lower(), x["owner_username"]))


def list_grouped_sse_desktop_targets(
    username: str,
    include_cross_account: bool = False,
    *,
    include_mobile: bool = False,
    exclude_device_id: str = "",
) -> Dict[str, Any]:
    """Mengembalikan target Desktop (dan opsional Mobile) datar (compat) beserta own_devices dan other_accounts."""
    all_targets = list_active_sse_desktop_targets(
        username,
        include_cross_account=include_cross_account,
        include_mobile=include_mobile,
        exclude_device_id=exclude_device_id,
    )
    own_devices = [t for t in all_targets if t.get("is_own_account", True)]
    grouped_other: Dict[str, list] = {}
    for t in all_targets:
        if t.get("is_own_account", True):
            continue
        owner = str(t.get("owner_username") or "").strip().lower()
        if not owner:
            continue
        grouped_other.setdefault(owner, []).append(t)
    other_accounts = [
        {
            "username": owner,
            "devices": sorted(devs, key=lambda d: str(d.get("device_name") or "").lower()),
        }
        for owner, devs in sorted(grouped_other.items(), key=lambda kv: kv[0])
    ]
    return {
        "targets": all_targets,
        "own_devices": own_devices,
        "other_accounts": other_accounts,
    }


def update_sse_desktop_cross_open(username: str, device_id: str, allow_cross_open: bool) -> int:
    """Memperbarui flag allow_cross_open secara langsung pada sesi SSE Desktop Agent aktif."""
    target_u = str(username or "").strip().lower()
    target_dev = str(device_id or "").strip()
    if not target_u or not target_dev:
        return 0
    updated = 0
    with _SSE_LOCK:
        for _, entry in _SSE_SUBSCRIBERS.items():
            meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else None
            if not meta:
                continue
            if str(meta.get("channel") or "").strip().lower() != "desktop_agent":
                continue
            if str(meta.get("username") or "").strip().lower() != target_u:
                continue
            if str(meta.get("device_id") or "").strip() != target_dev:
                continue
            meta["allow_cross_open"] = bool(allow_cross_open)
            updated += 1
    return updated


def find_active_sse_desktop_target(username: str, device_id: str) -> Optional[Dict[str, Any]]:
    """Mencari satu Desktop Agent SSE online milik username dan device_id tertentu."""
    target_u = str(username or "").strip().lower()
    target_dev = str(device_id or "").strip()
    if not target_u or not target_dev:
        return None
    with _SSE_LOCK:
        entries = list(_SSE_SUBSCRIBERS.values())
    for entry in entries:
        meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
        if str(meta.get("channel") or "").strip().lower() != "desktop_agent":
            continue
        if str(meta.get("username") or "").strip().lower() != target_u:
            continue
        if str(meta.get("device_id") or "").strip() != target_dev:
            continue
        return {
            "device_id": target_dev,
            "device_name": str(meta.get("device_name") or target_dev).strip() or target_dev,
            "connected_at": int(meta.get("connected_at") or 0),
            "owner_username": target_u,
            "allow_cross_open": bool(meta.get("allow_cross_open", False)),
        }
    return None


def publish_realtime_event(
    event_type: str,
    payload: Optional[Dict[str, Any]] = None,
    *,
    target_username: Optional[str] = None,
    target_device_id: Optional[str] = None,
    target_channel: Optional[str] = None,
) -> int:
    """Mengirim event real-time ke subscriber SSE aktif dengan isolasi user/perangkat di server."""
    evt = {
        "type": str(event_type or "update"),
        "ts": int(time.time()),
        "data": payload or {},
    }
    want_user = str(target_username or "").strip().lower() or None
    want_dev = str(target_device_id or "").strip() or None
    want_ch = str(target_channel or "").strip().lower() or None
    delivered = 0
    with _SSE_LOCK:
        items = list(_SSE_SUBSCRIBERS.items())
    for sub_id, entry in items:
        q_obj = entry[0]
        loop = entry[1] if len(entry) >= 2 else None
        meta = entry[2] if len(entry) >= 3 and isinstance(entry[2], dict) else {}
        if want_user and str(meta.get("username") or "").strip().lower() != want_user:
            continue
        if want_dev and str(meta.get("device_id") or "").strip() != want_dev:
            continue
        if want_ch and str(meta.get("channel") or "").strip().lower() != want_ch:
            continue
        if _signal_sse_queue(q_obj, loop, evt):
            delivered += 1
        else:
            unsubscribe_realtime_events(sub_id)
    return delivered
