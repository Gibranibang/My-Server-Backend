"""
Backup Engine Router for MyServer Native Backend
Core Endpoints: Deduplication, Chunked Streaming Upload, File Merge & Commit
"""

import asyncio
import contextlib
import json
import os
import re
import shutil
import hashlib
import threading
import time
import uuid
from typing import List, Optional, Dict, Any, Tuple
from fastapi import APIRouter, HTTPException, status, UploadFile, File, Form, Query, Depends, Body
from fastapi.responses import FileResponse
from app.auth import get_current_user, verify_active_jwt_user
from app.database import normalize_user_role
from app.services.smb_manager import resolve_safe_storage_target, is_storage_path_forbidden
from app.services.backup_marker import BackupMarkerMissingError, verify_backup_folder_marker

from app.models import (
    CheckHashesRequest, CheckHashesResponse,
    InitUploadRequest, InitUploadResponse,
    UploadChunkResponse,
    CommitFileRequest, CommitFileResponse,
    FileListResponse, FileItemResponse
)
from app.database import (
    check_hashes_bulk, create_upload_session, save_chunk_record,
    commit_file_record, reset_upload_session_chunks, prune_missing_chunk_records,
    get_db, log_activity, DB_PATH
)
from app.config import STORAGE_DIR, TEMP_DIR, MAX_UPLOAD_SIZE_BYTES, is_admin_username

router = APIRouter(prefix="/api/v1/backup", tags=["Backup Engine"])

_UPLOAD_ID_RE = re.compile(r"^[A-Za-z0-9_-]{8,64}$")
_UPLOAD_LOCKS_GUARD = threading.Lock()
_UPLOAD_LOCKS: Dict[str, List[Any]] = {}
_UPLOAD_LOCKS_MAX = 2048

_LIVE_BACKUP_LOCK = threading.Lock()
_LIVE_BACKUP_STATE: Dict[Tuple[str, str], Dict[str, Any]] = {}
_LIVE_ACTIVE_TTL_SEC = 20.0
_LIVE_FINISHED_TTL_SEC = 8.0

_TEMP_GC_LOCK = threading.Lock()
_LAST_TEMP_GC_MONO = 0.0
_TEMP_GC_INTERVAL_SEC = 1800.0


def _gc_stale_temp_sessions(max_age_sec: float = 86400.0) -> None:
    """Membersihkan folder chunk yatim di TEMP_DIR yang lebih tua dari 24 jam secara periodik."""
    global _LAST_TEMP_GC_MONO
    now_mono = time.monotonic()
    with _TEMP_GC_LOCK:
        if (now_mono - _LAST_TEMP_GC_MONO) < _TEMP_GC_INTERVAL_SEC:
            return
        _LAST_TEMP_GC_MONO = now_mono

    if not TEMP_DIR or not os.path.isdir(TEMP_DIR):
        return
    cutoff = time.time() - max_age_sec
    try:
        with _UPLOAD_LOCKS_GUARD:
            locked_ids = {k for k, entry in _UPLOAD_LOCKS.items() if entry[1] > 0 or entry[0].locked()}
        with os.scandir(TEMP_DIR) as it:
            for entry in it:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                if entry.name in locked_ids:
                    continue
                try:
                    st = entry.stat(follow_symlinks=False)
                    if st.st_mtime < cutoff:
                        shutil.rmtree(entry.path, ignore_errors=True)
                except OSError:
                    continue
    except OSError:
        pass


