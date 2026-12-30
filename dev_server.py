"""
Standalone HTTP Server Runner for MyServer Native Backend
Runs on Windows PC without Docker or third-party dependencies using Python's standard library.
Also works seamlessly on Linux/macOS.
"""

import os
import queue
import re
import sys
import json
import socket
import shutil
import hashlib
from http.server import HTTPServer, BaseHTTPRequestHandler
from socketserver import ThreadingMixIn
import urllib.parse
from datetime import datetime, timedelta, timezone
import mimetypes
import html
import uuid
from typing import Optional, Tuple, Dict, Any, List

# Pastikan folder backend ada di sys.path
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

import time
import threading
import app.config as _app_config
from app.config import (
    PORT, HOST, DATA_DIR, STORAGE_DIR, TEMP_DIR, DB_PATH, SERVER_VERSION,
    JWT_EXPIRE_HOURS, is_admin_username
)
from app.database import (
    init_db, get_db, get_or_create_user, upsert_device, update_device_heartbeat,
    upsert_task, check_hashes_bulk, create_upload_session, save_chunk_record,
    commit_file_record, log_activity, track_session, get_active_sessions, get_activity_logs,
    get_all_managed_vms, get_managed_vm, upsert_managed_vm, delete_managed_vm, update_vm_runtime_and_status,
    create_or_update_user, decrypt_smb_password, delete_user_by_id, get_user_by_id,
    get_user_by_username, has_password_configured_users, list_all_users, normalize_user_role,
    update_user_smb_password, verify_password, bump_user_token_version, set_system_setting,
    update_user_role,
    create_public_share, get_public_share, list_public_shares, revoke_public_share,
    get_public_base_url, set_public_base_url, increment_share_download_count,
    record_public_share_upload, remove_public_share_upload_records,
    upsert_internal_share, update_internal_share_role, get_internal_share_by_id,
    list_internal_shares_for_path, list_internal_shares_for_grantee, delete_internal_share,
    delete_internal_shares_under_path, list_share_account_candidates,
    record_internal_share_upload, get_internal_upload_owner, list_internal_owned_paths_in_dir,
    is_internal_dir_fully_owned_by_user, remove_internal_upload_records, move_internal_upload_records,
    get_user_preference, set_user_preference, sanitize_dashboard_layout, toggle_media_favorite,
    move_media_metadata_and_favorites, remove_media_metadata_and_favorites,
)
from app.auth import (
    HTTPException as AppHTTPException,
    create_access_token,
    create_refresh_token,
    create_stream_token,
    publish_realtime_event,
    subscribe_realtime_events,
    unsubscribe_realtime_events,
    verify_access_token,
    verify_active_jwt_user,
    verify_refresh_token,
)
from app.routers.auth import (
    _VALID_USER_ROLES,
    _count_other_admins,
    _sanitize_recent_files_list,
    _sanitize_favorite_folders_list,
    authorize_system_update_request,
    verify_with_zimaos,
    verify_zimaos_token,
)
from app.routers.share import (
    SHARE_SESSION_TTL_SECONDS,
    UPLOADER_COOKIE_NAME,
    UPLOADER_COOKIE_TTL_SECONDS,
    _build_share_item_dict,
    build_share_meta_payload,
    check_session_can_delete_target,
    create_share_access_token,
    extract_uploader_sid,
    is_share_request_unlocked,
    issue_uploader_sid,
    load_active_share_or_raise,
    render_public_share_viewer_html,
    resolve_share_subpath_target,
    resolve_share_write_dir,
    share_cookie_name,
    stream_directory_as_zip_file,
    verify_uploader_cookie,
)
from app.routers.storage import (
    _INTERNAL_ROLE_RANKS,
    _build_batch_zip_spooled,
    _build_gallery_memories_payload,
    _build_gallery_timeline_payload,
    _build_smart_widget_mix_payload,
    _build_storage_info_payload,
    _caller_grant_ceiling_rank,
    _collect_sorted_gallery_items,
    _get_cached_disk_usage,
    _get_valid_gallery_folders,
    _parse_single_byte_range,
    invalidate_disk_usage_cache,
    invalidate_gallery_scan_cache,
    resolve_effective_path_permission,
    validate_public_share_role_and_limit,
)
from app.services.dashboard_service import (
    build_dashboard_summary,
    build_pwa_manifest,
    build_service_worker_js,
)
from app.services.ota_utils import apply_ota_zip, get_process_boot_id
from app.services.smb_manager import (
    _UPLOAD_RENAME_LOCK,
    build_content_disposition,
    build_stream_security_headers,
    get_samba_paths,
    get_smb_shares_for_user,
    get_smb_status,
    initialize_smb_on_startup,
    is_storage_path_forbidden,
    remove_unix_and_samba_user,
    render_media_player_html,
    resolve_non_colliding_target,
    resolve_safe_storage_target,
    resolve_static_bundle_asset,
    set_smb_mode,
    stop_backend_smbd,
    sync_samba_configuration,
    sync_unix_and_samba_user,
    validate_smb_username,
)

_active_http_server = None
_DEV_SERVER_STARTED_AT = time.time()
_BOOTSTRAP_LOCK = threading.Lock()
_INITIAL_DATA_DIR = DATA_DIR
_INITIAL_STORAGE_DIR = STORAGE_DIR
_INITIAL_TEMP_DIR = TEMP_DIR
_INITIAL_DB_PATH = DB_PATH


def _dev_data_dir() -> str:
    if DATA_DIR != _INITIAL_DATA_DIR:
        return str(DATA_DIR)
    return str(getattr(_app_config, "DATA_DIR", DATA_DIR))


def _dev_avatar_meta(user_rec: Optional[Dict[str, Any]]):
    if not user_rec:
        return False, None
    raw_path = str(user_rec.get("avatar_path") or "").strip()
    avatar_path = raw_path if (raw_path and os.path.isfile(raw_path)) else None
    if not avatar_path:
        uid = user_rec.get("id")
        if uid is not None:
            fallback_path = os.path.join(_dev_data_dir(), "avatars", f"user_{int(uid)}.jpg")
            if os.path.isfile(fallback_path):
                avatar_path = fallback_path
    if not avatar_path:
        return False, None
    try:
        mtime = int(os.path.getmtime(avatar_path))
    except OSError:
        mtime = int(user_rec.get("token_version") or 1)
    return True, f"/api/v1/auth/me/avatar?v={mtime}"


def _dev_storage_dir() -> str:
    if STORAGE_DIR != _INITIAL_STORAGE_DIR:
        return str(STORAGE_DIR)
    return str(getattr(_app_config, "STORAGE_DIR", STORAGE_DIR))


def _dev_temp_dir() -> str:
    if TEMP_DIR != _INITIAL_TEMP_DIR:
        return str(TEMP_DIR)
    cfg_temp = getattr(_app_config, "TEMP_DIR", _INITIAL_TEMP_DIR)
    if cfg_temp != _INITIAL_TEMP_DIR:
        return str(cfg_temp)
    d = _dev_data_dir()
    if d != _INITIAL_DATA_DIR:
        return os.path.join(d, "temp_chunks")
    return str(TEMP_DIR)


def _dev_db_path() -> str:
    if DB_PATH != _INITIAL_DB_PATH:
        return str(DB_PATH)
    return str(getattr(_app_config, "DB_PATH", DB_PATH))


def _parse_allowed_disks_dev(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(x).strip() for x in parsed if str(x).strip()]
        except Exception:
            return [x.strip() for x in raw.split(",") if x.strip()]
    return []


def run_cleanup_temp_dev(max_age_hours: float = 1.0) -> dict:
    cutoff_time = time.time() - (max_age_hours * 3600)
    deleted_files = []
    freed_bytes = 0
    temp_dir = _dev_temp_dir()
    db_path = _dev_db_path()

    if os.path.exists(temp_dir):
        for root, dirs, files in os.walk(temp_dir, topdown=False):
            for f in files:
                fpath = os.path.join(root, f)
                try:
                    st = os.stat(fpath)
                    if st.st_mtime < cutoff_time:
                        fsize = st.st_size
                        os.remove(fpath)
                        deleted_files.append(f)
                        freed_bytes += fsize
                except Exception:
                    pass
            if root != temp_dir:
                try:
                    if not os.listdir(root):
                        os.rmdir(root)
                except Exception:
                    pass

    # Potongan chunk (.part) hanya berada di temp_dir; jangan traversal penuh ke storage_dir.

    try:
        with get_db(db_path) as conn:
            conn.execute("""
                UPDATE upload_sessions 
                SET status = 'failed' 
                WHERE status IN ('pending', 'uploading') 
                AND strftime('%s', 'now') - strftime('%s', created_at) > ?
            """, (int(max_age_hours * 3600),))
    except Exception:
        pass

    try:
        log_activity(
            device_id=None,
            task_id=None,
            action="TEMP_CLEANUP",
            message=f"Pembersihan temp chunk: {len(deleted_files)} berkas dihapus ({freed_bytes} bytes dibebaskan).",
            details={"deleted_count": len(deleted_files), "freed_bytes": freed_bytes}
        )
    except Exception:
        pass

    return {
        "success": True,
        "total_deleted": len(deleted_files),
        "freed_bytes": freed_bytes,
        "deleted_files": deleted_files[:100]
    }


def is_path_forbidden_dev(
    check_p: str,
    req_user: Optional[str],
    allowed_list: Optional[list] = None,
    is_admin: bool = False,
) -> bool:
    """Memeriksa apakah jalur mencoba mengakses namespace user lain atau disk tak terotorisasi (Fail-Closed)."""
    return is_storage_path_forbidden(check_p, req_user, allowed_list, is_admin=is_admin)


class ThreadedHTTPServer(ThreadingMixIn, HTTPServer):
    """Server HTTP multi-threaded untuk menangani upload chunk paralel."""
    daemon_threads = True
    allow_reuse_address = True


