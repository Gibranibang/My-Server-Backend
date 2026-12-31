"""
Backup Tasks Router for MyServer Native Backend
"""

import hashlib
import json
import os
import re
from typing import List, Optional, Dict, Any
from fastapi import APIRouter, Depends, HTTPException, status, Query
from app.auth import get_control_plane_user
from app.models import TaskCreateRequest, TaskResponse
from app.config import STORAGE_DIR, is_admin_username
from app.services.smb_manager import resolve_safe_storage_target, is_storage_path_forbidden
from app.services.backup_marker import BackupMarkerMissingError, ensure_backup_folder_marker
from app.database import upsert_task, upsert_device, get_db, log_activity, DB_PATH

router = APIRouter(
    prefix="/api/v1/tasks",
    tags=["Backup Tasks"],
    dependencies=[Depends(get_control_plane_user)],
)


def _assert_target_folder_acl_or_403(target_folder: str, caller: Dict[str, Any]) -> str:
    clean_raw = str(target_folder or "").replace("\\", "/").strip("/")
    if not clean_raw:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Folder tujuan backup wajib diisi.",
        )
    try:
        safe_rel, _ = resolve_safe_storage_target(STORAGE_DIR, clean_raw)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))

    uname = str(caller.get("username") or "").strip().lower()
    is_admin = bool(caller.get("is_admin")) or is_admin_username(uname)
    raw_disks = caller.get("allowed_disks")
    if isinstance(raw_disks, list):
        allowed_disks = [str(d).strip() for d in raw_disks if str(d).strip()]
    elif isinstance(raw_disks, str):
        try:
            parsed = json.loads(raw_disks)
            allowed_disks = [str(d).strip() for d in parsed if str(d).strip()] if isinstance(parsed, list) else []
        except Exception:
            allowed_disks = [d.strip() for d in raw_disks.split(",") if d.strip()]
    else:
        allowed_disks = []

    if is_storage_path_forbidden(safe_rel, uname, allowed_disks, is_admin=is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan mencadangkan ke disk atau folder di luar hak akses akun Anda.",
        )
    return safe_rel