@contextlib.contextmanager
def _acquire_upload_lock(upload_id: str):
    """Refcounted, leak-free per-upload_id lock that prevents premature eviction under contention."""
    with _UPLOAD_LOCKS_GUARD:
        entry = _UPLOAD_LOCKS.get(upload_id)
        if entry is None:
            if len(_UPLOAD_LOCKS) >= _UPLOAD_LOCKS_MAX:
                idle_keys = [k for k, v in _UPLOAD_LOCKS.items() if v[1] <= 0 and not v[0].locked()]
                for k in idle_keys[: max(1, len(_UPLOAD_LOCKS) - _UPLOAD_LOCKS_MAX + 1)]:
                    _UPLOAD_LOCKS.pop(k, None)
            entry = [threading.Lock(), 0]
            _UPLOAD_LOCKS[upload_id] = entry
        entry[1] += 1
        lock = entry[0]
    try:
        with lock:
            yield lock
    finally:
        with _UPLOAD_LOCKS_GUARD:
            entry[1] -= 1
            if entry[1] <= 0 and not entry[0].locked() and _UPLOAD_LOCKS.get(upload_id) is entry:
                _UPLOAD_LOCKS.pop(upload_id, None)


def _get_upload_lock(upload_id: str) -> threading.Lock:
    with _UPLOAD_LOCKS_GUARD:
        entry = _UPLOAD_LOCKS.get(upload_id)
        if entry is None:
            entry = [threading.Lock(), 0]
            _UPLOAD_LOCKS[upload_id] = entry
        entry[1] += 1
        return entry[0]


def _release_upload_lock(upload_id: str) -> None:
    with _UPLOAD_LOCKS_GUARD:
        entry = _UPLOAD_LOCKS.get(upload_id)
        if entry is not None:
            if entry[1] > 0:
                entry[1] -= 1
            if entry[1] <= 0 and not entry[0].locked():
                _UPLOAD_LOCKS.pop(upload_id, None)


def _validate_upload_id_or_400(upload_id: str) -> str:
    clean = str(upload_id or "").strip()
    if not _UPLOAD_ID_RE.match(clean):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Format upload_id tidak valid.",
        )
    return clean


def _parse_allowed_disks(raw: Any) -> List[str]:
    if raw is None:
        return []
    if isinstance(raw, list):
        return [str(d).strip() for d in raw if str(d).strip()]
    if isinstance(raw, str):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(d).strip() for d in parsed if str(d).strip()]
        except Exception:
            return [d.strip() for d in raw.split(",") if d.strip()]
    return []


def _assert_backup_path_acl_or_403(rel_path: str, user_rec: Dict[str, Any]) -> None:
    uname = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = role in ("admin", "root") or is_admin_username(uname)
    allowed_disks = _parse_allowed_disks(user_rec.get("allowed_disks"))
    if is_storage_path_forbidden(rel_path, uname, allowed_disks, is_admin=is_admin):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan mengakses disk atau folder di luar hak akses akun Anda.",
        )


def _assert_task_ownership_or_403(task_id: str, user_rec: Dict[str, Any]) -> Dict[str, Any]:
    with get_db(DB_PATH) as conn:
        task = conn.execute("SELECT * FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
    if not task:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Tugas backup terkait tidak ditemukan")
    t_dict = dict(task)
    uname = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = role in ("admin", "root") or is_admin_username(uname)
    owner = str(t_dict.get("username") or "").strip().lower()
    if not is_admin and owner != uname:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Tidak diizinkan mengakses tugas backup milik pengguna lain.",
        )
    return t_dict


