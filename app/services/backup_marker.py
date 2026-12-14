"""
Syncthing-style folder marker (.myserver-backup) helper for backup destinations.
Protects against writing backups into unmounted or vanished disk mountpoints
and preserves folder-level task identity inside the destination directory.
"""

import json
import os
import time
import uuid
from typing import Callable, Optional, Tuple

BACKUP_MARKER_DIR_NAME = ".myserver-backup"
BACKUP_MARKER_FILE_NAME = "marker.json"


class BackupMarkerMissingError(RuntimeError):
    """Raised when a previously populated backup folder lost its directory or marker safely."""


def _resolve_target(
    storage_dir: str,
    target_folder: str,
    resolve_fn: Optional[Callable[[str, str], Tuple[str, str]]] = None,
) -> Tuple[str, str]:
    clean_rel = str(target_folder or "").replace("\\", "/").strip("/")
    if not clean_rel:
        raise ValueError("Folder tujuan backup wajib diisi.")
    if resolve_fn is not None:
        return resolve_fn(storage_dir, clean_rel)
    root_abs = os.path.abspath(storage_dir)
    target_abs = os.path.abspath(os.path.join(root_abs, clean_rel))
    if os.path.commonpath([root_abs, target_abs]) != root_abs:
        raise ValueError("Invalid target folder path")
    return clean_rel, target_abs


def _dir_has_entries(dir_path: str) -> bool:
    try:
        with os.scandir(dir_path) as it:
            return next(it, None) is not None
    except OSError:
        return False


def ensure_backup_folder_marker(
    storage_dir: str,
    target_folder: str,
    task_id: str,
    device_id: str = "",
    username: str = "",
    existing_total_files: int = 0,
    resolve_fn: Optional[Callable[[str, str], Tuple[str, str]]] = None,
) -> str:
    """
    Create or refresh <target_folder>/.myserver-backup/marker.json atomically.
    When existing_total_files > 0, refuses to recreate a missing marker on a
    non-existent or empty target directory (unmounted disk guard).
    """
    safe_rel, target_abs = _resolve_target(storage_dir, target_folder, resolve_fn=resolve_fn)
    marker_dir = os.path.join(target_abs, BACKUP_MARKER_DIR_NAME)

    if int(existing_total_files or 0) > 0:
        if not os.path.isdir(target_abs):
            raise BackupMarkerMissingError(
                "Folder tujuan backup tidak ditemukan (kemungkinan disk terlepas). Backup dihentikan demi keamanan."
            )
        if not os.path.isdir(marker_dir) and not _dir_has_entries(target_abs):
            raise BackupMarkerMissingError(
                "Penanda folder backup (.myserver-backup) hilang dan folder tujuan kosong (kemungkinan disk belum terpasang). Backup dihentikan demi keamanan."
            )

    os.makedirs(marker_dir, exist_ok=True)
    marker_file = os.path.join(marker_dir, BACKUP_MARKER_FILE_NAME)
    now_ts = int(time.time())
    created_ts = now_ts
    if os.path.isfile(marker_file):
        try:
            with open(marker_file, "r", encoding="utf-8") as rf:
                existing_meta = json.load(rf)
            if isinstance(existing_meta, dict) and existing_meta.get("created_at"):
                created_ts = int(existing_meta["created_at"])
        except Exception:
            pass

    payload = {
        "marker": "myserver-backup-folder",
        "version": 1,
        "task_id": str(task_id or ""),
        "device_id": str(device_id or ""),
        "username": str(username or ""),
        "target_folder": safe_rel,
        "created_at": created_ts,
        "updated_at": now_ts,
    }
    tmp_path = f"{marker_file}.tmp.{uuid.uuid4().hex[:8]}"
    with open(tmp_path, "w", encoding="utf-8") as wf:
        json.dump(payload, wf, ensure_ascii=False, indent=2)
        wf.flush()
        os.fsync(wf.fileno())
    os.replace(tmp_path, marker_file)
    return marker_dir


def verify_backup_folder_marker(
    storage_dir: str,
    target_folder: str,
    task_id: str,
    device_id: str = "",
    username: str = "",
    existing_total_files: int = 0,
    resolve_fn: Optional[Callable[[str, str], Tuple[str, str]]] = None,
) -> str:
    """
    Fast-path check during chunk/commit uploads; creates marker only if folder is
    brand new (existing_total_files == 0) or non-empty legacy backup folder.
    """
    _, target_abs = _resolve_target(storage_dir, target_folder, resolve_fn=resolve_fn)
    marker_dir = os.path.join(target_abs, BACKUP_MARKER_DIR_NAME)
    if os.path.isdir(marker_dir):
        return marker_dir
    return ensure_backup_folder_marker(
        storage_dir=storage_dir,
        target_folder=target_folder,
        task_id=task_id,
        device_id=device_id,
        username=username,
        existing_total_files=existing_total_files,
        resolve_fn=resolve_fn,
    )