@router.post("", response_model=TaskResponse)
def create_or_update_task(
    req: TaskCreateRequest,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Membuat atau memperbarui konfigurasi tugas cadangan dengan isolasi kepemilikan."""
    caller_name = str(caller["username"]).strip().lower()
    caller_uid = int(caller["user_id"])
    is_admin = bool(caller["is_admin"])

    fields_set = getattr(req, "model_fields_set", None) or getattr(req, "__fields_set__", None)
    raw_req_user = getattr(req, "username", None)
    req_user_clean = str(raw_req_user).strip().lower() if raw_req_user is not None else ""
    username_supplied = ("username" in fields_set) if fields_set is not None else (raw_req_user is not None)

    if not is_admin and username_supplied and req_user_clean and req_user_clean != caller_name:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan membuat tugas untuk pengguna lain.",
        )

    with get_db(DB_PATH) as conn:
        existing_task = conn.execute(
            "SELECT username, target_folder, total_files FROM backup_tasks WHERE task_id = ?",
            (req.task_id,),
        ).fetchone()
        if not is_admin and existing_task is not None:
            task_owner = str(existing_task["username"] or "").strip().lower()
            if task_owner != caller_name:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tidak diizinkan mengubah tugas atau perangkat milik pengguna lain.",
                )

        dev_row = conn.execute(
            "SELECT d.user_id, u.username FROM devices d LEFT JOIN users u ON d.user_id = u.id WHERE d.device_id = ?",
            (req.device_id,),
        ).fetchone()
        if not is_admin and dev_row is not None:
            dev_owner = str(dev_row["username"] or "").strip().lower()
            if int(dev_row["user_id"] or -1) != caller_uid and dev_owner != caller_name:
                raise HTTPException(
                    status_code=status.HTTP_403_FORBIDDEN,
                    detail="Tidak diizinkan mengubah tugas atau perangkat milik pengguna lain.",
                )

    safe_target_folder = _assert_target_folder_acl_or_403(req.target_folder, caller)
    eff_username = req_user_clean if (is_admin and username_supplied and req_user_clean) else caller_name
    eff_device_id = req.device_id
    if dev_row is None:
        up_dev = upsert_device(
            device_id=req.device_id,
            user_id=caller_uid,
            device_name=req.task_name or req.device_id,
            device_type="android",
            app_version="1.0",
            db_path=DB_PATH,
        )
        eff_device_id = str((up_dev or {}).get("device_id") or req.device_id).strip() or req.device_id

    norm_target_l = safe_target_folder.lower()
    with get_db(DB_PATH) as conn:
        same_scope_rows = conn.execute(
            """
            SELECT task_id, total_files, total_bytes, created_at
            FROM backup_tasks
            WHERE device_id = ?
              AND LOWER(username) = ?
              AND LOWER(REPLACE(TRIM(target_folder, '/'), '\\', '/')) = ?
            ORDER BY COALESCE(total_files, 0) DESC, COALESCE(total_bytes, 0) DESC, created_at ASC, task_id ASC
            """,
            (eff_device_id, eff_username, norm_target_l),
        ).fetchall()

    if not same_scope_rows and str(req.task_id or "").startswith("android_backup_"):
        with get_db(DB_PATH) as conn:
            same_scope_rows = conn.execute(
                """
                SELECT task_id, total_files, total_bytes, created_at
                FROM backup_tasks
                WHERE LOWER(username) = ?
                  AND LOWER(REPLACE(TRIM(target_folder, '/'), '\\', '/')) = ?
                  AND task_id LIKE 'android_backup_%'
                ORDER BY COALESCE(total_files, 0) DESC, COALESCE(total_bytes, 0) DESC, created_at ASC, task_id ASC
                """,
                (eff_username, norm_target_l),
            ).fetchall()

    reused_across_device = False
    if same_scope_rows:
        canonical_task_id = str(same_scope_rows[0]["task_id"])
        dup_ids = [
            str(r["task_id"])
            for r in same_scope_rows[1:]
            if str(r["task_id"]) and str(r["task_id"]) != canonical_task_id
        ]
        reused_across_device = True
    else:
        canonical_task_id = req.task_id
        dup_ids = []
        if existing_task is not None:
            existing_target_l = str(existing_task["target_folder"] or "").replace("\\", "/").strip("/").lower()
            if existing_target_l and existing_target_l != norm_target_l:
                existing_has_files = int(existing_task["total_files"] or 0) > 0
                if not existing_has_files:
                    with get_db(DB_PATH) as conn:
                        existing_has_files = conn.execute(
                            "SELECT 1 FROM files WHERE task_id = ? LIMIT 1",
                            (req.task_id,),
                        ).fetchone() is not None
                if existing_has_files:
                    folder_hash = hashlib.sha256(f"{eff_username}:{norm_target_l}".encode("utf-8")).hexdigest()[:8]
                    if str(req.task_id or "").startswith("android_backup_"):
                        dev_part = re.sub(r"[^A-Za-z0-9_-]", "", str(eff_device_id or "")).strip()[:16] or "android"
                        canonical_task_id = f"android_backup_{dev_part}_{folder_hash}"
                    else:
                        canonical_task_id = f"{str(req.task_id or 'task').strip()[:48]}_{folder_hash}"

    task_data = upsert_task(
        task_id=canonical_task_id,
        device_id=eff_device_id,
        task_name=req.task_name,
        target_folder=safe_target_folder,
        sync_mode=req.sync_mode,
        username=eff_username,
        db_path=DB_PATH,
    )

    if reused_across_device and str(task_data.get("device_id") or "") != eff_device_id:
        with get_db(DB_PATH) as conn:
            conn.execute(
                "UPDATE backup_tasks SET device_id = ? WHERE task_id = ?",
                (eff_device_id, canonical_task_id),
            )
            refreshed_dev = conn.execute(
                "SELECT * FROM backup_tasks WHERE task_id = ?",
                (canonical_task_id,),
            ).fetchone()
            if refreshed_dev:
                task_data = dict(refreshed_dev)

    if dup_ids:
        with get_db(DB_PATH) as conn:
            for dup_id in dup_ids:
                conn.execute(
                    "UPDATE OR IGNORE files SET task_id = ? WHERE task_id = ?",
                    (canonical_task_id, dup_id),
                )
                conn.execute("DELETE FROM upload_sessions WHERE task_id = ?", (dup_id,))
                conn.execute("DELETE FROM files WHERE task_id = ?", (dup_id,))
                conn.execute("DELETE FROM backup_tasks WHERE task_id = ?", (dup_id,))
            counts = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(file_size), 0) FROM files WHERE task_id = ? AND status = 'active'",
                (canonical_task_id,),
            ).fetchone()
            conn.execute(
                "UPDATE backup_tasks SET total_files = ?, total_bytes = ? WHERE task_id = ?",
                (int(counts[0] or 0), int(counts[1] or 0), canonical_task_id),
            )
            refreshed = conn.execute(
                "SELECT * FROM backup_tasks WHERE task_id = ?",
                (canonical_task_id,),
            ).fetchone()
            if refreshed:
                task_data = dict(refreshed)

    try:
        ensure_backup_folder_marker(
            storage_dir=STORAGE_DIR,
            target_folder=safe_target_folder,
            task_id=canonical_task_id,
            device_id=eff_device_id,
            username=eff_username,
            existing_total_files=int(task_data.get("total_files") or 0),
            resolve_fn=resolve_safe_storage_target,
        )
    except BackupMarkerMissingError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        )

    log_activity(
        device_id=eff_device_id,
        task_id=canonical_task_id,
        action="TASK_CONFIGURED",
        message=f"Tugas '{req.task_name}' dikonfigurasi ke folder '{safe_target_folder}'.",
        details={"mode": req.sync_mode, "username": eff_username},
        db_path=DB_PATH,
    )

    return TaskResponse(**task_data)


@router.get("", response_model=List[TaskResponse])
def list_tasks(
    device_id: Optional[str] = Query(None),
    username: Optional[str] = Query(None),
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Mengambil daftar tugas cadangan dengan isolasi multi-user."""
    caller_name = str(caller["username"]).strip().lower()
    is_admin = bool(caller["is_admin"])
    with get_db(DB_PATH) as conn:
        if not is_admin:
            if device_id:
                rows = conn.execute(
                    "SELECT * FROM backup_tasks WHERE device_id = ? AND LOWER(username) = LOWER(?) ORDER BY created_at DESC",
                    (device_id, caller_name),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM backup_tasks WHERE LOWER(username) = LOWER(?) ORDER BY created_at DESC",
                    (caller_name,),
                ).fetchall()
        else:
            req_user = str(username or "").strip()
            if req_user and device_id:
                rows = conn.execute(
                    "SELECT * FROM backup_tasks WHERE device_id = ? AND LOWER(username) = LOWER(?) ORDER BY created_at DESC",
                    (device_id, req_user),
                ).fetchall()
            elif req_user:
                rows = conn.execute(
                    "SELECT * FROM backup_tasks WHERE LOWER(username) = LOWER(?) ORDER BY created_at DESC",
                    (req_user,),
                ).fetchall()
            elif device_id:
                rows = conn.execute(
                    "SELECT * FROM backup_tasks WHERE device_id = ? ORDER BY created_at DESC",
                    (device_id,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM backup_tasks ORDER BY created_at DESC").fetchall()
        return [TaskResponse(**dict(r)) for r in rows]


@router.get("/{task_id}", response_model=TaskResponse)
def get_task(
    task_id: str,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Mengambil detail satu tugas cadangan (hanya pemilik atau admin)."""
    caller_name = str(caller["username"]).strip().lower()
    is_admin = bool(caller["is_admin"])
    with get_db(DB_PATH) as conn:
        row = conn.execute("SELECT * FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tugas tidak ditemukan")
        row_dict = dict(row)
        if not is_admin and str(row_dict.get("username") or "").strip().lower() != caller_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tidak diizinkan mengakses tugas milik pengguna lain.",
            )
        return TaskResponse(**row_dict)


@router.delete("/{task_id}")
def delete_task(
    task_id: str,
    caller: Dict[str, Any] = Depends(get_control_plane_user),
):
    """Menghapus tugas cadangan beserta berkas dan sesi terkait (hanya pemilik atau admin)."""
    caller_name = str(caller["username"]).strip().lower()
    is_admin = bool(caller["is_admin"])
    with get_db(DB_PATH) as conn:
        row = conn.execute("SELECT username FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tugas tidak ditemukan")
        if not is_admin and str(row["username"] or "").strip().lower() != caller_name:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Tidak diizinkan menghapus tugas milik pengguna lain.",
            )
        conn.execute("DELETE FROM files WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM upload_sessions WHERE task_id = ?", (task_id,))
        conn.execute("DELETE FROM backup_tasks WHERE task_id = ?", (task_id,))
    return {"status": "deleted", "task_id": task_id}