@router.post("/check-hashes", response_model=CheckHashesResponse)
def check_hashes(req: CheckHashesRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Deduplikasi Berkas Cerdas (Smart Deduplication):
    Memeriksa batch hash SHA-256 berkas lokal klien terhadap database server.
    Berkas yang sudah ada dengan hash identik langsung diskip (hemat bandwidth & waktu).
    """
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    task = _assert_task_ownership_or_403(req.task_id, user_rec)
    entries = [f.model_dump() for f in req.files]
    result = check_hashes_bulk(
        req.task_id,
        entries,
        db_path=DB_PATH,
        target_folder=task.get("target_folder"),
        storage_dir=STORAGE_DIR,
        username=task.get("username"),
    )
    return CheckHashesResponse(**result)


@router.post("/init-upload", response_model=InitUploadResponse)
def init_upload(req: InitUploadRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Inisialisasi Sesi Unggah Potongan:
    Mempersiapkan server untuk menerima file berukuran besar dalam potongan (chunks).
    Mendukung resume upload jika sebelumnya sempat terputus.
    """
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    task = _assert_task_ownership_or_403(req.task_id, user_rec)
    if req.file_size < 0 or req.file_size > MAX_UPLOAD_SIZE_BYTES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Ukuran berkas di luar batas yang diizinkan (maks {MAX_UPLOAD_SIZE_BYTES // (1024 * 1024)} MB).",
        )
    if req.total_chunks <= 0 or req.total_chunks > 100000:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Jumlah total chunk tidak valid.",
        )
    try:
        target_rel = os.path.normpath(req.relative_path).lstrip("/\\")
        safe_storage_rel, _ = resolve_safe_storage_target(STORAGE_DIR, os.path.join(task["target_folder"], target_rel))
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    _assert_backup_path_acl_or_403(safe_storage_rel, user_rec)
    try:
        verify_backup_folder_marker(
            storage_dir=STORAGE_DIR,
            target_folder=task["target_folder"],
            task_id=task["task_id"],
            device_id=str(task.get("device_id") or ""),
            username=str(task.get("username") or ""),
            existing_total_files=int(task.get("total_files") or 0),
            resolve_fn=resolve_safe_storage_target,
        )
    except BackupMarkerMissingError as exc:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))
    # Gunakan hash berkas + task_id sebagai upload_id unik stabil
    upload_id = hashlib.sha256(f"{req.task_id}:{req.relative_path}:{req.file_hash}".encode("utf-8")).hexdigest()[:32]
    _gc_stale_temp_sessions()

    with _acquire_upload_lock(upload_id):
        session_temp_dir = os.path.join(TEMP_DIR, upload_id)
        needs_reset = bool(getattr(req, "force_reset", False))
        if not needs_reset:
            with get_db(DB_PATH) as conn:
                existing = conn.execute(
                    "SELECT total_chunks, file_size FROM upload_sessions WHERE upload_id = ?",
                    (upload_id,),
                ).fetchone()
            if existing and (
                int(existing["total_chunks"] or 0) != int(req.total_chunks)
                or int(existing["file_size"] or 0) != int(req.file_size)
            ):
                needs_reset = True

        if needs_reset:
            shutil.rmtree(session_temp_dir, ignore_errors=True)
            reset_upload_session_chunks(upload_id, db_path=DB_PATH)

        session_data = create_upload_session(
            upload_id=upload_id,
            task_id=req.task_id,
            relative_path=req.relative_path,
            file_size=req.file_size,
            file_hash=req.file_hash,
            total_chunks=req.total_chunks,
            db_path=DB_PATH,
        )

        os.makedirs(session_temp_dir, exist_ok=True)

        # Rekonsiliasi status DB vs disk agar resume tidak melaporkan chunk palsu jika file temp sudah terhapus
        db_uploaded = list(session_data.get("uploaded_chunks") or [])
        verified_uploaded: List[int] = []
        stale_indices: List[int] = []
        for idx in db_uploaded:
            c_path = os.path.join(session_temp_dir, f"chunk_{idx:06d}.part")
            try:
                if os.path.isfile(c_path) and os.path.getsize(c_path) > 0:
                    verified_uploaded.append(idx)
                else:
                    stale_indices.append(idx)
            except OSError:
                stale_indices.append(idx)

        if stale_indices:
            prune_missing_chunk_records(upload_id, stale_indices, db_path=DB_PATH)
            verified_set = set(verified_uploaded)
            session_data["uploaded_chunks"] = verified_uploaded
            session_data["missing_chunks"] = [i for i in range(req.total_chunks) if i not in verified_set]

        return InitUploadResponse(**session_data)