class NativeBackupHandler(BaseHTTPRequestHandler):
    """Request Handler standar untuk seluruh REST endpoints Native Backup."""

    def log_message(self, format, *args):
        # Format log bersih
        sys.stdout.write(f"[{datetime.now().strftime('%H:%M:%S')}] {args[0]} {args[1]}\n")

    def _send_json(self, status_code: int, data: dict):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_html(self, status_code: int, html_content: str):
        body = html_content.encode("utf-8")
        self.send_response(status_code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self, content_length: int) -> Optional[Dict[str, Any]]:
        if content_length <= 0:
            return {}
        try:
            raw = self.rfile.read(content_length).decode("utf-8")
            if not raw.strip():
                return {}
            parsed = json.loads(raw)
            if not isinstance(parsed, dict):
                self._send_json(400, {"detail": "Body JSON harus berupa objek."})
                return None
            return parsed
        except Exception:
            self._send_json(400, {"detail": "Body JSON tidak valid."})
            return None

    def _extract_token(self, qs: dict) -> str:
        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        if auth_hdr.lower().startswith("bearer "):
            return auth_hdr[7:].strip()
        return str((qs.get("token") or [""])[0] or "").strip()

    def _decode_jwt_or_401(self, qs: dict) -> Optional[Dict[str, Any]]:
        raw_token = self._extract_token(qs)
        if not raw_token:
            self._send_json(
                401,
                {"detail": "Token autentikasi tidak ditemukan. Harap sertakan Authorization: Bearer <token>."},
            )
            return None

        auth_payload = verify_access_token(raw_token)
        if auth_payload:
            return auth_payload

        if os.getenv("MYSERVER_ALLOW_DEV_TOKENS") == "1" and raw_token.startswith("auth_verified_"):
            uname = raw_token.replace("auth_verified_", "")
            return {"sub": uname, "uid": 1, "role": "admin"}

        self._send_json(401, {"detail": "Token autentikasi tidak valid atau telah kedaluwarsa."})
        return None

    def _resolve_optional_auth_payload(self, qs: dict) -> Optional[Dict[str, Any]]:
        raw_token = self._extract_token(qs)
        if not raw_token:
            return None
        auth_payload = verify_access_token(raw_token)
        if auth_payload:
            return auth_payload
        if os.getenv("MYSERVER_ALLOW_DEV_TOKENS") == "1" and raw_token.startswith("auth_verified_"):
            uname = raw_token.replace("auth_verified_", "")
            return {"sub": uname, "uid": 1, "role": "admin"}
        return None

    def _resolve_safe_storage_or_400(self, storage_dir: str, raw_path: Optional[str]) -> Optional[Tuple[str, str]]:
        try:
            return resolve_safe_storage_target(storage_dir, raw_path)
        except ValueError:
            self._send_json(400, {"detail": "Akses path di luar ruang penyimpanan yang diizinkan."})
            return None

    def _require_auth_dev(
        self,
        qs: dict,
        require_admin: bool = False,
        allow_stream_scope: bool = False,
        target_path: Optional[str] = None,
        auth_payload: Optional[Dict[str, Any]] = None,
    ) -> Optional[Tuple[str, Optional[List[str]], bool, str, Dict[str, Any]]]:
        if auth_payload is None:
            auth_payload = self._decode_jwt_or_401(qs)
            if auth_payload is None:
                return None

        db_p = _dev_db_path()
        try:
            user_rec = verify_active_jwt_user(
                auth_payload,
                allow_stream_scope=allow_stream_scope,
                target_path=target_path,
                db_path=db_p,
            )
        except Exception as exc:
            status_code = getattr(exc, "status_code", 401)
            detail = getattr(exc, "detail", "Token autentikasi tidak valid atau pengguna telah dihapus.")
            self._send_json(status_code, {"detail": detail})
            return None

        jwt_user = str(user_rec.get("username") or "").strip().lower()
        role = normalize_user_role(user_rec.get("role"))
        is_admin = bool(role in ("admin", "root") or is_admin_username(jwt_user))

        if require_admin and not is_admin:
            self._send_json(403, {"detail": "Hanya administrator yang diizinkan mengakses endpoint ini."})
            return None

        if is_admin:
            eff_user = jwt_user
            allowed_list: Optional[List[str]] = None
        else:
            eff_user = jwt_user
            allowed_list = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]"))

        return eff_user, allowed_list, is_admin, role, auth_payload

    def _assert_task_ownership_dev(
        self,
        task_id: str,
        eff_user: str,
        is_admin: bool,
        db_path: str,
    ) -> Optional[Dict[str, Any]]:
        with get_db(db_path) as conn:
            task = conn.execute("SELECT * FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not task:
            self._send_json(404, {"detail": "Tugas backup terkait tidak ditemukan"})
            return None
        t_dict = dict(task)
        owner = str(t_dict.get("username") or "").strip().lower()
        if not is_admin and owner != eff_user:
            self._send_json(403, {"detail": "Tidak diizinkan mengakses tugas backup milik pengguna lain."})
            return None
        return t_dict

    def _serve_explorer_html(self):
        template_paths = [
            os.path.join(BASE_DIR, "app", "templates", "explorer.html"),
            os.path.join(BASE_DIR, "app", "routers", "templates", "explorer.html"),
            os.path.join(_dev_data_dir(), "templates", "explorer.html"),
        ]
        html_content = None
        for p in template_paths:
            if os.path.exists(p):
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        html_content = f.read()
                    break
                except Exception:
                    pass
        if not html_content:
            html_content = "<html><body><h3>MyServer Explorer: template not found</h3></body></html>"
        self._send_html(200, html_content)

    def _serve_static_bundle_dev(self, subdir: str, raw_asset_path: str):
        """Menyajikan aset statis self-hosted dengan MIME eksplisit & proteksi traversal."""
        try:
            candidate, media_type = resolve_static_bundle_asset(subdir, raw_asset_path)
        except PermissionError as exc:
            self._send_json(403, {"detail": str(exc)})
            return
        except FileNotFoundError as exc:
            self._send_json(404, {"detail": str(exc)})
            return
        file_size = os.path.getsize(candidate)
        self.send_response(200)
        self.send_header("Content-Type", media_type)
        self.send_header("Content-Length", str(file_size))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "public, max-age=86400")
        self.end_headers()
        with open(candidate, "rb") as f:
            shutil.copyfileobj(f, self.wfile, length=65536)

    def _serve_file_with_range_dev(self, target_file: str, mime_type: str, sec_headers: Dict[str, str]):
        """Menyajikan berkas streaming dengan paritas RFC 9110 Range (206/416/200) bersama FastAPI."""
        file_size = os.path.getsize(target_file)
        range_header = self.headers.get("Range")
        if range_header:
            kind, bounds = _parse_single_byte_range(range_header, file_size)
            if kind == "unsatisfiable":
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{file_size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Type", mime_type)
                self.send_header("Content-Length", "0")
                for hk, hv in sec_headers.items():
                    self.send_header(hk, hv)
                self.end_headers()
                return
            if kind == "ok" and bounds is not None:
                start, end = bounds
                content_length = end - start + 1
                self.send_response(206)
                self.send_header("Content-Type", mime_type)
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(content_length))
                for hk, hv in sec_headers.items():
                    self.send_header(hk, hv)
                self.end_headers()
                with open(target_file, "rb") as f:
                    f.seek(start)
                    remaining = content_length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
                return

        self.send_response(200)
        self.send_header("Content-Type", mime_type)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(file_size))
        for hk, hv in sec_headers.items():
            self.send_header(hk, hv)
        self.end_headers()
        with open(target_file, "rb") as f:
            shutil.copyfileobj(f, self.wfile, length=65536)

    def do_OPTIONS(self):
        """Dukungan CORS pre-flight."""
        self.send_response(200)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "*")
        self.end_headers()

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query)
        storage_dir = _dev_storage_dir()
        data_dir = _dev_data_dir()
        db_path = _dev_db_path()

        if path in ("", "/api/v1/storage/explorer"):
            self._serve_explorer_html()
            return

        if path.startswith("/static/pdfjs/"):
            self._serve_static_bundle_dev("pdfjs", urllib.parse.unquote(path[len("/static/pdfjs/"):]))
            return

        if path.startswith("/static/vendor/"):
            self._serve_static_bundle_dev("vendor", urllib.parse.unquote(path[len("/static/vendor/"):]))
            return

        if path.startswith("/static/icons/"):
            self._serve_static_bundle_dev("icons", urllib.parse.unquote(path[len("/static/icons/"):]))
            return

        if path == "/manifest.webmanifest":
            body = json.dumps(build_pwa_manifest()).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/manifest+json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/sw.js":
            ver = str(getattr(_app_config, "SERVER_VERSION", SERVER_VERSION))
            body = build_service_worker_js(ver).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/javascript; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Service-Worker-Allowed", "/")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.end_headers()
            self.wfile.write(body)
            return

        if path in ("/health", "/api/v1/health"):
            self._send_json(200, {
                "status": "ok",
                "app": "MyServer Native Backend (Standalone)",
                "version": SERVER_VERSION,
                "timestamp": datetime.now().isoformat(),
                "boot_id": get_process_boot_id()
            })
            return

        if path == "/api/v1/dashboard/summary":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, role, _ = auth_ctx
            summary_payload = build_dashboard_summary(
                current_user={
                    "username": eff_user,
                    "role": "admin" if is_admin else role,
                    "allowed_disks": allowed_list or [],
                },
                storage_dir=storage_dir,
                db_path=db_path,
                started_at=_DEV_SERVER_STARTED_AT,
            )
            self._send_json(200, summary_payload)
            return

        if path == "/api/v1/auth/bootstrap-status":
            self._send_json(200, {
                "needs_bootstrap": not has_password_configured_users(db_path),
                "total_users": len(list_all_users(db_path)),
            })
            return

        if path == "/api/v1/auth/me":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, role, auth_payload = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            if user_rec and is_admin_username(eff_user) and normalize_user_role(user_rec.get("role")) not in ("admin", "root"):
                update_user_role(int(user_rec["id"]), "admin", db_path=db_path)
            eff_role = "admin" if is_admin else role
            parsed_allowed = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]") if user_rec else "[]")
            has_avatar, avatar_url = _dev_avatar_meta(user_rec)
            self._send_json(200, {
                "status": "ok",
                "username": eff_user,
                "user_id": (user_rec.get("id") if user_rec else None) or auth_payload.get("uid"),
                "role": eff_role,
                "is_admin": is_admin,
                "allowed_disks": parsed_allowed,
                "has_avatar": has_avatar,
                "avatar_url": avatar_url,
            })
            return

        if path == "/api/v1/auth/me/workspace-prefs":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            uid = user_rec.get("id") if user_rec else None
            if uid is None:
                self._send_json(401, {"detail": "Akun pengguna tidak ditemukan."})
                return
            uid_int = int(uid)
            recent_raw = get_user_preference(uid_int, "recent_files", "[]", db_path=db_path)
            fav_raw = get_user_preference(uid_int, "favorite_folders", "[]", db_path=db_path)
            layout_raw = get_user_preference(uid_int, "dashboard_layout", "", db_path=db_path)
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
            self._send_json(200, {
                "status": "ok",
                "recent_files": recent_list,
                "favorite_folders": fav_list,
                "dashboard_layout": layout_out,
            })
            return

        if path == "/api/v1/auth/users":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            users = list_all_users(db_path)
            items = [
                {
                    "id": u["id"],
                    "username": u["username"],
                    "role": normalize_user_role(u.get("role")),
                    "allowed_disks": u["allowed_disks"],
                    "created_at": str(u.get("created_at") or ""),
                }
                for u in users
            ]
            self._send_json(200, {"users": items, "total": len(items)})
            return

        if path == "/api/v1/smb/status":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            st = get_smb_status(db_path=db_path, storage_dir=storage_dir)
            self._send_json(200, st)
            return

        if path == "/api/v1/smb/shares":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, role, _ = auth_ctx
            shares_raw = get_smb_shares_for_user(
                eff_user,
                role=role,
                allowed_disks=allowed_list,
                storage_dir=storage_dir,
            )
            st = get_smb_status(db_path=db_path, storage_dir=storage_dir)
            self._send_json(200, {
                "mode": st["mode"],
                "shares": shares_raw,
                "username": eff_user,
                "is_admin": is_admin,
            })
            return

        # --- Managed VMs REST Endpoints (v1.2.0) ---
        if path == "/api/v1/vms":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            vms = [{k: v for k, v in item.items() if k != "_db_snapshot"} for item in get_all_managed_vms()]
            self._send_json(200, {
                "vms": vms,
                "server_time": datetime.now().isoformat()
            })
            return

        if path.startswith("/api/v1/vms/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            vm_id = path.split("/api/v1/vms/")[1].strip("/")
            vm = get_managed_vm(vm_id)
            if vm:
                vm.pop("_db_snapshot", None)
                self._send_json(200, vm)
            else:
                self._send_json(404, {"error": f"Virtual Machine '{vm_id}' tidak ditemukan"})
            return

        if path == "/api/v1/system/info":
            total, used, free = _get_cached_disk_usage(storage_dir)
            percent = (used / total * 100.0) if total > 0 else 0.0
            with get_db(db_path) as conn:
                dev_c = conn.execute("SELECT COUNT(*) AS c FROM devices").fetchone()["c"]
                task_c = conn.execute("SELECT COUNT(*) AS c FROM backup_tasks").fetchone()["c"]
                file_c = conn.execute("SELECT COUNT(*) AS c FROM files WHERE status = 'active'").fetchone()["c"]
                byte_c = conn.execute("SELECT COALESCE(SUM(file_size), 0) AS s FROM files WHERE status = 'active'").fetchone()["s"]

            self._send_json(200, {
                "version": SERVER_VERSION,
                "hostname": socket.gethostname(),
                "storage": {
                    "total_bytes": total,
                    "used_bytes": used,
                    "free_bytes": free,
                    "percent_used": round(percent, 2)
                },
                "total_devices": dev_c,
                "total_tasks": task_c,
                "total_backed_up_files": file_c,
                "total_backed_up_bytes": byte_c
            })
            return

        if path == "/api/v1/devices":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            caller_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = int(caller_rec["id"]) if caller_rec else -1
            req_user = str(qs.get("username", [""])[0] or "").strip()
            try:
                from app.database import deduplicate_devices_by_ip
                deduplicate_devices_by_ip(db_path)
            except Exception:
                pass
            with get_db(db_path) as conn:
                if not is_admin:
                    rows = conn.execute(
                        "SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name FROM devices d INNER JOIN users u ON d.user_id = u.id WHERE d.user_id = ? ORDER BY d.last_seen DESC",
                        (caller_uid,),
                    ).fetchall()
                elif req_user:
                    rows = conn.execute(
                        "SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name FROM devices d INNER JOIN users u ON d.user_id = u.id WHERE LOWER(u.username) = LOWER(?) ORDER BY d.last_seen DESC",
                        (req_user,),
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name FROM devices d INNER JOIN users u ON d.user_id = u.id ORDER BY d.last_seen DESC"
                    ).fetchall()
                from app.database import _parse_known_ips, _parse_channels
                out_devs = []
                for r in rows:
                    item = dict(r)
                    item["known_ips"] = _parse_known_ips(item.get("known_ips"))
                    item["channels"] = _parse_channels(item.get("channels"))
                    out_devs.append(item)
                self._send_json(200, out_devs)
            return

        if path == "/api/v1/tasks":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            dev_id = qs.get("device_id", [None])[0]
            req_user = str(qs.get("username", [""])[0] or "").strip()
            with get_db(db_path) as conn:
                if not is_admin:
                    if dev_id:
                        rows = conn.execute("SELECT * FROM backup_tasks WHERE device_id = ? AND LOWER(username) = LOWER(?) ORDER BY created_at DESC", (dev_id, eff_user)).fetchall()
                    else:
                        rows = conn.execute("SELECT * FROM backup_tasks WHERE LOWER(username) = LOWER(?) ORDER BY created_at DESC", (eff_user,)).fetchall()
                elif req_user and dev_id:
                    rows = conn.execute("SELECT * FROM backup_tasks WHERE device_id = ? AND LOWER(username) = LOWER(?) ORDER BY created_at DESC", (dev_id, req_user)).fetchall()
                elif req_user:
                    rows = conn.execute("SELECT * FROM backup_tasks WHERE LOWER(username) = LOWER(?) ORDER BY created_at DESC", (req_user,)).fetchall()
                elif dev_id:
                    rows = conn.execute("SELECT * FROM backup_tasks WHERE device_id = ? ORDER BY created_at DESC", (dev_id,)).fetchall()
                else:
                    rows = conn.execute("SELECT * FROM backup_tasks ORDER BY created_at DESC").fetchall()
                self._send_json(200, [dict(r) for r in rows])
            return

        if path.startswith("/api/v1/tasks/"):
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            task_id = path[len("/api/v1/tasks/"):].strip("/")
            with get_db(db_path) as conn:
                row = conn.execute("SELECT * FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
            if not row:
                self._send_json(404, {"detail": "Tugas tidak ditemukan"})
                return
            row_dict = dict(row)
            if not is_admin and str(row_dict.get("username") or "").strip().lower() != eff_user:
                self._send_json(403, {"detail": "Tidak diizinkan mengakses tugas milik pengguna lain."})
                return
            self._send_json(200, row_dict)
            return

        if path == "/api/v1/backup/files":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            task_id = qs.get("task_id", [""])[0]
            if not self._assert_task_ownership_dev(task_id, eff_user, is_admin, db_path):
                return
            with get_db(db_path) as conn:
                rows = conn.execute("SELECT * FROM files WHERE task_id = ? AND status = 'active' ORDER BY relative_path ASC", (task_id,)).fetchall()
                file_items = [dict(r) for r in rows]
                total_bytes = sum(f["file_size"] for f in file_items)
                self._send_json(200, {
                    "task_id": task_id,
                    "total_files": len(file_items),
                    "total_bytes": total_bytes,
                    "files": file_items
                })
            return

        if path == "/api/v1/backup/download-file":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            file_id = qs.get("file_id", [""])[0]
            if not file_id.isdigit():
                self._send_json(400, {"detail": "file_id tidak valid"})
                return
            with get_db(db_path) as conn:
                row = conn.execute("SELECT * FROM files WHERE file_id = ?", (int(file_id),)).fetchone()
                if not row:
                    self._send_json(404, {"detail": "Berkas tidak ditemukan di katalog"})
                    return
            if not self._assert_task_ownership_dev(row["task_id"], eff_user, is_admin, db_path):
                return
            res_target = self._resolve_safe_storage_or_400(storage_dir, row["storage_path"])
            if res_target is None:
                return
            _, full_path = res_target
            if not os.path.exists(full_path):
                self._send_json(404, {"detail": "Berkas fisik hilang dari storage"})
                return

            f_size = os.path.getsize(full_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(f_size))
            self.send_header("Content-Disposition", build_content_disposition("attachment", os.path.basename(row['relative_path'])))
            self.end_headers()
            with open(full_path, "rb") as f:
                shutil.copyfileobj(f, self.wfile, length=65536)
            return

        if path == "/api/v1/storage/disks":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx

            disks = []
            os.makedirs(storage_dir, exist_ok=True)
            try:
                for entry in os.scandir(storage_dir):
                    if entry.is_dir():
                        if entry.name == ".trash":
                            continue
                        try:
                            safe_name, _ = resolve_safe_storage_target(storage_dir, entry.name)
                        except ValueError:
                            continue
                        is_accessible = True if is_admin else (not is_path_forbidden_dev(safe_name, eff_user, allowed_list, is_admin=is_admin))
                        if not is_admin and not is_accessible:
                            continue
                        total_b, used_b, free_b = _get_cached_disk_usage(entry.path)
                        disks.append({
                            "name": entry.name,
                            "relative_path": entry.name,
                            "label": entry.name,
                            "mount_point": entry.path,
                            "total_bytes": total_b,
                            "used_bytes": used_b,
                            "free_bytes": free_b,
                            "is_accessible": is_accessible
                        })
            except Exception:
                pass

            if not disks and is_admin:
                total_b, used_b, free_b = _get_cached_disk_usage(storage_dir)
                disks.append({
                    "name": "Storage",
                    "relative_path": "",
                    "label": "Storage Utama",
                    "mount_point": os.path.abspath(storage_dir),
                    "total_bytes": total_b,
                    "used_bytes": used_b,
                    "free_bytes": free_b,
                    "is_accessible": True
                })

            disks.sort(key=lambda d: d["name"].lower())
            self._send_json(200, {
                "disks": disks,
                "total_disks": len(disks),
                "username": eff_user,
                "is_admin": is_admin
            })
            return

        if path == "/api/v1/storage/browse":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            res_dir = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_dir is None:
                return
            rel_req, target_dir = res_dir

            if rel_req:
                perm = resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)
                if perm["level"] == "none":
                    self._send_json(403, {"detail": "Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi."})
                    return
                if perm["via"] == "internal_share":
                    if not os.path.exists(target_dir):
                        self._send_json(404, {"detail": "Direktori tidak ditemukan."})
                        return
                    if not os.path.isdir(target_dir):
                        self._send_json(400, {"detail": "Target adalah berkas, bukan direktori."})
                        return
                else:
                    os.makedirs(target_dir, exist_ok=True)
            else:
                if is_path_forbidden_dev(rel_req, eff_user, allowed_list, is_admin=is_admin):
                    self._send_json(403, {"detail": "Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi."})
                    return
                perm = {"level": "system_admin" if is_admin else "owner", "via": "admin" if is_admin else "disk", "grant": None, "is_share_root": False}
                os.makedirs(target_dir, exist_ok=True)

            dirs = []
            try:
                for entry in os.scandir(target_dir):
                    if entry.is_dir():
                        raw_sub = (f"{rel_req}/{entry.name}" if rel_req else entry.name).replace("\\", "/")
                        try:
                            sub_rel, _ = resolve_safe_storage_target(storage_dir, raw_sub)
                        except ValueError:
                            continue
                        if perm["via"] != "internal_share" and is_path_forbidden_dev(sub_rel, eff_user, allowed_list, is_admin=is_admin):
                            continue
                        dirs.append({
                            "name": entry.name,
                            "relative_path": sub_rel
                        })
            except Exception as e:
                self._send_json(500, {"detail": f"Gagal membaca direktori: {e}"})
                return

            dirs.sort(key=lambda x: x["name"].lower())
            parent = os.path.dirname(rel_req).replace("\\", "/") if rel_req else ""

            self._send_json(200, {
                "current_path": rel_req,
                "parent_path": parent,
                "directories": dirs
            })
            return

        if path == "/api/v1/storage/browse-files":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            res_dir = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_dir is None:
                return
            rel_req, target_dir = res_dir

            if rel_req:
                perm = resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)
                if perm["level"] == "none":
                    self._send_json(403, {"detail": "Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi."})
                    return
                if perm["via"] == "internal_share":
                    if not os.path.exists(target_dir):
                        self._send_json(404, {"detail": "Direktori tidak ditemukan."})
                        return
                    if not os.path.isdir(target_dir):
                        self._send_json(400, {"detail": "Target adalah berkas, bukan direktori."})
                        return
                else:
                    os.makedirs(target_dir, exist_ok=True)
            else:
                if is_path_forbidden_dev(rel_req, eff_user, allowed_list, is_admin=is_admin):
                    self._send_json(403, {"detail": "Tidak diizinkan mengakses direktori milik pengguna lain atau disk yang tidak diotorisasi."})
                    return
                perm = {"level": "system_admin" if is_admin else "owner", "via": "admin" if is_admin else "disk", "grant": None, "is_share_root": False}
                os.makedirs(target_dir, exist_ok=True)

            caller_uid = user_rec.get("id") if user_rec else None
            owned_children = set()
            if perm["level"] == "editor" and caller_uid is not None:
                owned_children = list_internal_owned_paths_in_dir(rel_req, int(caller_uid), db_path=db_path)

            items = []
            try:
                for entry in os.scandir(target_dir):
                    raw_sub = (f"{rel_req}/{entry.name}" if rel_req else entry.name).replace("\\", "/")
                    try:
                        sub_rel, _ = resolve_safe_storage_target(storage_dir, raw_sub)
                    except ValueError:
                        continue
                    if perm["via"] != "internal_share" and is_path_forbidden_dev(sub_rel, eff_user, allowed_list, is_admin=is_admin):
                        continue
                    try:
                        st = entry.stat()
                        is_dir = entry.is_dir()
                        size = 0 if is_dir else st.st_size
                        mtime = int(st.st_mtime)
                    except Exception:
                        is_dir = entry.is_dir()
                        size = 0
                        mtime = 0

                    ext = "" if is_dir else os.path.splitext(entry.name)[1].lower()
                    mime_type = "inode/directory" if is_dir else (mimetypes.guess_type(entry.name)[0] or "application/octet-stream")
                    if perm["level"] in ("system_admin", "owner", "administrator"):
                        can_delete = True
                    elif perm["level"] == "editor":
                        can_delete = sub_rel in owned_children
                    else:
                        can_delete = False

                    items.append({
                        "name": entry.name,
                        "relative_path": sub_rel,
                        "is_dir": is_dir,
                        "size": size,
                        "mtime": mtime,
                        "extension": ext,
                        "mime_type": mime_type,
                        "can_delete": can_delete,
                    })
            except Exception as e:
                self._send_json(500, {"detail": f"Gagal membaca direktori berkas: {e}"})
                return

            items.sort(key=lambda x: (not x["is_dir"], x["name"].lower()))
            parent = os.path.dirname(rel_req).replace("\\", "/") if rel_req else ""
            folders_count = sum(1 for x in items if x["is_dir"])
            files_count = len(items) - folders_count

            self._send_json(200, {
                "current_path": rel_req,
                "parent_path": parent,
                "items": items,
                "total_count": len(items),
                "folders_count": folders_count,
                "files_count": files_count,
                "effective_role": perm["level"],
                "is_share_root": bool(perm.get("is_share_root")),
            })
            return

        if path == "/api/v1/storage/stream":
            pre_payload = self._decode_jwt_or_401(qs)
            if pre_payload is None:
                return
            res_file = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_file is None:
                return
            rel_req, target_file = res_file
            if not rel_req:
                self._send_json(400, {"detail": "Path tidak boleh kosong"})
                return

            auth_ctx = self._require_auth_dev(
                qs,
                allow_stream_scope=True,
                target_path=rel_req,
                auth_payload=pre_payload,
            )
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)

            if resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)["level"] == "none":
                self._send_json(403, {"detail": "Tidak diizinkan mengakses berkas dari direktori terlarang."})
                return

            if not os.path.exists(target_file):
                self._send_json(404, {"detail": "Berkas tidak ditemukan"})
                return
            if os.path.isdir(target_file):
                self._send_json(400, {"detail": "Target adalah direktori, bukan berkas."})
                return

            file_size = os.path.getsize(target_file)
            mime_type, _ = mimetypes.guess_type(target_file)
            if not mime_type:
                ext = os.path.splitext(target_file)[1].lower()
                if ext in (".mkv", ".webm"):
                    mime_type = "video/webm" if ext == ".webm" else "video/x-matroska"
                elif ext in (".flac", ".m4a"):
                    mime_type = "audio/flac" if ext == ".flac" else "audio/mp4"
                else:
                    mime_type = "application/octet-stream"

            inline_flag = str(qs.get("inline", [""])[0] or "").strip().lower() in ("1", "true", "yes")
            sec_headers = build_stream_security_headers(target_file, inline=inline_flag)

            session_id = self.headers.get("X-Session-Id") or f"sess_{abs(hash(target_file))}_{int(time.time() // 60)}"
            client_ip = self.client_address[0] if self.client_address else "unknown"
            try:
                track_session(session_id, eff_user or "anonymous", rel_req, client_ip, session_type="stream")
                if not self.headers.get("Range") or self.headers.get("Range").strip().startswith("bytes=0-"):
                    log_activity(None, None, "STORAGE_STREAM", f"User '{eff_user or 'anonymous'}' memutar stream '{os.path.basename(target_file)}'", {"path": rel_req, "ip": client_ip})
            except Exception:
                pass

            self._serve_file_with_range_dev(target_file, mime_type, sec_headers)
            return

        if path == "/api/v1/storage/player":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            raw_token = self._extract_token(qs)

            res_file = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_file is None:
                return
            rel_req, target_file = res_file
            if not rel_req:
                self._send_json(400, {"detail": "Path tidak boleh kosong"})
                return

            user_rec = get_user_by_username(eff_user, db_path=db_path)
            if resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)["level"] == "none":
                self._send_json(403, {"detail": "Tidak diizinkan mengakses berkas."})
                return

            if not os.path.exists(target_file):
                self._send_json(404, {"detail": "Berkas tidak ditemukan"})
                return
            if os.path.isdir(target_file):
                self._send_json(400, {"detail": "Target adalah direktori, bukan berkas."})
                return

            filename = os.path.basename(target_file)
            stream_url = f"/api/v1/storage/stream?path={urllib.parse.quote(rel_req)}"
            download_url = f"/api/v1/storage/download?path={urllib.parse.quote(rel_req)}"
            if raw_token:
                quoted_tok = urllib.parse.quote(raw_token)
                stream_url += f"&token={quoted_tok}"
                download_url += f"&token={quoted_tok}"

            html_content = render_media_player_html(filename, rel_req, stream_url, download_url)
            self._send_html(200, html_content)
            return

        if path == "/api/v1/storage/download":
            pre_payload = self._decode_jwt_or_401(qs)
            if pre_payload is None:
                return
            res_file = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_file is None:
                return
            rel_req, target_file = res_file
            if not rel_req:
                self._send_json(400, {"detail": "Path tidak boleh kosong"})
                return

            auth_ctx = self._require_auth_dev(
                qs,
                allow_stream_scope=True,
                target_path=rel_req,
                auth_payload=pre_payload,
            )
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)

            if resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)["level"] == "none":
                self._send_json(403, {"detail": "Tidak diizinkan mengunduh berkas dari direktori terlarang."})
                return

            if not os.path.exists(target_file):
                self._send_json(404, {"detail": "Berkas tidak ditemukan"})
                return
            if os.path.isdir(target_file):
                self._send_json(400, {"detail": "Target adalah direktori, bukan berkas."})
                return

            filename = os.path.basename(target_file)
            file_size = os.path.getsize(target_file)
            mime_type, _ = mimetypes.guess_type(target_file)
            mime_type = mime_type or "application/octet-stream"

            try:
                log_activity(None, None, "STORAGE_DOWNLOAD", f"User '{eff_user or 'anonymous'}' mengunduh '{filename}'", {"path": rel_req, "size": file_size})
            except Exception:
                pass

            self.send_response(200)
            self.send_header("Content-Type", mime_type)
            self.send_header("Content-Length", str(file_size))
            self.send_header("Content-Disposition", build_content_disposition("attachment", filename))
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Accept-Ranges", "bytes")
            self.end_headers()
            with open(target_file, "rb") as f:
                shutil.copyfileobj(f, self.wfile, length=65536)
            return

        if path == "/api/v1/storage/activity-logs":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            limit = int(qs.get("limit", [50])[0])
            req_filter = qs.get("username", [None])[0]
            user_filter = req_filter if (is_admin and req_filter is not None) else (None if is_admin else eff_user)
            act_filter = qs.get("action", [None])[0]
            logs = get_activity_logs(limit=limit, username=user_filter, action=act_filter)
            self._send_json(200, {"logs": logs, "total": len(logs)})
            return

        if path == "/api/v1/storage/sessions":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            sessions = get_active_sessions()
            if not is_admin:
                sessions = [s for s in sessions if str(s.get("username") or "").strip().lower() == eff_user]
            self._send_json(200, {"sessions": sessions, "active_count": len(sessions)})
            return

        if path == "/api/v1/storage/cleanup-temp":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            max_age = float(qs.get("max_age_hours", [1.0])[0])
            res = run_cleanup_temp_dev(max_age_hours=max_age)
            invalidate_disk_usage_cache()
            self._send_json(200, res)
            return

        if path == "/api/v1/storage/gallery/config":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            valid_folders = _get_valid_gallery_folders(storage_dir, user_rec, allowed_list, is_admin, db_path)
            self._send_json(200, {
                "configured": len(valid_folders) > 0,
                "folders": valid_folders,
            })
            return

        if path == "/api/v1/storage/gallery/media":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            folder = qs.get("folder", [""])[0]
            media_type = qs.get("media_type", ["all"])[0]
            date_from = qs.get("date_from", [""])[0]
            date_to = qs.get("date_to", [""])[0]
            q_val = qs.get("q", [""])[0]
            sort = qs.get("sort", ["newest"])[0]
            fav_raw = str(qs.get("favorite_only", ["false"])[0]).strip().lower()
            favorite_only = fav_raw in ("1", "true", "yes", "on")
            try:
                limit = max(1, min(500, int(qs.get("limit", [120])[0])))
            except Exception:
                limit = 120
            try:
                offset = max(0, int(qs.get("offset", [0])[0]))
            except Exception:
                offset = 0

            valid_folders, all_items = _collect_sorted_gallery_items(
                storage_root=storage_dir,
                db_path=db_path,
                user_rec=user_rec,
                allowed_list=allowed_list,
                is_admin=is_admin,
                folder=folder,
                media_type=media_type,
                date_from=date_from,
                date_to=date_to,
                q=q_val,
                sort=sort,
                favorite_only=favorite_only,
            )
            if not valid_folders:
                self._send_json(200, {
                    "configured": False,
                    "folders": [],
                    "items": [],
                    "total": 0,
                    "has_more": False,
                })
                return
            total = len(all_items)
            sliced = all_items[offset: offset + limit]
            self._send_json(200, {
                "configured": True,
                "folders": valid_folders,
                "items": sliced,
                "total": total,
                "has_more": (offset + len(sliced)) < total,
            })
            return

        if path == "/api/v1/storage/gallery/timeline":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            fav_raw = str(qs.get("favorite_only", ["false"])[0]).strip().lower()
            payload = _build_gallery_timeline_payload(
                storage_root=storage_dir,
                db_path=db_path,
                user_rec=user_rec,
                allowed_list=allowed_list,
                is_admin=is_admin,
                folder=qs.get("folder", [""])[0],
                media_type=qs.get("media_type", ["all"])[0],
                date_from=qs.get("date_from", [""])[0],
                date_to=qs.get("date_to", [""])[0],
                q=qs.get("q", [""])[0],
                sort=qs.get("sort", ["newest"])[0],
                favorite_only=fav_raw in ("1", "true", "yes", "on"),
            )
            self._send_json(200, payload)
            return

        if path == "/api/v1/storage/gallery/memories":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            utc_raw = qs.get("utc_offset_sec", [""])[0]
            try:
                utc_off = int(utc_raw) if utc_raw != "" else None
            except Exception:
                utc_off = None
            ref_raw = str(qs.get("refresh", ["false"])[0]).strip().lower()
            payload = _build_gallery_memories_payload(
                storage_root=storage_dir,
                db_path=db_path,
                user_rec=user_rec,
                allowed_list=allowed_list,
                is_admin=is_admin,
                folder=qs.get("folder", [""])[0],
                bypass_cache=ref_raw in ("1", "true", "yes", "on"),
                local_date=qs.get("local_date", [None])[0],
                utc_offset_sec=utc_off,
            )
            self._send_json(200, payload)
            return

        if path == "/api/v1/storage/gallery/widget-mix":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            utc_raw = qs.get("utc_offset_sec", [""])[0]
            seed_raw = qs.get("seed", [""])[0]
            lim_raw = qs.get("limit", ["120"])[0]
            try:
                utc_off = int(utc_raw) if utc_raw != "" else None
            except Exception:
                utc_off = None
            try:
                seed_val = int(seed_raw) if seed_raw != "" else None
            except Exception:
                seed_val = None
            try:
                lim_val = max(10, min(200, int(lim_raw)))
            except Exception:
                lim_val = 120
            payload = _build_smart_widget_mix_payload(
                storage_root=storage_dir,
                db_path=db_path,
                user_rec=user_rec,
                allowed_list=allowed_list,
                is_admin=is_admin,
                source=qs.get("source", ["auto"])[0],
                limit=lim_val,
                local_date=qs.get("local_date", [None])[0],
                utc_offset_sec=utc_off,
                seed=seed_val,
            )
            self._send_json(200, payload)
            return

        if path == "/api/v1/storage/info":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            raw_p = qs.get("path", [""])[0]
            try:
                payload = _build_storage_info_payload(
                    storage_root=storage_dir,
                    db_path=db_path,
                    user_rec=user_rec,
                    allowed_list=allowed_list,
                    is_admin=is_admin,
                    raw_path=raw_p,
                )
            except AppHTTPException as exc:
                self._send_json(exc.status_code, {"detail": exc.detail})
                return
            self._send_json(200, payload)
            return

        if path == "/api/v1/storage/thumbnail":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            res_file = self._resolve_safe_storage_or_400(storage_dir, qs.get("path", [""])[0])
            if res_file is None:
                return
            rel_req, target_file = res_file
            size = int(qs.get("size", [256])[0])

            if not rel_req:
                self._send_json(400, {"detail": "Path tidak boleh kosong"})
                return

            user_rec = get_user_by_username(eff_user, db_path=db_path)
            if resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)["level"] == "none":
                self._send_json(403, {"detail": "Tidak diizinkan mengakses berkas."})
                return

            if not os.path.exists(target_file):
                self._send_json(404, {"detail": "Berkas tidak ditemukan"})
                return
            if os.path.isdir(target_file):
                self._send_json(400, {"detail": "Target adalah direktori, bukan berkas."})
                return

            thumb_dir = os.path.join(data_dir, ".thumbnails")
            os.makedirs(thumb_dir, exist_ok=True)
            file_mtime = int(os.path.getmtime(target_file))
            cache_key = hashlib.md5(f"{rel_req}_{file_mtime}_{size}".encode("utf-8")).hexdigest()
            cache_path = os.path.join(thumb_dir, f"{cache_key}.jpg")

            if os.path.exists(cache_path):
                f_size = os.path.getsize(cache_path)
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("Content-Length", str(f_size))
                self.end_headers()
                with open(cache_path, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, length=65536)
                return

            ext = os.path.splitext(target_file)[1].lower()
            valid_img_exts = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif"}
            if ext in valid_img_exts:
                try:
                    from PIL import Image, ImageOps
                    with Image.open(target_file) as im:
                        im = ImageOps.exif_transpose(im)
                        im.thumbnail((size, size))
                        if im.mode in ("RGBA", "P"):
                            im = im.convert("RGB")
                        im.save(cache_path, format="JPEG", quality=85)
                    f_size = os.path.getsize(cache_path)
                    self.send_response(200)
                    self.send_header("Content-Type", "image/jpeg")
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Length", str(f_size))
                    self.end_headers()
                    with open(cache_path, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, length=65536)
                    return
                except Exception:
                    mime_type = mimetypes.guess_type(target_file)[0] or "application/octet-stream"
                    f_size = os.path.getsize(target_file)
                    self.send_response(200)
                    self.send_header("Content-Type", mime_type)
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Content-Length", str(f_size))
                    self.end_headers()
                    with open(target_file, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, length=65536)
                    return
            else:
                self._send_json(415, {"detail": f"Pembuatan thumbnail tidak didukung untuk tipe berkas {ext}"})
                return

        if path == "/api/v1/storage/shares":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            inc_rev = str(qs.get("include_revoked", ["false"])[0] or "false").strip().lower() in ("1", "true", "yes")
            if is_admin:
                shares = list_public_shares(
                    owner_username=eff_user,
                    is_admin=True,
                    include_revoked=inc_rev,
                    db_path=db_path,
                )
            else:
                user_rec = get_user_by_username(eff_user, db_path=db_path)
                all_shares = list_public_shares(
                    owner_username=None,
                    is_admin=True,
                    include_revoked=inc_rev,
                    db_path=db_path,
                )
                shares = []
                for s in all_shares:
                    if str(s.get("owner_username") or "").strip().lower() == eff_user.lower():
                        shares.append(s)
                        continue
                    s_perm = resolve_effective_path_permission(
                        str(s.get("target_path") or ""),
                        user_rec,
                        allowed_list,
                        is_admin=False,
                        db_path=db_path,
                    )
                    if s_perm["level"] == "administrator":
                        shares.append(s)
            self._send_json(200, {
                "shares": shares,
                "total": len(shares),
                "public_base_url": get_public_base_url(db_path=db_path),
                "username": eff_user,
                "is_admin": is_admin,
            })
            return

        if path == "/api/v1/storage/share-accounts":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, _, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = user_rec.get("id") if user_rec else None
            accounts = list_share_account_candidates(exclude_user_id=caller_uid, db_path=db_path)
            self._send_json(200, {"accounts": accounts})
            return

        if path == "/api/v1/storage/shared-with-me":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, _, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = user_rec.get("id") if user_rec else None
            if caller_uid is None:
                self._send_json(200, {"items": [], "total": 0})
                return
            grants = list_internal_shares_for_grantee(int(caller_uid), db_path=db_path)
            items = []
            for g in grants:
                tp = str(g.get("target_path") or "").strip().replace("\\", "/").strip("/")
                if not tp:
                    continue
                try:
                    canonical_rel, target_abs = resolve_safe_storage_target(storage_dir, tp)
                except ValueError:
                    continue
                if not os.path.exists(target_abs):
                    continue
                perm = resolve_effective_path_permission(
                    canonical_rel,
                    user_rec,
                    allowed_list,
                    is_admin=False,
                    db_path=db_path,
                )
                if perm["level"] == "none":
                    continue
                items.append({
                    "id": int(g["id"]),
                    "target_path": canonical_rel,
                    "name": os.path.basename(canonical_rel) or canonical_rel,
                    "is_dir": bool(os.path.isdir(target_abs)),
                    "role": str(perm["level"] if perm["via"] == "internal_share" else g["role"]),
                    "owner_username": str(g.get("owner_username") or ""),
                    "exists": True,
                    "created_at": str(g.get("created_at") or ""),
                    "updated_at": str(g.get("updated_at") or ""),
                })
            self._send_json(200, {"items": items, "total": len(items)})
            return

        if path == "/api/v1/storage/account-shares":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            res_target = self._resolve_safe_storage_or_400(storage_dir, qs.get("target_path", [""])[0])
            if res_target is None:
                return
            canonical_rel, _ = res_target
            if not canonical_rel:
                self._send_json(400, {"detail": "target_path tidak boleh kosong."})
                return
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] not in ("system_admin", "owner", "administrator"):
                self._send_json(403, {"detail": "Tidak diizinkan mengelola berbagi internal untuk jalur ini."})
                return
            shares = list_internal_shares_for_path(canonical_rel, db_path=db_path)
            self._send_json(200, {"shares": shares, "total": len(shares), "caller_role": perm["level"]})
            return

        if path.startswith("/s/"):
            token = path[len("/s/"):].strip("/")
            share = get_public_share(token, db_path=db_path, include_secret=False)
            if not share:
                self._send_html(
                    404,
                    render_public_share_viewer_html(
                        None,
                        status_code=404,
                        error_title="Tautan Tidak Ditemukan",
                        error_message="Tautan berbagi publik yang Anda akses tidak ditemukan atau tidak valid.",
                    ),
                )
                return
            owner_username = str(share.get("owner_username") or "").strip()
            owner_missing = bool(owner_username and get_user_by_username(owner_username, db_path=db_path) is None)
            if share.get("revoked") or share.get("is_expired") or share.get("status") != "active" or owner_missing:
                self._send_html(
                    410,
                    render_public_share_viewer_html(
                        share,
                        status_code=410,
                        error_title="Tautan Kedaluwarsa",
                        error_message="Tautan berbagi publik ini telah melewati masa berlaku atau dicabut oleh pemiliknya.",
                    ),
                )
                return
            html_body = render_public_share_viewer_html(share, status_code=200)
            if share.get("role") == "editor" and bool(share.get("is_dir")):
                if not extract_uploader_sid(cookie_header=self.headers.get("Cookie")):
                    _, uploader_cookie_val = issue_uploader_sid()
                    encoded = html_body.encode("utf-8")
                    self.send_response(200)
                    self.send_header("Content-Type", "text/html; charset=utf-8")
                    self.send_header("Content-Length", str(len(encoded)))
                    self.send_header(
                        "Set-Cookie",
                        f"{UPLOADER_COOKIE_NAME}={uploader_cookie_val}; Path=/; HttpOnly; SameSite=Lax; Max-Age={UPLOADER_COOKIE_TTL_SECONDS}",
                    )
                    self.end_headers()
                    self.wfile.write(encoded)
                    return
            self._send_html(200, html_body)
            return

        if path.startswith("/api/v1/share/"):
            tail = path[len("/api/v1/share/"):].strip("/")
            if "/" in tail:
                token, action = tail.split("/", 1)
                action = action.strip("/")
            else:
                token, action = tail, ""

            if action in ("meta", "stream", "download"):
                try:
                    share = load_active_share_or_raise(token, db_path=db_path, include_secret=True)
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 404),
                        {"detail": getattr(exc, "detail", "Tautan berbagi tidak valid.")},
                    )
                    return

                subpath = str(qs.get("subpath", [""])[0] or "")
                query_tok = str((qs.get("access_token") or qs.get("share_token") or [""])[0] or "")
                hdr_tok = self.headers.get("X-Share-Auth")
                cookie_hdr = self.headers.get("Cookie")
                unlocked = is_share_request_unlocked(
                    share,
                    query_token=query_tok,
                    header_token=hdr_tok,
                    cookie_header=cookie_hdr,
                )

                if action == "meta":
                    try:
                        uploader_sid = extract_uploader_sid(cookie_header=cookie_hdr)
                        meta_payload = build_share_meta_payload(
                            storage_root=storage_dir,
                            share=share,
                            subpath=subpath,
                            unlocked=unlocked,
                            db_path=db_path,
                            uploader_sid=uploader_sid,
                        )
                        self._send_json(200, meta_payload)
                    except Exception as exc:
                        self._send_json(
                            getattr(exc, "status_code", 400),
                            {"detail": getattr(exc, "detail", str(exc))},
                        )
                    return

                if not unlocked:
                    self._send_json(401, {"detail": "Tautan ini dilindungi kata sandi."})
                    return

                try:
                    _, share_root_abs = resolve_safe_storage_target(storage_dir, share["target_path"])
                    target_rel, target_abs, clean_sub = resolve_share_subpath_target(
                        storage_root=storage_dir,
                        share=share,
                        subpath=subpath,
                        db_path=db_path,
                    )
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 400),
                        {"detail": getattr(exc, "detail", str(exc))},
                    )
                    return

                if action == "stream":
                    if os.path.isdir(target_abs):
                        self._send_json(400, {"detail": "Target adalah direktori, bukan berkas."})
                        return

                    file_size = os.path.getsize(target_abs)
                    mime_type, _ = mimetypes.guess_type(target_abs)
                    if not mime_type:
                        ext = os.path.splitext(target_abs)[1].lower()
                        if ext in (".mkv", ".webm"):
                            mime_type = "video/webm" if ext == ".webm" else "video/x-matroska"
                        elif ext in (".flac", ".m4a"):
                            mime_type = "audio/flac" if ext == ".flac" else "audio/mp4"
                        else:
                            mime_type = "application/octet-stream"

                    inline_flag = str(qs.get("inline", [""])[0] or "").strip().lower() in ("1", "true", "yes")
                    sec_headers = build_stream_security_headers(target_abs, inline=inline_flag)
                    self._serve_file_with_range_dev(target_abs, mime_type, sec_headers)
                    return

                if action == "download":
                    increment_share_download_count(share["token"], db_path=db_path)
                    try:
                        log_activity(
                            None,
                            None,
                            "PUBLIC_SHARE_DOWNLOAD",
                            f"Unduhan publik pada tautan '{share['token']}' ({target_rel})",
                            {"token": share["token"], "path": target_rel, "subpath": clean_sub},
                            db_path=db_path,
                        )
                    except Exception:
                        pass

                    if os.path.isdir(target_abs):
                        archive_base = (
                            os.path.basename(target_abs)
                            if clean_sub
                            else (share.get("label") or os.path.basename(target_abs))
                        )
                        safe_zip_name = (
                            os.path.basename(str(archive_base or "shared_folder").strip())
                            .replace('"', "_")
                            .replace("\r", "")
                            .replace("\n", "")
                        )
                        if not safe_zip_name.lower().endswith(".zip"):
                            safe_zip_name = f"{safe_zip_name}.zip"
                        spooled, total_zip_bytes = stream_directory_as_zip_file(
                            share_root_abs=share_root_abs,
                            target_dir_abs=target_abs,
                            archive_root_name=os.path.splitext(safe_zip_name)[0],
                        )
                        try:
                            self.send_response(200)
                            self.send_header("Content-Type", "application/zip")
                            self.send_header("Content-Length", str(total_zip_bytes))
                            self.send_header("Content-Disposition", build_content_disposition("attachment", safe_zip_name))
                            self.send_header("X-Content-Type-Options", "nosniff")
                            self.end_headers()
                            shutil.copyfileobj(spooled, self.wfile, length=65536)
                        finally:
                            try:
                                spooled.close()
                            except Exception:
                                pass
                        return

                    filename = os.path.basename(target_abs)
                    file_size = os.path.getsize(target_abs)
                    mime_type = mimetypes.guess_type(target_abs)[0] or "application/octet-stream"
                    self.send_response(200)
                    self.send_header("Content-Type", mime_type)
                    self.send_header("Content-Length", str(file_size))
                    self.send_header("Content-Disposition", build_content_disposition("attachment", filename))
                    self.send_header("X-Content-Type-Options", "nosniff")
                    self.send_header("Accept-Ranges", "bytes")
                    self.end_headers()
                    with open(target_abs, "rb") as f:
                        shutil.copyfileobj(f, self.wfile, length=65536)
                    return

        if path == "/api/v1/events/stream":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            sub_id = uuid.uuid4().hex[:12]
            q: queue.Queue = queue.Queue(maxsize=64)
            subscribe_realtime_events(sub_id, q)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-cache")
            self.send_header("X-Accel-Buffering", "no")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                hello = f"event: connected\ndata: {json.dumps({'version': SERVER_VERSION, 'ts': int(time.time())})}\n\n"
                self.wfile.write(hello.encode("utf-8"))
                self.wfile.flush()
                while True:
                    try:
                        evt = q.get(timeout=15.0)
                        evt_name = str(evt.get("type") or "update")
                        chunk = f"event: {evt_name}\ndata: {json.dumps(evt)}\n\n"
                        self.wfile.write(chunk.encode("utf-8"))
                        self.wfile.flush()
                    except queue.Empty:
                        keepalive = f": keepalive {int(time.time())}\n\n"
                        self.wfile.write(keepalive.encode("utf-8"))
                        self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
            finally:
                unsubscribe_realtime_events(sub_id)
            return

        self._send_json(404, {"detail": f"Endpoint GET {path} tidak ditemukan"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        path = parsed.path.rstrip("/")
        content_type = self.headers.get("Content-Type", "")
        content_length = int(self.headers.get("Content-Length", 0))
        storage_dir = _dev_storage_dir()
        data_dir = _dev_data_dir()
        temp_dir = _dev_temp_dir()
        db_path = _dev_db_path()

        # --- Managed VMs REST Endpoints (v1.2.0) ---
        if path == "/api/v1/vms":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            try:
                payload = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length > 0 else {}
            except Exception:
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            if not payload.get("id"):
                self._send_json(400, {"error": "Field 'id' wajib diisi"})
                return
            payload.pop("_db_snapshot", None)
            saved = upsert_managed_vm(payload)
            if not saved:
                self._send_json(409, {"error": f"Virtual Machine '{payload.get('id')}' baru saja dihapus (tombstone aktif)"})
                return
            if isinstance(saved, dict):
                saved.pop("_db_snapshot", None)
            self._send_json(201, saved)
            return

        if path.startswith("/api/v1/vms/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            sub = path.split("/api/v1/vms/")[1].strip("/")
            if "/" in sub:
                vm_id, action = sub.split("/", 1)
                vm = get_managed_vm(vm_id)
                if not vm:
                    self._send_json(404, {"error": f"Virtual Machine '{vm_id}' tidak ditemukan"})
                    return
                if action == "wake":
                    update_vm_runtime_and_status(vm_id, status="running")
                    self._send_json(200, {"status": "ok", "action": "wake", "vm_id": vm_id, "message": "Sinyal wake berhasil dikirim."})
                    return
                elif action == "sleep":
                    update_vm_runtime_and_status(vm_id, status="sleeping")
                    self._send_json(200, {"status": "ok", "action": "sleep", "vm_id": vm_id, "message": "Sinyal sleep berhasil dikirim."})
                    return
                elif action == "smart-reset":
                    update_vm_runtime_and_status(vm_id, status="running", runtime_minutes=0)
                    self._send_json(200, {"status": "ok", "action": "smart_reset", "vm_id": vm_id, "message": "Smart reset runtime 8h berhasil."})
                    return
            self._send_json(400, {"error": "Aksi VM tidak valid"})
            return

        if path in ("/api/v1/auth/verify", "/api/v1/auth/login-app"):
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            raw_username = str(payload.get("username") or "").strip()
            if not raw_username:
                self._send_json(400, {"detail": "Username tidak boleh kosong"})
                return
            username = raw_username.lower()
            req_password = payload.get("password")
            zimaos_token = payload.get("zimaos_token")

            user_rec = get_user_by_username(username, db_path=db_path)
            role = "user"
            allowed_disks: List[str] = []

            if user_rec and user_rec.get("password_hash"):
                if req_password and verify_password(req_password, user_rec["password_hash"]):
                    role = normalize_user_role(user_rec.get("role"))
                    allowed_disks = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]"))
                else:
                    self._send_json(401, {"detail": "Nama pengguna atau kata sandi tidak valid."})
                    return
            else:
                if req_password:
                    is_valid, err_msg, _ = verify_with_zimaos(username, req_password)
                    if not is_valid:
                        self._send_json(401, {"detail": err_msg or "Nama pengguna atau kata sandi tidak valid."})
                        return
                    if is_admin_username(username):
                        role = "admin"
                elif zimaos_token:
                    z_ok, z_user = verify_zimaos_token(zimaos_token)
                    if not z_ok or not z_user or z_user.strip().lower() != username:
                        self._send_json(401, {"detail": "Token ZimaOS tidak valid atau tidak sesuai dengan akun yang diminta."})
                        return
                    if is_admin_username(username):
                        role = "admin"
                else:
                    self._send_json(401, {"detail": "Kata sandi atau token autentikasi wajib diisi."})
                    return

            eff_default_role = "admin" if is_admin_username(username) else "user"
            user_id = user_rec["id"] if user_rec else get_or_create_user(username, db_path=db_path, default_role=eff_default_role)
            if user_rec and not user_rec.get("password_hash"):
                db_role = normalize_user_role(user_rec.get("role"))
                if is_admin_username(username) and db_role != "admin":
                    update_user_role(user_rec["id"], "admin", db_path=db_path)
                    role = "admin"
                elif user_rec.get("role"):
                    role = "admin" if (db_role in ("admin", "root") or is_admin_username(username)) else db_role
                allowed_disks = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]"))
            elif user_rec and is_admin_username(username) and role not in ("admin", "root"):
                update_user_role(user_rec["id"], "admin", db_path=db_path)
                role = "admin"

            if req_password:
                try:
                    is_new_user = user_rec is None
                    existing_enc = user_rec.get("smb_password_enc", "") if user_rec else ""
                    pw_changed = (not existing_enc) or (decrypt_smb_password(existing_enc) != req_password)
                    conf_missing = not os.path.isfile(get_samba_paths()["conf"])
                    if pw_changed:
                        update_user_smb_password(username, req_password, db_path=db_path)
                    if is_new_user or pw_changed:
                        sync_unix_and_samba_user(username, password=req_password, uid_hint=user_id, db_path=db_path)
                    if is_new_user or pw_changed or conf_missing:
                        sync_samba_configuration(storage_dir=storage_dir, db_path=db_path, force_reload=False)
                except Exception:
                    pass

            set_system_setting("bootstrap_locked", "1", db_path=db_path)
            latest_rec = get_user_by_id(user_id, db_path=db_path) or user_rec or {}
            token_ver = int(latest_rec.get("token_version") or 1)
            token = create_access_token(username, user_id, role=role, token_version=token_ver)
            refresh_tok = create_refresh_token(username, user_id, role=role, token_version=token_ver)
            try:
                log_activity(
                    device_id=None,
                    task_id=None,
                    action="USER_AUTHENTICATED",
                    message=f"Pengguna '{username}' (role: {role}) berhasil diautentikasi.",
                    details={"user_id": user_id, "role": role},
                )
            except Exception:
                pass
            has_avatar, avatar_url = _dev_avatar_meta(latest_rec)
            self._send_json(200, {
                "success": True,
                "access_token": token,
                "refresh_token": refresh_tok,
                "token_type": "bearer",
                "user_id": user_id,
                "username": username,
                "expires_in_hours": JWT_EXPIRE_HOURS,
                "role": role,
                "allowed_disks": allowed_disks,
                "has_avatar": has_avatar,
                "avatar_url": avatar_url,
            })
            return

        if path == "/api/v1/auth/refresh":
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            ref_payload = verify_refresh_token(str(payload.get("refresh_token") or ""))
            if not ref_payload:
                self._send_json(401, {"detail": "Refresh token tidak valid atau telah kedaluwarsa."})
                return
            sub = str(ref_payload.get("sub") or "").strip().lower()
            user_rec = get_user_by_username(sub, db_path=db_path) if sub else None
            if not user_rec or int(ref_payload.get("uid") or -1) != int(user_rec["id"]):
                self._send_json(401, {"detail": "Akun pengguna tidak lagi valid."})
                return
            raw_tv = ref_payload.get("tv")
            try:
                token_tv = int(raw_tv) if raw_tv is not None else 1
            except (TypeError, ValueError):
                token_tv = -1
            if token_tv != int(user_rec.get("token_version") or 1):
                self._send_json(401, {"detail": "Sesi refresh token telah dicabut."})
                return
            db_role = normalize_user_role(user_rec.get("role"))
            if is_admin_username(sub) and db_role not in ("admin", "root"):
                update_user_role(int(user_rec["id"]), "admin", db_path=db_path)
            role = "admin" if (db_role in ("admin", "root") or is_admin_username(sub)) else db_role
            allowed_disks = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]"))
            tv = int(user_rec.get("token_version") or 1)
            has_avatar, avatar_url = _dev_avatar_meta(user_rec)
            self._send_json(200, {
                "success": True,
                "access_token": create_access_token(sub, int(user_rec["id"]), role=role, token_version=tv),
                "refresh_token": create_refresh_token(sub, int(user_rec["id"]), role=role, token_version=tv),
                "token_type": "bearer",
                "user_id": int(user_rec["id"]),
                "username": sub,
                "expires_in_hours": JWT_EXPIRE_HOURS,
                "role": role,
                "allowed_disks": allowed_disks,
                "has_avatar": has_avatar,
                "avatar_url": avatar_url,
            })
            return

        if path == "/api/v1/auth/logout-all":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user = auth_ctx[0]
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            if not user_rec:
                self._send_json(401, {"detail": "Akun pengguna tidak lagi valid."})
                return
            new_ver = bump_user_token_version(int(user_rec["id"]), db_path=db_path)
            self._send_json(200, {"status": "ok", "token_version": new_ver, "message": "Seluruh sesi aktif telah dicabut."})
            return

        if path == "/api/v1/auth/stream-token":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, auth_payload = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            res_file = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_file is None:
                return
            canonical_rel, _ = res_file
            if not canonical_rel:
                self._send_json(400, {"detail": "Path berkas tidak boleh kosong."})
                return
            if is_path_forbidden_dev(canonical_rel, eff_user, allowed_list, is_admin=is_admin):
                self._send_json(403, {"detail": "Tidak diizinkan membuat token stream untuk direktori terlarang."})
                return
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            uid_val = int(user_rec["id"]) if user_rec else int(auth_payload.get("uid") or 0)
            ttl_sec = 300
            stream_tok = create_stream_token(
                username=eff_user,
                user_id=uid_val,
                path=canonical_rel,
                ttl_seconds=ttl_sec,
            )
            self._send_json(200, {
                "stream_token": stream_tok,
                "token_type": "bearer",
                "scope": "stream",
                "path": canonical_rel,
                "expires_in_seconds": ttl_sec,
            })
            return

        if path == "/api/v1/auth/bootstrap":
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            with _BOOTSTRAP_LOCK:
                if has_password_configured_users(db_path):
                    self._send_json(403, {"detail": "Bootstrap admin sudah terkunci karena akun telah terdaftar."})
                    return
                try:
                    u_clean = validate_smb_username(payload.get("username") or "")
                except ValueError as exc:
                    self._send_json(400, {"detail": str(exc)})
                    return
                password = payload.get("password") or ""
                if len(password) < 4:
                    self._send_json(400, {"detail": "Kata sandi admin minimal 4 karakter."})
                    return
                created = create_or_update_user(
                    username=u_clean,
                    password=password,
                    role="admin",
                    allowed_disks=[],
                    db_path=db_path,
                )
                set_system_setting("bootstrap_locked", "1", db_path=db_path)
                try:
                    sync_unix_and_samba_user(u_clean, password=password, uid_hint=created["id"], db_path=db_path)
                    sync_samba_configuration(storage_dir=storage_dir, db_path=db_path)
                except Exception:
                    pass

            latest_rec = get_user_by_id(created["id"], db_path=db_path) or created
            token_ver = int(latest_rec.get("token_version") or 1)
            token = create_access_token(u_clean, created["id"], role="admin", token_version=token_ver)
            refresh_tok = create_refresh_token(u_clean, created["id"], role="admin", token_version=token_ver)
            try:
                log_activity(
                    device_id=None,
                    task_id=None,
                    action="ADMIN_BOOTSTRAPPED",
                    message=f"Akun administrator pertama '{u_clean}' berhasil dibuat via bootstrap.",
                    details={"user_id": created["id"], "role": "admin"},
                )
            except Exception:
                pass
            self._send_json(200, {
                "success": True,
                "access_token": token,
                "refresh_token": refresh_tok,
                "token_type": "bearer",
                "user_id": created["id"],
                "username": u_clean,
                "expires_in_hours": JWT_EXPIRE_HOURS,
                "role": "admin",
                "allowed_disks": [],
            })
            return

        if path == "/api/v1/auth/users":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            admin_sub = auth_ctx[0]
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            try:
                u_clean = validate_smb_username(payload.get("username") or "")
            except ValueError as exc:
                self._send_json(400, {"detail": str(exc)})
                return

            password = payload.get("password")
            if not password or len(str(password)) < 4:
                self._send_json(400, {"detail": "Kata sandi akun minimal 4 karakter."})
                return

            existing = get_user_by_username(u_clean, db_path=db_path)
            if existing and existing.get("password_hash"):
                self._send_json(400, {"detail": f"Pengguna '{u_clean}' sudah terdaftar."})
                return

            role_val = str(payload.get("role") or "user").strip().lower()
            if role_val == "staff":
                role_val = "user"
            if role_val not in _VALID_USER_ROLES:
                self._send_json(400, {"detail": "Peran pengguna harus 'admin' atau 'user'."})
                return
            allowed_val = _parse_allowed_disks_dev(payload.get("allowed_disks") or [])
            created = create_or_update_user(
                username=u_clean,
                password=password,
                role=role_val,
                allowed_disks=allowed_val,
                db_path=db_path,
            )
            try:
                sync_unix_and_samba_user(u_clean, password=password, uid_hint=created["id"], db_path=db_path)
                sync_samba_configuration(storage_dir=storage_dir, db_path=db_path)
            except Exception:
                pass
            try:
                log_activity(
                    device_id=None,
                    task_id=None,
                    action="USER_CREATED",
                    message=f"Administrator '{admin_sub}' membuat akun '{u_clean}' (role: {role_val}).",
                    details={"created_user": u_clean, "allowed_disks": allowed_val},
                )
            except Exception:
                pass
            self._send_json(200, {
                "id": created["id"],
                "username": created["username"],
                "role": normalize_user_role(created.get("role")),
                "allowed_disks": created["allowed_disks"],
                "created_at": str(created.get("created_at") or ""),
            })
            return

        if path == "/api/v1/smb/mode":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, role, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            mode = str(payload.get("mode") or "").strip().lower()
            if mode not in ("zimaos", "backend"):
                self._send_json(400, {"detail": "Mode SMB harus 'zimaos' atau 'backend'."})
                return

            req_user = str(payload.get("username") or "").strip().lower()
            req_pass = payload.get("password")

            if req_user or req_pass:
                if req_user and req_user != eff_user:
                    self._send_json(403, {"detail": "Username permintaan tidak sesuai dengan akun yang sedang login."})
                    return
                if req_pass:
                    if user_rec and user_rec.get("password_hash") and not verify_password(req_pass, user_rec["password_hash"]):
                        self._send_json(403, {"detail": "Kata sandi akun tidak valid."})
                        return
                    if user_rec and mode == "backend":
                        update_user_smb_password(eff_user, req_pass, db_path=db_path)
                        sync_unix_and_samba_user(eff_user, password=req_pass, uid_hint=user_rec["id"], db_path=db_path)

            try:
                res = set_smb_mode(mode, db_path=db_path, storage_dir=storage_dir)
            except RuntimeError as exc:
                self._send_json(500, {"detail": str(exc)})
                return
            try:
                log_activity(
                    device_id=None,
                    task_id=None,
                    action="SMB_MODE_CHANGED",
                    message=f"Pengguna '{eff_user}' mengubah mode SMB ke '{mode}'.",
                    details={"mode": mode, "username": eff_user},
                )
            except Exception:
                pass
            self._send_json(200, res)
            return

        if path == "/api/v1/smb/sync":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            eff_user = auth_ctx[0]
            res = sync_samba_configuration(storage_dir=storage_dir, db_path=db_path, force_reload=True)
            try:
                log_activity(
                    device_id=None,
                    task_id=None,
                    action="SMB_SYNCED",
                    message=f"Administrator '{eff_user}' menyinkronkan konfigurasi Samba ({res.get('users_count', 0)} user, {res.get('shares_count', 0)} share).",
                    details={"users_count": res.get("users_count", 0), "shares_count": res.get("shares_count", 0)},
                )
            except Exception:
                pass
            self._send_json(200, res)
            return

        if path == "/api/v1/devices/register":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            caller_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = int(caller_rec["id"]) if caller_rec else -1
            raw_req_user = payload.get("username")
            req_user_clean = str(raw_req_user).strip().lower() if raw_req_user is not None else ""
            if not is_admin:
                if req_user_clean and req_user_clean != eff_user:
                    self._send_json(403, {"detail": "Tidak diizinkan mendaftarkan perangkat untuk pengguna lain."})
                    return
                with get_db(db_path) as conn:
                    existing_dev = conn.execute(
                        "SELECT user_id FROM devices WHERE device_id = ?",
                        (payload.get("device_id", ""),),
                    ).fetchone()
                if existing_dev is not None and int(existing_dev["user_id"] or -1) != caller_uid:
                    self._send_json(403, {"detail": "ID perangkat sudah terdaftar milik pengguna lain."})
                    return
                uid = caller_uid
            else:
                if req_user_clean and req_user_clean != eff_user and not (req_user_clean == "admin" and eff_user != "admin"):
                    target_rec = get_user_by_username(req_user_clean, db_path=db_path)
                    uid = int(target_rec["id"]) if target_rec else caller_uid
                else:
                    uid = caller_uid
            ch_name = payload.get("channel") or ("desktop_agent" if str(payload.get("device_id", "")).startswith("desktop-") else "web_session")
            dev = upsert_device(
                device_id=payload["device_id"],
                user_id=uid,
                device_name=payload.get("device_name", "Device"),
                device_type=payload.get("device_type", "windows"),
                app_version=payload.get("app_version", "3.8.18"),
                db_path=db_path,
                ip_address=payload.get("ip_address") or "",
                mac_address=payload.get("mac_address") or "",
                device_fingerprint=payload.get("device_fingerprint") or "",
                channel=ch_name,
                channel_meta={
                    "client": payload.get("device_name", ""),
                    "browser": payload.get("browser_name", "") if ch_name == "web_session" else "",
                    "ip": payload.get("ip_address") or "",
                },
            )
            self._send_json(200, dev)
            return

        if path == "/api/v1/devices/heartbeat":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            caller_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = int(caller_rec["id"]) if caller_rec else -1
            dev_id = str(payload.get("device_id", ""))
            with get_db(db_path) as conn:
                dev_row = conn.execute(
                    """
                    SELECT d.user_id, u.username, u.password_hash
                    FROM devices d
                    LEFT JOIN users u ON d.user_id = u.id
                    WHERE d.device_id = ?
                    """,
                    (dev_id,),
                ).fetchone()
            if not dev_row:
                self._send_json(404, {"detail": "Perangkat tidak ditemukan", "status": "error"})
                return
            owner_uid = int(dev_row["user_id"] or -1)
            owner_uname = str(dev_row["username"] or "").strip().lower()
            owner_pw = str(dev_row["password_hash"] or "").strip()
            can_reclaim_adm = (
                eff_user != "admin"
                and owner_uid != caller_uid
                and owner_uname == "admin"
                and (is_admin or owner_pw == "")
            )
            if not is_admin and owner_uid != caller_uid and not can_reclaim_adm:
                self._send_json(403, {"detail": "Tidak diizinkan memperbarui perangkat milik pengguna lain."})
                return
            if can_reclaim_adm:
                with get_db(db_path) as conn:
                    conn.execute("UPDATE devices SET user_id = ? WHERE device_id = ?", (caller_uid, dev_id))
                    conn.execute(
                        "UPDATE backup_tasks SET username = ? WHERE device_id = ? AND LOWER(TRIM(COALESCE(username, ''))) = 'admin'",
                        (eff_user, dev_id),
                    )
            ok = update_device_heartbeat(dev_id, db_path=db_path)
            self._send_json(200 if ok else 404, {"status": "ok" if ok else "error"})
            return

        if path == "/api/v1/tasks":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            caller_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = int(caller_rec["id"]) if caller_rec else -1
            raw_req_user = payload.get("username")
            req_user_clean = str(raw_req_user).strip().lower() if raw_req_user is not None else ""
            if not is_admin:
                if req_user_clean and req_user_clean != eff_user:
                    self._send_json(403, {"detail": "Tidak diizinkan membuat tugas untuk pengguna lain."})
                    return
                with get_db(db_path) as conn:
                    existing_task = conn.execute(
                        "SELECT username FROM backup_tasks WHERE task_id = ?",
                        (payload.get("task_id", ""),),
                    ).fetchone()
                    if existing_task is not None and str(existing_task["username"] or "").strip().lower() != eff_user:
                        self._send_json(403, {"detail": "Tidak diizinkan mengubah tugas atau perangkat milik pengguna lain."})
                        return
                    dev_row = conn.execute(
                        "SELECT d.user_id, u.username FROM devices d LEFT JOIN users u ON d.user_id = u.id WHERE d.device_id = ?",
                        (payload.get("device_id", ""),),
                    ).fetchone()
                    if dev_row is not None:
                        dev_owner = str(dev_row["username"] or "").strip().lower()
                        if int(dev_row["user_id"] or -1) != caller_uid and dev_owner != eff_user:
                            self._send_json(403, {"detail": "Tidak diizinkan mengubah tugas atau perangkat milik pengguna lain."})
                            return
                task_user = eff_user
            else:
                task_user = req_user_clean or eff_user
            t = upsert_task(
                task_id=payload["task_id"],
                device_id=payload["device_id"],
                task_name=payload["task_name"],
                target_folder=payload["target_folder"],
                sync_mode=payload.get("sync_mode", "one_way"),
                username=task_user,
                db_path=db_path
            )
            self._send_json(200, t)
            return

        if path == "/api/v1/backup/check-hashes":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            if not self._assert_task_ownership_dev(payload.get("task_id", ""), eff_user, is_admin, db_path):
                return
            res = check_hashes_bulk(payload["task_id"], payload.get("files", []), db_path=db_path)
            self._send_json(200, res)
            return

        if path == "/api/v1/backup/init-upload":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            task = self._assert_task_ownership_dev(payload.get("task_id", ""), eff_user, is_admin, db_path)
            if not task:
                return
            target_rel = os.path.normpath(payload["relative_path"]).lstrip("/\\")
            if self._resolve_safe_storage_or_400(storage_dir, os.path.join(task["target_folder"], target_rel)) is None:
                return
            upload_id = hashlib.sha256(f"{payload['task_id']}:{payload['relative_path']}:{payload['file_hash']}".encode("utf-8")).hexdigest()[:32]
            res = create_upload_session(
                upload_id=upload_id,
                task_id=payload["task_id"],
                relative_path=payload["relative_path"],
                file_size=payload["file_size"],
                file_hash=payload["file_hash"],
                total_chunks=payload["total_chunks"],
                db_path=db_path
            )
            os.makedirs(os.path.join(temp_dir, upload_id), exist_ok=True)
            self._send_json(200, res)
            return

        if path == "/api/v1/backup/upload-chunk":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            # Multipart Parser Manual yang Ringan dan Handal
            boundary = content_type.split("boundary=")[-1].strip().strip('"')
            boundary_bytes = f"--{boundary}".encode("utf-8")
            raw_data = self.rfile.read(content_length)

            parts = raw_data.split(boundary_bytes)
            fields = {}
            file_bytes = None

            for part in parts:
                if not part or part == b"--\r\n" or part == b"\r\n":
                    continue
                header_part, _, body = part.partition(b"\r\n\r\n")
                if body.endswith(b"\r\n"):
                    body = body[:-2]
                header_text = header_part.decode("utf-8", errors="ignore")

                if 'name="file"' in header_text:
                    file_bytes = body
                else:
                    for field in ["upload_id", "chunk_index", "chunk_hash"]:
                        if f'name="{field}"' in header_text:
                            fields[field] = body.decode("utf-8", errors="ignore").strip()

            upload_id = fields.get("upload_id")
            chunk_index = int(fields.get("chunk_index", 0))
            chunk_hash = fields.get("chunk_hash", "")

            if not upload_id or file_bytes is None:
                self._send_json(400, {"detail": "Payload multipart tidak lengkap"})
                return
            if not re.match(r"^[A-Za-z0-9_-]{8,64}$", str(upload_id)):
                self._send_json(400, {"detail": "Format upload_id tidak valid."})
                return

            with get_db(db_path) as conn:
                sess = conn.execute("SELECT * FROM upload_sessions WHERE upload_id = ?", (upload_id,)).fetchone()
            if not sess:
                self._send_json(404, {"detail": "Sesi unggah tidak ditemukan"})
                return
            if not self._assert_task_ownership_dev(sess["task_id"], eff_user, is_admin, db_path):
                return

            # Verifikasi hash chunk
            calc_hash = hashlib.sha256(file_bytes).hexdigest()
            if calc_hash.lower() != chunk_hash.lower():
                self._send_json(400, {"detail": f"Hash chunk tidak cocok! {calc_hash} != {chunk_hash}"})
                return

            session_dir = os.path.join(temp_dir, upload_id)
            os.makedirs(session_dir, exist_ok=True)
            chunk_file = os.path.join(session_dir, f"chunk_{chunk_index:06d}.part")
            with open(chunk_file, "wb") as f_out:
                f_out.write(file_bytes)

            save_chunk_record(upload_id, chunk_index, calc_hash, len(file_bytes), db_path=db_path)
            self._send_json(200, {
                "status": "chunk_received",
                "upload_id": upload_id,
                "chunk_index": chunk_index,
                "bytes_received": len(file_bytes)
            })
            return

        if path == "/api/v1/backup/commit-file":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            upload_id = payload.get("upload_id")
            if not upload_id or not re.match(r"^[A-Za-z0-9_-]{8,64}$", str(upload_id)):
                self._send_json(400, {"detail": "Format upload_id tidak valid."})
                return
            mod_time = payload.get("modified_time", int(datetime.now().timestamp()))

            with get_db(db_path) as conn:
                session = conn.execute("SELECT * FROM upload_sessions WHERE upload_id = ?", (upload_id,)).fetchone()
                if not session:
                    self._send_json(404, {"detail": "Sesi upload tidak ditemukan"})
                    return
            task = self._assert_task_ownership_dev(session["task_id"], eff_user, is_admin, db_path)
            if not task:
                return

            total_chunks = session["total_chunks"]
            session_dir = os.path.join(temp_dir, upload_id)

            target_rel = os.path.normpath(session["relative_path"]).lstrip("/\\")
            raw_storage_rel = os.path.join(task["target_folder"], target_rel)
            res_target = self._resolve_safe_storage_or_400(storage_dir, raw_storage_rel)
            if res_target is None:
                return
            final_storage_rel, final_full_path = res_target
            os.makedirs(os.path.dirname(final_full_path), exist_ok=True)

            # Gabungkan chunk
            sha_total = hashlib.sha256()
            with open(final_full_path, "wb") as f_out:
                for i in range(total_chunks):
                    c_path = os.path.join(session_dir, f"chunk_{i:06d}.part")
                    if not os.path.exists(c_path):
                        self._send_json(400, {"detail": f"Chunk ke-{i} hilang"})
                        return
                    with open(c_path, "rb") as f_in:
                        b = f_in.read()
                        sha_total.update(b)
                        f_out.write(b)

            if sha_total.hexdigest().lower() != session["file_hash"].lower():
                self._send_json(400, {"detail": "Hash berkas hasil penggabungan tidak cocok"})
                return

            shutil.rmtree(session_dir, ignore_errors=True)
            committed = commit_file_record(upload_id, final_storage_rel, mod_time, db_path=db_path)
            self._send_json(200, {
                "status": "file_committed",
                "file_id": committed["file_id"],
                "task_id": committed["task_id"],
                "relative_path": committed["relative_path"],
                "file_size": committed["file_size"],
                "file_hash": committed["file_hash"],
                "storage_path": committed["storage_path"],
                "version": committed["version"]
            })
            return

        if path == "/api/v1/storage/mkdir":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            res_dir = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_dir is None:
                return
            dir_name, target_dir = res_dir
            if not dir_name:
                self._send_json(400, {"detail": "Path direktori tidak boleh kosong"})
                return

            perm = resolve_effective_path_permission(dir_name, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan membuat direktori di dalam ruang akun pengguna lain atau disk yang tidak diotorisasi."})
                return

            if perm["level"] == "editor":
                parent_rel = os.path.dirname(dir_name).replace("\\", "/").strip("/")
                base_name = os.path.basename(dir_name)
                parent_abs = os.path.dirname(target_dir)
                os.makedirs(parent_abs, exist_ok=True)
                with _UPLOAD_RENAME_LOCK:
                    saved_name, final_abs, renamed = resolve_non_colliding_target(parent_abs, base_name, is_dir=True)
                    actual_rel = f"{parent_rel}/{saved_name}" if parent_rel else saved_name
                    os.makedirs(final_abs, exist_ok=True)
                caller_uid = user_rec.get("id") if user_rec else None
                if caller_uid is not None:
                    record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=True, db_path=db_path)
                invalidate_disk_usage_cache()
                try:
                    log_activity(None, None, "STORAGE_MKDIR", f"User '{eff_user}' membuat direktori '{actual_rel}'", {"path": actual_rel, "renamed": renamed})
                except Exception:
                    pass
                self._send_json(200, {"success": True, "created_path": actual_rel, "saved_name": saved_name, "renamed": renamed})
                return

            os.makedirs(target_dir, exist_ok=True)
            invalidate_disk_usage_cache()
            try:
                log_activity(None, None, "STORAGE_MKDIR", f"User '{eff_user}' membuat direktori '{dir_name}'", {"path": dir_name})
            except Exception:
                pass
            self._send_json(200, {"success": True, "created_path": dir_name})
            return

        if path == "/api/v1/storage/touch":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            res_file = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_file is None:
                return
            rel_req, target_path = res_file
            if not rel_req:
                self._send_json(400, {"detail": "Path berkas tidak boleh kosong"})
                return

            perm = resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan membuat berkas di luar otorisasi pengguna."})
                return

            parent_dir = os.path.dirname(target_path)
            os.makedirs(parent_dir, exist_ok=True)

            base_dir = os.path.dirname(rel_req)
            orig_name = os.path.basename(rel_req)
            if not orig_name or orig_name in (".", ".."):
                self._send_json(400, {"detail": "Nama berkas tidak valid"})
                return
            name_no_ext, ext = os.path.splitext(orig_name)
            counter = 1
            actual_rel = rel_req
            actual_path = target_path
            while os.path.exists(actual_path):
                new_name = f"{name_no_ext} ({counter}){ext}"
                cand_rel = f"{base_dir}/{new_name}".strip("/") if base_dir else new_name
                res_cand = self._resolve_safe_storage_or_400(storage_dir, cand_rel)
                if res_cand is None:
                    return
                actual_rel, actual_path = res_cand
                cand_perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
                if cand_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                    self._send_json(403, {"detail": "Tidak diizinkan membuat berkas di luar otorisasi pengguna."})
                    return
                counter += 1

            with open(actual_path, "w", encoding="utf-8") as f:
                pass
            if perm["level"] == "editor":
                caller_uid = user_rec.get("id") if user_rec else None
                if caller_uid is not None:
                    record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=False, db_path=db_path)
            invalidate_disk_usage_cache()

            try:
                log_activity(None, None, "STORAGE_TOUCH", f"User '{eff_user}' membuat berkas baru '{actual_rel}'", {"path": actual_rel})
            except Exception:
                pass
            self._send_json(200, {"success": True, "created_path": actual_rel, "filename": os.path.basename(actual_rel)})
            return

        if path == "/api/v1/storage/copy":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            src_paths = payload.get("src_paths", [])
            if not src_paths:
                self._send_json(400, {"detail": "Daftar berkas sumber tidak boleh kosong"})
                return

            raw_mode = str(payload.get("conflict_mode") or "rename").strip().lower()
            if raw_mode not in ("rename", "overwrite", "skip"):
                self._send_json(400, {"detail": "conflict_mode tidak valid (gunakan rename, overwrite, atau skip)."})
                return

            dest_res = self._resolve_safe_storage_or_400(storage_dir, payload.get("dest_dir", ""))
            if dest_res is None:
                return
            dest_rel, dest_full = dest_res
            dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if (not is_admin and not dest_rel) or dest_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan menyalin ke direktori tujuan."})
                return

            eff_mode = "rename" if dest_perm["level"] == "editor" else raw_mode

            validated_srcs = []
            for s in src_paths:
                raw_s = str(s or "").strip()
                if not raw_s:
                    continue
                src_res = self._resolve_safe_storage_or_400(storage_dir, raw_s)
                if src_res is None:
                    return
                src_rel, src_full = src_res
                src_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
                if (not is_admin and not src_rel) or src_perm["level"] == "none":
                    self._send_json(403, {"detail": "Tidak diizinkan menyalin berkas dari direktori sumber terlarang."})
                    return
                if src_rel:
                    validated_srcs.append((src_rel, src_full))

            os.makedirs(dest_full, exist_ok=True)

            caller_uid = user_rec.get("id") if user_rec else None
            copied = []
            skipped_items = []
            for src_rel, src_full in validated_srcs:
                if not os.path.exists(src_full):
                    continue
                base_name = os.path.basename(src_full)
                target_item = os.path.join(dest_full, base_name)
                if os.path.exists(target_item):
                    if eff_mode == "skip":
                        skipped_items.append(base_name)
                        continue
                    elif eff_mode == "overwrite":
                        src_abs = os.path.abspath(src_full)
                        tgt_abs = os.path.abspath(target_item)
                        if src_abs == tgt_abs:
                            skipped_items.append(base_name)
                            continue
                        if os.path.isdir(src_abs) and os.path.commonpath([src_abs, tgt_abs]) == src_abs:
                            skipped_items.append(base_name)
                            continue
                        if os.path.isdir(tgt_abs) and not os.path.isdir(src_abs):
                            skipped_items.append(base_name)
                            continue
                        if os.path.isdir(tgt_abs):
                            shutil.rmtree(tgt_abs)
                        else:
                            os.remove(tgt_abs)
                    else:
                        name_no_ext, ext = os.path.splitext(base_name)
                        counter = 1
                        if os.path.dirname(src_full) == dest_full:
                            target_item = os.path.join(dest_full, f"{name_no_ext} - Copy{ext}")
                        while os.path.exists(target_item):
                            target_item = os.path.join(dest_full, f"{name_no_ext} - Copy ({counter}){ext}")
                            counter += 1
                try:
                    cand_dest_rel = f"{dest_rel}/{os.path.basename(target_item)}".strip("/")
                    resolve_safe_storage_target(storage_dir, cand_dest_rel)
                    is_dir_src = os.path.isdir(src_full)
                    if is_dir_src:
                        shutil.copytree(src_full, target_item)
                    else:
                        shutil.copy2(src_full, target_item)
                    copied.append(os.path.basename(target_item))
                    if dest_perm["level"] == "editor" and caller_uid is not None:
                        record_internal_share_upload(cand_dest_rel, int(caller_uid), eff_user, is_dir=is_dir_src, db_path=db_path)
                except Exception:
                    pass
            try:
                log_activity(None, None, "STORAGE_COPY", f"User '{eff_user}' menyalin {len(copied)} item ke '{dest_rel}'", {"count": len(copied), "conflict_mode": eff_mode})
            except Exception:
                pass
            invalidate_disk_usage_cache()
            self._send_json(200, {
                "success": True,
                "copied_count": len(copied),
                "items": copied,
                "skipped_items": skipped_items,
                "conflict_mode": eff_mode,
            })
            return

        if path == "/api/v1/storage/desktop-clipboard":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            raw_paths = [str(p or "").strip() for p in (payload.get("paths") or []) if str(p or "").strip()]
            if not raw_paths:
                self._send_json(400, {"detail": "Daftar paths tidak boleh kosong."})
                return

            validated_items = []
            for raw_p in raw_paths:
                res_p = self._resolve_safe_storage_or_400(storage_dir, raw_p)
                if res_p is None:
                    return
                rel_p, abs_p = res_p
                if not rel_p:
                    self._send_json(400, {"detail": "Path tidak boleh kosong."})
                    return
                perm = resolve_effective_path_permission(rel_p, user_rec, allowed_list, is_admin, db_path=db_path)
                if perm["level"] == "none":
                    self._send_json(403, {"detail": "Tidak diizinkan menyalin item dari direktori terlarang."})
                    return
                if not os.path.exists(abs_p):
                    self._send_json(404, {"detail": "Berkas atau direktori tidak ditemukan."})
                    return
                is_dir = os.path.isdir(abs_p)
                validated_items.append({
                    "relative_path": rel_p,
                    "name": os.path.basename(abs_p),
                    "is_dir": is_dir,
                    "size": 0 if is_dir else os.path.getsize(abs_p),
                })

            delivered = publish_realtime_event(
                "desktop_clipboard_copy",
                {"username": eff_user, "items": validated_items},
            )
            self._send_json(200, {
                "success": True,
                "count": len(validated_items),
                "items": validated_items,
                "delivered": delivered,
            })
            return

        if path == "/api/v1/storage/move":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            src_paths = payload.get("src_paths", [])
            if not src_paths:
                self._send_json(400, {"detail": "Daftar berkas sumber tidak boleh kosong"})
                return

            dest_res = self._resolve_safe_storage_or_400(storage_dir, payload.get("dest_dir", ""))
            if dest_res is None:
                return
            dest_rel, dest_full = dest_res
            dest_perm = resolve_effective_path_permission(dest_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if (not is_admin and not dest_rel) or dest_perm["level"] not in ("system_admin", "owner", "administrator"):
                self._send_json(403, {"detail": "Tidak diizinkan memindahkan ke direktori tujuan."})
                return

            validated_srcs = []
            for s in src_paths:
                raw_s = str(s or "").strip()
                if not raw_s:
                    continue
                src_res = self._resolve_safe_storage_or_400(storage_dir, raw_s)
                if src_res is None:
                    return
                src_rel, src_full = src_res
                src_perm = resolve_effective_path_permission(src_rel, user_rec, allowed_list, is_admin, db_path=db_path)
                if (not is_admin and not src_rel) or src_perm["level"] not in ("system_admin", "owner", "administrator"):
                    self._send_json(403, {"detail": "Tidak diizinkan memindahkan berkas dari direktori sumber terlarang."})
                    return
                if src_perm["level"] == "administrator" and src_perm["is_share_root"]:
                    self._send_json(403, {"detail": "Tidak diizinkan memindahkan folder akar yang dibagikan."})
                    return
                if src_rel:
                    validated_srcs.append((src_rel, src_full))

            os.makedirs(dest_full, exist_ok=True)

            moved = []
            for src_rel, src_full in validated_srcs:
                if not os.path.exists(src_full):
                    continue
                if os.path.isdir(src_full):
                    if dest_full == src_full or dest_full.startswith(src_full + os.sep):
                        continue
                base_name = os.path.basename(src_full)
                if os.path.dirname(src_full) == dest_full:
                    continue
                target_item = os.path.join(dest_full, base_name)
                if os.path.exists(target_item):
                    name_no_ext, ext = os.path.splitext(base_name)
                    counter = 1
                    while os.path.exists(target_item):
                        target_item = os.path.join(dest_full, f"{name_no_ext} ({counter}){ext}")
                        counter += 1
                try:
                    cand_dest_rel = f"{dest_rel}/{os.path.basename(target_item)}".strip("/")
                    resolve_safe_storage_target(storage_dir, cand_dest_rel)
                    was_dir = os.path.isdir(src_full)
                    shutil.move(src_full, target_item)
                    moved.append(os.path.basename(target_item))
                    move_internal_upload_records(src_rel, cand_dest_rel, is_dir=was_dir, db_path=db_path)
                except Exception:
                    pass
            try:
                log_activity(None, None, "STORAGE_MOVE", f"User '{eff_user}' memindahkan {len(moved)} item ke '{dest_rel}'", {"count": len(moved)})
            except Exception:
                pass
            invalidate_disk_usage_cache()
            self._send_json(200, {"success": True, "moved_count": len(moved), "items": moved})
            return

        if path == "/api/v1/storage/gallery/favorite":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            uid = user_rec.get("id") if user_rec else None
            if uid is None:
                self._send_json(401, {"detail": "Akun pengguna tidak ditemukan."})
                return
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            res_t = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_t is None:
                return
            canonical_rel, target_abs = res_t
            if not canonical_rel:
                self._send_json(400, {"detail": "Path tidak boleh kosong."})
                return
            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] == "none":
                self._send_json(403, {"detail": "Tidak diizinkan mengakses berkas ini."})
                return
            if not os.path.exists(target_abs) or os.path.isdir(target_abs):
                self._send_json(404, {"detail": "Berkas media tidak ditemukan."})
                return
            fav_val = payload.get("favorite", None)
            is_fav = toggle_media_favorite(
                int(uid),
                canonical_rel,
                favorite=bool(fav_val) if fav_val is not None else None,
                db_path=db_path,
            )
            self._send_json(200, {
                "success": True,
                "path": canonical_rel,
                "is_favorite": is_fav,
            })
            return

        if path == "/api/v1/storage/download-zip":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            try:
                spool = _build_batch_zip_spooled(
                    storage_root=storage_dir,
                    db_path=db_path,
                    user_rec=user_rec,
                    allowed_list=allowed_list,
                    is_admin=is_admin,
                    raw_paths=payload.get("paths") or [],
                )
            except AppHTTPException as exc:
                self._send_json(exc.status_code, {"detail": exc.detail})
                return
            try:
                spool.seek(0, os.SEEK_END)
                zip_size = spool.tell()
                spool.seek(0)
                self.send_response(200)
                self.send_header("Content-Type", "application/zip")
                self.send_header("Content-Length", str(zip_size))
                self.send_header("Content-Disposition", build_content_disposition("attachment", "myserver-media.zip"))
                self.send_header("X-Content-Type-Options", "nosniff")
                self.end_headers()
                shutil.copyfileobj(spool, self.wfile, length=65536)
            finally:
                spool.close()
            return

        if path == "/api/v1/storage/rename":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            res_t = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_t is None:
                return
            canonical_rel, target_abs = res_t
            if not canonical_rel:
                self._send_json(400, {"detail": "Path target tidak boleh kosong."})
                return

            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] not in ("system_admin", "owner", "administrator"):
                self._send_json(403, {"detail": "Tidak diizinkan mengganti nama berkas atau folder ini."})
                return
            if perm["level"] == "administrator" and perm["is_share_root"]:
                self._send_json(403, {"detail": "Tidak diizinkan mengganti nama folder akar yang dibagikan."})
                return

            raw_new_name = str(payload.get("new_name") or "").strip()
            if (
                not raw_new_name
                or raw_new_name in (".", "..")
                or "/" in raw_new_name
                or "\\" in raw_new_name
                or "\x00" in raw_new_name
            ):
                self._send_json(400, {"detail": "Nama baru tidak valid."})
                return

            if not os.path.exists(target_abs):
                self._send_json(404, {"detail": "Berkas atau folder tidak ditemukan."})
                return

            parent_rel = os.path.dirname(canonical_rel).replace("\\", "/").strip("/")
            new_rel_raw = f"{parent_rel}/{raw_new_name}" if parent_rel else raw_new_name
            new_res = self._resolve_safe_storage_or_400(storage_dir, new_rel_raw)
            if new_res is None:
                return
            new_rel, new_abs = new_res
            new_perm = resolve_effective_path_permission(new_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if new_perm["level"] not in ("system_admin", "owner", "administrator"):
                self._send_json(403, {"detail": "Tidak diizinkan mengganti nama ke lokasi terlarang."})
                return

            if new_abs == target_abs:
                self._send_json(200, {"success": True, "old_path": canonical_rel, "new_path": new_rel, "new_name": raw_new_name})
                return

            if os.path.exists(new_abs):
                self._send_json(409, {"detail": "Berkas atau folder dengan nama tersebut sudah ada."})
                return

            was_dir = os.path.isdir(target_abs)
            os.replace(target_abs, new_abs)
            move_internal_upload_records(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
            move_media_metadata_and_favorites(canonical_rel, new_rel, is_dir=was_dir, db_path=db_path)
            invalidate_gallery_scan_cache()
            invalidate_disk_usage_cache()
            try:
                log_activity(None, None, "STORAGE_RENAME", f"User '{eff_user}' mengganti nama '{canonical_rel}' menjadi '{new_rel}'", {"old_path": canonical_rel, "new_path": new_rel}, db_path=db_path)
            except Exception:
                pass
            self._send_json(200, {"success": True, "old_path": canonical_rel, "new_path": new_rel, "new_name": raw_new_name})
            return

        if path == "/api/v1/storage/delete":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = user_rec.get("id") if user_rec else None
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            raw_target_paths = []
            if payload.get("paths"):
                raw_target_paths = [str(p) for p in payload["paths"] if str(p).strip()]
            elif payload.get("path"):
                raw_target_paths = [str(payload["path"])]

            if not raw_target_paths:
                self._send_json(400, {"detail": "Path tidak boleh kosong"})
                return

            resolved_targets = []
            for raw_p in raw_target_paths:
                res_t = self._resolve_safe_storage_or_400(storage_dir, raw_p)
                if res_t is None:
                    return
                rel_req, target_path = res_t
                perm = resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)
                if (not is_admin and not rel_req) or perm["level"] in ("none", "viewer"):
                    self._send_json(403, {"detail": "Tidak diizinkan menghapus berkas atau direktori terlarang."})
                    return
                if perm["level"] == "administrator" and perm["is_share_root"]:
                    self._send_json(403, {"detail": "Tidak diizinkan menghapus folder akar yang dibagikan."})
                    return
                if perm["level"] == "editor":
                    if perm["is_share_root"] or caller_uid is None:
                        self._send_json(403, {"detail": "Editor hanya diizinkan menghapus item yang diunggah sendiri."})
                        return
                    if os.path.exists(target_path):
                        if os.path.isdir(target_path):
                            if not is_internal_dir_fully_owned_by_user(storage_dir, rel_req, target_path, int(caller_uid), db_path=db_path):
                                self._send_json(403, {"detail": "Folder berisi item milik pengguna lain dan tidak dapat dihapus oleh Editor."})
                                return
                        else:
                            up_owner = get_internal_upload_owner(rel_req, db_path=db_path)
                            if not up_owner or int(up_owner["uploaded_by_user_id"]) != int(caller_uid):
                                self._send_json(403, {"detail": "Editor hanya diizinkan menghapus berkas yang diunggah sendiri."})
                                return
                if rel_req:
                    resolved_targets.append((rel_req, target_path))

            storage_root_real = os.path.realpath(os.path.abspath(storage_dir))
            deleted = []
            for rel_req, target_path in resolved_targets:
                if not os.path.exists(target_path) or target_path == storage_root_real:
                    continue
                is_dir_t = os.path.isdir(target_path)
                try:
                    if is_dir_t:
                        shutil.rmtree(target_path)
                    else:
                        os.remove(target_path)
                    deleted.append(rel_req)
                    remove_internal_upload_records(rel_req, is_dir=is_dir_t, db_path=db_path)
                    delete_internal_shares_under_path(rel_req, is_dir=is_dir_t, db_path=db_path)
                    remove_media_metadata_and_favorites(rel_req, is_dir=is_dir_t, db_path=db_path)
                except Exception:
                    pass
            try:
                log_activity(None, None, "STORAGE_DELETE", f"User '{eff_user}' menghapus {len(deleted)} target", {"deleted": deleted})
            except Exception:
                pass
            if deleted:
                invalidate_gallery_scan_cache()
            invalidate_disk_usage_cache()
            self._send_json(200, {"success": True, "deleted_count": len(deleted), "deleted_paths": deleted})
            return

        if path == "/api/v1/storage/cleanup-temp":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            max_age = float(qs.get("max_age_hours", [1.0])[0])
            res = run_cleanup_temp_dev(max_age_hours=max_age)
            invalidate_disk_usage_cache()
            self._send_json(200, res)
            return

        if path == "/api/v1/storage/upload":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx

            boundary = content_type.split("boundary=")[-1].strip().strip('"') if "boundary=" in content_type else ""
            raw_data = self.rfile.read(content_length) if content_length > 0 else b""
            file_bytes = None
            part_filename = ""
            form_filename = None
            form_path = None
            qs_path = qs.get("path", [None])[0]

            if boundary:
                boundary_bytes = f"--{boundary}".encode("utf-8")
                parts = raw_data.split(boundary_bytes)
                for part in parts:
                    if not part or part == b"--\r\n" or part == b"\r\n":
                        continue
                    header_part, _, body = part.partition(b"\r\n\r\n")
                    if body.endswith(b"\r\n"):
                        body = body[:-2]
                    header_text = header_part.decode("utf-8", errors="ignore")
                    if 'name="path"' in header_text and 'filename="' not in header_text:
                        form_path = body.decode("utf-8", errors="ignore")
                    elif 'name="filename"' in header_text and 'filename="' not in header_text:
                        form_filename = body.decode("utf-8", errors="ignore")
                    if 'filename="' in header_text:
                        m = re.search(r'filename="([^"]*)"', header_text)
                        if m:
                            part_filename = m.group(1)
                        file_bytes = body

            resolved_path = form_path if form_path is not None else (qs_path if qs_path is not None else "")
            resolved_dir = self._resolve_safe_storage_or_400(storage_dir, str(resolved_path))
            if resolved_dir is None:
                return
            rel_req, target_dir = resolved_dir
            user_rec = get_user_by_username(eff_user, db_path=db_path)

            dir_perm = resolve_effective_path_permission(rel_req, user_rec, allowed_list, is_admin, db_path=db_path)
            if (not is_admin and not rel_req) or dir_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan mengunggah berkas ke direktori terlarang."})
                return

            chosen_name = qs.get("filename", [None])[0] or form_filename or part_filename or ""
            clean_filename = os.path.basename(str(chosen_name).strip().replace("\\", "/"))
            if not clean_filename or clean_filename in (".", ".."):
                self._send_json(400, {"detail": "Nama berkas tidak valid"})
                return

            os.makedirs(target_dir, exist_ok=True)
            cand_rel = f"{rel_req}/{clean_filename}".strip("/")
            resolved_file = self._resolve_safe_storage_or_400(storage_dir, cand_rel)
            if resolved_file is None:
                return
            cand_rel, target_file = resolved_file
            file_perm = resolve_effective_path_permission(cand_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if file_perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan mengunggah berkas ke direktori terlarang."})
                return

            is_internal_editor = (dir_perm["level"] == "editor")
            saved_name = clean_filename
            renamed = False
            b_written = 0
            if file_bytes is not None:
                if is_internal_editor:
                    with _UPLOAD_RENAME_LOCK:
                        saved_name, final_abs, renamed = resolve_non_colliding_target(
                            target_dir, clean_filename, is_dir=False
                        )
                        cand_rel = f"{rel_req}/{saved_name}".strip("/")
                        target_file = final_abs
                        with open(target_file, "wb") as f_out:
                            f_out.write(file_bytes)
                else:
                    with open(target_file, "wb") as f_out:
                        f_out.write(file_bytes)
                b_written = len(file_bytes)

            if is_internal_editor:
                caller_uid = user_rec.get("id") if user_rec else None
                if caller_uid is not None:
                    record_internal_share_upload(cand_rel, int(caller_uid), eff_user, is_dir=False, db_path=db_path)

            try:
                log_activity(None, None, "STORAGE_UPLOAD", f"User '{eff_user}' mengunggah '{saved_name}'", {"path": cand_rel, "bytes": b_written, "renamed": renamed})
            except Exception:
                pass
            invalidate_disk_usage_cache()

            self._send_json(200, {
                "success": True,
                "filename": saved_name,
                "saved_name": saved_name,
                "renamed": renamed,
                "bytes_written": b_written,
                "relative_path": cand_rel,
            })
            return

        if path == "/api/v1/storage/upload-chunk":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return

            boundary = content_type.split("boundary=")[-1].strip().strip('"') if "boundary=" in content_type else ""
            raw_data = self.rfile.read(content_length) if content_length > 0 else b""
            fields = {}
            file_bytes = None
            if boundary:
                boundary_bytes = f"--{boundary}".encode("utf-8")
                parts = raw_data.split(boundary_bytes)
                for part in parts:
                    if not part or part == b"--\r\n" or part == b"\r\n":
                        continue
                    header_part, _, body = part.partition(b"\r\n\r\n")
                    if body.endswith(b"\r\n"):
                        body = body[:-2]
                    header_text = header_part.decode("utf-8", errors="ignore")
                    if 'name="file"' in header_text:
                        file_bytes = body
                    else:
                        for field in ("upload_id", "chunk_index", "total_chunks"):
                            if f'name="{field}"' in header_text:
                                fields[field] = body.decode("utf-8", errors="ignore").strip()

            clean_uid = str(fields.get("upload_id") or qs.get("upload_id", [""])[0] or "").strip()
            if not re.match(r"^[A-Za-z0-9_-]{8,64}$", clean_uid):
                self._send_json(400, {"detail": "Format upload_id tidak valid."})
                return
            try:
                chunk_index = int(fields.get("chunk_index", qs.get("chunk_index", [0])[0]))
                total_chunks = int(fields.get("total_chunks", qs.get("total_chunks", [0])[0]))
            except (TypeError, ValueError):
                self._send_json(400, {"detail": "Indeks chunk tidak valid."})
                return
            if total_chunks <= 0 or chunk_index < 0 or chunk_index >= total_chunks or total_chunks > 10000:
                self._send_json(400, {"detail": "Indeks chunk tidak valid."})
                return
            if file_bytes is None:
                self._send_json(400, {"detail": "Payload chunk file tidak ditemukan."})
                return

            chunk_dir = os.path.join(temp_dir, f"web_{clean_uid}")
            chunk_path = os.path.join(chunk_dir, f"part_{chunk_index:06d}.tmp")
            stage_path = f"{chunk_path}.{uuid.uuid4().hex[:6]}"
            os.makedirs(chunk_dir, exist_ok=True)
            bytes_written = len(file_bytes)
            try:
                with open(stage_path, "wb") as fh:
                    fh.write(file_bytes)
                    fh.flush()
                    os.fsync(fh.fileno())
                os.replace(stage_path, chunk_path)
            except Exception:
                if os.path.exists(stage_path):
                    try:
                        os.remove(stage_path)
                    except Exception:
                        pass
                raise
            self._send_json(200, {
                "success": True,
                "upload_id": clean_uid,
                "chunk_index": chunk_index,
                "bytes_written": bytes_written,
            })
            return

        if path == "/api/v1/storage/upload-commit":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx

            clean_uid = str(qs.get("upload_id", [""])[0] or "").strip()
            if not re.match(r"^[A-Za-z0-9_-]{8,64}$", clean_uid):
                self._send_json(400, {"detail": "Format upload_id tidak valid."})
                return
            rel_path_raw = qs.get("path", [""])[0]
            filename_raw = qs.get("filename", [""])[0]
            try:
                total_chunks = int(qs.get("total_chunks", [0])[0])
            except (TypeError, ValueError):
                self._send_json(400, {"detail": "total_chunks tidak valid."})
                return
            if total_chunks <= 0 or total_chunks > 10000:
                self._send_json(400, {"detail": "total_chunks tidak valid."})
                return

            resolved_dir = self._resolve_safe_storage_or_400(storage_dir, rel_path_raw)
            if resolved_dir is None:
                return
            canonical_rel, target_dir = resolved_dir
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            clean_filename = os.path.basename(str(filename_raw).strip().replace("\\", "/"))
            if not clean_filename or clean_filename in (".", ".."):
                self._send_json(400, {"detail": "Nama berkas tidak valid."})
                return
            resolved_file = self._resolve_safe_storage_or_400(
                storage_dir, f"{canonical_rel}/{clean_filename}" if canonical_rel else clean_filename
            )
            if resolved_file is None:
                return
            actual_rel, target_file = resolved_file
            perm = resolve_effective_path_permission(actual_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if (not is_admin and not actual_rel) or perm["level"] not in ("system_admin", "owner", "administrator", "editor"):
                self._send_json(403, {"detail": "Tidak diizinkan mengunggah ke direktori terlarang."})
                return

            chunk_dir = os.path.join(temp_dir, f"web_{clean_uid}")
            for idx in range(total_chunks):
                if not os.path.isfile(os.path.join(chunk_dir, f"part_{idx:06d}.tmp")):
                    self._send_json(400, {"detail": f"Potongan chunk ke-{idx} belum tersedia."})
                    return

            os.makedirs(target_dir, exist_ok=True)
            tmp_target = f"{target_file}.tmp.{uuid.uuid4().hex[:8]}"
            bytes_written = 0
            is_internal_editor = (perm["level"] == "editor")
            saved_name = clean_filename
            renamed = False
            try:
                with open(tmp_target, "wb") as f_out:
                    for idx in range(total_chunks):
                        with open(os.path.join(chunk_dir, f"part_{idx:06d}.tmp"), "rb") as f_in:
                            while True:
                                buf = f_in.read(256 * 1024)
                                if not buf:
                                    break
                                f_out.write(buf)
                                bytes_written += len(buf)
                    f_out.flush()
                    os.fsync(f_out.fileno())
                if is_internal_editor:
                    with _UPLOAD_RENAME_LOCK:
                        saved_name, final_abs, renamed = resolve_non_colliding_target(
                            target_dir, clean_filename, is_dir=False
                        )
                        actual_rel = f"{canonical_rel}/{saved_name}" if canonical_rel else saved_name
                        os.replace(tmp_target, final_abs)
                else:
                    os.replace(tmp_target, target_file)
            except Exception:
                if os.path.exists(tmp_target):
                    try:
                        os.remove(tmp_target)
                    except Exception:
                        pass
                raise
            shutil.rmtree(chunk_dir, ignore_errors=True)
            if is_internal_editor:
                caller_uid = user_rec.get("id") if user_rec else None
                if caller_uid is not None:
                    record_internal_share_upload(actual_rel, int(caller_uid), eff_user, is_dir=False, db_path=db_path)
            try:
                log_activity(None, None, "STORAGE_UPLOAD", f"User '{eff_user or 'anonymous'}' mengunggah (chunked) '{saved_name}'", {"path": actual_rel, "bytes": bytes_written, "renamed": renamed})
            except Exception:
                pass
            invalidate_disk_usage_cache()
            self._send_json(200, {
                "success": True,
                "filename": saved_name,
                "saved_name": saved_name,
                "renamed": renamed,
                "bytes_written": bytes_written,
                "relative_path": actual_rel,
            })
            return

        if path == "/api/v1/system/update":
            auth_payload = self._resolve_optional_auth_payload(qs)
            boundary = content_type.split("boundary=")[-1].strip().strip('"') if "boundary=" in content_type else ""
            raw_data = self.rfile.read(content_length) if content_length > 0 else b""

            file_bytes = None
            part_filename = ""
            form_username = None
            form_password = None
            form_zimaos_token = None

            if boundary:
                boundary_bytes = f"--{boundary}".encode("utf-8")
                parts = raw_data.split(boundary_bytes)
                for part in parts:
                    if not part or part == b"--\r\n" or part == b"\r\n":
                        continue
                    header_part, _, body = part.partition(b"\r\n\r\n")
                    if body.endswith(b"\r\n"):
                        body = body[:-2]
                    header_text = header_part.decode("utf-8", errors="ignore")
                    if 'name="username"' in header_text and 'filename="' not in header_text:
                        form_username = body.decode("utf-8", errors="ignore").strip()
                    elif 'name="password"' in header_text and 'filename="' not in header_text:
                        form_password = body.decode("utf-8", errors="ignore")
                    elif 'name="zimaos_token"' in header_text and 'filename="' not in header_text:
                        form_zimaos_token = body.decode("utf-8", errors="ignore").strip()
                    elif 'name="file"' in header_text:
                        m = re.search(r'filename="([^"]*)"', header_text)
                        if m:
                            part_filename = m.group(1)
                        file_bytes = body

            try:
                authorize_system_update_request(
                    current_user=auth_payload,
                    username=form_username,
                    password=form_password,
                    zimaos_token=form_zimaos_token,
                    db_path=db_path,
                )
            except Exception as exc:
                self._send_json(
                    getattr(exc, "status_code", 401),
                    {"detail": getattr(exc, "detail", "Autentikasi administrator diperlukan untuk pembaruan OTA.")},
                )
                return

            if part_filename and not part_filename.lower().endswith(".zip"):
                self._send_json(400, {"detail": "Paket pembaruan harus berformat berkas .zip."})
                return

            if not file_bytes or len(file_bytes) < 50:
                self._send_json(400, {"detail": "Berkas ZIP pembaruan tidak ditemukan atau tidak lengkap"})
                return

            import zipfile
            temp_zip = os.path.join(data_dir, f"update_{int(datetime.now().timestamp())}.zip")
            try:
                with open(temp_zip, "wb") as f_out:
                    f_out.write(file_bytes)

                if not zipfile.is_zipfile(temp_zip):
                    self._send_json(400, {"detail": "Berkas bukan format ZIP yang valid"})
                    return

                app_dir = os.path.join(BASE_DIR, "app")
                base_dir = BASE_DIR
                try:
                    ota_res = apply_ota_zip(
                        temp_zip=temp_zip,
                        app_dir=app_dir,
                        base_dir=base_dir,
                        data_dir=data_dir,
                        current_version=SERVER_VERSION,
                        keep_backups=3,
                    )
                except ValueError as ve:
                    self._send_json(400, {"detail": str(ve)})
                    return

                def _delayed_restart():
                    time.sleep(1.5)
                    srv_ref = _active_http_server
                    if srv_ref is not None:
                        try:
                            srv_ref.shutdown()
                            srv_ref.server_close()
                        except Exception:
                            pass
                    if os.path.exists("/.dockerenv") or os.environ.get("MYSERVER_SUPERVISED") == "1":
                        os._exit(1)
                    try:
                        os.execv(sys.executable, [sys.executable] + sys.argv)
                    except Exception:
                        os._exit(1)

                threading.Thread(target=_delayed_restart, daemon=True).start()

                msg = (
                    f"Pembaruan berhasil disinkronkan ({ota_res['files_extracted']} berkas). "
                    "Server akan merestart otomatis dalam 2 detik."
                )
                if ota_res["rebuild_required"]:
                    msg += " Perubahan Dockerfile/requirements.txt terdeteksi; disarankan rebuild image container."

                self._send_json(200, {
                    "status": "success",
                    "message": msg,
                    "old_version": SERVER_VERSION,
                    "new_version": ota_res["new_version"],
                    "backup_dir": ota_res["backup_dir"],
                    "files_extracted": ota_res["files_extracted"],
                    "files_removed": ota_res["files_removed"],
                    "rebuild_required": ota_res["rebuild_required"],
                    "backups_pruned": ota_res["backups_pruned"],
                    "boot_id": ota_res["boot_id"]
                })
            finally:
                if os.path.exists(temp_zip):
                    try:
                        os.remove(temp_zip)
                    except Exception:
                        pass
            return

        if path == "/api/v1/storage/shares":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, auth_payload = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            res_target = self._resolve_safe_storage_or_400(storage_dir, payload.get("path", ""))
            if res_target is None:
                return
            canonical_rel, target_abs = res_target
            if not canonical_rel:
                self._send_json(400, {"detail": "Path berkas atau folder tidak boleh kosong."})
                return

            user_rec = get_user_by_username(eff_user, db_path=db_path)
            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            if perm["level"] not in ("system_admin", "owner", "administrator"):
                self._send_json(
                    403,
                    {"detail": "Tidak diizinkan membagikan berkas atau direktori di luar otorisasi akun."},
                )
                return

            if not os.path.exists(target_abs):
                self._send_json(404, {"detail": "Berkas atau direktori tidak ditemukan."})
                return

            target_is_dir = os.path.isdir(target_abs)
            try:
                eff_role, max_upload_bytes = validate_public_share_role_and_limit(
                    payload.get("role", "viewer"),
                    payload.get("max_upload_mb", None),
                    target_is_dir,
                )
            except Exception as exc:
                self._send_json(
                    getattr(exc, "status_code", 400),
                    {"detail": getattr(exc, "detail", str(exc))},
                )
                return

            if payload.get("public_base_url") is not None:
                raw_base = str(payload.get("public_base_url") or "").strip().rstrip("/")
                if not is_admin:
                    current_base = get_public_base_url(db_path=db_path).strip().rstrip("/")
                    if raw_base and raw_base != current_base:
                        self._send_json(403, {"detail": "Hanya administrator yang diizinkan mengubah Public Base URL."})
                        return
                else:
                    try:
                        set_public_base_url(str(payload.get("public_base_url") or ""), db_path=db_path)
                    except ValueError as exc:
                        self._send_json(400, {"detail": str(exc)})
                        return

            expires_at = None
            if payload.get("expires_in_hours") is not None:
                try:
                    hrs = float(payload.get("expires_in_hours"))
                except (TypeError, ValueError):
                    self._send_json(400, {"detail": "Nilai expires_in_hours tidak valid."})
                    return
                if hrs > 0:
                    now_utc = datetime.now(timezone.utc).replace(tzinfo=None, microsecond=0)
                    expires_at = (now_utc + timedelta(hours=hrs)).isoformat() + "Z"
            elif payload.get("expires_at") and str(payload.get("expires_at")).strip():
                expires_at = str(payload.get("expires_at")).strip()

            u_rec = get_user_by_username(eff_user, db_path=db_path)
            owner_uid = (u_rec.get("id") if u_rec else None) or auth_payload.get("uid")
            raw_pwd = payload.get("password")
            clean_pwd = str(raw_pwd).strip() if (raw_pwd and str(raw_pwd).strip()) else None

            share_rec = create_public_share(
                owner_username=eff_user,
                owner_user_id=owner_uid,
                target_path=canonical_rel,
                is_dir=target_is_dir,
                label=str(payload.get("label") or os.path.basename(canonical_rel)),
                expires_at=expires_at,
                password=clean_pwd,
                role=eff_role,
                max_upload_bytes=max_upload_bytes,
                db_path=db_path,
            )
            try:
                log_activity(
                    None,
                    None,
                    "PUBLIC_SHARE_CREATED",
                    f"User '{eff_user}' membuat tautan berbagi publik '{canonical_rel}'",
                    {
                        "token": share_rec["token"],
                        "path": canonical_rel,
                        "is_dir": share_rec["is_dir"],
                        "role": share_rec["role"],
                        "max_upload_bytes": share_rec["max_upload_bytes"],
                    },
                    db_path=db_path,
                )
            except Exception:
                pass
            self._send_json(200, {"success": True, "share": share_rec})
            return

        if path == "/api/v1/storage/account-shares":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            res_target = self._resolve_safe_storage_or_400(storage_dir, payload.get("target_path", ""))
            if res_target is None:
                return
            canonical_rel, target_abs = res_target
            if not canonical_rel:
                self._send_json(400, {"detail": "target_path tidak boleh kosong."})
                return

            req_role = str(payload.get("role") or "viewer").strip().lower()
            if req_role not in ("viewer", "editor", "administrator"):
                self._send_json(400, {"detail": "Peran berbagi internal harus viewer, editor, atau administrator."})
                return

            user_rec = get_user_by_username(eff_user, db_path=db_path)
            perm = resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
            ceiling = _caller_grant_ceiling_rank(perm["level"])
            if ceiling <= 0:
                self._send_json(403, {"detail": "Tidak diizinkan membagikan jalur ini secara internal."})
                return
            if _INTERNAL_ROLE_RANKS.get(req_role, 99) > ceiling:
                self._send_json(403, {"detail": "Tidak dapat memberikan peran lebih tinggi dari otoritas Anda."})
                return

            if not os.path.exists(target_abs):
                self._send_json(404, {"detail": "Berkas atau folder target tidak ditemukan."})
                return

            grantee_uname = str(payload.get("grantee_username") or "").strip().lower()
            if not grantee_uname:
                self._send_json(400, {"detail": "grantee_username wajib diisi."})
                return
            if grantee_uname == eff_user.lower():
                self._send_json(400, {"detail": "Tidak dapat membagikan ke akun sendiri."})
                return

            grantee_rec = get_user_by_username(grantee_uname, db_path=db_path)
            if not grantee_rec:
                self._send_json(404, {"detail": "Akun penerima tidak ditemukan."})
                return

            target_is_dir = os.path.isdir(target_abs)
            eff_role = req_role if target_is_dir else "viewer"
            owner_uid = user_rec.get("id") if user_rec else None

            share_rec = upsert_internal_share(
                owner_user_id=owner_uid,
                owner_username=eff_user,
                target_path=canonical_rel,
                is_dir=target_is_dir,
                grantee_user_id=int(grantee_rec["id"]),
                grantee_username=str(grantee_rec["username"]),
                role=eff_role,
                db_path=db_path,
            )
            try:
                log_activity(
                    None,
                    None,
                    "INTERNAL_SHARE_GRANTED",
                    f"User '{eff_user}' membagikan '{canonical_rel}' ke '{grantee_rec['username']}' ({eff_role})",
                    {"path": canonical_rel, "grantee": grantee_rec["username"], "role": eff_role, "grant_id": share_rec["id"]},
                    db_path=db_path,
                )
            except Exception:
                pass
            self._send_json(200, {"success": True, "share": share_rec})
            return

        if path.startswith("/api/v1/share/"):
            tail = path[len("/api/v1/share/"):].strip("/")
            if "/" in tail:
                token, action = tail.split("/", 1)
                action = action.strip("/")
            else:
                token, action = tail, ""

            if action == "auth":
                payload = self._read_json_body(content_length)
                if payload is None:
                    return
                try:
                    share = load_active_share_or_raise(token, db_path=db_path, include_secret=True)
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 404),
                        {"detail": getattr(exc, "detail", "Tautan berbagi tidak valid.")},
                    )
                    return

                pwd_hash = str(share.get("password_hash") or "").strip()
                req_pwd = str(payload.get("password") or "")
                if pwd_hash and (not req_pwd or not verify_password(req_pwd, pwd_hash)):
                    self._send_json(401, {"detail": "Kata sandi tautan tidak valid."})
                    return

                access_token = create_share_access_token(
                    share["token"],
                    pwd_hash,
                    ttl_seconds=SHARE_SESSION_TTL_SECONDS,
                )
                cookie_key = share_cookie_name(share["token"])
                cookie_val = (
                    f"{cookie_key}={access_token}; Path=/; HttpOnly; SameSite=Lax; "
                    f"Max-Age={SHARE_SESSION_TTL_SECONDS}"
                )
                extra_uploader_cookie = None
                if share.get("role") == "editor" and bool(share.get("is_dir")):
                    if not extract_uploader_sid(cookie_header=self.headers.get("Cookie")):
                        _, uploader_cookie_val = issue_uploader_sid()
                        extra_uploader_cookie = (
                            f"{UPLOADER_COOKIE_NAME}={uploader_cookie_val}; Path=/; HttpOnly; SameSite=Lax; "
                            f"Max-Age={UPLOADER_COOKIE_TTL_SECONDS}"
                        )
                body = json.dumps({
                    "success": True,
                    "token": share["token"],
                    "access_token": access_token,
                    "cookie_name": cookie_key,
                    "expires_in": SHARE_SESSION_TTL_SECONDS,
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Set-Cookie", cookie_val)
                if extra_uploader_cookie:
                    self.send_header("Set-Cookie", extra_uploader_cookie)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(body)
                return

            if action == "upload":
                try:
                    share = load_active_share_or_raise(token, db_path=db_path, include_secret=True)
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 404),
                        {"detail": getattr(exc, "detail", "Tautan berbagi tidak valid.")},
                    )
                    return

                query_tok = str((qs.get("access_token") or qs.get("share_token") or [""])[0] or "")
                hdr_tok = self.headers.get("X-Share-Auth")
                cookie_hdr = self.headers.get("Cookie")
                if not is_share_request_unlocked(
                    share,
                    query_token=query_tok,
                    header_token=hdr_tok,
                    cookie_header=cookie_hdr,
                ):
                    self._send_json(401, {"detail": "Tautan ini dilindungi kata sandi."})
                    return

                if str(share.get("role") or "viewer").strip().lower() != "editor" or not bool(share.get("is_dir")):
                    self._send_json(403, {"detail": "Tautan berbagi ini hanya memiliki izin lihat (Viewer)."})
                    return

                global_max = int(getattr(_app_config, "MAX_UPLOAD_SIZE_BYTES", 4096 * 1024 * 1024))
                share_max = share.get("max_upload_bytes")
                effective_max = min(global_max, int(share_max)) if share_max is not None else global_max

                if content_length > effective_max + 262144:
                    self._send_json(
                        413,
                        {"detail": f"Ukuran berkas melebihi batas unggahan tautan ({effective_max} byte)."},
                    )
                    return

                boundary = content_type.split("boundary=")[-1].strip().strip('"') if "boundary=" in content_type else ""
                raw_data = self.rfile.read(content_length) if content_length > 0 else b""
                file_bytes = None
                part_filename = ""
                form_filename = None
                form_subpath = None
                qs_subpath = qs.get("subpath", [None])[0]

                if boundary:
                    boundary_bytes = f"--{boundary}".encode("utf-8")
                    parts = raw_data.split(boundary_bytes)
                    for part in parts:
                        if not part or part in (b"--\r\n", b"\r\n", b"--"):
                            continue
                        if part.startswith(b"\r\n"):
                            part = part[2:]
                        header_part, sep, body = part.partition(b"\r\n\r\n")
                        if not sep:
                            continue
                        if body.endswith(b"\r\n"):
                            body = body[:-2]
                        header_text = header_part.decode("utf-8", errors="ignore")
                        if 'name="subpath"' in header_text and 'filename="' not in header_text:
                            form_subpath = body.decode("utf-8", errors="ignore")
                        elif 'name="filename"' in header_text and 'filename="' not in header_text:
                            form_filename = body.decode("utf-8", errors="ignore")
                        elif 'filename="' in header_text:
                            m = re.search(r'filename="([^"]*)"', header_text)
                            if m:
                                part_filename = m.group(1)
                            file_bytes = body

                resolved_sub = form_subpath if form_subpath is not None else (qs_subpath or "")
                try:
                    _, share_root_abs = resolve_safe_storage_target(storage_dir, share["target_path"])
                    dir_rel, dir_abs, clean_sub = resolve_share_write_dir(
                        storage_root=storage_dir,
                        share=share,
                        subpath=resolved_sub,
                        db_path=db_path,
                    )
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 400),
                        {"detail": getattr(exc, "detail", str(exc))},
                    )
                    return

                if file_bytes is None:
                    self._send_json(400, {"detail": "Berkas unggahan tidak ditemukan dalam permintaan."})
                    return

                if len(file_bytes) > effective_max:
                    self._send_json(
                        413,
                        {"detail": f"Ukuran berkas melebihi batas unggahan tautan ({effective_max} byte)."},
                    )
                    return

                chosen_name = qs.get("filename", [None])[0] or form_filename or part_filename or ""
                raw_name = str(chosen_name).strip().replace("\\", "/")
                if "\x00" in raw_name:
                    self._send_json(400, {"detail": "Nama berkas tidak valid."})
                    return
                clean_filename = os.path.basename(raw_name)
                if not clean_filename or clean_filename in (".", ".."):
                    self._send_json(400, {"detail": "Nama berkas tidak valid."})
                    return

                tmp_file = os.path.join(dir_abs, f".share_upload_{uuid.uuid4().hex[:12]}.tmp")
                try:
                    with open(tmp_file, "wb") as f_out:
                        f_out.write(file_bytes)
                        f_out.flush()
                        os.fsync(f_out.fileno())
                    with _UPLOAD_RENAME_LOCK:
                        saved_name, final_abs, renamed = resolve_non_colliding_target(
                            dir_abs, clean_filename, is_dir=False
                        )
                        final_real = os.path.realpath(final_abs)
                        if os.path.commonpath([share_root_abs, final_real]) != share_root_abs:
                            raise ValueError("Akses keluar dari folder yang dibagikan ditolak.")
                        os.replace(tmp_file, final_abs)
                except ValueError as exc:
                    if os.path.exists(tmp_file):
                        try:
                            os.remove(tmp_file)
                        except Exception:
                            pass
                    self._send_json(403, {"detail": str(exc)})
                    return
                except Exception as exc:
                    if os.path.exists(tmp_file):
                        try:
                            os.remove(tmp_file)
                        except Exception:
                            pass
                    self._send_json(500, {"detail": f"Gagal menyimpan berkas: {exc}"})
                    return

                uploader_sid = extract_uploader_sid(cookie_header=cookie_hdr)
                new_cookie_hdr = None
                if not uploader_sid:
                    uploader_sid, uploader_cookie_val = issue_uploader_sid()
                    new_cookie_hdr = (
                        f"{UPLOADER_COOKIE_NAME}={uploader_cookie_val}; Path=/; HttpOnly; SameSite=Lax; "
                        f"Max-Age={UPLOADER_COOKIE_TTL_SECONDS}"
                    )

                item_rel = f"{dir_rel}/{saved_name}" if dir_rel else saved_name
                item_sub = f"{clean_sub}/{saved_name}" if clean_sub else saved_name
                record_public_share_upload(share["token"], item_rel, uploader_sid, is_dir=False, db_path=db_path)

                client_ip = self.client_address[0] if getattr(self, "client_address", None) else "unknown"
                try:
                    log_activity(
                        None,
                        None,
                        "PUBLIC_SHARE_UPLOAD",
                        f"Unggahan publik pada tautan '{share['token']}' ({item_rel})",
                        {
                            "token": share["token"],
                            "role": share.get("role", "editor"),
                            "client_ip": client_ip,
                            "rel_path": item_rel,
                            "bytes": len(file_bytes),
                        },
                        db_path=db_path,
                    )
                except Exception:
                    pass

                st = os.stat(final_abs)
                item_payload = _build_share_item_dict(
                    token=share["token"],
                    name=saved_name,
                    item_sub=item_sub,
                    is_dir=False,
                    size=int(st.st_size),
                    mtime=int(st.st_mtime),
                    can_delete=True,
                )
                resp_body = json.dumps({
                    "success": True,
                    "filename": clean_filename,
                    "saved_name": saved_name,
                    "renamed": renamed,
                    "bytes_written": len(file_bytes),
                    "subpath": item_sub,
                    "rel_path": item_rel,
                    "item": item_payload,
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_body)))
                if new_cookie_hdr:
                    self.send_header("Set-Cookie", new_cookie_hdr)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(resp_body)
                return

            if action == "mkdir":
                payload = self._read_json_body(content_length)
                if payload is None:
                    return
                try:
                    share = load_active_share_or_raise(token, db_path=db_path, include_secret=True)
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 404),
                        {"detail": getattr(exc, "detail", "Tautan berbagi tidak valid.")},
                    )
                    return

                query_tok = str((qs.get("access_token") or qs.get("share_token") or [""])[0] or "")
                hdr_tok = self.headers.get("X-Share-Auth")
                cookie_hdr = self.headers.get("Cookie")
                if not is_share_request_unlocked(
                    share,
                    query_token=query_tok,
                    header_token=hdr_tok,
                    cookie_header=cookie_hdr,
                ):
                    self._send_json(401, {"detail": "Tautan ini dilindungi kata sandi."})
                    return

                if str(share.get("role") or "viewer").strip().lower() != "editor" or not bool(share.get("is_dir")):
                    self._send_json(403, {"detail": "Tautan berbagi ini hanya memiliki izin lihat (Viewer)."})
                    return

                try:
                    _, share_root_abs = resolve_safe_storage_target(storage_dir, share["target_path"])
                    dir_rel, dir_abs, clean_sub = resolve_share_write_dir(
                        storage_root=storage_dir,
                        share=share,
                        subpath=str(payload.get("subpath") or ""),
                        db_path=db_path,
                    )
                except Exception as exc:
                    self._send_json(
                        getattr(exc, "status_code", 400),
                        {"detail": getattr(exc, "detail", str(exc))},
                    )
                    return

                raw_name = str(payload.get("name") or "")
                try:
                    with _UPLOAD_RENAME_LOCK:
                        saved_name, final_abs, renamed = resolve_non_colliding_target(
                            dir_abs, raw_name, is_dir=True
                        )
                        final_real = os.path.realpath(final_abs)
                        if os.path.commonpath([share_root_abs, final_real]) != share_root_abs:
                            self._send_json(403, {"detail": "Akses keluar dari folder yang dibagikan ditolak."})
                            return
                        os.makedirs(final_abs, exist_ok=False)
                except ValueError as exc:
                    self._send_json(400, {"detail": str(exc)})
                    return

                uploader_sid = extract_uploader_sid(cookie_header=cookie_hdr)
                new_cookie_hdr = None
                if not uploader_sid:
                    uploader_sid, uploader_cookie_val = issue_uploader_sid()
                    new_cookie_hdr = (
                        f"{UPLOADER_COOKIE_NAME}={uploader_cookie_val}; Path=/; HttpOnly; SameSite=Lax; "
                        f"Max-Age={UPLOADER_COOKIE_TTL_SECONDS}"
                    )

                item_rel = f"{dir_rel}/{saved_name}" if dir_rel else saved_name
                item_sub = f"{clean_sub}/{saved_name}" if clean_sub else saved_name
                record_public_share_upload(share["token"], item_rel, uploader_sid, is_dir=True, db_path=db_path)

                client_ip = self.client_address[0] if getattr(self, "client_address", None) else "unknown"
                try:
                    log_activity(
                        None,
                        None,
                        "PUBLIC_SHARE_MKDIR",
                        f"Pembuatan folder publik pada tautan '{share['token']}' ({item_rel})",
                        {
                            "token": share["token"],
                            "role": share.get("role", "editor"),
                            "client_ip": client_ip,
                            "rel_path": item_rel,
                        },
                        db_path=db_path,
                    )
                except Exception:
                    pass

                resp_body = json.dumps({
                    "success": True,
                    "name": saved_name,
                    "saved_name": saved_name,
                    "renamed": renamed,
                    "subpath": item_sub,
                    "rel_path": item_rel,
                }).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(resp_body)))
                if new_cookie_hdr:
                    self.send_header("Set-Cookie", new_cookie_hdr)
                self.send_header("Access-Control-Allow-Origin", "*")
                self.end_headers()
                self.wfile.write(resp_body)
                return

            if action == "delete":
                payload = self._read_json_body(content_length)
                if payload is None:
                    return
                self._handle_public_share_delete_dev(
                    token=token,
                    subpath=str(payload.get("subpath") or ""),
                    qs=qs,
                    db_path=db_path,
                    storage_dir=storage_dir,
                )
                return

        self._send_json(404, {"detail": f"Endpoint POST {path} tidak ditemukan"})

    def _handle_public_share_delete_dev(
        self,
        token: str,
        subpath: str,
        qs: dict,
        db_path: str,
        storage_dir: str,
    ):
        try:
            share = load_active_share_or_raise(token, db_path=db_path, include_secret=True)
        except Exception as exc:
            self._send_json(
                getattr(exc, "status_code", 404),
                {"detail": getattr(exc, "detail", "Tautan berbagi tidak valid.")},
            )
            return

        query_tok = str((qs.get("access_token") or qs.get("share_token") or [""])[0] or "")
        hdr_tok = self.headers.get("X-Share-Auth")
        cookie_hdr = self.headers.get("Cookie")
        if not is_share_request_unlocked(
            share,
            query_token=query_tok,
            header_token=hdr_tok,
            cookie_header=cookie_hdr,
        ):
            self._send_json(401, {"detail": "Tautan ini dilindungi kata sandi."})
            return

        share_role = str(share.get("role") or "viewer").strip().lower()
        if share_role != "editor" or not bool(share.get("is_dir")):
            self._send_json(403, {"detail": "Tautan berbagi ini tidak mengizinkan penghapusan."})
            return

        raw_sub = str(subpath or "").strip().replace("\\", "/").strip("/")
        if not raw_sub:
            self._send_json(403, {"detail": "Tidak diizinkan menghapus folder root tautan berbagi."})
            return

        try:
            target_rel, target_abs, clean_sub = resolve_share_subpath_target(
                storage_root=storage_dir,
                share=share,
                subpath=raw_sub,
                db_path=db_path,
            )
        except Exception as exc:
            self._send_json(
                getattr(exc, "status_code", 400),
                {"detail": getattr(exc, "detail", str(exc))},
            )
            return

        if not clean_sub:
            self._send_json(403, {"detail": "Tidak diizinkan menghapus folder root tautan berbagi."})
            return

        uploader_sid = extract_uploader_sid(cookie_header=cookie_hdr)
        if not uploader_sid or not check_session_can_delete_target(
            share["token"], target_rel, target_abs, uploader_sid, db_path=db_path
        ):
            self._send_json(403, {"detail": "Hanya item yang diunggah dari sesi peramban ini yang dapat dihapus."})
            return

        is_dir = os.path.isdir(target_abs)
        if is_dir:
            shutil.rmtree(target_abs)
        else:
            os.remove(target_abs)
        remove_public_share_upload_records(share["token"], target_rel, is_dir=is_dir, db_path=db_path)

        client_ip = self.client_address[0] if getattr(self, "client_address", None) else "unknown"
        try:
            log_activity(
                None,
                None,
                "PUBLIC_SHARE_ITEM_DELETE",
                f"Penghapusan item publik pada tautan '{share['token']}' ({target_rel})",
                {
                    "token": share["token"],
                    "role": share.get("role", "editor"),
                    "client_ip": client_ip,
                    "rel_path": target_rel,
                    "is_dir": is_dir,
                },
                db_path=db_path,
            )
        except Exception:
            pass

        self._send_json(
            200,
            {
                "success": True,
                "deleted_subpath": clean_sub,
                "rel_path": target_rel,
                "is_dir": is_dir,
            },
        )

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query)
        db_path = _dev_db_path()
        storage_dir = _dev_storage_dir()

        if path.startswith("/api/v1/share/"):
            tail = path[len("/api/v1/share/"):].strip("/")
            if "/" in tail:
                token, action = tail.split("/", 1)
                action = action.strip("/")
            else:
                token, action = tail, ""
            if action == "item":
                subpath = str(qs.get("subpath", [""])[0] or "")
                self._handle_public_share_delete_dev(
                    token=token,
                    subpath=subpath,
                    qs=qs,
                    db_path=db_path,
                    storage_dir=storage_dir,
                )
                return

        if path.startswith("/api/v1/auth/users/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            user_id_str = path.split("/api/v1/auth/users/")[1].strip("/")
            if not user_id_str.isdigit():
                self._send_json(400, {"detail": "user_id tidak valid"})
                return
            user_id = int(user_id_str)
            user_rec = get_user_by_id(user_id, db_path=db_path)
            if not user_rec:
                self._send_json(404, {"detail": "Pengguna tidak ditemukan."})
                return
            if is_admin_username(user_rec["username"]):
                self._send_json(400, {"detail": "Akun administrator utama tidak dapat dihapus."})
                return
            target_role = normalize_user_role(user_rec.get("role"))
            if target_role in ("admin", "root") and _count_other_admins(user_id, db_path=db_path) == 0:
                self._send_json(
                    400,
                    {"detail": "Administrator terakhir tidak dapat dihapus untuk mencegah penguncian sistem."},
                )
                return
            success = delete_user_by_id(user_id, db_path=db_path)
            if success:
                try:
                    remove_unix_and_samba_user(user_rec["username"])
                    sync_samba_configuration(storage_dir=storage_dir, db_path=db_path)
                except Exception:
                    pass
            self._send_json(200, {"status": "ok", "message": f"Pengguna '{user_rec['username']}' berhasil dihapus."})
            return

        if path.startswith("/api/v1/devices/"):
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            caller_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = int(caller_rec["id"]) if caller_rec else -1
            device_id = path[len("/api/v1/devices/"):].strip("/")
            with get_db(db_path) as conn:
                dev_row = conn.execute("SELECT user_id FROM devices WHERE device_id = ?", (device_id,)).fetchone()
                if not dev_row:
                    self._send_json(404, {"detail": "Perangkat tidak ditemukan"})
                    return
                if not is_admin and int(dev_row["user_id"] or -1) != caller_uid:
                    self._send_json(403, {"detail": "Tidak diizinkan menghapus perangkat milik pengguna lain."})
                    return
                conn.execute("DELETE FROM devices WHERE device_id = ?", (device_id,))
            log_activity(device_id=device_id, task_id=None, action="DEVICE_DELETED", message=f"Perangkat {device_id} dihapus.")
            self._send_json(200, {"status": "ok", "message": f"Perangkat {device_id} berhasil dihapus"})
            return

        if path.startswith("/api/v1/tasks/"):
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            task_id = path[len("/api/v1/tasks/"):].strip("/")
            with get_db(db_path) as conn:
                row = conn.execute("SELECT username FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
                if not row:
                    self._send_json(404, {"detail": "Tugas tidak ditemukan"})
                    return
                if not is_admin and str(row["username"] or "").strip().lower() != eff_user:
                    self._send_json(403, {"detail": "Tidak diizinkan menghapus tugas milik pengguna lain."})
                    return
                conn.execute("DELETE FROM files WHERE task_id = ?", (task_id,))
                conn.execute("DELETE FROM upload_sessions WHERE task_id = ?", (task_id,))
                conn.execute("DELETE FROM backup_tasks WHERE task_id = ?", (task_id,))
            self._send_json(200, {"status": "deleted", "task_id": task_id})
            return

        if path.startswith("/api/v1/vms/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            vm_id = path.split("/api/v1/vms/")[1].strip("/")
            success = delete_managed_vm(vm_id)
            if success:
                self._send_json(200, {"status": "ok", "action": "delete", "vm_id": vm_id, "message": f"VM {vm_id} berhasil dihapus dari server."})
                return
            self._send_json(404, {"error": f"Virtual Machine '{vm_id}' tidak ditemukan"})
            return

        if path.startswith("/api/v1/storage/shares/"):
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            token = path[len("/api/v1/storage/shares/"):].strip("/")
            can_revoke_as_admin = bool(is_admin)
            if not can_revoke_as_admin:
                existing_share = get_public_share(token, db_path=db_path, include_secret=False)
                if not existing_share:
                    self._send_json(404, {"detail": "Tautan berbagi tidak ditemukan."})
                    return
                if str(existing_share.get("owner_username") or "").strip().lower() != eff_user.lower():
                    user_rec = get_user_by_username(eff_user, db_path=db_path)
                    s_perm = resolve_effective_path_permission(
                        str(existing_share.get("target_path") or ""),
                        user_rec,
                        allowed_list,
                        is_admin=False,
                        db_path=db_path,
                    )
                    if s_perm["level"] == "administrator":
                        can_revoke_as_admin = True
            ok, reason = revoke_public_share(
                token=token,
                requester_username=eff_user,
                is_admin=can_revoke_as_admin,
                db_path=db_path,
            )
            if not ok and reason == "not_found":
                self._send_json(404, {"detail": "Tautan berbagi tidak ditemukan."})
                return
            if not ok and reason == "forbidden":
                self._send_json(403, {"detail": "Tidak diizinkan mencabut tautan milik pengguna lain."})
                return
            try:
                log_activity(
                    None,
                    None,
                    "PUBLIC_SHARE_REVOKED",
                    f"User '{eff_user}' mencabut tautan berbagi publik '{token}'",
                    {"token": token},
                    db_path=db_path,
                )
            except Exception:
                pass
            self._send_json(200, {"success": True, "token": token, "status": "revoked"})
            return

        if path.startswith("/api/v1/storage/account-shares/"):
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            grant_id_str = path[len("/api/v1/storage/account-shares/"):].strip("/")
            if not grant_id_str.isdigit():
                self._send_json(400, {"detail": "grant_id tidak valid."})
                return
            grant_id = int(grant_id_str)
            grant = get_internal_share_by_id(grant_id, db_path=db_path)
            if not grant:
                self._send_json(404, {"detail": "Izin berbagi internal tidak ditemukan."})
                return
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            caller_uid = user_rec.get("id") if user_rec else None
            is_grantee = bool(
                (caller_uid is not None and int(caller_uid) == int(grant["grantee_user_id"]))
                or str(grant.get("grantee_username") or "").strip().lower() == eff_user.lower()
            )
            if not is_grantee:
                perm = resolve_effective_path_permission(grant["target_path"], user_rec, allowed_list, is_admin, db_path=db_path)
                if perm["level"] not in ("system_admin", "owner", "administrator"):
                    self._send_json(403, {"detail": "Tidak diizinkan mencabut izin berbagi internal ini."})
                    return
            delete_internal_share(grant_id, db_path=db_path)
            try:
                log_activity(
                    None,
                    None,
                    "INTERNAL_SHARE_REVOKED",
                    f"User '{eff_user}' mencabut izin berbagi '{grant['target_path']}' dari '{grant['grantee_username']}'",
                    {"grant_id": grant_id, "path": grant["target_path"], "grantee": grant["grantee_username"]},
                    db_path=db_path,
                )
            except Exception:
                pass
            self._send_json(200, {"success": True, "id": grant_id, "status": "revoked"})
            return

        self._send_json(404, {"detail": f"Endpoint DELETE {path} tidak ditemukan"})

    def _handle_update_account_share_dev(self, path: str, qs: dict, content_length: int, db_path: str):
        grant_id_str = path[len("/api/v1/storage/account-shares/"):].strip("/")
        if not grant_id_str.isdigit():
            self._send_json(400, {"detail": "grant_id tidak valid."})
            return
        grant_id = int(grant_id_str)
        auth_ctx = self._require_auth_dev(qs)
        if not auth_ctx:
            return
        eff_user, allowed_list, is_admin, _, _ = auth_ctx
        payload = self._read_json_body(content_length)
        if payload is None:
            return
        req_role = str(payload.get("role") or "").strip().lower()
        if req_role not in ("viewer", "editor", "administrator"):
            self._send_json(400, {"detail": "Peran berbagi internal harus viewer, editor, atau administrator."})
            return
        grant = get_internal_share_by_id(grant_id, db_path=db_path)
        if not grant:
            self._send_json(404, {"detail": "Izin berbagi internal tidak ditemukan."})
            return
        user_rec = get_user_by_username(eff_user, db_path=db_path)
        perm = resolve_effective_path_permission(grant["target_path"], user_rec, allowed_list, is_admin, db_path=db_path)
        ceiling = _caller_grant_ceiling_rank(perm["level"])
        if ceiling <= 0:
            self._send_json(403, {"detail": "Tidak diizinkan mengubah izin berbagi internal untuk jalur ini."})
            return
        if _INTERNAL_ROLE_RANKS.get(req_role, 99) > ceiling:
            self._send_json(403, {"detail": "Tidak dapat memberikan peran lebih tinggi dari otoritas Anda."})
            return
        eff_role = req_role if bool(grant["is_dir"]) else "viewer"
        updated = update_internal_share_role(grant_id, eff_role, db_path=db_path)
        if not updated:
            self._send_json(404, {"detail": "Izin berbagi internal tidak ditemukan."})
            return
        try:
            log_activity(
                None,
                None,
                "INTERNAL_SHARE_UPDATED",
                f"User '{eff_user}' memperbarui izin '{grant['target_path']}' untuk '{grant['grantee_username']}' menjadi '{eff_role}'",
                {"grant_id": grant_id, "path": grant["target_path"], "role": eff_role},
                db_path=db_path,
            )
        except Exception:
            pass
        self._send_json(200, {"success": True, "share": updated})

    def do_PATCH(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query)
        content_length = int(self.headers.get("Content-Length", 0))
        db_path = _dev_db_path()
        if path.startswith("/api/v1/storage/account-shares/"):
            self._handle_update_account_share_dev(path, qs, content_length, db_path)
            return
        self._send_json(404, {"detail": f"Endpoint PATCH {path} tidak ditemukan"})

    def do_PUT(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path.rstrip("/")
        qs = urllib.parse.parse_qs(parsed.query)
        content_length = int(self.headers.get("Content-Length", 0))
        db_path = _dev_db_path()
        storage_dir = _dev_storage_dir()

        if path == "/api/v1/auth/me/workspace-prefs":
            auth_ctx = self._require_auth_dev(qs, allow_stream_scope=False)
            if not auth_ctx:
                return
            eff_user, _, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            uid = user_rec.get("id") if user_rec else None
            if uid is None:
                self._send_json(401, {"detail": "Akun pengguna tidak ditemukan."})
                return
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            uid_int = int(uid)

            if "recent_files" in payload:
                recent_out = _sanitize_recent_files_list(payload.get("recent_files") or [])
                set_user_preference(uid_int, "recent_files", json.dumps(recent_out), db_path=db_path)
            else:
                try:
                    recent_out = _sanitize_recent_files_list(
                        json.loads(get_user_preference(uid_int, "recent_files", "[]", db_path=db_path) or "[]")
                    )
                except Exception:
                    recent_out = []

            if "favorite_folders" in payload:
                fav_out = _sanitize_favorite_folders_list(payload.get("favorite_folders") or [])
                set_user_preference(uid_int, "favorite_folders", json.dumps(fav_out), db_path=db_path)
            else:
                try:
                    fav_out = _sanitize_favorite_folders_list(
                        json.loads(get_user_preference(uid_int, "favorite_folders", "[]", db_path=db_path) or "[]")
                    )
                except Exception:
                    fav_out = []

            if "dashboard_layout" in payload:
                raw_layout = payload.get("dashboard_layout")
                if raw_layout is None:
                    layout_out = None
                    set_user_preference(uid_int, "dashboard_layout", "", db_path=db_path)
                else:
                    layout_out = sanitize_dashboard_layout(raw_layout, is_admin=is_admin)
                    set_user_preference(
                        uid_int,
                        "dashboard_layout",
                        json.dumps(layout_out) if layout_out is not None else "",
                        db_path=db_path,
                    )
            else:
                try:
                    layout_raw = get_user_preference(uid_int, "dashboard_layout", "", db_path=db_path)
                    layout_out = sanitize_dashboard_layout(json.loads(layout_raw), is_admin=is_admin) if layout_raw else None
                except Exception:
                    layout_out = None

            self._send_json(200, {
                "status": "ok",
                "recent_files": recent_out,
                "favorite_folders": fav_out,
                "dashboard_layout": layout_out,
            })
            return

        if path == "/api/v1/storage/gallery/config":
            auth_ctx = self._require_auth_dev(qs)
            if not auth_ctx:
                return
            eff_user, allowed_list, is_admin, _, _ = auth_ctx
            user_rec = get_user_by_username(eff_user, db_path=db_path)
            uid = user_rec.get("id") if user_rec else None
            if uid is None:
                self._send_json(401, {"detail": "Akun pengguna tidak ditemukan."})
                return
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            cleaned = []
            for raw_p in (payload.get("folders") or []):
                try:
                    canon_rel, target_abs = resolve_safe_storage_target(storage_dir, str(raw_p))
                except ValueError:
                    continue
                if not canon_rel or not os.path.isdir(target_abs):
                    continue
                perm = resolve_effective_path_permission(canon_rel, user_rec, allowed_list, is_admin, db_path=db_path)
                if perm["level"] == "none":
                    self._send_json(403, {"detail": f"Tidak memiliki izin akses ke folder '{canon_rel}'."})
                    return
                if canon_rel not in cleaned:
                    cleaned.append(canon_rel)
            set_user_preference(int(uid), "gallery_folders", json.dumps(cleaned), db_path=db_path)
            invalidate_gallery_scan_cache()
            self._send_json(200, {
                "configured": len(cleaned) > 0,
                "folders": cleaned,
            })
            return

        if path.startswith("/api/v1/storage/account-shares/"):
            self._handle_update_account_share_dev(path, qs, content_length, db_path)
            return

        if path == "/api/v1/storage/shares/settings":
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            payload = self._read_json_body(content_length)
            if payload is None:
                return
            try:
                clean_url = set_public_base_url(str(payload.get("public_base_url") or ""), db_path=db_path)
            except ValueError as exc:
                self._send_json(400, {"detail": str(exc)})
                return
            self._send_json(200, {"success": True, "public_base_url": clean_url})
            return

        if path.startswith("/api/v1/auth/users/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            user_id_str = path.split("/api/v1/auth/users/")[1].strip("/")
            if not user_id_str.isdigit():
                self._send_json(400, {"detail": "user_id tidak valid"})
                return
            user_id = int(user_id_str)
            user_rec = get_user_by_id(user_id, db_path=db_path)
            if not user_rec:
                self._send_json(404, {"detail": "Pengguna tidak ditemukan."})
                return
            payload = self._read_json_body(content_length)
            if payload is None:
                return

            if payload.get("role") is not None:
                role_to_set = str(payload.get("role")).strip().lower()
                if role_to_set == "staff":
                    role_to_set = "user"
                if role_to_set not in _VALID_USER_ROLES:
                    self._send_json(400, {"detail": "Peran pengguna harus 'admin' atau 'user'."})
                    return
            else:
                role_to_set = normalize_user_role(user_rec.get("role"))

            cur_role = normalize_user_role(user_rec.get("role"))
            if (cur_role in ("admin", "root") or is_admin_username(user_rec["username"])) and role_to_set != "admin":
                if is_admin_username(user_rec["username"]) or _count_other_admins(user_id, db_path=db_path) == 0:
                    self._send_json(
                        400,
                        {"detail": "Tidak dapat menurunkan peran akun administrator utama atau administrator terakhir."},
                    )
                    return

            new_password = payload.get("password") or None
            if new_password is not None and len(new_password) < 4:
                self._send_json(400, {"detail": "Kata sandi akun minimal 4 karakter."})
                return

            if payload.get("allowed_disks") is not None:
                disks_to_set = _parse_allowed_disks_dev(payload.get("allowed_disks"))
            else:
                disks_to_set = _parse_allowed_disks_dev(user_rec.get("allowed_disks", "[]"))

            updated = create_or_update_user(
                username=user_rec["username"],
                password=new_password,
                role=role_to_set,
                allowed_disks=disks_to_set,
                db_path=db_path,
            )
            try:
                if new_password:
                    sync_unix_and_samba_user(updated["username"], password=new_password, uid_hint=updated["id"], db_path=db_path)
                sync_samba_configuration(storage_dir=storage_dir, db_path=db_path)
            except Exception:
                pass
            self._send_json(200, {
                "id": updated["id"],
                "username": updated["username"],
                "role": normalize_user_role(updated.get("role")),
                "allowed_disks": updated["allowed_disks"],
                "created_at": str(updated.get("created_at") or ""),
            })
            return

        if path.startswith("/api/v1/vms/"):
            auth_ctx = self._require_auth_dev(qs, require_admin=True)
            if not auth_ctx:
                return
            vm_id = path.split("/api/v1/vms/")[1].strip("/")
            existing = get_managed_vm(vm_id)
            if not existing:
                self._send_json(404, {"error": f"Virtual Machine '{vm_id}' tidak ditemukan"})
                return
            try:
                payload = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length > 0 else {}
            except Exception:
                self._send_json(400, {"error": "Invalid JSON body"})
                return
            merged = {**existing, **payload}
            merged.pop("_db_snapshot", None)
            saved = upsert_managed_vm(merged)
            if not saved:
                self._send_json(404, {"error": f"Virtual Machine '{vm_id}' telah dihapus"})
                return
            if isinstance(saved, dict):
                saved.pop("_db_snapshot", None)
            self._send_json(200, saved)
            return

        self._send_json(404, {"detail": f"Endpoint PUT {path} tidak ditemukan"})


def _bg_gc_worker_dev():
    while True:
        try:
            time.sleep(1800)  # Setiap 30 menit
            run_cleanup_temp_dev(1.0)
        except Exception:
            pass


def run_standalone_server(port: int = PORT, host: str = HOST):
    """Menjalankan server standalone HTTP pada port yang ditentukan."""
    global _active_http_server
    db_path = _dev_db_path()
    storage_dir = _dev_storage_dir()
    init_db(db_path)
    try:
        initialize_smb_on_startup(db_path=db_path, storage_dir=storage_dir)
    except Exception as exc:
        print(f"[SMB] Inisialisasi SMB dilewati: {exc}")
    gc_t = threading.Thread(target=_bg_gc_worker_dev, daemon=True)
    gc_t.start()
    server = ThreadedHTTPServer((host, port), NativeBackupHandler)
    _active_http_server = server
    print("=" * 75)
    print(f"🚀 [MyServer Native Backend Engine] AKTIF")
    print(f"   * Status  : ONLINE (Standard Library HTTP Engine)")
    print(f"   * Alamat  : http://{host}:{port}")
    print(f"   * Health  : http://{host}:{port}/health")
    print(f"   * Storage : {storage_dir}")
    print(f"   * Data DB : {db_path}")
    print("=" * 75)
    print("Tekan Ctrl+C untuk menghentikan server.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nMenghentikan server...")
    finally:
        _active_http_server = None
        try:
            stop_backend_smbd()
        except Exception:
            pass
        server.server_close()


if __name__ == "__main__":
    run_standalone_server()