@router.post("/upload-chunk", response_model=UploadChunkResponse)
async def upload_chunk(
    upload_id: str = Form(...),
    chunk_index: int = Form(...),
    chunk_hash: str = Form(...),
    file: UploadFile = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user)
):
    """
    Unggah Potongan Berkas (Chunk):
    Menerima potongan biner (misal 4MB) dan memverifikasi integritas hash SHA-256 chunk
    secara non-blocking dengan staging atomik + per-upload_id lock.
    """
    user_rec = await asyncio.to_thread(verify_active_jwt_user, current_user, False)
    clean_uid = _validate_upload_id_or_400(upload_id)

    def _load_and_authorize_session():
        with get_db(DB_PATH) as conn:
            s = conn.execute("SELECT * FROM upload_sessions WHERE upload_id = ?", (clean_uid,)).fetchone()
        if not s:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sesi unggah tidak ditemukan")
        s_dict = dict(s)
        _assert_task_ownership_or_403(s_dict["task_id"], user_rec)
        return s_dict

    session = await asyncio.to_thread(_load_and_authorize_session)
    total_chunks = int(session.get("total_chunks") or 0)
    if chunk_index < 0 or chunk_index >= total_chunks:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Indeks chunk {chunk_index} di luar rentang [0, {max(0, total_chunks - 1)}].",
        )

    session_temp_dir = os.path.join(TEMP_DIR, clean_uid)
    chunk_file_path = os.path.join(session_temp_dir, f"chunk_{chunk_index:06d}.part")
    tmp_chunk_path = f"{chunk_file_path}.tmp.{uuid.uuid4().hex[:8]}"

    sha = hashlib.sha256()
    bytes_count = 0
    max_chunk_bytes = min(32 * 1024 * 1024, max(4 * 1024 * 1024, int(MAX_UPLOAD_SIZE_BYTES)))
    await asyncio.to_thread(os.makedirs, session_temp_dir, exist_ok=True)
    try:
        temp_free = (await asyncio.to_thread(shutil.disk_usage, session_temp_dir)).free
        if temp_free < (64 * 1024 * 1024):
            raise HTTPException(
                status_code=507,
                detail="Penyimpanan sementara server penuh. Kosongkan ruang disk terlebih dahulu.",
            )
    except HTTPException:
        raise
    except OSError:
        pass
    f_out = await asyncio.to_thread(open, tmp_chunk_path, "wb")
    try:
        while True:
            chunk_data = await file.read(65536)  # 64KB stream buffer langsung ke disk
            if not chunk_data:
                break
            bytes_count += len(chunk_data)
            if bytes_count > max_chunk_bytes:
                raise HTTPException(
                    status_code=getattr(status, "HTTP_413_REQUEST_ENTITY_TOO_LARGE", 413),
                    detail="Ukuran chunk melebihi batas maksimal.",
                )
            sha.update(chunk_data)
            await asyncio.to_thread(f_out.write, chunk_data)

        calc_hash = sha.hexdigest()
        if calc_hash.lower() != chunk_hash.lower():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Hash chunk tidak cocok! Dikirim: {chunk_hash}, Dihitung: {calc_hash}"
            )

        def _persist_chunk_atomic():
            with _acquire_upload_lock(clean_uid):
                f_out.flush()
                os.fsync(f_out.fileno())
                f_out.close()
                os.replace(tmp_chunk_path, chunk_file_path)
                save_chunk_record(clean_uid, chunk_index, calc_hash, bytes_count, db_path=DB_PATH)

        await asyncio.to_thread(_persist_chunk_atomic)
    except Exception:
        try:
            await asyncio.to_thread(f_out.close)
        except Exception:
            pass
        if os.path.exists(tmp_chunk_path):
            try:
                await asyncio.to_thread(os.remove, tmp_chunk_path)
            except OSError:
                pass
        raise

    return UploadChunkResponse(
        status="chunk_received",
        upload_id=clean_uid,
        chunk_index=chunk_index,
        bytes_received=bytes_count
    )


@router.post("/commit-file", response_model=CommitFileResponse)
def commit_file(req: CommitFileRequest, current_user: Dict[str, Any] = Depends(get_current_user)):
    """
    Penggabungan & Finalisasi Berkas (Merge & Commit):
    Menggabungkan seluruh potongan chunk yang tersimpan menjadi berkas utuh secara atomik
    (.tmp + fsync + os.replace) dengan proteksi path traversal & per-upload_id lock.
    """
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    clean_uid = _validate_upload_id_or_400(req.upload_id)

    with _acquire_upload_lock(clean_uid):
        with get_db(DB_PATH) as conn:
            session = conn.execute("SELECT * FROM upload_sessions WHERE upload_id = ?", (clean_uid,)).fetchone()
            if not session:
                raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Sesi unggah tidak ditemukan")

        task = _assert_task_ownership_or_403(session["task_id"], user_rec)
        if str(dict(session).get("status") or "").lower() == "completed":
            with get_db(DB_PATH) as conn:
                existing_file = conn.execute(
                    "SELECT * FROM files WHERE task_id = ? AND relative_path = ? AND status = 'active'",
                    (session["task_id"], session["relative_path"]),
                ).fetchone()
            if existing_file and str(existing_file["file_hash"] or "").lower() == str(session["file_hash"] or "").lower():
                try:
                    _, existing_full_path = resolve_safe_storage_target(STORAGE_DIR, existing_file["storage_path"])
                    if os.path.isfile(existing_full_path):
                        return CommitFileResponse(
                            status="file_committed",
                            file_id=existing_file["file_id"],
                            task_id=existing_file["task_id"],
                            relative_path=existing_file["relative_path"],
                            file_size=existing_file["file_size"],
                            file_hash=existing_file["file_hash"],
                            storage_path=existing_file["storage_path"],
                            version=existing_file["version"],
                        )
                except ValueError:
                    pass
        total_chunks = int(session["total_chunks"])
        session_temp_dir = os.path.join(TEMP_DIR, clean_uid)

        # Verifikasi seluruh chunk ada di disk
        for i in range(total_chunks):
            c_path = os.path.join(session_temp_dir, f"chunk_{i:06d}.part")
            if not os.path.exists(c_path):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Potongan chunk ke-{i} belum lengkap atau hilang!"
                )

        # Tentukan jalur berkas final secara aman di dalam STORAGE_DIR
        target_rel = os.path.normpath(session["relative_path"]).lstrip("/\\")
        raw_storage_rel = os.path.join(task["target_folder"], target_rel)
        try:
            final_storage_rel, final_full_path = resolve_safe_storage_target(STORAGE_DIR, raw_storage_rel)
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
        _assert_backup_path_acl_or_403(final_storage_rel, user_rec)
        try:
            verify_backup_folder_marker(
                storage_dir=STORAGE_DIR,
                target_folder=task["target_folder"],
                task_id=task["task_id"],
                device_id=str(task.get("device_id") or ""),
                username=str(task.get("username") or ""),
                existing_total_files=int(task.get("total_files") or 0),
                resolve_fn=resolve_safe_storage_target,
            )
        except BackupMarkerMissingError as exc:
            raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc))

        os.makedirs(os.path.dirname(final_full_path), exist_ok=True)
        try:
            disk_free = shutil.disk_usage(os.path.dirname(final_full_path)).free
            needed_bytes = max(0, int(session["file_size"] or 0)) + (32 * 1024 * 1024)
            if disk_free < needed_bytes:
                raise HTTPException(
                    status_code=507,
                    detail="Penyimpanan server penuh. Kosongkan ruang disk terlebih dahulu.",
                )
        except HTTPException:
            raise
        except OSError:
            pass

        tmp_final_path = f"{final_full_path}.tmp.{uuid.uuid4().hex[:8]}"

        sha_total = hashlib.sha256()
        merged_bytes = 0
        try:
            with open(tmp_final_path, "wb") as f_out:
                for i in range(total_chunks):
                    c_path = os.path.join(session_temp_dir, f"chunk_{i:06d}.part")
                    with open(c_path, "rb") as f_in:
                        while True:
                            b = f_in.read(65536)
                            if not b:
                                break
                            merged_bytes += len(b)
                            sha_total.update(b)
                            f_out.write(b)
                f_out.flush()
                os.fsync(f_out.fileno())

            expected_size = int(session["file_size"] or 0)
            if merged_bytes != expected_size:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Ukuran berkas gabungan ({merged_bytes} B) tidak cocok dengan ekspektasi sesi ({expected_size} B)!"
                )

            final_hash = sha_total.hexdigest()
            if final_hash.lower() != session["file_hash"].lower():
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Hash berkas gabungan tidak cocok dengan ekspektasi sesi!"
                )
            os.replace(tmp_final_path, final_full_path)
            try:
                raw_mtime = float(req.modified_time or 0)
                if raw_mtime > 10**11:
                    raw_mtime = raw_mtime / 1000.0
                if 946684800.0 <= raw_mtime <= 4102444800.0:
                    os.utime(final_full_path, (raw_mtime, raw_mtime))
            except OSError:
                pass
        except Exception:
            if os.path.exists(tmp_final_path):
                try:
                    os.remove(tmp_final_path)
                except OSError:
                    pass
            raise

        # Catat ke database terlebih dahulu sebelum membersihkan folder chunks sementara
        committed = commit_file_record(clean_uid, final_storage_rel, req.modified_time)
        if not committed:
            raise HTTPException(status_code=500, detail="Gagal mencatat berkas ke katalog database")
        shutil.rmtree(session_temp_dir, ignore_errors=True)

        try:
            from app.routers.storage import _enqueue_file_prewarm_if_media
            _enqueue_file_prewarm_if_media(final_storage_rel, final_full_path)
        except Exception:
            pass

        log_activity(
            device_id=task["device_id"],
            task_id=task["task_id"],
            action="FILE_COMMITTED",
            message=f"Berkas '{session['relative_path']}' ({session['file_size']} bytes) berhasil dicadangkan.",
            details={"storage_path": final_storage_rel}
        )

        return CommitFileResponse(
            status="file_committed",
            file_id=committed["file_id"],
            task_id=committed["task_id"],
            relative_path=committed["relative_path"],
            file_size=committed["file_size"],
            file_hash=committed["file_hash"],
            storage_path=committed["storage_path"],
            version=committed["version"]
        )


@router.get("/files", response_model=FileListResponse)
def list_files(task_id: str = Query(...), current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengambil daftar berkas yang telah berhasil dicadangkan untuk satu tugas."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    _assert_task_ownership_or_403(task_id, user_rec)
    with get_db(DB_PATH) as conn:
        rows = conn.execute(
            "SELECT * FROM files WHERE task_id = ? AND status = 'active' ORDER BY relative_path ASC",
            (task_id,)
        ).fetchall()

        file_items = [FileItemResponse(**dict(r)) for r in rows]
        total_bytes = sum(f.file_size for f in file_items)

        return FileListResponse(
            task_id=task_id,
            total_files=len(file_items),
            total_bytes=total_bytes,
            files=file_items
        )


@router.get("/download-file")
def download_file(file_id: int = Query(...), current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengunduh berkas cadangan untuk proses restore."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    with get_db(DB_PATH) as conn:
        row = conn.execute("SELECT * FROM files WHERE file_id = ?", (file_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Berkas tidak ditemukan")

    _assert_task_ownership_or_403(row["task_id"], user_rec)
    try:
        safe_storage_rel, full_path = resolve_safe_storage_target(STORAGE_DIR, row["storage_path"])
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    _assert_backup_path_acl_or_403(safe_storage_rel, user_rec)

    if not os.path.exists(full_path):
        raise HTTPException(status_code=404, detail="Berkas fisik tidak ditemukan di media penyimpanan")

    filename = os.path.basename(row["relative_path"])
    return FileResponse(path=full_path, filename=filename, media_type="application/octet-stream")


def _sync_task_status_from_progress(task_id: str, state_str: str, user_rec: Dict[str, Any]) -> None:
    clean_tid = str(task_id or "").strip()[:80]
    if not clean_tid:
        return
    if state_str in ("scanning", "hashing", "uploading"):
        mapped = "syncing"
        touch_last_run = False
    elif state_str == "completed":
        mapped = "completed"
        touch_last_run = True
    elif state_str == "partial":
        mapped = "partial"
        touch_last_run = True
    elif state_str in ("error", "auth_required"):
        mapped = "error"
        touch_last_run = True
    elif state_str in ("idle", "stopped", "paused", "waiting_wifi", "waiting_charging"):
        mapped = "idle"
        touch_last_run = False
    else:
        return

    uname = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = role in ("admin", "root") or is_admin_username(uname)
    try:
        with get_db(DB_PATH) as conn:
            if is_admin:
                if touch_last_run:
                    conn.execute(
                        "UPDATE backup_tasks SET status = ?, last_run = CURRENT_TIMESTAMP WHERE task_id = ?",
                        (mapped, clean_tid),
                    )
                else:
                    conn.execute(
                        "UPDATE backup_tasks SET status = ? WHERE task_id = ? AND COALESCE(status, '') != ?",
                        (mapped, clean_tid, mapped),
                    )
            else:
                if touch_last_run:
                    conn.execute(
                        "UPDATE backup_tasks SET status = ?, last_run = CURRENT_TIMESTAMP WHERE task_id = ? AND LOWER(username) = LOWER(?)",
                        (mapped, clean_tid, uname),
                    )
                else:
                    conn.execute(
                        "UPDATE backup_tasks SET status = ? WHERE task_id = ? AND LOWER(username) = LOWER(?) AND COALESCE(status, '') != ?",
                        (mapped, clean_tid, uname, mapped),
                    )
    except Exception:
        pass


@router.post("/progress")
def report_backup_progress(
    payload: Dict[str, Any] = Body(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    """Mencatat progres live backup/transfer perangkat agar terpantau di seluruh perangkat akun."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uname = str(user_rec.get("username") or "").strip().lower()
    if not uname:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Sesi tidak valid.")

    device_id = str(payload.get("device_id") or "").strip()[:80]
    if not device_id:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="device_id wajib diisi.")

    state_str = str(payload.get("state") or "idle").strip().lower()[:32]
    task_id = str(payload.get("task_id") or "").strip()[:80]
    key = (uname, device_id)
    now_mono = time.monotonic()

    if state_str in ("idle", "stopped"):
        with _LIVE_BACKUP_LOCK:
            _LIVE_BACKUP_STATE.pop(key, None)
        _sync_task_status_from_progress(task_id, state_str, user_rec)
        return {"status": "cleared"}

    try:
        pct = max(0, min(100, int(payload.get("progress_pct") or 0)))
    except (TypeError, ValueError):
        pct = 0

    def _safe_int(val: Any) -> int:
        try:
            return max(0, int(val or 0))
        except (TypeError, ValueError):
            return 0

    cur_file_raw = str(payload.get("current_file") or "").strip()
    cur_file = os.path.basename(cur_file_raw.replace("\\", "/"))[:120]

    rec = {
        "username": uname,
        "device_id": device_id,
        "device_name": (str(payload.get("device_name") or "").strip() or device_id)[:64],
        "task_id": task_id,
        "state": state_str,
        "progress_pct": pct,
        "files_uploaded": _safe_int(payload.get("files_uploaded")),
        "files_skipped": _safe_int(payload.get("files_skipped")),
        "files_failed": _safe_int(payload.get("files_failed")),
        "files_total": _safe_int(payload.get("files_total")),
        "bytes_uploaded": _safe_int(payload.get("bytes_uploaded")),
        "bytes_total": _safe_int(payload.get("bytes_total")),
        "speed_bps": _safe_int(payload.get("speed_bps")),
        "current_file": cur_file,
        "updated_mono": now_mono,
        "finished": state_str in ("completed", "partial", "error", "auth_required"),
    }
    with _LIVE_BACKUP_LOCK:
        _LIVE_BACKUP_STATE[key] = rec
    _sync_task_status_from_progress(task_id, state_str, user_rec)
    return {"status": "ok"}


@router.get("/active-transfers")
def list_active_transfers(current_user: Dict[str, Any] = Depends(get_current_user)):
    """Mengembalikan daftar backup/transfer aktif milik seluruh perangkat pada akun yang sama."""
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uname = str(user_rec.get("username") or "").strip().lower()
    if not uname:
        return {"transfers": []}

    now_mono = time.monotonic()
    items: List[Dict[str, Any]] = []
    seen_dev_ids = set()

    with _LIVE_BACKUP_LOCK:
        stale_keys = []
        for k, entry in _LIVE_BACKUP_STATE.items():
            ttl = _LIVE_FINISHED_TTL_SEC if entry.get("finished") else _LIVE_ACTIVE_TTL_SEC
            if (now_mono - float(entry.get("updated_mono") or 0.0)) > ttl:
                stale_keys.append(k)
        for k in stale_keys:
            _LIVE_BACKUP_STATE.pop(k, None)

        for (u_k, dev_id), entry in _LIVE_BACKUP_STATE.items():
            if u_k != uname:
                continue
            seen_dev_ids.add(dev_id)
            items.append({k: v for k, v in entry.items() if k not in ("username", "updated_mono", "finished")})

    # Fallback: check recent incomplete chunk upload sessions for this user in SQLite
    try:
        with get_db(DB_PATH) as conn:
            rows = conn.execute(
                """
                SELECT us.task_id, us.relative_path, us.file_size, us.total_chunks, us.chunks_received,
                       bt.device_id, bt.task_name, d.device_name
                FROM upload_sessions us
                JOIN backup_tasks bt ON us.task_id = bt.task_id
                LEFT JOIN devices d ON bt.device_id = d.device_id
                WHERE LOWER(bt.username) = LOWER(?)
                  AND us.status != 'completed'
                  AND us.updated_at >= datetime('now', '-3 minutes')
                ORDER BY us.updated_at DESC
                LIMIT 10
                """,
                (uname,),
            ).fetchall()
        for r in rows:
            dev_id = str(r["device_id"] or "").strip()
            if not dev_id or dev_id in seen_dev_ids:
                continue
            seen_dev_ids.add(dev_id)
            tot = max(1, int(r["total_chunks"] or 1))
            rec_c = max(0, int(r["chunks_received"] or 0))
            pct = max(0, min(99, int((rec_c * 100) / tot)))
            items.append({
                "device_id": dev_id,
                "device_name": str(r["device_name"] or r["task_name"] or "Device")[:64],
                "task_id": str(r["task_id"] or ""),
                "state": "uploading",
                "progress_pct": pct,
                "files_uploaded": 0,
                "files_skipped": 0,
                "files_failed": 0,
                "files_total": 1,
                "bytes_uploaded": 0,
                "bytes_total": max(0, int(r["file_size"] or 0)),
                "speed_bps": 0,
                "current_file": os.path.basename(str(r["relative_path"] or "").replace("\\", "/"))[:120],
            })
    except Exception:
        pass

    items.sort(key=lambda x: (0 if x.get("state") in ("uploading", "hashing", "scanning") else 1, x.get("device_name") or ""))
    return {"transfers": items}
