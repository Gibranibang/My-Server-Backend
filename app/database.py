"""
Database Manager for MyServer Native Backend
SQLite Schema & Data Access Layer (WAL mode enabled)
"""

import sqlite3
import os
import re
import json
import logging
import threading
import time
import hashlib
import hmac
import secrets
import base64
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import List, Dict, Any, Optional, Tuple, Set
import app.config as _app_config
from app.config import DB_PATH

_INITIAL_DB_PATH = DB_PATH
logger = logging.getLogger("myserver.database")
_USER_CACHE_LOCK = threading.RLock()
_USER_CACHE_BY_ID: Dict[Tuple[str, int], Tuple[float, Dict[str, Any]]] = {}
_USER_CACHE_BY_NAME: Dict[Tuple[str, str], Tuple[float, Dict[str, Any]]] = {}
_USER_CACHE_TTL_SEC = 5.0

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA temp_store = MEMORY;
PRAGMA cache_size = -16384;
PRAGMA foreign_keys = ON;

-- 1. Tabel Pengguna (Users)
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    username TEXT UNIQUE NOT NULL,
    password_hash TEXT DEFAULT '',
    smb_password_enc TEXT DEFAULT '',
    role TEXT DEFAULT 'user',
    allowed_disks TEXT DEFAULT '[]',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 2. Tabel Perangkat Klien (Devices: Desktop Windows, Mobile Android/iOS)
CREATE TABLE IF NOT EXISTS devices (
    device_id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    device_name TEXT NOT NULL,
    device_type TEXT NOT NULL, -- 'windows', 'android', 'ios', 'linux'
    app_version TEXT NOT NULL,
    ip_address TEXT DEFAULT '',
    mac_address TEXT DEFAULT '',
    last_seen TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

-- 3. Tabel Tugas Cadangan (Backup Tasks)
CREATE TABLE IF NOT EXISTS backup_tasks (
    task_id TEXT PRIMARY KEY,
    device_id TEXT NOT NULL,
    task_name TEXT NOT NULL,
    target_folder TEXT NOT NULL,
    sync_mode TEXT DEFAULT 'one_way', -- 'one_way', 'mirror'
    username TEXT DEFAULT 'admin',
    status TEXT DEFAULT 'idle', -- 'idle', 'syncing', 'completed', 'error'
    total_files INTEGER DEFAULT 0,
    total_bytes INTEGER DEFAULT 0,
    last_run TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (device_id) REFERENCES devices (device_id) ON DELETE CASCADE
);

-- 4. Tabel Berkas Tercatat (Files Registry)
CREATE TABLE IF NOT EXISTS files (
    file_id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    file_hash TEXT NOT NULL, -- SHA-256 berkas utuh
    modified_time INTEGER NOT NULL, -- Client timestamp (epoch seconds)
    storage_path TEXT NOT NULL, -- Lokasi fisik relatif di HDD server
    status TEXT DEFAULT 'active', -- 'active', 'deleted', 'archived'
    version INTEGER DEFAULT 1,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (task_id) REFERENCES backup_tasks (task_id) ON DELETE CASCADE,
    UNIQUE(task_id, relative_path)
);

-- 5. Tabel Sesi Unggah Potongan (Upload Sessions)
CREATE TABLE IF NOT EXISTS upload_sessions (
    upload_id TEXT PRIMARY KEY,
    task_id TEXT NOT NULL,
    relative_path TEXT NOT NULL,
    file_size INTEGER NOT NULL,
    file_hash TEXT NOT NULL,
    total_chunks INTEGER NOT NULL,
    chunks_received INTEGER DEFAULT 0,
    status TEXT DEFAULT 'pending', -- 'pending', 'uploading', 'merging', 'completed', 'failed'
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (task_id) REFERENCES backup_tasks (task_id) ON DELETE CASCADE
);

-- 6. Tabel Potongan Berkas (Chunks)
CREATE TABLE IF NOT EXISTS chunks (
    chunk_id INTEGER PRIMARY KEY AUTOINCREMENT,
    upload_id TEXT NOT NULL,
    chunk_index INTEGER NOT NULL,
    chunk_hash TEXT NOT NULL,
    chunk_size INTEGER NOT NULL,
    is_uploaded BOOLEAN DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (upload_id) REFERENCES upload_sessions (upload_id) ON DELETE CASCADE,
    UNIQUE(upload_id, chunk_index)
);

-- 7. Tabel Log Aktivitas (Activity Logs)
CREATE TABLE IF NOT EXISTS activity_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    device_id TEXT,
    task_id TEXT,
    action TEXT NOT NULL, -- 'DEVICE_REGISTERED', 'BACKUP_STARTED', 'FILE_UPLOADED', 'ERROR'
    message TEXT NOT NULL,
    details TEXT, -- JSON string
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 8. Tabel Multi-Akun Cloud Storage (Google Drive / OneDrive per Akun)
CREATE TABLE IF NOT EXISTS cloud_accounts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL,
    provider TEXT DEFAULT 'gdrive', -- 'gdrive', 'onedrive', 'dropbox'
    email TEXT NOT NULL,
    display_name TEXT,
    access_token TEXT,
    refresh_token TEXT,
    token_expiry TIMESTAMP,
    quota_total INTEGER DEFAULT 0,
    quota_used INTEGER DEFAULT 0,
    status TEXT DEFAULT 'connected', -- 'connected', 'expired', 'disconnected'
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE,
    UNIQUE(user_id, provider, email)
);

-- 9. Tabel Virtual Machine Terkelola (Managed VMs & 24/7 Server Automation - v1.2.0)
CREATE TABLE IF NOT EXISTS managed_vms (
    id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    provider TEXT NOT NULL DEFAULT 'instabox',
    status TEXT NOT NULL DEFAULT 'sleeping',
    ssh_host TEXT DEFAULT '',
    ssh_port INTEGER DEFAULT 22,
    ssh_user TEXT DEFAULT '',
    token_expiry TEXT DEFAULT '',
    web_port INTEGER,
    web_url TEXT,
    screen_url TEXT,
    screen_target TEXT DEFAULT 'ask',
    api_key TEXT,
    machine_id TEXT,
    keep_alive_enabled BOOLEAN DEFAULT 0,
    auto_on_enabled BOOLEAN DEFAULT 0,
    auto_on_mode TEXT DEFAULT 'clock',
    auto_on_time TEXT DEFAULT '07:00',
    auto_on_delay_min INTEGER DEFAULT 60,
    auto_on_delay_unit TEXT DEFAULT 'minutes',
    auto_on_days TEXT DEFAULT '["Mon","Tue","Wed","Thu","Fri","Sat","Sun"]',
    auto_restart_enabled BOOLEAN DEFAULT 0,
    auto_restart_mode TEXT DEFAULT 'interval',
    auto_restart_val INTEGER DEFAULT 7,
    auto_restart_unit TEXT DEFAULT 'hours',
    auto_restart_time TEXT DEFAULT '03:00',
    smart_reset_cycle TEXT DEFAULT 'sleep_2s',
    runtime_limit_hours INTEGER DEFAULT 8,
    max_runtime_minutes INTEGER,
    runtime_minutes INTEGER DEFAULT 0,
    schedule_timezone TEXT DEFAULT '',
    tz_offset_minutes INTEGER,
    last_runtime_check TIMESTAMP,
    last_wake_time TIMESTAMP,
    last_sleep_time TIMESTAMP,
    last_reset_time TIMESTAMP,
    telemetry TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 10. Tabel Pengaturan Sistem (System Settings)
CREATE TABLE IF NOT EXISTS system_settings (
    key TEXT PRIMARY KEY,
    value TEXT DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 11. Tabel Tautan Berbagi Publik (Public Share Links)
CREATE TABLE IF NOT EXISTS public_shares (
    token TEXT PRIMARY KEY,
    owner_user_id INTEGER,
    owner_username TEXT NOT NULL,
    target_path TEXT NOT NULL,
    is_dir INTEGER DEFAULT 0,
    label TEXT DEFAULT '',
    expires_at TEXT,
    password_hash TEXT,
    revoked INTEGER DEFAULT 0,
    download_count INTEGER DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Indeks Performa Tinggi
CREATE INDEX IF NOT EXISTS idx_devices_user ON devices(user_id);
CREATE INDEX IF NOT EXISTS idx_tasks_device ON backup_tasks(device_id);
CREATE INDEX IF NOT EXISTS idx_files_lookup ON files(task_id, relative_path);
CREATE INDEX IF NOT EXISTS idx_files_hash ON files(file_hash);
CREATE INDEX IF NOT EXISTS idx_upload_sessions_task ON upload_sessions(task_id);
CREATE INDEX IF NOT EXISTS idx_chunks_session ON chunks(upload_id, chunk_index);
CREATE INDEX IF NOT EXISTS idx_logs_timestamp ON activity_logs(timestamp);
CREATE INDEX IF NOT EXISTS idx_cloud_accounts_user ON cloud_accounts(user_id);
CREATE INDEX IF NOT EXISTS idx_managed_vms_provider ON managed_vms(provider);
CREATE INDEX IF NOT EXISTS idx_managed_vms_status ON managed_vms(status);
CREATE INDEX IF NOT EXISTS idx_public_shares_owner ON public_shares(owner_username);
CREATE INDEX IF NOT EXISTS idx_public_shares_path ON public_shares(target_path);

-- 12. Tabel Pelacakan Unggahan Sesi Publik (SHRL-01)
CREATE TABLE IF NOT EXISTS public_share_uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    share_token TEXT NOT NULL,
    rel_path TEXT NOT NULL,
    is_dir INTEGER DEFAULT 0,
    uploader_session_id TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_public_share_uploads_token_path
    ON public_share_uploads(share_token, rel_path);

-- 13. Tabel Berbagi Akun Internal (SHRL-02)
CREATE TABLE IF NOT EXISTS internal_shares (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_user_id INTEGER,
    owner_username TEXT NOT NULL,
    target_path TEXT NOT NULL,
    is_dir INTEGER DEFAULT 0,
    grantee_user_id INTEGER NOT NULL,
    grantee_username TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'viewer',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(target_path, grantee_user_id)
);
CREATE INDEX IF NOT EXISTS idx_internal_shares_grantee
    ON internal_shares(grantee_user_id);
CREATE INDEX IF NOT EXISTS idx_internal_shares_path
    ON internal_shares(target_path);

-- 14. Tabel Pelacakan Unggahan Berbagi Internal (SHRL-02)
CREATE TABLE IF NOT EXISTS internal_share_uploads (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    rel_path TEXT NOT NULL UNIQUE,
    is_dir INTEGER DEFAULT 0,
    uploaded_by_user_id INTEGER NOT NULL,
    uploaded_by_username TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_internal_share_uploads_user
    ON internal_share_uploads(uploaded_by_user_id);

-- 15. Tabel Preferensi Pengguna (Gallery folders, UI preferences, dll)
CREATE TABLE IF NOT EXISTS user_preferences (
    user_id INTEGER NOT NULL,
    pref_key TEXT NOT NULL,
    pref_value TEXT DEFAULT '',
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, pref_key),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

-- 16. Tabel Cache Metadata Media Gallery (EXIF / Creation Time / Lokasi GPS)
CREATE TABLE IF NOT EXISTS media_metadata (
    rel_path TEXT PRIMARY KEY,
    mtime INTEGER NOT NULL,
    file_size INTEGER NOT NULL,
    taken_at INTEGER,
    lat REAL,
    lon REAL,
    location_name TEXT,
    meta_version INTEGER DEFAULT 1,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 17. Tabel Favorit Media Gallery per Pengguna
CREATE TABLE IF NOT EXISTS media_favorites (
    user_id INTEGER NOT NULL,
    rel_path TEXT NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, rel_path),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_media_favorites_user_created
    ON media_favorites(user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_media_favorites_path
    ON media_favorites(rel_path);

-- 18. Tabel Preset Remote Controller (Xbox & PC Gaming) dengan Cloud Sync & Share Code
CREATE TABLE IF NOT EXISTS remote_presets (
    id TEXT PRIMARY KEY,
    owner_username TEXT NOT NULL,
    controller_type TEXT NOT NULL DEFAULT 'xbox',
    name TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    share_code TEXT UNIQUE,
    updated_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_remote_presets_owner
    ON remote_presets(owner_username, controller_type);

-- 19. Tabel Notifikasi Persisten Lintas Perangkat per Pengguna
CREATE TABLE IF NOT EXISTS notifications (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    title TEXT NOT NULL,
    message TEXT DEFAULT '',
    variant TEXT NOT NULL DEFAULT 'info',
    category TEXT NOT NULL DEFAULT 'system',
    dedupe_key TEXT DEFAULT '',
    action_json TEXT DEFAULT '',
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    is_read INTEGER NOT NULL DEFAULT 0,
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_notifications_user_updated
    ON notifications(user_id, updated_at DESC);
CREATE INDEX IF NOT EXISTS idx_notifications_user_dedupe
    ON notifications(user_id, dedupe_key);

-- 20. Tabel Preferensi Notifikasi per Pengguna
CREATE TABLE IF NOT EXISTS notification_preferences (
    user_id INTEGER PRIMARY KEY,
    prefs_json TEXT NOT NULL DEFAULT '{}',
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);

-- 21. Tabel Saved Listen Together Rooms per Pengguna (dengan Delay Offset per Device)
CREATE TABLE IF NOT EXISTS music_saved_rooms (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    username TEXT NOT NULL,
    name TEXT NOT NULL,
    room_code TEXT NOT NULL,
    allow_guest_control INTEGER NOT NULL DEFAULT 0,
    device_offsets_json TEXT NOT NULL DEFAULT '{}',
    master_volume INTEGER NOT NULL DEFAULT 100,
    master_muted INTEGER NOT NULL DEFAULT 0,
    device_volumes_json TEXT NOT NULL DEFAULT '{}',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    UNIQUE(user_id, room_code),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_music_saved_rooms_user_updated
    ON music_saved_rooms(user_id, updated_at DESC);

-- 22. Tabel Favorit Musik per Pengguna
CREATE TABLE IF NOT EXISTS music_favorites (
    user_id INTEGER NOT NULL,
    track_key TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    PRIMARY KEY (user_id, track_key),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_music_favorites_user_created
    ON music_favorites(user_id, created_at DESC);

-- 23. Tabel Playlist Musik per Pengguna
CREATE TABLE IF NOT EXISTS music_playlists (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    name TEXT NOT NULL,
    tracks_json TEXT NOT NULL DEFAULT '[]',
    created_at INTEGER NOT NULL,
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_music_playlists_user_updated
    ON music_playlists(user_id, updated_at DESC);

-- 24. Tabel Statistik Putar Musik (Most Played & Recently Played) per Pengguna
CREATE TABLE IF NOT EXISTS music_track_stats (
    user_id INTEGER NOT NULL,
    track_key TEXT NOT NULL,
    play_count INTEGER NOT NULL DEFAULT 0,
    last_played_at INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (user_id, track_key),
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_music_track_stats_user_recent
    ON music_track_stats(user_id, last_played_at DESC);
CREATE INDEX IF NOT EXISTS idx_music_track_stats_user_count
    ON music_track_stats(user_id, play_count DESC);

-- 25. Tabel State & Preferensi Audio Musik per Pengguna
CREATE TABLE IF NOT EXISTS music_user_state (
    user_id INTEGER PRIMARY KEY,
    last_played_json TEXT NOT NULL DEFAULT '{}',
    server_folders_json TEXT NOT NULL DEFAULT '[]',
    audio_prefs_json TEXT NOT NULL DEFAULT '{}',
    updated_at INTEGER NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users (id) ON DELETE CASCADE
);
"""


def _resolve_db_path(db_path: Optional[str] = None) -> str:
    """Resolve active SQLite DB path dynamically when app.config.DB_PATH or app.database.DB_PATH is patched."""
    if db_path and db_path != _INITIAL_DB_PATH:
        return db_path
    if DB_PATH != _INITIAL_DB_PATH:
        return DB_PATH
    cfg_db = getattr(_app_config, "DB_PATH", DB_PATH)
    if cfg_db != _INITIAL_DB_PATH:
        return str(cfg_db)
    return str(db_path or DB_PATH)


@contextmanager
def get_db(db_path: str = DB_PATH):
    """Context manager untuk koneksi SQLite yang thread-safe & auto-commit."""
    resolved = _resolve_db_path(db_path)
    conn = sqlite3.connect(resolved, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON;")
    conn.execute("PRAGMA busy_timeout = 10000;")
    conn.execute("PRAGMA synchronous = NORMAL;")
    conn.execute("PRAGMA temp_store = MEMORY;")
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init_db(db_path: str = DB_PATH):
    """Inisialisasi tabel dan indeks database jika belum ada."""
    db_path = _resolve_db_path(db_path)
    os.makedirs(os.path.dirname(os.path.abspath(db_path)), exist_ok=True)
    with get_db(db_path) as conn:
        conn.executescript(SCHEMA_SQL)
        # Migrasi otomatis multi-user isolation
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(backup_tasks)").fetchall()]
        if "username" not in cols:
            conn.execute("ALTER TABLE backup_tasks ADD COLUMN username TEXT DEFAULT 'admin'")
        
        # Migrasi otomatis tabel users untuk custom account & RBAC
        user_cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
        if "password_hash" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN password_hash TEXT DEFAULT ''")
        if "role" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN role TEXT DEFAULT 'user'")
        if "allowed_disks" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN allowed_disks TEXT DEFAULT '[]'")
        if "smb_password_enc" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN smb_password_enc TEXT DEFAULT ''")
        if "token_version" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN token_version INTEGER DEFAULT 1")
        if "avatar_path" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN avatar_path TEXT DEFAULT ''")
        if "display_name" not in user_cols:
            conn.execute("ALTER TABLE users ADD COLUMN display_name TEXT DEFAULT ''")
        conn.execute(
            "UPDATE users SET role = 'user' WHERE role IS NULL OR LOWER(TRIM(role)) IN ('', 'staff')"
        )
        conn.execute("UPDATE users SET token_version = 1 WHERE token_version IS NULL")

        # Migrasi otomatis tabel managed_vms untuk kolom jadwal & reset
        vm_cols = [r["name"] for r in conn.execute("PRAGMA table_info(managed_vms)").fetchall()]
        if "auto_on_delay_unit" not in vm_cols:
            conn.execute("ALTER TABLE managed_vms ADD COLUMN auto_on_delay_unit TEXT DEFAULT 'minutes'")
        if "last_reset_time" not in vm_cols:
            conn.execute("ALTER TABLE managed_vms ADD COLUMN last_reset_time TIMESTAMP")
        if "schedule_timezone" not in vm_cols:
            conn.execute("ALTER TABLE managed_vms ADD COLUMN schedule_timezone TEXT DEFAULT ''")
        if "tz_offset_minutes" not in vm_cols:
            conn.execute("ALTER TABLE managed_vms ADD COLUMN tz_offset_minutes INTEGER")

        dev_cols = [r["name"] for r in conn.execute("PRAGMA table_info(devices)").fetchall()]
        if "ip_address" not in dev_cols:
            conn.execute("ALTER TABLE devices ADD COLUMN ip_address TEXT DEFAULT ''")
        if "mac_address" not in dev_cols:
            conn.execute("ALTER TABLE devices ADD COLUMN mac_address TEXT DEFAULT ''")
        if "known_ips" not in dev_cols:
            conn.execute("ALTER TABLE devices ADD COLUMN known_ips TEXT DEFAULT '[]'")
        if "channels" not in dev_cols:
            conn.execute("ALTER TABLE devices ADD COLUMN channels TEXT DEFAULT '{}'")
        if "device_fingerprint" not in dev_cols:
            conn.execute("ALTER TABLE devices ADD COLUMN device_fingerprint TEXT DEFAULT ''")
        if "max_runtime_minutes" not in vm_cols:
            conn.execute("ALTER TABLE managed_vms ADD COLUMN max_runtime_minutes INTEGER")

        # Migrasi otomatis tabel public_shares untuk role & max_upload_bytes (SHRL-01)
        ps_cols = [r["name"] for r in conn.execute("PRAGMA table_info(public_shares)").fetchall()]
        if "role" not in ps_cols:
            conn.execute("ALTER TABLE public_shares ADD COLUMN role TEXT DEFAULT 'viewer'")
        if "max_upload_bytes" not in ps_cols:
            conn.execute("ALTER TABLE public_shares ADD COLUMN max_upload_bytes INTEGER")
        conn.execute("UPDATE public_shares SET role = 'viewer' WHERE role IS NULL OR TRIM(role) = ''")

        # Migrasi otomatis kolom lokasi GPS dan dimensi media pada media_metadata
        mm_cols = [r["name"] for r in conn.execute("PRAGMA table_info(media_metadata)").fetchall()]
        if "lat" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN lat REAL")
        if "lon" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN lon REAL")
        if "location_name" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN location_name TEXT")
        if "meta_version" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN meta_version INTEGER DEFAULT 1")
        if "width" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN width INTEGER")
        if "height" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN height INTEGER")
        if "duration_sec" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN duration_sec REAL")
        if "camera_make" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN camera_make TEXT")
        if "camera_model" not in mm_cols:
            conn.execute("ALTER TABLE media_metadata ADD COLUMN camera_model TEXT")

        # Migrasi otomatis kolom volume universal & per-device pada music_saved_rooms
        msr_cols = [r["name"] for r in conn.execute("PRAGMA table_info(music_saved_rooms)").fetchall()]
        if msr_cols:
            if "master_volume" not in msr_cols:
                conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN master_volume INTEGER NOT NULL DEFAULT 100")
            if "master_muted" not in msr_cols:
                conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN master_muted INTEGER NOT NULL DEFAULT 0")
            if "device_volumes_json" not in msr_cols:
                conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN device_volumes_json TEXT NOT NULL DEFAULT '{}'")
    logger.info(f"Database initialized successfully at: {db_path}")


# ==============================================================================
# DATA ACCESS HELPERS: AUTH & USER MANAGEMENT
# ==============================================================================

def _derive_smb_master_key() -> bytes:
    """Derive master secret bytes dynamically from app.config.JWT_SECRET."""
    import app.config as _cfg
    secret = str(getattr(_cfg, "JWT_SECRET", "") or "").strip()
    if not secret:
        raise RuntimeError("JWT_SECRET tidak tersedia untuk derivasi kunci enkripsi SMB.")
    return hashlib.sha256(f"myserver-smb-enc-v1:{secret}".encode("utf-8")).digest()


def _derive_smb_subkeys() -> Tuple[bytes, bytes]:
    """Derive independent encryption and MAC subkeys via domain-separated KDF labels."""
    master_key = _derive_smb_master_key()
    enc_key = hashlib.sha256(master_key + b":enc").digest()
    mac_key = hashlib.sha256(master_key + b":mac").digest()
    return enc_key, mac_key


def _smb_keystream(enc_key: bytes, nonce: bytes, length: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < length:
        block = hashlib.sha256(enc_key + nonce + counter.to_bytes(4, "big")).digest()
        out.extend(block)
        counter += 1
    return bytes(out[:length])


def encrypt_smb_password(plain: str) -> str:
    """Encrypt SMB password using independent enc_key/mac_key + 16-byte nonce + HMAC tag (enc1:)."""
    if not plain:
        return ""
    enc_key, mac_key = _derive_smb_subkeys()
    nonce = secrets.token_bytes(16)
    plain_bytes = plain.encode("utf-8")
    stream = _smb_keystream(enc_key, nonce, len(plain_bytes))
    cipher = bytes(a ^ b for a, b in zip(plain_bytes, stream))
    mac = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()[:16]
    payload = base64.urlsafe_b64encode(nonce + mac + cipher).decode("ascii")
    return f"enc1:{payload}"


def decrypt_smb_password(stored: str) -> str:
    """Decrypt enc1:-prefixed SMB password back to plaintext (supports legacy single-key payloads)."""
    if not stored or not isinstance(stored, str) or not stored.startswith("enc1:"):
        return ""
    try:
        raw = base64.urlsafe_b64decode(stored[5:].encode("ascii"))
        if len(raw) < 32:
            return ""
        nonce = raw[:16]
        mac = raw[16:32]
        cipher = raw[32:]
        enc_key, mac_key = _derive_smb_subkeys()
        expected_mac = hmac.new(mac_key, nonce + cipher, hashlib.sha256).digest()[:16]
        if hmac.compare_digest(mac, expected_mac):
            stream = _smb_keystream(enc_key, nonce, len(cipher))
            plain_bytes = bytes(a ^ b for a, b in zip(cipher, stream))
            return plain_bytes.decode("utf-8")

        legacy_key = _derive_smb_master_key()
        legacy_mac = hmac.new(legacy_key, nonce + cipher, hashlib.sha256).digest()[:16]
        if hmac.compare_digest(mac, legacy_mac):
            stream = _smb_keystream(legacy_key, nonce, len(cipher))
            plain_bytes = bytes(a ^ b for a, b in zip(cipher, stream))
            return plain_bytes.decode("utf-8")
        return ""
    except Exception:
        return ""


def hash_password(password: str, salt: bytes = None) -> str:
    """Hash password menggunakan PBKDF2-HMAC-SHA256 (100.000 iterasi)."""
    if not salt:
        salt = secrets.token_bytes(16)
    key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100000)
    return f"{salt.hex()}:{key.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    """Verifikasi kecocokan password dengan hash tersimpan (timing-attack resistant)."""
    if not stored_hash or ":" not in stored_hash:
        return False
    try:
        salt_hex, key_hex = stored_hash.split(":", 1)
        salt = bytes.fromhex(salt_hex)
        key = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100000)
        return hmac.compare_digest(key.hex(), key_hex)
    except Exception:
        return False


def normalize_user_role(role: Optional[str]) -> str:
    """Menormalkan peran pengguna ke nilai kanonik ('admin', 'root', atau 'user')."""
    cleaned = str(role or "").strip().lower()
    if cleaned in ("admin", "root"):
        return cleaned
    return "user"


def _invalidate_user_cache(db_path: Optional[str] = None, user_id: Optional[int] = None, username: Optional[str] = None) -> None:
    resolved = _resolve_db_path(db_path)
    with _USER_CACHE_LOCK:
        if user_id is None and username is None:
            _USER_CACHE_BY_ID.clear()
            _USER_CACHE_BY_NAME.clear()
            return
        if user_id is not None:
            cached = _USER_CACHE_BY_ID.pop((resolved, int(user_id)), None)
            if cached and cached[1].get("username"):
                _USER_CACHE_BY_NAME.pop((resolved, str(cached[1]["username"]).strip().lower()), None)
        if username is not None:
            uname_key = str(username).strip().lower()
            cached = _USER_CACHE_BY_NAME.pop((resolved, uname_key), None)
            if cached and cached[1].get("id") is not None:
                _USER_CACHE_BY_ID.pop((resolved, int(cached[1]["id"])), None)


def encrypt_sensitive_secret(plain: Optional[str]) -> Optional[str]:
    """Mengenkripsi token/API key sensitif (idempoten jika sudah berprefix enc1:)."""
    if plain is None:
        return None
    s = str(plain)
    if not s or s.startswith("enc1:"):
        return s
    return encrypt_smb_password(s)


def decrypt_sensitive_secret(stored: Optional[str]) -> Optional[str]:
    """Mendekripsi token/API key berprefix enc1: atau mengembalikan plaintext legacy."""
    if stored is None:
        return None
    s = str(stored)
    if not s:
        return s
    if s.startswith("enc1:"):
        return decrypt_smb_password(s)
    return s


def get_user_by_username(username: str, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil data lengkap pengguna berdasarkan username."""
    resolved = _resolve_db_path(db_path)
    uname_clean = str(username or "").strip().lower()
    if not uname_clean:
        return None
    with get_db(resolved) as conn:
        row = conn.execute("SELECT * FROM users WHERE LOWER(username) = LOWER(?)", (uname_clean,)).fetchone()
        if not row:
            return None
        res = dict(row)
        res["role"] = normalize_user_role(res.get("role"))
        res["token_version"] = int(res.get("token_version") or 1)
    return res


def get_user_by_id(user_id: int, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil data lengkap pengguna berdasarkan user_id."""
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
        if not row:
            return None
        res = dict(row)
        res["role"] = normalize_user_role(res.get("role"))
        res["token_version"] = int(res.get("token_version") or 1)
    return res


def list_all_users(db_path: str = DB_PATH, include_unprovisioned: bool = False) -> List[Dict[str, Any]]:
    """Daftar seluruh pengguna terdaftar untuk manajemen akun administrator."""
    where_clause = (
        ""
        if include_unprovisioned
        else "WHERE (COALESCE(password_hash, '') != '' OR COALESCE(smb_password_enc, '') != '') "
    )
    with get_db(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, username, role, allowed_disks, created_at FROM users {where_clause}ORDER BY id ASC"
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["role"] = normalize_user_role(d.get("role"))
            try:
                d["allowed_disks"] = json.loads(d["allowed_disks"]) if d.get("allowed_disks") else []
            except Exception:
                d["allowed_disks"] = []
            result.append(d)
        return result


def list_users_with_smb_secrets(
    db_path: str = DB_PATH, include_unprovisioned: bool = False
) -> List[Dict[str, Any]]:
    """Daftar internal pengguna beserta smb_password_enc untuk sinkronisasi Samba (jangan diekspos ke API publik)."""
    where_clause = (
        ""
        if include_unprovisioned
        else "WHERE (COALESCE(password_hash, '') != '' OR COALESCE(smb_password_enc, '') != '') "
    )
    with get_db(db_path) as conn:
        rows = conn.execute(
            f"SELECT id, username, role, allowed_disks, password_hash, smb_password_enc, created_at FROM users {where_clause}ORDER BY id ASC"
        ).fetchall()
        result = []
        for r in rows:
            d = dict(r)
            d["role"] = normalize_user_role(d.get("role"))
            try:
                d["allowed_disks"] = json.loads(d["allowed_disks"]) if d.get("allowed_disks") else []
            except Exception:
                d["allowed_disks"] = []
            result.append(d)
        return result


def create_or_update_user(
    username: str,
    password: Optional[str] = None,
    role: str = "user",
    allowed_disks: Optional[List[str]] = None,
    db_path: str = DB_PATH
) -> Dict[str, Any]:
    """Membuat pengguna baru atau memperbarui role/allowed_disks/password pengguna eksisting."""
    u_clean = username.strip().lower()
    norm_role = normalize_user_role(role)
    disks_json = json.dumps(allowed_disks if allowed_disks is not None else [])
    
    with get_db(db_path) as conn:
        existing = conn.execute("SELECT * FROM users WHERE LOWER(username) = ?", (u_clean,)).fetchone()
        if existing:
            updates = ["role = ?", "allowed_disks = ?"]
            params = [norm_role, disks_json]
            if password:
                pwd_h = hash_password(password)
                smb_enc = encrypt_smb_password(password)
                updates.append("password_hash = ?")
                params.append(pwd_h)
                updates.append("smb_password_enc = ?")
                params.append(smb_enc)
                updates.append("token_version = COALESCE(token_version, 1) + 1")
            params.append(existing["id"])
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)
            user_id = existing["id"]
        else:
            pwd_h = hash_password(password) if password else ""
            smb_enc = encrypt_smb_password(password) if password else ""
            cursor = conn.execute("""
                INSERT INTO users (username, password_hash, smb_password_enc, role, allowed_disks, token_version)
                VALUES (?, ?, ?, ?, ?, 1)
            """, (u_clean, pwd_h, smb_enc, norm_role, disks_json))
            user_id = cursor.lastrowid

        row = conn.execute("SELECT id, username, role, allowed_disks, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
        res = dict(row)
        res["role"] = normalize_user_role(res.get("role"))
        try:
            res["allowed_disks"] = json.loads(res["allowed_disks"])
        except Exception:
            res["allowed_disks"] = []
    _invalidate_user_cache(db_path, user_id=user_id, username=u_clean)
    return res


def update_user_smb_password(username: str, password: str, db_path: str = DB_PATH) -> bool:
    """Memperbarui smb_password_enc pengguna untuk sinkronisasi Samba tanpa mengubah password_hash."""
    if not username or not password:
        return False
    u_clean = username.strip().lower()
    smb_enc = encrypt_smb_password(password)
    with get_db(db_path) as conn:
        cursor = conn.execute(
            "UPDATE users SET smb_password_enc = ? WHERE LOWER(username) = ?",
            (smb_enc, u_clean),
        )
        updated = cursor.rowcount > 0
    _invalidate_user_cache(db_path, username=u_clean)
    return updated


def bump_user_token_version(user_id: int, db_path: str = DB_PATH) -> int:
    """Menaikkan token_version pengguna agar seluruh JWT lama otomatis tercabut."""
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE users SET token_version = COALESCE(token_version, 1) + 1 WHERE id = ?",
            (int(user_id),),
        )
        row = conn.execute("SELECT token_version FROM users WHERE id = ?", (int(user_id),)).fetchone()
        new_ver = int(row["token_version"] or 1) if row else 1
    _invalidate_user_cache(db_path, user_id=user_id)
    return new_ver


def update_user_role(user_id: int, role: str, db_path: str = DB_PATH) -> bool:
    """Memperbarui role pengguna di database SQLite dan menginvalidasi cache."""
    norm_role = normalize_user_role(role)
    with get_db(db_path) as conn:
        cursor = conn.execute(
            "UPDATE users SET role = ? WHERE id = ?",
            (norm_role, int(user_id)),
        )
        updated = cursor.rowcount > 0
    _invalidate_user_cache(db_path, user_id=int(user_id))
    return updated


def delete_user_by_id(user_id: int, db_path: str = DB_PATH) -> bool:
    """Menghapus akun pengguna dari database dan mencabut tautan berbagi publik miliknya secara atomik."""
    uname: Optional[str] = None
    with get_db(db_path) as conn:
        row = conn.execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
        if row:
            uname = str(row["username"] or "").strip()
        try:
            if uname:
                conn.execute(
                    "UPDATE public_shares SET revoked = 1 WHERE owner_user_id = ? OR LOWER(owner_username) = LOWER(?)",
                    (user_id, uname),
                )
            else:
                conn.execute(
                    "UPDATE public_shares SET revoked = 1 WHERE owner_user_id = ?",
                    (user_id,),
                )
        except sqlite3.OperationalError as exc:
            if "no such table: public_shares" not in str(exc).lower():
                raise
        try:
            if uname:
                conn.execute(
                    """
                    DELETE FROM internal_shares
                    WHERE owner_user_id = ?
                       OR grantee_user_id = ?
                       OR LOWER(owner_username) = LOWER(?)
                       OR LOWER(grantee_username) = LOWER(?)
                    """,
                    (user_id, user_id, uname, uname),
                )
            else:
                conn.execute(
                    "DELETE FROM internal_shares WHERE owner_user_id = ? OR grantee_user_id = ?",
                    (user_id, user_id),
                )
        except sqlite3.OperationalError as exc:
            if "no such table: internal_shares" not in str(exc).lower():
                raise
        try:
            conn.execute(
                "DELETE FROM internal_share_uploads WHERE uploaded_by_user_id = ?",
                (user_id,),
            )
        except sqlite3.OperationalError as exc:
            if "no such table: internal_share_uploads" not in str(exc).lower():
                raise
        cursor = conn.execute("DELETE FROM users WHERE id = ?", (user_id,))
        deleted = cursor.rowcount > 0
    _invalidate_user_cache(db_path, username=uname, user_id=user_id)
    return deleted


def get_system_setting(key: str, default: str = "", db_path: str = DB_PATH) -> str:
    """Mengambil nilai pengaturan sistem dari tabel system_settings."""
    try:
        with get_db(db_path) as conn:
            row = conn.execute("SELECT value FROM system_settings WHERE key = ?", (key,)).fetchone()
            if row and row["value"] is not None:
                return str(row["value"])
    except Exception:
        pass



    return default


def set_system_setting(key: str, value: str, db_path: str = DB_PATH) -> None:
    """Menyimpan atau memperbarui nilai pengaturan sistem pada tabel system_settings."""
    with get_db(db_path) as conn:
        conn.execute("""
            INSERT INTO system_settings (key, value, updated_at)
            VALUES (?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(key) DO UPDATE SET
                value = excluded.value,
                updated_at = CURRENT_TIMESTAMP
        """, (key, str(value)))


def has_password_configured_users(db_path: str = DB_PATH) -> bool:
    """Memeriksa apakah bootstrap telah terkunci (ada akun dengan password_hash/smb_password_enc atau bootstrap_locked='1')."""
    if get_system_setting("bootstrap_locked", "", db_path=db_path).strip() == "1":
        return True
    try:
        with get_db(db_path) as conn:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM users WHERE TRIM(COALESCE(password_hash, '')) != '' OR TRIM(COALESCE(smb_password_enc, '')) != ''"
            ).fetchone()
            return bool(row and int(row["cnt"]) > 0)
    except Exception:
        return False


is_bootstrap_locked = has_password_configured_users


# ==============================================================================
# DATA ACCESS HELPERS: CLOUD / GOOGLE DRIVE MULTI-ACCOUNT
# ==============================================================================

def create_or_update_cloud_account(
    user_id: int,
    email: str,
    provider: str = "gdrive",
    display_name: Optional[str] = None,
    access_token: Optional[str] = None,
    refresh_token: Optional[str] = None,
    token_expiry: Optional[str] = None,
    quota_total: int = 0,
    quota_used: int = 0,
    status: str = "connected",
    db_path: str = DB_PATH
) -> Dict[str, Any]:
    """Menyimpan atau memperbarui akun Google Drive / Cloud storage untuk user tertentu."""
    with get_db(db_path) as conn:
        existing = conn.execute(
            "SELECT id FROM cloud_accounts WHERE user_id = ? AND provider = ? AND LOWER(email) = ?",
            (user_id, provider, email.lower().strip())
        ).fetchone()

        enc_access = encrypt_sensitive_secret(access_token)
        enc_refresh = encrypt_sensitive_secret(refresh_token)
        if existing:
            account_id = existing["id"]
            conn.execute("""
                UPDATE cloud_accounts 
                SET display_name = COALESCE(?, display_name),
                    access_token = COALESCE(?, access_token),
                    refresh_token = COALESCE(?, refresh_token),
                    token_expiry = COALESCE(?, token_expiry),
                    quota_total = ?,
                    quota_used = ?,
                    status = ?,
                    updated_at = CURRENT_TIMESTAMP
                WHERE id = ?
            """, (display_name, enc_access, enc_refresh, token_expiry, quota_total, quota_used, status, account_id))
        else:
            cursor = conn.execute("""
                INSERT INTO cloud_accounts (
                    user_id, provider, email, display_name, access_token, refresh_token,
                    token_expiry, quota_total, quota_used, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (user_id, provider, email.lower().strip(), display_name or email, enc_access, enc_refresh,
                  token_expiry, quota_total, quota_used, status))
            account_id = cursor.lastrowid

        row = conn.execute("SELECT * FROM cloud_accounts WHERE id = ?", (account_id,)).fetchone()
        out = dict(row)
        out["access_token"] = decrypt_sensitive_secret(out.get("access_token"))
        out["refresh_token"] = decrypt_sensitive_secret(out.get("refresh_token"))
        return out


def get_cloud_accounts_by_user(user_id: int, provider: Optional[str] = None, db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    """Mengambil daftar akun cloud storage milik seorang user."""
    with get_db(db_path) as conn:
        if provider:
            rows = conn.execute(
                "SELECT id, user_id, provider, email, display_name, quota_total, quota_used, status, created_at, updated_at "
                "FROM cloud_accounts WHERE user_id = ? AND provider = ? ORDER BY created_at ASC",
                (user_id, provider)
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, user_id, provider, email, display_name, quota_total, quota_used, status, created_at, updated_at "
                "FROM cloud_accounts WHERE user_id = ? ORDER BY created_at ASC",
                (user_id,)
            ).fetchall()
        return [dict(r) for r in rows]


def get_cloud_account_by_id(account_id: int, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil detail akun cloud berdasarkan ID."""
    with get_db(db_path) as conn:
        row = conn.execute("SELECT * FROM cloud_accounts WHERE id = ?", (account_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        out["access_token"] = decrypt_sensitive_secret(out.get("access_token"))
        out["refresh_token"] = decrypt_sensitive_secret(out.get("refresh_token"))
        return out


def delete_cloud_account(account_id: int, user_id: Optional[int] = None, db_path: str = DB_PATH) -> bool:
    """Menghapus akun cloud storage."""
    with get_db(db_path) as conn:
        if user_id is not None:
            cursor = conn.execute("DELETE FROM cloud_accounts WHERE id = ? AND user_id = ?", (account_id, user_id))
        else:
            cursor = conn.execute("DELETE FROM cloud_accounts WHERE id = ?", (account_id,))
        return cursor.rowcount > 0


# ==============================================================================
# DATA ACCESS HELPERS
# ==============================================================================

def get_or_create_user(username: str, db_path: str = DB_PATH, default_role: str = "user") -> int:
    """Mengambil atau membuat entri pengguna baru dengan role awal tervalidasi."""
    clean_role = normalize_user_role(default_role)
    with get_db(db_path) as conn:
        row = conn.execute("SELECT id FROM users WHERE username = ?", (username,)).fetchone()
        if row:
            return row["id"]
        cursor = conn.execute("INSERT INTO users (username, role) VALUES (?, ?)", (username, clean_role))
        new_id = cursor.lastrowid
    _invalidate_user_cache(db_path, username=username, user_id=new_id)
    return new_id


def _normalize_device_ip(ip_address: Optional[str]) -> str:
    ip_norm = str(ip_address or "").strip().lower()
    if ip_norm.startswith("::ffff:"):
        ip_norm = ip_norm[7:]
    return ip_norm


def _is_loopback_or_empty_ip(ip_norm: str) -> bool:
    return (not ip_norm) or ip_norm in ("127.0.0.1", "::1", "localhost")


def _parse_known_ips(raw: Any) -> List[str]:
    if isinstance(raw, list):
        items = raw
    elif isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            items = parsed if isinstance(parsed, list) else []
        except Exception:
            items = []
    else:
        items = []
    out: List[str] = []
    seen = set()
    for it in items:
        norm = _normalize_device_ip(str(it or ""))
        if norm and norm not in seen:
            seen.add(norm)
            out.append(norm)
            if len(out) >= 16:
                break
    return out


def _merge_known_ips(existing_raw: Any, *extra_ips: Any) -> str:
    merged = _parse_known_ips(existing_raw)
    seen = set(merged)
    for item in extra_ips:
        candidates = item if isinstance(item, (list, tuple, set)) else [item]
        for cand in candidates:
            norm = _normalize_device_ip(str(cand or ""))
            if norm and norm not in seen:
                seen.add(norm)
                merged.append(norm)
                if len(merged) >= 16:
                    break
    return json.dumps(merged)


def _parse_channels(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, dict):
        return dict(raw)
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return dict(parsed)
        except Exception:
            pass
    return {}


_DEVICE_FP_RE = re.compile(r"^[a-z0-9._-]{8,96}$")
_GENERIC_WEB_NAME_RE = re.compile(
    r"^(?:device|web(?:\s+device)?|windows\s+pc|mac|macos|linux(?:\s+pc)?|android(?:\s+device)?|iphone|ipad|iphone\s*/\s*ipad|"
    r"(?:chrome|edge|firefox|safari|opera|brave|browser|client|web)\s*\([^)]+\))$",
    re.IGNORECASE,
)
_KNOWN_BROWSER_PREFIX_RE = re.compile(
    r"^(edge|chrome|firefox|safari|opera|brave|myserver\s+app)\b",
    re.IGNORECASE,
)


def _normalize_device_fingerprint(raw: Optional[str]) -> str:
    val = str(raw or "").strip().lower()
    if val and _DEVICE_FP_RE.fullmatch(val):
        return val
    return ""


_NATIVE_DEVICE_UUID_RE = re.compile(r"^[0-9a-f]{32}$", re.IGNORECASE)


def _is_native_device_id(device_id: str) -> bool:
    clean = str(device_id or "").strip().lower()
    if not clean:
        return False
    return (
        clean.startswith("desktop-")
        or clean.startswith("android-")
        or clean.startswith("and_")
        or bool(_NATIVE_DEVICE_UUID_RE.fullmatch(clean))
    )


def _is_generic_web_device_name(name: str) -> bool:
    clean = str(name or "").strip()
    if not clean:
        return True
    return bool(_GENERIC_WEB_NAME_RE.fullmatch(clean))


def _generic_os_display_name(device_type: str, fallback: str = "") -> str:
    dt = str(device_type or "").strip().lower()
    if dt == "windows":
        return "Windows PC"
    if dt == "macos":
        return "Mac"
    if dt == "linux":
        return "Linux PC"
    if dt == "android":
        return "Android Device"
    if dt == "ios":
        return "iPhone / iPad"
    return str(fallback or "").strip() or "Web Device"


def _is_phantom_admin_user(conn: sqlite3.Connection, user_id: int) -> bool:
    try:
        row = conn.execute(
            "SELECT username, password_hash FROM users WHERE id = ? LIMIT 1",
            (int(user_id),),
        ).fetchone()
        if not row:
            return False
        uname = str(row["username"] or "").strip().lower()
        pw = str(row["password_hash"] or "").strip()
        return uname == "admin" and pw == ""
    except Exception:
        return False


def _extract_browser_label(meta: Optional[Dict[str, Any]]) -> str:
    if not isinstance(meta, dict):
        return ""
    explicit = str(meta.get("browser") or "").strip()
    if explicit:
        return explicit[:24]
    client = str(meta.get("client") or "").strip()
    if client:
        m = _KNOWN_BROWSER_PREFIX_RE.match(client)
        if m:
            raw = m.group(1)
            return "MyServer App" if "myserver" in raw.lower() else raw.title()
    return ""


def _merge_browser_lists(*lists: Any) -> List[str]:
    out: List[str] = []
    seen = set()
    for item in lists:
        cands = item if isinstance(item, (list, tuple, set)) else ([item] if item else [])
        for b in cands:
            clean = str(b or "").strip()
            if not clean:
                continue
            low = clean.lower()
            if low not in seen:
                seen.add(low)
                out.append(clean[:24])
                if len(out) >= 8:
                    return out
    return out


def _merge_channels(existing_raw: Any, channel_name: Optional[str], meta: Optional[Dict[str, Any]] = None) -> str:
    ch_map = _parse_channels(existing_raw)
    if channel_name:
        key = str(channel_name).strip().lower()
        if key:
            prev = ch_map.get(key) if isinstance(ch_map.get(key), dict) else {}
            merged_meta = dict(prev)
            if isinstance(meta, dict):
                for k, v in meta.items():
                    if k == "browsers":
                        continue
                    if v is not None and v != "":
                        merged_meta[k] = v
            if key == "web_session":
                prev_browsers = prev.get("browsers") if isinstance(prev.get("browsers"), list) else []
                in_browsers = meta.get("browsers") if isinstance(meta, dict) and isinstance(meta.get("browsers"), list) else []
                prev_extracted = _extract_browser_label(prev)
                in_extracted = _extract_browser_label(meta)
                combined = _merge_browser_lists(prev_browsers, prev_extracted, in_browsers, in_extracted)
                if combined:
                    merged_meta["browsers"] = combined
            merged_meta["last_seen"] = datetime.utcnow().strftime("%Y-%m-%d %H:%M:%S")
            ch_map[key] = merged_meta
    return json.dumps(ch_map)


def _merge_channels_dicts(base_raw: Any, other_raw: Any) -> str:
    base = _parse_channels(base_raw)
    other = _parse_channels(other_raw)
    for k, v in other.items():
        if k not in base:
            if k == "web_session" and isinstance(v, dict):
                copy_v = dict(v)
                combined = _merge_browser_lists(v.get("browsers"), _extract_browser_label(v))
                if combined:
                    copy_v["browsers"] = combined
                base[k] = copy_v
            else:
                base[k] = v
        elif isinstance(base.get(k), dict) and isinstance(v, dict):
            b_seen = str(base[k].get("last_seen") or "")
            o_seen = str(v.get("last_seen") or "")
            merged = dict(base[k])
            if o_seen >= b_seen:
                merged.update({mk: mv for mk, mv in v.items() if mk != "browsers" and mv is not None and mv != ""})
            else:
                for mk, mv in v.items():
                    if mk != "browsers" and mk not in merged and mv is not None and mv != "":
                        merged[mk] = mv
            if k == "web_session":
                combined = _merge_browser_lists(
                    base[k].get("browsers"),
                    _extract_browser_label(base[k]),
                    v.get("browsers"),
                    _extract_browser_label(v),
                )
                if combined:
                    merged["browsers"] = combined
            base[k] = merged
    return json.dumps(base)


def _infer_channel(device_id: str, device_type: str, explicit: Optional[str] = None) -> str:
    if explicit and str(explicit).strip():
        return str(explicit).strip().lower()
    did = str(device_id or "").lower()
    dt = str(device_type or "").lower()
    if did.startswith("desktop-"):
        return "desktop_agent"
    if did.startswith("smb-") or dt == "smb":
        return "smb"
    return "web_session"


def _device_richness_rank(device_id: str, device_type: str, app_version: str) -> int:
    did = str(device_id or "")
    dt = str(device_type or "").lower()
    ver = str(app_version or "")
    if did.startswith("desktop-") or (dt == "windows" and (ver.startswith("4.") or ver.startswith("5."))):
        return 4
    if did.startswith("and_") or (dt == "android" and "backup" in did.lower()):
        return 3
    if did.startswith("web-"):
        return 2
    if did.startswith("sess-"):
        return 1
    if did.startswith("smb-") or dt == "smb":
        return 0
    return 1


def deduplicate_devices_by_ip(db_path: str = DB_PATH) -> int:
    """
    Membersihkan entri perangkat duplikat atau usang secara tiga tahap (ketat per akun):
    0. Pass 0 (Phantom-admin reclaim): memindahkan data perangkat milik user phantom `admin`
       tanpa password ke perangkat milik user asli jika MAC, IP non-loopback, atau
       (device_type, device_fingerprint) cocok.
    1. Pass 1 (Per-user hardware/IP/fingerprint): Union-Find dikunci per `user_id` untuk
       MAC sama, IP sama, atau (device_type, device_fingerprint) sama.
    2. Pass 2 (Per-user non-generic name drift): menggabungkan baris milik user_id yang sama
       dengan nama perangkat non-generik identik lintas IP berbeda, tanpa pernah menggabungkan
       dua baris yang memiliki `device_fingerprint` non-kosong berbeda.
    """
    removed = 0
    with get_db(db_path) as conn:
        dev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(devices)").fetchall()}
        has_fp_col = "device_fingerprint" in dev_cols
        fp_select = "device_fingerprint" if has_fp_col else "'' AS device_fingerprint"

        linked_rows = conn.execute("SELECT DISTINCT device_id FROM backup_tasks").fetchall()
        protected_ids = {str(r["device_id"]) for r in linked_rows if r["device_id"]}

        def _row_fp(r: sqlite3.Row) -> str:
            try:
                return _normalize_device_fingerprint(r["device_fingerprint"])
            except Exception:
                return ""

        def _client_rank(r: sqlite3.Row) -> Tuple[int, int, int, int, str, str]:
            richness = _device_richness_rank(r["device_id"], r["device_type"], r["app_version"])
            has_mac = 1 if str(r["mac_address"] or "").strip() else 0
            has_fp = 1 if _row_fp(r) else 0
            non_generic = 0 if _is_generic_web_device_name(str(r["device_name"] or "")) else 1
            return (richness, non_generic, has_mac, has_fp, str(r["last_seen"] or ""), str(r["created_at"] or ""))

        def _merge_groups(groups: Dict[Any, List[sqlite3.Row]]) -> int:
            local_removed = 0
            for grp in groups.values():
                if len(grp) <= 1:
                    continue
                # Never collapse distinct native device IDs (desktop-*, android-*, and_*, 32-hex UUIDs)
                # into one another; keep each native row intact and only fold non-native duplicates.
                native_rows = [r for r in grp if _is_native_device_id(str(r["device_id"] or ""))]
                if len(native_rows) > 1:
                    continue
                best = max(
                    grp,
                    key=lambda r: (
                        1 if r["device_id"] in protected_ids else 0,
                        _client_rank(r),
                    ),
                )
                best_id = str(best["device_id"])
                best_mac = str(best["mac_address"] or "").strip()
                best_fp = _row_fp(best)
                best_seen = str(best["last_seen"] or "")
                best_name = str(best["device_name"] or "").strip()
                best_type = str(best["device_type"] or "").strip()
                merged_ips_json = _merge_known_ips(best["known_ips"], best["ip_address"])
                merged_ch_json = best["channels"] or "{}"

                all_generic = True
                for cand in grp:
                    cname = str(cand["device_name"] or "").strip()
                    if cname and not _is_generic_web_device_name(cname):
                        all_generic = False
                        if _is_generic_web_device_name(best_name):
                            best_name = cname
                    cand_mac = str(cand["mac_address"] or "").strip()
                    if not best_mac and cand_mac:
                        best_mac = cand_mac
                    cand_fp = _row_fp(cand)
                    if not best_fp and cand_fp:
                        best_fp = cand_fp
                    cs = str(cand["last_seen"] or "")
                    if cs > best_seen:
                        best_seen = cs
                    merged_ips_json = _merge_known_ips(merged_ips_json, cand["ip_address"], _parse_known_ips(cand["known_ips"]))
                    merged_ch_json = _merge_channels_dicts(merged_ch_json, cand["channels"])

                if all_generic and _is_generic_web_device_name(best_name):
                    best_name = _generic_os_display_name(best_type, best_name)

                if has_fp_col:
                    conn.execute(
                        "UPDATE devices SET device_name = ?, mac_address = ?, device_fingerprint = ?, known_ips = ?, channels = ?, last_seen = ? WHERE device_id = ?",
                        (best_name or best["device_name"], best_mac, best_fp, merged_ips_json, merged_ch_json, best_seen or best["last_seen"], best_id),
                    )
                else:
                    conn.execute(
                        "UPDATE devices SET device_name = ?, mac_address = ?, known_ips = ?, channels = ?, last_seen = ? WHERE device_id = ?",
                        (best_name or best["device_name"], best_mac, merged_ips_json, merged_ch_json, best_seen or best["last_seen"], best_id),
                    )

                for cand in grp:
                    cid = str(cand["device_id"])
                    if cid == best_id or cid in protected_ids:
                        continue
                    cur = conn.execute("DELETE FROM devices WHERE device_id = ?", (cid,))
                    local_removed += int(cur.rowcount or 0)
            return local_removed

        # Pass 0: safely fold orphaned devices owned by a phantom passwordless 'admin' account
        # into matching real-user devices (never touches real password-configured admin accounts).
        phantom_rows = conn.execute(
            f"""
            SELECT d.device_id, d.user_id, d.device_name, d.device_type, d.app_version, d.ip_address, d.mac_address, {fp_select}, d.known_ips, d.channels, d.last_seen, d.created_at
            FROM devices d
            JOIN users u ON d.user_id = u.id
            WHERE LOWER(TRIM(u.username)) = 'admin' AND COALESCE(TRIM(u.password_hash), '') = ''
            """
        ).fetchall()
        if phantom_rows:
            real_rows = conn.execute(
                f"""
                SELECT d.device_id, d.user_id, d.device_name, d.device_type, d.app_version, d.ip_address, d.mac_address, {fp_select}, d.known_ips, d.channels, d.last_seen, d.created_at
                FROM devices d
                JOIN users u ON d.user_id = u.id
                WHERE NOT (LOWER(TRIM(u.username)) = 'admin' AND COALESCE(TRIM(u.password_hash), '') = '')
                ORDER BY d.last_seen DESC
                """
            ).fetchall()
            for prow in phantom_rows:
                pid = str(prow["device_id"])
                pmac = str(prow["mac_address"] or "").strip().upper()
                if pmac == "00:00:00:00:00:00":
                    pmac = ""
                pips = {ip for ip in _parse_known_ips([prow["ip_address"], *_parse_known_ips(prow["known_ips"])]) if not _is_loopback_or_empty_ip(ip)}
                pfp = _row_fp(prow)
                ptype = str(prow["device_type"] or "").strip().lower()
                matched_real = None
                for rrow in real_rows:
                    rmac = str(rrow["mac_address"] or "").strip().upper()
                    if pmac and rmac and pmac == rmac:
                        matched_real = rrow
                        break
                    rfp = _row_fp(rrow)
                    if pfp and rfp and pfp == rfp and ptype == str(rrow["device_type"] or "").strip().lower():
                        matched_real = rrow
                        break
                    rips = {ip for ip in _parse_known_ips([rrow["ip_address"], *_parse_known_ips(rrow["known_ips"])]) if not _is_loopback_or_empty_ip(ip)}
                    if pips and pips.intersection(rips):
                        matched_real = rrow
                        break
                if matched_real is not None:
                    rid = str(matched_real["device_id"])
                    target_uid = int(matched_real["user_id"] or 0)
                    target_uname_row = conn.execute("SELECT username FROM users WHERE id = ?", (target_uid,)).fetchone()
                    target_uname = str(target_uname_row["username"] or "").strip().lower() if target_uname_row else ""
                    if target_uname:
                        conn.execute(
                            "UPDATE backup_tasks SET device_id = ?, username = ? WHERE device_id = ? AND (LOWER(TRIM(COALESCE(username, ''))) = '' OR LOWER(TRIM(username)) = 'admin')",
                            (rid, target_uname, pid),
                        )
                    else:
                        conn.execute("UPDATE backup_tasks SET device_id = ? WHERE device_id = ?", (rid, pid))
                    protected_ids.discard(pid)
                    merged_ips = _merge_known_ips(matched_real["known_ips"], matched_real["ip_address"], prow["ip_address"], _parse_known_ips(prow["known_ips"]))
                    merged_ch = _merge_channels_dicts(matched_real["channels"], prow["channels"])
                    new_mac = str(matched_real["mac_address"] or "").strip() or pmac
                    new_fp = _row_fp(matched_real) or pfp
                    if has_fp_col:
                        conn.execute(
                            "UPDATE devices SET mac_address = ?, device_fingerprint = ?, known_ips = ?, channels = ? WHERE device_id = ?",
                            (new_mac, new_fp, merged_ips, merged_ch, rid),
                        )
                    else:
                        conn.execute(
                            "UPDATE devices SET mac_address = ?, known_ips = ?, channels = ? WHERE device_id = ?",
                            (new_mac, merged_ips, merged_ch, rid),
                        )
                    cur = conn.execute("DELETE FROM devices WHERE device_id = ?", (pid,))
                    removed += int(cur.rowcount or 0)

        # Pass 1: Strict per-user hardware/IP/fingerprint Union-Find
        rows = conn.execute(
            f"""
            SELECT device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, {fp_select}, known_ips, channels, last_seen, created_at
            FROM devices
            ORDER BY last_seen DESC, created_at DESC
            """
        ).fetchall()
        if len(rows) <= 1:
            return removed

        n = len(rows)
        parent = list(range(n))

        def _find(x: int) -> int:
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x

        def _union(a: int, b: int) -> None:
            ra, rb = _find(a), _find(b)
            if ra != rb:
                parent[rb] = ra

        mac_owner: Dict[Tuple[int, str], int] = {}
        ip_owner: Dict[Tuple[int, str], int] = {}
        fp_owner: Dict[Tuple[int, str, str], int] = {}

        for i, r in enumerate(rows):
            uid = int(r["user_id"] or 0)
            dtype_norm = str(r["device_type"] or "").strip().lower()
            mac_norm = str(r["mac_address"] or "").strip().upper()
            if mac_norm and mac_norm != "00:00:00:00:00:00":
                mk = (uid, mac_norm)
                if mk in mac_owner:
                    _union(mac_owner[mk], i)
                else:
                    mac_owner[mk] = i

            fp_norm = _row_fp(r)
            if fp_norm and dtype_norm:
                fk = (uid, dtype_norm, fp_norm)
                if fk in fp_owner:
                    _union(fp_owner[fk], i)
                else:
                    fp_owner[fk] = i

            row_ips = _parse_known_ips([r["ip_address"], *_parse_known_ips(r["known_ips"])])
            for ip in row_ips:
                ip_norm = _normalize_device_ip(ip)
                if not ip_norm:
                    continue
                ik = (uid, ip_norm)
                if ik in ip_owner:
                    # Never merge two devices on the same IP if they have distinct non-empty fingerprints
                    other_idx = ip_owner[ik]
                    other_fp = _row_fp(rows[other_idx])
                    if fp_norm and other_fp and fp_norm != other_fp:
                        continue
                    _union(other_idx, i)
                else:
                    ip_owner[ik] = i

        pass1_groups: Dict[int, List[sqlite3.Row]] = {}
        for i, r in enumerate(rows):
            pass1_groups.setdefault(_find(i), []).append(r)
        removed += _merge_groups(pass1_groups)

        # Pass 2: Same-owner IP-drift cleanup (never merges distinct non-empty fingerprints)
        rows2 = conn.execute(
            f"""
            SELECT device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, {fp_select}, known_ips, channels, last_seen, created_at
            FROM devices
            ORDER BY last_seen DESC, created_at DESC
            """
        ).fetchall()
        pass2_groups: Dict[Tuple[int, str, str, str], List[sqlite3.Row]] = {}
        for r in rows2:
            dname = str(r["device_name"] or "").strip().lower()
            dtype = str(r["device_type"] or "").strip().lower()
            if not dname or not dtype or dname == "device":
                continue
            fp_norm = _row_fp(r)
            if _is_generic_web_device_name(dname) and not fp_norm:
                continue
            uid = int(r["user_id"] or 0)
            pass2_groups.setdefault((uid, dtype, dname, fp_norm), []).append(r)
        removed += _merge_groups(pass2_groups)

    return removed


def upsert_device(
    device_id: str,
    user_id: int,
    device_name: str,
    device_type: str,
    app_version: str,
    db_path: str = DB_PATH,
    ip_address: Optional[str] = None,
    mac_address: Optional[str] = None,
    channel: Optional[str] = None,
    channel_meta: Optional[Dict[str, Any]] = None,
    known_ips: Optional[List[str]] = None,
    allow_cross_user_merge: bool = False,
    device_fingerprint: Optional[str] = None,
) -> Dict[str, Any]:
    """Registrasi atau perbarui status perangkat klien dengan penyatuan identitas multi-browser ketat per akun."""
    ip_clean = _normalize_device_ip(ip_address)
    mac_clean = str(mac_address or "").strip().upper()
    if mac_clean == "00:00:00:00:00:00":
        mac_clean = ""
    fp_clean = _normalize_device_fingerprint(device_fingerprint)
    is_loopback = _is_loopback_or_empty_ip(ip_clean)
    all_ips = _parse_known_ips([ip_clean, *(known_ips or [])])
    non_loop_ips = [ip for ip in all_ips if not _is_loopback_or_empty_ip(ip)]
    eff_channel = _infer_channel(device_id, device_type, channel)
    incoming_rank = _device_richness_rank(device_id, device_type, app_version)
    dtype_lc = str(device_type or "").strip().lower()
    dname_lc = str(device_name or "").strip().lower()

    with get_db(db_path) as conn:
        dev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(devices)").fetchall()}
        has_fp_col = "device_fingerprint" in dev_cols
        caller_is_phantom = _is_phantom_admin_user(conn, int(user_id))

        def _row_fp(r: sqlite3.Row) -> str:
            if not has_fp_col:
                return ""
            try:
                return _normalize_device_fingerprint(r["device_fingerprint"])
            except Exception:
                return ""

        def _can_claim_row(r: sqlite3.Row) -> bool:
            row_uid = int(r["user_id"] or 0)
            if row_uid == int(user_id):
                return True
            if allow_cross_user_merge:
                return True
            if not caller_is_phantom and _is_phantom_admin_user(conn, row_uid):
                return True
            return False

        # 1. Exact device_id lookup
        existing_row = conn.execute("SELECT * FROM devices WHERE device_id = ?", (device_id,)).fetchone()
        if existing_row is not None and not _can_claim_row(existing_row):
            raise PermissionError("Device ID belongs to another user.")
        matched_by_identity = existing_row is not None

        # Candidate pool strictly scoped to caller's user_id (plus phantom passwordless admin rows)
        incoming_is_native = _is_native_device_id(device_id)
        candidate_rows = conn.execute(
            """
            SELECT d.*
            FROM devices d
            LEFT JOIN users u ON d.user_id = u.id
            WHERE d.user_id = ?
               OR (? = 0 AND LOWER(TRIM(COALESCE(u.username, ''))) = 'admin' AND COALESCE(TRIM(u.password_hash), '') = '')
            ORDER BY CASE WHEN d.user_id = ? THEN 0 ELSE 1 END, d.last_seen DESC
            """,
            (int(user_id), 1 if caller_is_phantom else 0, int(user_id)),
        ).fetchall()

        def _is_distinct_native_pair(cand: sqlite3.Row) -> bool:
            cand_id = str(cand["device_id"] or "").strip()
            return bool(incoming_is_native and _is_native_device_id(cand_id) and cand_id != device_id)

        # 2. Exact MAC match (same user or phantom admin; never collapse distinct native device IDs)
        if existing_row is None and mac_clean:
            for cand in candidate_rows:
                if _is_distinct_native_pair(cand):
                    continue
                cmac = str(cand["mac_address"] or "").strip().upper()
                if cmac and cmac == mac_clean:
                    existing_row = cand
                    break

        # 3. Overlapping IP match (same user or phantom admin; never merge distinct non-empty fingerprints or native IDs)
        if existing_row is None and (non_loop_ips or (is_loopback and ip_clean)):
            for cand in candidate_rows:
                if _is_distinct_native_pair(cand):
                    continue
                cfp = _row_fp(cand)
                if fp_clean and cfp and fp_clean != cfp:
                    continue
                cand_ips = set(_parse_known_ips([cand["ip_address"], *_parse_known_ips(cand["known_ips"])]))
                if non_loop_ips and any(ip in cand_ips for ip in non_loop_ips):
                    existing_row = cand
                    break
                if is_loopback and ip_clean and int(cand["user_id"] or 0) == int(user_id) and ip_clean in cand_ips:
                    existing_row = cand
                    break

        # 4. Exact cross-browser device_fingerprint + same device_type (unifies Chrome/Firefox/Edge; never merges 2 native phones!)
        if existing_row is None and fp_clean and dtype_lc:
            for cand in candidate_rows:
                if _is_distinct_native_pair(cand):
                    continue
                cfp = _row_fp(cand)
                ctype = str(cand["device_type"] or "").strip().lower()
                if cfp and cfp == fp_clean and ctype == dtype_lc:
                    existing_row = cand
                    break

        # 5. Same-user non-generic name match (never merges 2 distinct native device IDs!)
        if existing_row is None and dname_lc and dtype_lc and dname_lc != "device":
            incoming_generic = _is_generic_web_device_name(device_name)
            for cand in candidate_rows:
                if _is_distinct_native_pair(cand):
                    continue
                if int(cand["user_id"] or 0) != int(user_id):
                    continue
                cname = str(cand["device_name"] or "").strip().lower()
                ctype = str(cand["device_type"] or "").strip().lower()
                if ctype != dtype_lc or cname != dname_lc:
                    continue
                cfp = _row_fp(cand)
                if fp_clean and cfp and fp_clean != cfp:
                    continue
                if incoming_generic and (fp_clean or cfp):
                    continue
                nc_ch = _parse_channels(cand["channels"])
                if str(device_id).startswith("sess-") or eff_channel in nc_ch or "web_session" in nc_ch or str(cand["device_id"]).startswith("sess-"):
                    existing_row = cand
                    break

        target_id = device_id
        eff_name = device_name
        eff_type = device_type
        eff_ver = app_version
        eff_mac = mac_clean
        eff_ip = ip_clean
        eff_fp = fp_clean
        merged_ips_json = _merge_known_ips("[]", all_ips)
        merged_ch_json = _merge_channels("{}", eff_channel, channel_meta)

        if existing_row is not None:
            ex_id = str(existing_row["device_id"])
            ex_rank = _device_richness_rank(ex_id, existing_row["device_type"], existing_row["app_version"])
            ex_name = str(existing_row["device_name"] or "").strip()
            ex_fp = _row_fp(existing_row)
            incoming_has_tasks = False
            ex_has_tasks = False
            if ex_id != device_id:
                try:
                    incoming_has_tasks = bool(
                        conn.execute("SELECT 1 FROM backup_tasks WHERE device_id = ? LIMIT 1", (device_id,)).fetchone()
                    )
                    ex_has_tasks = bool(
                        conn.execute("SELECT 1 FROM backup_tasks WHERE device_id = ? LIMIT 1", (ex_id,)).fetchone()
                    )
                except Exception:
                    pass
            ex_channels = _parse_channels(existing_row["channels"])
            ex_non_generic = bool(ex_name and not _is_generic_web_device_name(ex_name))
            in_generic = _is_generic_web_device_name(device_name)
            preserve_existing_meta = (
                ex_rank > incoming_rank
                or ("desktop_agent" in ex_channels and eff_channel != "desktop_agent")
                or (ex_non_generic and in_generic)
            )
            keep_incoming_for_tasks = incoming_has_tasks and not ex_has_tasks
            if not keep_incoming_for_tasks and (
                matched_by_identity
                or ex_has_tasks
                or preserve_existing_meta
                or str(device_id).startswith("sess-")
                or str(ex_id).startswith("sess-")
                or (eff_channel == "web_session" and "web_session" in ex_channels)
            ):
                target_id = ex_id
            if preserve_existing_meta:
                eff_name = ex_name or device_name
                eff_type = existing_row["device_type"] or device_type
                eff_ver = existing_row["app_version"] or app_version
            elif in_generic and _is_generic_web_device_name(ex_name):
                eff_name = _generic_os_display_name(eff_type, eff_name)
            if not eff_mac and existing_row["mac_address"]:
                eff_mac = str(existing_row["mac_address"]).strip().upper()
            if not eff_ip and existing_row["ip_address"]:
                eff_ip = _normalize_device_ip(existing_row["ip_address"])
            if not eff_fp and ex_fp:
                eff_fp = ex_fp
            merged_ips_json = _merge_known_ips(existing_row["known_ips"], existing_row["ip_address"], all_ips)
            merged_ch_json = _merge_channels(existing_row["channels"], eff_channel, channel_meta)

        if has_fp_col:
            conn.execute("""
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, device_fingerprint, known_ips, channels, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(device_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    device_name = excluded.device_name,
                    device_type = excluded.device_type,
                    app_version = excluded.app_version,
                    ip_address = CASE WHEN excluded.ip_address != '' THEN excluded.ip_address ELSE devices.ip_address END,
                    mac_address = CASE WHEN excluded.mac_address != '' THEN excluded.mac_address ELSE devices.mac_address END,
                    device_fingerprint = CASE WHEN excluded.device_fingerprint != '' THEN excluded.device_fingerprint ELSE devices.device_fingerprint END,
                    known_ips = excluded.known_ips,
                    channels = excluded.channels,
                    last_seen = CURRENT_TIMESTAMP;
            """, (target_id, user_id, eff_name, eff_type, eff_ver, eff_ip, eff_mac, eff_fp, merged_ips_json, merged_ch_json))
        else:
            conn.execute("""
                INSERT INTO devices (device_id, user_id, device_name, device_type, app_version, ip_address, mac_address, known_ips, channels, last_seen)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(device_id) DO UPDATE SET
                    user_id = excluded.user_id,
                    device_name = excluded.device_name,
                    device_type = excluded.device_type,
                    app_version = excluded.app_version,
                    ip_address = CASE WHEN excluded.ip_address != '' THEN excluded.ip_address ELSE devices.ip_address END,
                    mac_address = CASE WHEN excluded.mac_address != '' THEN excluded.mac_address ELSE devices.mac_address END,
                    known_ips = excluded.known_ips,
                    channels = excluded.channels,
                    last_seen = CURRENT_TIMESTAMP;
            """, (target_id, user_id, eff_name, eff_type, eff_ver, eff_ip, eff_mac, merged_ips_json, merged_ch_json))

        # Remove stale duplicates strictly within caller's user_id (or phantom passwordless admin rows),
        # never deleting another real user's device, a distinct non-empty fingerprint, or another native device ID.
        target_is_native = _is_native_device_id(target_id)
        def _delete_stale_if_non_native(sql: str, params: Tuple[Any, ...]) -> None:
            cand_rows = conn.execute(sql, params).fetchall()
            for cr in cand_rows:
                cid = str(cr["device_id"] or "").strip()
                if not cid or cid == target_id:
                    continue
                if target_is_native and _is_native_device_id(cid):
                    continue
                conn.execute("DELETE FROM devices WHERE device_id = ?", (cid,))

        if eff_fp and has_fp_col:
            _delete_stale_if_non_native(
                """
                SELECT device_id FROM devices
                WHERE device_id != ?
                  AND LOWER(TRIM(device_type)) = ?
                  AND LOWER(TRIM(device_fingerprint)) = ?
                  AND (
                    user_id = ?
                    OR user_id IN (SELECT id FROM users WHERE LOWER(TRIM(username)) = 'admin' AND COALESCE(TRIM(password_hash), '') = '')
                  )
                  AND NOT EXISTS (SELECT 1 FROM backup_tasks bt WHERE bt.device_id = devices.device_id)
                """,
                (target_id, str(eff_type or "").strip().lower(), eff_fp, user_id),
            )
        if ip_clean:
            fp_clause = "AND (COALESCE(TRIM(device_fingerprint), '') = '' OR LOWER(TRIM(device_fingerprint)) = ?)" if (has_fp_col and eff_fp) else ""
            params: List[Any] = [user_id, ip_clean, target_id]
            if fp_clause:
                params.append(eff_fp)
            if is_loopback:
                _delete_stale_if_non_native(
                    f"""
                    SELECT device_id FROM devices
                    WHERE user_id = ?
                      AND LOWER(TRIM(REPLACE(ip_address, '::ffff:', ''))) = ?
                      AND device_id != ?
                      {fp_clause}
                      AND NOT EXISTS (SELECT 1 FROM backup_tasks bt WHERE bt.device_id = devices.device_id)
                    """,
                    tuple(params),
                )
            else:
                _delete_stale_if_non_native(
                    f"""
                    SELECT device_id FROM devices
                    WHERE (
                        user_id = ?
                        OR user_id IN (SELECT id FROM users WHERE LOWER(TRIM(username)) = 'admin' AND COALESCE(TRIM(password_hash), '') = '')
                    )
                      AND LOWER(TRIM(REPLACE(ip_address, '::ffff:', ''))) = ?
                      AND device_id != ?
                      {fp_clause}
                      AND NOT EXISTS (SELECT 1 FROM backup_tasks bt WHERE bt.device_id = devices.device_id)
                    """,
                    tuple(params),
                )

        row = conn.execute("""
            SELECT d.*, u.username, COALESCE(NULLIF(TRIM(u.display_name), ''), u.username) AS display_name
            FROM devices d
            LEFT JOIN users u ON d.user_id = u.id
            WHERE d.device_id = ?
        """, (target_id,)).fetchone()
        return dict(row) if row else {}


def update_device_heartbeat(
    device_id: str,
    db_path: str = DB_PATH,
    ip_address: Optional[str] = None,
    mac_address: Optional[str] = None,
    known_ips: Optional[List[str]] = None,
    channel: Optional[str] = None,
    channel_meta: Optional[Dict[str, Any]] = None,
    device_fingerprint: Optional[str] = None,
) -> bool:
    """Perbarui waktu aktif, daftar IP dikenal, fingerprint, dan metadata channel perangkat terakhir."""
    ip_clean = _normalize_device_ip(ip_address)
    mac_clean = str(mac_address or "").strip().upper()
    if mac_clean == "00:00:00:00:00:00":
        mac_clean = ""
    fp_clean = _normalize_device_fingerprint(device_fingerprint)
    with get_db(db_path) as conn:
        dev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(devices)").fetchall()}
        has_fp_col = "device_fingerprint" in dev_cols
        row = conn.execute(
            "SELECT device_type, ip_address, known_ips, channels FROM devices WHERE device_id = ?",
            (device_id,),
        ).fetchone()
        if not row:
            return False
        merged_ips_json = _merge_known_ips(row["known_ips"], row["ip_address"], ip_clean, known_ips or [])
        eff_channel = _infer_channel(device_id, row["device_type"], channel)
        merged_ch_json = _merge_channels(row["channels"], eff_channel, channel_meta)
        if has_fp_col:
            cursor = conn.execute(
                """
                UPDATE devices
                SET last_seen = CURRENT_TIMESTAMP,
                    ip_address = CASE WHEN ? != '' THEN ? ELSE ip_address END,
                    mac_address = CASE WHEN ? != '' THEN ? ELSE mac_address END,
                    device_fingerprint = CASE WHEN ? != '' THEN ? ELSE device_fingerprint END,
                    known_ips = ?,
                    channels = ?
                WHERE device_id = ?
                """,
                (ip_clean, ip_clean, mac_clean, mac_clean, fp_clean, fp_clean, merged_ips_json, merged_ch_json, device_id),
            )
        else:
            cursor = conn.execute(
                """
                UPDATE devices
                SET last_seen = CURRENT_TIMESTAMP,
                    ip_address = CASE WHEN ? != '' THEN ? ELSE ip_address END,
                    mac_address = CASE WHEN ? != '' THEN ? ELSE mac_address END,
                    known_ips = ?,
                    channels = ?
                WHERE device_id = ?
                """,
                (ip_clean, ip_clean, mac_clean, mac_clean, merged_ips_json, merged_ch_json, device_id),
            )
        return cursor.rowcount > 0


def upsert_task(task_id: str, device_id: str, task_name: str, target_folder: str, sync_mode: str = "one_way", username: str = "admin", db_path: str = DB_PATH) -> Dict[str, Any]:
    """Registrasi atau perbarui definisi tugas backup."""
    with get_db(db_path) as conn:
        conn.execute("""
            INSERT INTO backup_tasks (task_id, device_id, task_name, target_folder, sync_mode, username)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(task_id) DO UPDATE SET
                task_name = excluded.task_name,
                target_folder = excluded.target_folder,
                sync_mode = excluded.sync_mode,
                username = excluded.username;
        """, (task_id, device_id, task_name, target_folder, sync_mode, username))
        row = conn.execute("SELECT * FROM backup_tasks WHERE task_id = ?", (task_id,)).fetchone()
        return dict(row) if row else {}


def check_hashes_bulk(
    task_id: str,
    file_entries: List[Dict[str, Any]],
    db_path: str = DB_PATH,
    target_folder: Optional[str] = None,
    storage_dir: Optional[str] = None,
    username: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Deduplikasi Cerdas (3-Tier Anti-Reupload):
    1. Cocokkan baris aktif pada `files` untuk `task_id` (memverifikasi keberadaan file fisik jika storage_dir ada).
    2. Untuk entri yang belum cocok, cari baris aktif pada `backup_tasks` saudara milik (username, target_folder)
       yang sama, verifikasi file fisik, lalu backfill ke `task_id` saat ini.
    3. Rekonsiliasi Disk Fisik: bila file fisik masih ada di storage_dir/target_folder/relative_path dengan ukuran cocok,
       hitung SHA-256 streaming; jika identik, auto-heal ke tabel `files` & tandai sebagai skipped (hemat upload ulang).
    """
    unique_paths: List[str] = []
    seen_paths = set()
    for entry in file_entries:
        rel_path = entry.get("relative_path")
        if rel_path and rel_path not in seen_paths:
            seen_paths.add(rel_path)
            unique_paths.append(rel_path)

    if not unique_paths:
        return {
            "needed_files": list(file_entries),
            "existing_files": [],
            "total_checked": len(file_entries),
            "skipped_count": 0,
        }

    norm_target = str(target_folder or "").replace("\\", "/").strip("/")
    norm_target_lc = norm_target.lower()
    uname_lc = str(username or "").strip().lower()
    verify_disk = bool(storage_dir)
    storage_root_abs = os.path.abspath(storage_dir) if verify_disk else ""

    def _is_valid_disk_file(norm_sp: str) -> Tuple[bool, str]:
        if not verify_disk:
            return True, ""
        clean_sp = str(norm_sp or "").replace("\\", "/").strip("/")
        if not clean_sp:
            return False, ""
        if norm_target_lc and not (clean_sp.lower() == norm_target_lc or clean_sp.lower().startswith(norm_target_lc + "/")):
            return False, ""
        full_p = os.path.abspath(os.path.join(storage_root_abs, *clean_sp.split("/")))
        try:
            if os.path.commonpath([storage_root_abs, full_p]) != storage_root_abs:
                return False, ""
            if not (os.path.isfile(full_p) and os.path.getsize(full_p) >= 0):
                return False, ""
        except (ValueError, OSError):
            return False, ""
        return True, full_p

    server_files: Dict[str, str] = {}
    healed_rows: List[Tuple[str, str, int, str, int, str]] = []

    with get_db(db_path) as conn:
        batch_size = 400
        # Tier 1: Direct task_id lookup
        for i in range(0, len(unique_paths), batch_size):
            batch = unique_paths[i:i + batch_size]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"SELECT relative_path, file_hash, storage_path FROM files WHERE task_id = ? AND status = 'active' AND relative_path IN ({placeholders})",
                [task_id, *batch],
            ).fetchall()
            for row in rows:
                ok_disk, _ = _is_valid_disk_file(row["storage_path"])
                if not ok_disk:
                    continue
                server_files[row["relative_path"]] = row["file_hash"]

        # Tier 2: Sibling task lookup for same (username, target_folder)
        unmatched_paths = [p for p in unique_paths if p not in server_files]
        if unmatched_paths and uname_lc and norm_target_lc:
            sib_rows = conn.execute(
                """
                SELECT task_id FROM backup_tasks
                WHERE task_id != ?
                  AND LOWER(username) = ?
                  AND LOWER(REPLACE(TRIM(target_folder, '/'), '\\', '/')) = ?
                """,
                (task_id, uname_lc, norm_target_lc),
            ).fetchall()
            sib_ids = [str(r["task_id"]) for r in sib_rows if r["task_id"]]
            if sib_ids:
                sib_ph = ",".join("?" for _ in sib_ids)
                for i in range(0, len(unmatched_paths), batch_size):
                    batch = unmatched_paths[i:i + batch_size]
                    p_ph = ",".join("?" for _ in batch)
                    s_rows = conn.execute(
                        f"""
                        SELECT relative_path, file_size, file_hash, modified_time, storage_path
                        FROM files
                        WHERE task_id IN ({sib_ph}) AND status = 'active' AND relative_path IN ({p_ph})
                        ORDER BY updated_at DESC
                        """,
                        [*sib_ids, *batch],
                    ).fetchall()
                    for srow in s_rows:
                        rp = srow["relative_path"]
                        if rp in server_files:
                            continue
                        ok_disk, _ = _is_valid_disk_file(srow["storage_path"])
                        if not ok_disk:
                            continue
                        server_files[rp] = srow["file_hash"]
                        healed_rows.append((
                            task_id,
                            rp,
                            int(srow["file_size"] or 0),
                            str(srow["file_hash"] or ""),
                            int(srow["modified_time"] or 0),
                            str(srow["storage_path"] or ""),
                        ))

    # Tier 3: Physical Disk Reconciliation for still-unmatched entries
    if verify_disk and norm_target:
        from app.services.smb_manager import resolve_safe_storage_target
        for entry in file_entries:
            rel_path = entry.get("relative_path")
            client_hash = str(entry.get("file_hash") or "").strip().lower()
            if not rel_path or not client_hash:
                continue
            if rel_path in server_files and str(server_files[rel_path]).lower() == client_hash:
                continue
            try:
                clean_rel = os.path.normpath(str(rel_path).replace("\\", "/")).lstrip("/\\")
                norm_rel_sp, full_p = resolve_safe_storage_target(
                    storage_dir, f"{norm_target}/{clean_rel}"
                )
            except (ValueError, OSError):
                continue
            if not os.path.isfile(full_p):
                continue
            try:
                disk_size = os.path.getsize(full_p)
                client_size = int(entry.get("file_size") or 0)
                if client_size > 0 and disk_size != client_size:
                    continue
                hasher = hashlib.sha256()
                with open(full_p, "rb") as f_in:
                    while True:
                        chunk = f_in.read(65536)
                        if not chunk:
                            break
                        hasher.update(chunk)
                disk_hash = hasher.hexdigest().lower()
                if disk_hash == client_hash:
                    server_files[rel_path] = disk_hash
                    mtime_val = int(entry.get("modified_time") or int(os.path.getmtime(full_p)))
                    healed_rows.append((
                        task_id,
                        rel_path,
                        disk_size,
                        disk_hash,
                        mtime_val,
                        norm_rel_sp,
                    ))
            except OSError:
                continue

    if healed_rows:
        try:
            with get_db(db_path) as conn:
                conn.executemany(
                    """
                    INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status, version, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, 'active', 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(task_id, relative_path) DO UPDATE SET
                        file_size = excluded.file_size,
                        file_hash = excluded.file_hash,
                        modified_time = excluded.modified_time,
                        storage_path = excluded.storage_path,
                        status = 'active',
                        updated_at = CURRENT_TIMESTAMP;
                    """,
                    healed_rows,
                )
                conn.execute(
                    """
                    UPDATE backup_tasks
                    SET total_files = (SELECT COUNT(*) FROM files WHERE task_id = ? AND status = 'active'),
                        total_bytes = (SELECT COALESCE(SUM(file_size), 0) FROM files WHERE task_id = ? AND status = 'active')
                    WHERE task_id = ?;
                    """,
                    (task_id, task_id, task_id),
                )
        except Exception:
            pass

    needed = []
    up_to_date = []

    for entry in file_entries:
        rel_path = entry.get("relative_path")
        client_hash = str(entry.get("file_hash") or "").strip().lower()

        if rel_path in server_files and str(server_files[rel_path]).strip().lower() == client_hash:
            up_to_date.append(rel_path)
        else:
            needed.append(entry)

    return {
        "needed_files": needed,
        "existing_files": up_to_date,
        "total_checked": len(file_entries),
        "skipped_count": len(up_to_date),
    }


def create_upload_session(upload_id: str, task_id: str, relative_path: str, file_size: int, file_hash: str, total_chunks: int, db_path: str = DB_PATH) -> Dict[str, Any]:
    """Inisialisasi sesi unggah bertahap untuk berkas baru/berubah."""
    with get_db(db_path) as conn:
        conn.execute("""
            INSERT INTO upload_sessions (upload_id, task_id, relative_path, file_size, file_hash, total_chunks, status)
            VALUES (?, ?, ?, ?, ?, ?, 'uploading')
            ON CONFLICT(upload_id) DO UPDATE SET
                file_size = excluded.file_size,
                file_hash = excluded.file_hash,
                total_chunks = excluded.total_chunks,
                status = 'uploading',
                updated_at = CURRENT_TIMESTAMP;
        """, (upload_id, task_id, relative_path, file_size, file_hash, total_chunks))
        
        # Cari chunk yang sudah pernah terunggah jika sesi di-resume
        uploaded = conn.execute("SELECT chunk_index FROM chunks WHERE upload_id = ? AND is_uploaded = 1", (upload_id,)).fetchall()
        uploaded_indices = [r["chunk_index"] for r in uploaded]
        missing_indices = [i for i in range(total_chunks) if i not in uploaded_indices]
        
        return {
            "upload_id": upload_id,
            "total_chunks": total_chunks,
            "uploaded_chunks": uploaded_indices,
            "missing_chunks": missing_indices
        }


def reset_upload_session_chunks(upload_id: str, db_path: str = DB_PATH) -> None:
    """Menghapus catatan chunk sesi upload untuk memulai ulang sesi dengan bersih."""
    with get_db(db_path) as conn:
        conn.execute("DELETE FROM chunks WHERE upload_id = ?", (upload_id,))
        conn.execute(
            "UPDATE upload_sessions SET chunks_received = 0, status = 'uploading', updated_at = CURRENT_TIMESTAMP WHERE upload_id = ?",
            (upload_id,),
        )


def prune_missing_chunk_records(upload_id: str, missing_indices: List[int], db_path: str = DB_PATH) -> None:
    """Menghapus catatan DB untuk chunk yang berkas fisiknya tidak ada lagi di disk."""
    clean = [int(i) for i in missing_indices]
    if not clean:
        return
    with get_db(db_path) as conn:
        batch_size = 400
        for i in range(0, len(clean), batch_size):
            batch = clean[i:i + batch_size]
            placeholders = ",".join("?" for _ in batch)
            conn.execute(
                f"DELETE FROM chunks WHERE upload_id = ? AND chunk_index IN ({placeholders})",
                [upload_id, *batch],
            )
        conn.execute(
            """
            UPDATE upload_sessions
            SET chunks_received = (SELECT COUNT(*) FROM chunks WHERE upload_id = ? AND is_uploaded = 1),
                updated_at = CURRENT_TIMESTAMP
            WHERE upload_id = ?
            """,
            (upload_id, upload_id),
        )


def save_chunk_record(upload_id: str, chunk_index: int, chunk_hash: str, chunk_size: int, db_path: str = DB_PATH) -> bool:
    """Mencatat potongan berkas yang berhasil diterima."""
    with get_db(db_path) as conn:
        conn.execute("""
            INSERT INTO chunks (upload_id, chunk_index, chunk_hash, chunk_size, is_uploaded)
            VALUES (?, ?, ?, ?, 1)
            ON CONFLICT(upload_id, chunk_index) DO UPDATE SET
                chunk_hash = excluded.chunk_hash,
                chunk_size = excluded.chunk_size,
                is_uploaded = 1;
        """, (upload_id, chunk_index, chunk_hash, chunk_size))
        
        conn.execute("""
            UPDATE upload_sessions
            SET chunks_received = (SELECT COUNT(*) FROM chunks WHERE upload_id = ? AND is_uploaded = 1),
                updated_at = CURRENT_TIMESTAMP
            WHERE upload_id = ?;
        """, (upload_id, upload_id))
        return True


def commit_file_record(upload_id: str, storage_path: str, modified_time: int, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Finalisasi berkas setelah seluruh chunk berhasil digabungkan."""
    with get_db(db_path) as conn:
        session = conn.execute("SELECT * FROM upload_sessions WHERE upload_id = ?", (upload_id,)).fetchone()
        if not session:
            return None
            
        task_id = session["task_id"]
        relative_path = session["relative_path"]
        file_size = session["file_size"]
        file_hash = session["file_hash"]
        
        # Simpan atau update berkas ke tabel files
        conn.execute("""
            INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status, version, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, 'active', 1, CURRENT_TIMESTAMP)
            ON CONFLICT(task_id, relative_path) DO UPDATE SET
                file_size = excluded.file_size,
                file_hash = excluded.file_hash,
                modified_time = excluded.modified_time,
                storage_path = excluded.storage_path,
                status = 'active',
                version = files.version + 1,
                updated_at = CURRENT_TIMESTAMP;
        """, (task_id, relative_path, file_size, file_hash, modified_time, storage_path))
        
        # Tandai sesi selesai
        conn.execute("UPDATE upload_sessions SET status = 'completed', updated_at = CURRENT_TIMESTAMP WHERE upload_id = ?", (upload_id,))
        
        # Perbarui total file & byte pada task
        conn.execute("""
            UPDATE backup_tasks
            SET total_files = (SELECT COUNT(*) FROM files WHERE task_id = ? AND status = 'active'),
                total_bytes = (SELECT COALESCE(SUM(file_size), 0) FROM files WHERE task_id = ? AND status = 'active'),
                last_run = CURRENT_TIMESTAMP
            WHERE task_id = ?;
        """, (task_id, task_id, task_id))
        
        row = conn.execute("SELECT * FROM files WHERE task_id = ? AND relative_path = ?", (task_id, relative_path)).fetchone()
        return dict(row) if row else None


def log_activity(device_id: Optional[str], task_id: Optional[str], action: str, message: str, details: Optional[Dict[str, Any]] = None, db_path: str = DB_PATH):
    """Mencatat aktivitas dan riwayat transaksi ke database."""
    details_str = json.dumps(details or {})
    try:
        with get_db(db_path) as conn:
            conn.execute("""
                INSERT INTO activity_logs (device_id, task_id, action, message, details)
                VALUES (?, ?, ?, ?, ?)
            """, (device_id, task_id, action, message, details_str))
    except Exception as e:
        logger.error(f"Gagal mencatat log aktivitas: {e}")


_active_sessions: Dict[str, Dict[str, Any]] = {}
_sessions_lock = threading.Lock()


def track_session(session_id: str, username: str, path: str, client_ip: str, session_type: str = "stream") -> Dict[str, Any]:
    """Mencatat atau memperbarui sesi streaming/akses berkas aktif."""
    now_iso = datetime.utcnow().isoformat() + "Z"
    with _sessions_lock:
        if session_id in _active_sessions:
            _active_sessions[session_id]["last_active"] = now_iso
        else:
            _active_sessions[session_id] = {
                "session_id": session_id,
                "username": username or "anonymous",
                "path": path,
                "client_ip": client_ip or "unknown",
                "session_type": session_type,
                "started_at": now_iso,
                "last_active": now_iso
            }
        return dict(_active_sessions[session_id])


def get_active_sessions(timeout_seconds: int = 300) -> List[Dict[str, Any]]:
    """Mengambil daftar sesi aktif yang belum kedaluwarsa."""
    now = datetime.utcnow()
    with _sessions_lock:
        expired = []
        for sid, sess in _active_sessions.items():
            try:
                last_dt = datetime.fromisoformat(sess["last_active"].replace("Z", "+00:00")).replace(tzinfo=None)
                if (now - last_dt).total_seconds() > timeout_seconds:
                    expired.append(sid)
            except Exception:
                pass
        for sid in expired:
            _active_sessions.pop(sid, None)
        return list(_active_sessions.values())


def get_activity_logs(limit: int = 50, username: Optional[str] = None, action: Optional[str] = None, db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    """Mengambil daftar riwayat log aktivitas dari database."""
    query = "SELECT * FROM activity_logs"
    params = []
    conditions = []
    if action:
        conditions.append("action LIKE ?")
        params.append(f"%{action}%")
    if username:
        conditions.append("(message LIKE ? OR details LIKE ?)")
        params.extend([f"%{username}%", f"%{username}%"])
    if conditions:
        query += " WHERE " + " AND ".join(conditions)
    query += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 500)))

    logs = []
    try:
        with get_db(db_path) as conn:
            rows = conn.execute(query, params).fetchall()
            for r in rows:
                item = dict(r)
                if item.get("details"):
                    try:
                        item["details"] = json.loads(item["details"])
                    except Exception:
                        pass
                logs.append(item)
    except Exception as e:
        logger.error(f"Gagal mengambil log aktivitas: {e}")
    return logs


# ==============================================================================
# 9. MANAGED VMS & 24/7 AUTOMATION DATA ACCESS METHODS (v1.4.1)
# ==============================================================================

import time as _time


def _resolve_runtime_limit_pair(vm: Dict[str, Any], snap: Optional[Dict[str, Any]] = None) -> tuple:
    """Mengembalikan pasangan (runtime_limit_hours, max_runtime_minutes) tanpa merusak nilai -1 (unlimited)."""
    snap_dict = snap if isinstance(snap, dict) else {}
    candidates_mrm = [
        (vm, "max_runtime_minutes", snap_dict.get("max_runtime_minutes")),
        (vm, "maxRuntimeMinutes", snap_dict.get("maxRuntimeMinutes")),
    ]
    candidates_rlh = [
        (vm, "runtime_limit_hours", snap_dict.get("runtime_limit_hours")),
    ]

    raw_mrm = None
    if snap_dict:
        for src, key, s_val in candidates_mrm:
            if key in src and src[key] is not None and src[key] != s_val:
                raw_mrm = src[key]
                break
    raw_rlh = None
    if snap_dict and raw_mrm is None:
        for src, key, s_val in candidates_rlh:
            if key in src and src[key] is not None and src[key] != s_val:
                raw_rlh = src[key]
                break

    if raw_mrm is None:
        if vm.get("max_runtime_minutes") is not None:
            raw_mrm = vm.get("max_runtime_minutes")
        elif vm.get("maxRuntimeMinutes") is not None:
            raw_mrm = vm.get("maxRuntimeMinutes")

    if raw_mrm is not None:
        try:
            mrm = int(raw_mrm)
            if mrm < 0:
                return -1, -1
            if mrm > 0:
                return max(1, mrm // 60), mrm
        except Exception:
            pass

    if raw_rlh is None:
        raw_rlh = vm.get("runtime_limit_hours")

    if raw_rlh is not None:
        try:
            rlh = int(raw_rlh)
            if rlh < 0:
                return -1, -1
            if rlh > 0:
                return rlh, rlh * 60
        except Exception:
            pass

    return 8, 480

_deleted_vms_tombstone: Dict[tuple, float] = {}
_deleted_vms_lock = threading.Lock()
_TOMBSTONE_TTL_SEC = 60.0


def is_vm_tombstoned(vm_id: str, db_path: str = DB_PATH) -> bool:
    """Mengecek apakah VM baru saja dihapus (mencegah zombie resurrection dari request paralel)."""
    key = (os.path.abspath(db_path), str(vm_id))
    now = _time.time()
    with _deleted_vms_lock:
        ts = _deleted_vms_tombstone.get(key)
        if ts is not None:
            if now - ts < _TOMBSTONE_TTL_SEC:
                return True
            _deleted_vms_tombstone.pop(key, None)
    return False


def clear_vm_tombstone(vm_id: str, db_path: str = DB_PATH) -> None:
    """Menghapus tombstone VM jika ingin dibuat ulang secara eksplisit."""
    key = (os.path.abspath(db_path), str(vm_id))
    with _deleted_vms_lock:
        _deleted_vms_tombstone.pop(key, None)


def _row_to_vm_dict(row: sqlite3.Row) -> Dict[str, Any]:
    """Helper untuk mengonversi row database managed_vms menjadi dict terstruktur."""
    item = dict(row)
    # Parse JSON fields
    if item.get("auto_on_days"):
        try:
            item["auto_on_days"] = json.loads(item["auto_on_days"])
        except Exception:
            item["auto_on_days"] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    else:
        item["auto_on_days"] = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

    if item.get("telemetry"):
        try:
            item["telemetry"] = json.loads(item["telemetry"])
        except Exception:
            item["telemetry"] = None

    # Cast boolean fields
    item["keep_alive_enabled"] = bool(item.get("keep_alive_enabled", 0))
    item["auto_on_enabled"] = bool(item.get("auto_on_enabled", 0))
    item["auto_restart_enabled"] = bool(item.get("auto_restart_enabled", 0))

    # v1.2.1+: Properti camelCase untuk kompatibilitas penuh MyServer Desktop Companion
    item["keepAliveEnabled"] = item["keep_alive_enabled"]
    item["autoOnEnabled"] = item["auto_on_enabled"]
    item["autoRestartEnabled"] = item["auto_restart_enabled"]
    item["api_key"] = decrypt_sensitive_secret(item.get("api_key"))
    item["apiKey"] = item.get("api_key")
    item["machineId"] = item.get("machine_id")
    item["sshHost"] = item.get("ssh_host")
    item["sshUser"] = item.get("ssh_user")
    item["sshPort"] = item.get("ssh_port")
    item["webPort"] = item.get("web_port")
    item["webUrl"] = item.get("web_url")
    item["screenUrl"] = item.get("screen_url")
    item["screenOpenTarget"] = item.get("screen_target")
    item["runtimeMinutes"] = int(item.get("runtime_minutes") or 0)
    limit_hours, max_runtime_mins = _resolve_runtime_limit_pair(item)
    item["runtime_limit_hours"] = limit_hours
    item["max_runtime_minutes"] = max_runtime_mins
    item["maxRuntimeMinutes"] = max_runtime_mins
    item["schedule_timezone"] = item.get("schedule_timezone") or ""
    item["scheduleTimezone"] = item["schedule_timezone"]
    item["tz_offset_minutes"] = item.get("tz_offset_minutes")
    item["tzOffsetMinutes"] = item["tz_offset_minutes"]

    delay_unit = item.get("auto_on_delay_unit") or "minutes"

    # Rekonstruksi struktur nested autoRestart & autoOn untuk sinkronisasi sempurna
    item["autoRestart"] = {
        "enabled": item["auto_restart_enabled"],
        "mode": item.get("auto_restart_mode", "interval"),
        "intervalValue": int(item.get("auto_restart_val") or 7),
        "intervalUnit": item.get("auto_restart_unit", "hours"),
        "clockTime": item.get("auto_restart_time", "03:00"),
        "resetCycleMode": item.get("smart_reset_cycle", "sleep_2s"),
    }
    item["autoOn"] = {
        "enabled": item["auto_on_enabled"],
        "mode": item.get("auto_on_mode", "clock"),
        "clockTime": item.get("auto_on_time", "07:00"),
        "delayValue": int(item.get("auto_on_delay_min") or 60),
        "delayUnit": delay_unit,
        "days": list(item.get("auto_on_days") or []),
    }

    # Snapshot nilai asli row agar shallow merge {**existing, **update_data}
    # dapat mendeteksi secara akurat field mana yang baru diubah (snake_case vs camelCase vs nested).
    item["_db_snapshot"] = {
        "keep_alive_enabled": item["keep_alive_enabled"],
        "keepAliveEnabled": item["keepAliveEnabled"],
        "auto_on_enabled": item["auto_on_enabled"],
        "autoOnEnabled": item["autoOnEnabled"],
        "auto_on_mode": item.get("auto_on_mode", "clock"),
        "auto_on_time": item.get("auto_on_time", "07:00"),
        "auto_on_delay_min": int(item.get("auto_on_delay_min") or 60),
        "auto_on_delay_unit": delay_unit,
        "auto_on_days": list(item.get("auto_on_days") or []),
        "auto_restart_enabled": item["auto_restart_enabled"],
        "autoRestartEnabled": item["autoRestartEnabled"],
        "auto_restart_mode": item.get("auto_restart_mode", "interval"),
        "auto_restart_val": int(item.get("auto_restart_val") or 7),
        "auto_restart_unit": item.get("auto_restart_unit", "hours"),
        "auto_restart_time": item.get("auto_restart_time", "03:00"),
        "smart_reset_cycle": item.get("smart_reset_cycle", "sleep_2s"),
        "autoRestart": dict(item["autoRestart"]),
        "autoOn": dict(item["autoOn"]),
        "runtime_minutes": item["runtimeMinutes"],
        "runtimeMinutes": item["runtimeMinutes"],
        "runtime_limit_hours": limit_hours,
        "max_runtime_minutes": max_runtime_mins,
        "maxRuntimeMinutes": max_runtime_mins,
        "schedule_timezone": item["schedule_timezone"],
        "scheduleTimezone": item["scheduleTimezone"],
        "tz_offset_minutes": item["tz_offset_minutes"],
        "tzOffsetMinutes": item["tzOffsetMinutes"],
    }
    return item


def get_all_managed_vms(db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    """Mengambil seluruh daftar VM yang dikelola oleh server ZimaOS."""
    vms = []
    try:
        with get_db(db_path) as conn:
            rows = conn.execute("SELECT * FROM managed_vms ORDER BY created_at ASC").fetchall()
            for r in rows:
                vid = r["id"]
                if is_vm_tombstoned(vid, db_path=db_path):
                    continue
                vms.append(_row_to_vm_dict(r))
    except Exception as e:
        logger.error(f"Gagal mengambil daftar VM: {e}")
    return vms


def get_managed_vm(vm_id: str, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil data detail satu VM berdasarkan ID."""
    if is_vm_tombstoned(vm_id, db_path=db_path):
        return None
    try:
        with get_db(db_path) as conn:
            row = conn.execute("SELECT * FROM managed_vms WHERE id = ?", (vm_id,)).fetchone()
            if row:
                return _row_to_vm_dict(row)
    except Exception as e:
        logger.error(f"Gagal mengambil VM {vm_id}: {e}")
    return None


def _resolve_aliased_field(vm: Dict[str, Any], snap: Dict[str, Any], candidates: List[tuple], default: Any) -> Any:
    """
    Memilih nilai terbaru dari daftar kandidat (source_dict, key, snap_key).
    Jika vm memiliki _db_snapshot (hasil merge dengan existing), kandidat yang nilainya
    berubah dibanding snapshot diprioritaskan agar nilai lama di alias lain tidak menimpa update baru.
    """
    if snap:
        for src, key, snap_val in candidates:
            if isinstance(src, dict) and key in src and src[key] is not None:
                if src[key] != snap_val:
                    return src[key]
    for src, key, _ in candidates:
        if isinstance(src, dict) and key in src and src[key] is not None:
            return src[key]
    return default


def upsert_managed_vm(vm: Dict[str, Any], db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Menyimpan atau memperbarui data VM ke dalam database SQLite server."""
    vm_id = vm.get("id")
    if not vm_id:
        raise ValueError("VM ID wajib ada")

    # Cegah zombie resurrection jika ada request save in-flight untuk VM yang baru dihapus
    force_recreate = bool(vm.get("force_recreate") or vm.get("forceRecreate") or vm.get("_force_recreate"))
    if force_recreate:
        clear_vm_tombstone(vm_id, db_path=db_path)
    elif is_vm_tombstoned(vm_id, db_path=db_path):
        logger.info(f"[database] Mengabaikan upsert untuk VM {vm_id} karena berstatus tombstoned (baru dihapus).")
        return None

    snap = vm.get("_db_snapshot") if isinstance(vm.get("_db_snapshot"), dict) else {}
    snap_ar = snap.get("autoRestart") if isinstance(snap.get("autoRestart"), dict) else {}
    snap_ao = snap.get("autoOn") if isinstance(snap.get("autoOn"), dict) else {}

    # Ekstrak autoRestart nested jika ada
    ar = vm.get("autoRestart") if isinstance(vm.get("autoRestart"), dict) else {}
    ar_enabled = bool(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_restart_enabled", snap.get("auto_restart_enabled")),
            (vm, "autoRestartEnabled", snap.get("autoRestartEnabled")),
            (ar, "enabled", snap_ar.get("enabled")),
        ],
        False,
    ))
    ar_mode = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_restart_mode", snap.get("auto_restart_mode")),
            (ar, "mode", snap_ar.get("mode")),
        ],
        "interval",
    ) or "interval")
    ar_val = int(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_restart_val", snap.get("auto_restart_val")),
            (ar, "intervalValue", snap_ar.get("intervalValue")),
        ],
        7,
    ) or 7)
    ar_unit = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_restart_unit", snap.get("auto_restart_unit")),
            (ar, "intervalUnit", snap_ar.get("intervalUnit")),
        ],
        "hours",
    ) or "hours")
    ar_time = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_restart_time", snap.get("auto_restart_time")),
            (ar, "clockTime", snap_ar.get("clockTime")),
        ],
        "03:00",
    ) or "03:00")
    ar_cycle = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "smart_reset_cycle", snap.get("smart_reset_cycle")),
            (ar, "resetCycleMode", snap_ar.get("resetCycleMode")),
        ],
        "sleep_2s",
    ) or "sleep_2s")

    # Ekstrak autoOn nested jika ada
    ao = vm.get("autoOn") if isinstance(vm.get("autoOn"), dict) else {}
    ao_enabled = bool(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_enabled", snap.get("auto_on_enabled")),
            (vm, "autoOnEnabled", snap.get("autoOnEnabled")),
            (ao, "enabled", snap_ao.get("enabled")),
        ],
        False,
    ))
    ao_mode = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_mode", snap.get("auto_on_mode")),
            (ao, "mode", snap_ao.get("mode")),
        ],
        "clock",
    ) or "clock")
    ao_time = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_time", snap.get("auto_on_time")),
            (ao, "clockTime", snap_ao.get("clockTime")),
        ],
        "07:00",
    ) or "07:00")
    ao_delay = int(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_delay_min", snap.get("auto_on_delay_min")),
            (ao, "delayValue", snap_ao.get("delayValue")),
        ],
        60,
    ) or 60)
    ao_delay_unit = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_delay_unit", snap.get("auto_on_delay_unit")),
            (ao, "delayUnit", snap_ao.get("delayUnit")),
        ],
        "minutes",
    ) or "minutes")

    # Konversi hari jika array integer [0, 1, 2, ...] atau string
    DAY_NUM_TO_STR = {0: "Sun", 1: "Mon", 2: "Tue", 3: "Wed", 4: "Thu", 5: "Fri", 6: "Sat"}
    raw_days = _resolve_aliased_field(
        vm, snap,
        [
            (vm, "auto_on_days", snap.get("auto_on_days")),
            (ao, "days", snap_ao.get("days")),
        ],
        ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    )
    converted_days = []
    if isinstance(raw_days, list):
        for d in raw_days:
            if isinstance(d, int) and d in DAY_NUM_TO_STR:
                converted_days.append(DAY_NUM_TO_STR[d])
            elif str(d).strip().isdigit() and int(str(d).strip()) in DAY_NUM_TO_STR:
                converted_days.append(DAY_NUM_TO_STR[int(str(d).strip())])
            elif str(d).strip():
                converted_days.append(str(d).strip())
    if not converted_days:
        converted_days = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    auto_on_days = json.dumps(converted_days)

    keep_alive = bool(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "keep_alive_enabled", snap.get("keep_alive_enabled")),
            (vm, "keepAliveEnabled", snap.get("keepAliveEnabled")),
        ],
        False,
    ))
    api_key_val = encrypt_sensitive_secret(vm.get("api_key") or vm.get("apiKey"))
    machine_id_val = vm.get("machine_id") or vm.get("machineId")
    ssh_host_val = vm.get("ssh_host") or vm.get("sshHost") or ""
    ssh_port_val = int(vm.get("ssh_port") or vm.get("sshPort") or 22)
    ssh_user_val = vm.get("ssh_user") or vm.get("sshUser") or ""
    screen_url_val = vm.get("screen_url") or vm.get("screenUrl")
    screen_target_val = vm.get("screen_target") or vm.get("screenOpenTarget") or "ask"
    raw_runtime = _resolve_aliased_field(
        vm, snap,
        [
            (vm, "runtime_minutes", snap.get("runtime_minutes")),
            (vm, "runtimeMinutes", snap.get("runtimeMinutes")),
        ],
        0,
    )
    runtime_mins_val = int(raw_runtime or 0)
    runtime_limit_val, max_runtime_val = _resolve_runtime_limit_pair(vm, snap)
    tz_name_val = str(_resolve_aliased_field(
        vm, snap,
        [
            (vm, "schedule_timezone", snap.get("schedule_timezone")),
            (vm, "scheduleTimezone", snap.get("scheduleTimezone")),
            (vm, "timezone", snap.get("timezone")),
        ],
        "",
    ) or "").strip()
    raw_tz_offset = _resolve_aliased_field(
        vm, snap,
        [
            (vm, "tz_offset_minutes", snap.get("tz_offset_minutes")),
            (vm, "tzOffsetMinutes", snap.get("tzOffsetMinutes")),
        ],
        None,
    )
    tz_offset_val = int(raw_tz_offset) if raw_tz_offset is not None and str(raw_tz_offset).strip() != "" else None
    reset_sleep_timer = (
        ao_enabled
        and ao_mode == "after_off"
        and (
            not bool(snap.get("auto_on_enabled"))
            or snap.get("auto_on_mode") != "after_off"
            or int(snap.get("auto_on_delay_min") or 60) != ao_delay
            or str(snap.get("auto_on_delay_unit") or "minutes") != ao_delay_unit
        )
    )

    telemetry = json.dumps(vm.get("telemetry")) if vm.get("telemetry") else None

    query = """
    INSERT INTO managed_vms (
        id, name, provider, status, ssh_host, ssh_port, ssh_user, token_expiry,
        web_port, web_url, screen_url, screen_target, api_key, machine_id,
        keep_alive_enabled, auto_on_enabled, auto_on_mode, auto_on_time, auto_on_delay_min, auto_on_delay_unit, auto_on_days,
        auto_restart_enabled, auto_restart_mode, auto_restart_val, auto_restart_unit, auto_restart_time,
        smart_reset_cycle, runtime_limit_hours, max_runtime_minutes, runtime_minutes, schedule_timezone, tz_offset_minutes, telemetry,
        last_wake_time, last_sleep_time, updated_at
    ) VALUES (
        ?, ?, ?, ?, ?, ?, ?, ?,
        ?, ?, ?, ?, ?, ?,
        ?, ?, ?, ?, ?, ?, ?,
        ?, ?, ?, ?, ?,
        ?, ?, ?, ?, ?, ?, ?,
        CASE WHEN ? = 'running' THEN CURRENT_TIMESTAMP ELSE NULL END,
        CASE WHEN ? != 'running' THEN CURRENT_TIMESTAMP ELSE NULL END,
        CURRENT_TIMESTAMP
    )
    ON CONFLICT(id) DO UPDATE SET
        name = excluded.name,
        provider = excluded.provider,
        status = excluded.status,
        ssh_host = CASE WHEN excluded.ssh_host != '' THEN excluded.ssh_host ELSE managed_vms.ssh_host END,
        ssh_port = excluded.ssh_port,
        ssh_user = CASE WHEN excluded.ssh_user != '' THEN excluded.ssh_user ELSE managed_vms.ssh_user END,
        token_expiry = excluded.token_expiry,
        web_port = COALESCE(excluded.web_port, managed_vms.web_port),
        web_url = COALESCE(excluded.web_url, managed_vms.web_url),
        screen_url = COALESCE(excluded.screen_url, managed_vms.screen_url),
        screen_target = excluded.screen_target,
        api_key = COALESCE(excluded.api_key, managed_vms.api_key),
        machine_id = COALESCE(excluded.machine_id, managed_vms.machine_id),
        keep_alive_enabled = excluded.keep_alive_enabled,
        auto_on_enabled = excluded.auto_on_enabled,
        auto_on_mode = excluded.auto_on_mode,
        auto_on_time = excluded.auto_on_time,
        auto_on_delay_min = excluded.auto_on_delay_min,
        auto_on_delay_unit = excluded.auto_on_delay_unit,
        auto_on_days = excluded.auto_on_days,
        auto_restart_enabled = excluded.auto_restart_enabled,
        auto_restart_mode = excluded.auto_restart_mode,
        auto_restart_val = excluded.auto_restart_val,
        auto_restart_unit = excluded.auto_restart_unit,
        auto_restart_time = excluded.auto_restart_time,
        smart_reset_cycle = excluded.smart_reset_cycle,
        runtime_limit_hours = excluded.runtime_limit_hours,
        max_runtime_minutes = COALESCE(excluded.max_runtime_minutes, managed_vms.max_runtime_minutes),
        runtime_minutes = CASE
            WHEN excluded.status != 'running' THEN 0
            WHEN excluded.runtime_minutes > 0 THEN excluded.runtime_minutes
            ELSE managed_vms.runtime_minutes
        END,
        schedule_timezone = CASE WHEN excluded.schedule_timezone != '' THEN excluded.schedule_timezone ELSE managed_vms.schedule_timezone END,
        tz_offset_minutes = COALESCE(excluded.tz_offset_minutes, managed_vms.tz_offset_minutes),
        last_wake_time = CASE
            WHEN excluded.status = 'running' AND (managed_vms.status != 'running' OR managed_vms.last_wake_time IS NULL) THEN CURRENT_TIMESTAMP
            ELSE managed_vms.last_wake_time
        END,
        last_sleep_time = CASE
            WHEN excluded.status != 'running' AND (managed_vms.status = 'running' OR managed_vms.last_sleep_time IS NULL OR ?) THEN CURRENT_TIMESTAMP
            ELSE managed_vms.last_sleep_time
        END,
        telemetry = COALESCE(excluded.telemetry, managed_vms.telemetry),
        updated_at = CURRENT_TIMESTAMP
    """

    status_val = str(vm.get("status", "sleeping") or "sleeping").lower()
    if status_val not in ("running", "sleeping", "stopped"):
        status_val = "sleeping"

    params = (
        vm_id,
        vm.get("name", "Unnamed VM"),
        vm.get("provider", "instabox"),
        status_val,
        ssh_host_val,
        ssh_port_val,
        ssh_user_val,
        vm.get("token_expiry", ""),
        vm.get("web_port") if vm.get("web_port") is not None else vm.get("webPort"),
        vm.get("web_url") if vm.get("web_url") is not None else vm.get("webUrl"),
        screen_url_val,
        screen_target_val,
        api_key_val,
        machine_id_val,
        1 if keep_alive else 0,
        1 if ao_enabled else 0,
        ao_mode,
        ao_time,
        ao_delay,
        ao_delay_unit,
        auto_on_days,
        1 if ar_enabled else 0,
        ar_mode,
        ar_val,
        ar_unit,
        ar_time,
        ar_cycle,
        runtime_limit_val,
        max_runtime_val,
        runtime_mins_val,
        tz_name_val,
        tz_offset_val,
        telemetry,
        status_val,
        status_val,
        1 if reset_sleep_timer else 0,
    )

    with get_db(db_path) as conn:
        conn.execute(query, params)

    return get_managed_vm(vm_id, db_path=db_path)


def delete_managed_vm(vm_id: str, db_path: str = DB_PATH) -> bool:
    """Menghapus data VM dari database server dan mencatat tombstone anti-zombie."""
    key = (os.path.abspath(db_path), str(vm_id))
    with _deleted_vms_lock:
        _deleted_vms_tombstone[key] = _time.time()
    try:
        with get_db(db_path) as conn:
            cur = conn.execute("DELETE FROM managed_vms WHERE id = ?", (vm_id,))
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal menghapus VM {vm_id}: {e}")
        return False


def update_vm_runtime_and_status(
    vm_id: str,
    status: Optional[str] = None,
    runtime_minutes: Optional[int] = None,
    telemetry: Optional[dict] = None,
    machine_id: Optional[str] = None,
    ssh_host: Optional[str] = None,
    ssh_port: Optional[int] = None,
    ssh_user: Optional[str] = None,
    runtime_limit_hours: Optional[int] = None,
    max_runtime_minutes: Optional[int] = None,
    mark_reset: bool = False,
    db_path: str = DB_PATH
) -> bool:
    """Memperbarui status runtime, waktu aktif, metrik telemetri, dan koneksi VM."""
    if is_vm_tombstoned(vm_id, db_path=db_path):
        return False

    sets = ["updated_at = CURRENT_TIMESTAMP"]
    params = []

    if status is not None:
        if status == "running":
            sets.append("last_wake_time = CASE WHEN status != 'running' OR last_wake_time IS NULL THEN CURRENT_TIMESTAMP ELSE last_wake_time END")
        elif status in ("sleeping", "stopped"):
            sets.append("last_sleep_time = CASE WHEN status NOT IN ('sleeping', 'stopped') OR last_sleep_time IS NULL THEN CURRENT_TIMESTAMP ELSE last_sleep_time END")
        sets.append("status = ?")
        params.append(status)

    if mark_reset:
        sets.append("last_reset_time = CURRENT_TIMESTAMP")

    if runtime_minutes is not None:
        sets.append("runtime_minutes = ?")
        params.append(runtime_minutes)
        sets.append("last_runtime_check = CURRENT_TIMESTAMP")

    if telemetry is not None:
        sets.append("telemetry = ?")
        params.append(json.dumps(telemetry))

    if machine_id:
        sets.append("machine_id = ?")
        params.append(machine_id)

    if ssh_host:
        sets.append("ssh_host = ?")
        params.append(ssh_host)

    if ssh_port:
        sets.append("ssh_port = ?")
        params.append(int(ssh_port))

    if ssh_user:
        sets.append("ssh_user = ?")
        params.append(ssh_user)

    if runtime_limit_hours is not None:
        sets.append("runtime_limit_hours = ?")
        params.append(int(runtime_limit_hours))

    if max_runtime_minutes is not None:
        sets.append("max_runtime_minutes = ?")
        params.append(int(max_runtime_minutes))

    params.append(vm_id)
    query = f"UPDATE managed_vms SET {', '.join(sets)} WHERE id = ?"

    try:
        with get_db(db_path) as conn:
            cur = conn.execute(query, params)
            return cur.rowcount > 0
    except Exception as e:
        logger.error(f"Gagal memperbarui status VM {vm_id}: {e}")
        return False


# ==============================================================================
# 11. PUBLIC SHARE LINKS DATA ACCESS METHODS (SHL-01)
# ==============================================================================

def generate_share_token() -> str:
    """Menghasilkan token berbagi publik URL-safe 24 karakter (144-bit entropy)."""
    return secrets.token_urlsafe(18)


def get_public_base_url(db_path: str = DB_PATH) -> str:
    """Mengambil pengaturan domain/URL publik (public_base_url) dari system_settings."""
    raw = get_system_setting("public_base_url", "", db_path=db_path)
    return str(raw or "").strip().rstrip("/")


def set_public_base_url(url: str, db_path: str = DB_PATH) -> str:
    """Memvalidasi dan menyimpan pengaturan public_base_url ke system_settings."""
    clean = str(url or "").strip().rstrip("/")
    if clean:
        lower = clean.lower()
        if not (lower.startswith("http://") or lower.startswith("https://")):
            raise ValueError("Format Public Base URL tidak valid. Gunakan awalan http:// atau https://.")
        if any(ch in clean for ch in ("<", ">", '"', "'", "\r", "\n")) or any(ch.isspace() for ch in clean):
            raise ValueError("Format Public Base URL tidak valid. Gunakan awalan http:// atau https://.")
    set_system_setting("public_base_url", clean, db_path=db_path)
    return clean


def is_share_expired(expires_at: Optional[str]) -> bool:
    """Memeriksa apakah waktu kedaluwarsa tautan publik (ISO-8601 UTC) telah terlewati."""
    if not expires_at:
        return False
    raw = str(expires_at).strip()
    if not raw:
        return False
    try:
        iso_str = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        dt = datetime.fromisoformat(iso_str)
        if dt.tzinfo is not None:
            dt = dt.astimezone(timezone.utc).replace(tzinfo=None)
        return datetime.now(timezone.utc).replace(tzinfo=None) >= dt
    except Exception:
        return True


def _format_share_row(
    row: sqlite3.Row,
    public_base_url: str = "",
    include_secret: bool = False,
) -> Dict[str, Any]:
    """Mengonversi baris public_shares menjadi dict respons terstruktur."""
    token = str(row["token"])
    target_path = str(row["target_path"] or "")
    raw_label = str(row["label"] or "").strip()
    label = raw_label or os.path.basename(target_path.rstrip("/")) or target_path
    revoked = bool(row["revoked"])
    expires_at = row["expires_at"]
    expired = is_share_expired(expires_at)
    status = "revoked" if revoked else ("expired" if expired else "active")
    pwd_hash = str(row["password_hash"] or "").strip()
    pub_base = str(public_base_url or "").strip().rstrip("/")
    share_path = f"/s/{token}"
    share_url = f"{pub_base}{share_path}" if pub_base else share_path
    is_dir = bool(row["is_dir"])
    row_keys = set(row.keys()) if hasattr(row, "keys") else set()
    raw_role = str((row["role"] if "role" in row_keys else "viewer") or "viewer").strip().lower()
    norm_role = "editor" if (raw_role == "editor" and is_dir) else "viewer"
    raw_max_bytes = row["max_upload_bytes"] if "max_upload_bytes" in row_keys else None
    max_upload_bytes = int(raw_max_bytes) if raw_max_bytes is not None else None
    max_upload_mb = (max_upload_bytes // (1024 * 1024)) if max_upload_bytes is not None else None

    res: Dict[str, Any] = {
        "token": token,
        "owner_user_id": row["owner_user_id"],
        "owner_username": str(row["owner_username"] or ""),
        "target_path": target_path,
        "is_dir": is_dir,
        "label": label,
        "role": norm_role,
        "max_upload_bytes": max_upload_bytes,
        "max_upload_mb": max_upload_mb,
        "expires_at": expires_at,
        "revoked": revoked,
        "is_expired": expired,
        "status": status,
        "password_protected": bool(pwd_hash),
        "download_count": int(row["download_count"] or 0),
        "created_at": str(row["created_at"] or ""),
        "share_path": share_path,
        "public_base_url": pub_base,
        "share_url": share_url,
    }
    if include_secret:
        res["password_hash"] = row["password_hash"]
    return res


def create_public_share(
    owner_username: str,
    target_path: str,
    is_dir: bool = False,
    owner_user_id: Optional[int] = None,
    label: Optional[str] = None,
    expires_at: Optional[str] = None,
    password: Optional[str] = None,
    token: Optional[str] = None,
    role: str = "viewer",
    max_upload_bytes: Optional[int] = None,
    db_path: str = DB_PATH,
) -> Dict[str, Any]:
    """Membuat entri tautan berbagi publik baru di tabel public_shares."""
    clean_path = str(target_path or "").strip().replace("\\", "/").strip("/")
    if not clean_path:
        raise ValueError("Path berkas atau folder tidak boleh kosong.")
    clean_owner = str(owner_username or "").strip().lower()
    if not clean_owner:
        raise ValueError("Owner username tidak boleh kosong.")

    raw_role = str(role or "viewer").strip().lower()
    if raw_role not in ("viewer", "editor"):
        raise ValueError("Peran tautan publik tidak valid. Gunakan 'viewer' atau 'editor'.")
    eff_role = "editor" if (raw_role == "editor" and bool(is_dir)) else "viewer"

    eff_max_bytes: Optional[int] = None
    if max_upload_bytes is not None:
        if isinstance(max_upload_bytes, bool):
            raise ValueError("Batas ukuran unggahan tidak valid.")
        eff_max_bytes = int(max_upload_bytes)
        if eff_max_bytes <= 0:
            raise ValueError("Batas ukuran unggahan harus lebih besar dari 0 byte.")

    share_token = str(token or "").strip() or generate_share_token()
    clean_label = str(label or "").strip() or os.path.basename(clean_path) or clean_path
    clean_expires = str(expires_at).strip() if (expires_at and str(expires_at).strip()) else None
    pwd_hash = hash_password(str(password)) if (password and str(password).strip()) else None

    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO public_shares (
                token, owner_user_id, owner_username, target_path,
                is_dir, label, expires_at, password_hash, revoked, download_count,
                role, max_upload_bytes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, 0, ?, ?)
            """,
            (
                share_token,
                owner_user_id,
                clean_owner,
                clean_path,
                1 if is_dir else 0,
                clean_label,
                clean_expires,
                pwd_hash,
                eff_role,
                eff_max_bytes,
            ),
        )
    rec = get_public_share(share_token, db_path=db_path, include_secret=False)
    if not rec:
        raise RuntimeError("Gagal membaca tautan berbagi yang baru dibuat.")
    return rec


def get_public_share(
    token: str,
    db_path: str = DB_PATH,
    include_secret: bool = False,
) -> Optional[Dict[str, Any]]:
    """Mengambil detail satu tautan berbagi publik berdasarkan token."""
    clean_token = str(token or "").strip()
    if not clean_token:
        return None
    pub_base = get_public_base_url(db_path=db_path)
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM public_shares WHERE token = ?",
            (clean_token,),
        ).fetchone()
        if not row:
            return None
        return _format_share_row(row, public_base_url=pub_base, include_secret=include_secret)


def list_public_shares(
    owner_username: Optional[str] = None,
    is_admin: bool = False,
    include_revoked: bool = False,
    db_path: str = DB_PATH,
) -> List[Dict[str, Any]]:
    """Mengambil daftar tautan berbagi publik (milik user atau seluruhnya untuk admin)."""
    pub_base = get_public_base_url(db_path=db_path)
    conditions: List[str] = []
    params: List[Any] = []
    if not is_admin and owner_username:
        conditions.append("LOWER(owner_username) = LOWER(?)")
        params.append(str(owner_username).strip())
    if not include_revoked:
        conditions.append("COALESCE(revoked, 0) = 0")

    where_sql = f"WHERE {' AND '.join(conditions)}" if conditions else ""
    query = f"SELECT * FROM public_shares {where_sql} ORDER BY created_at DESC, rowid DESC"
    with get_db(db_path) as conn:
        rows = conn.execute(query, params).fetchall()
        return [_format_share_row(r, public_base_url=pub_base, include_secret=False) for r in rows]


def revoke_public_share(
    token: str,
    requester_username: str,
    is_admin: bool = False,
    db_path: str = DB_PATH,
) -> Tuple[bool, str]:
    """Mencabut tautan berbagi publik (hanya pemilik atau administrator)."""
    clean_token = str(token or "").strip()
    if not clean_token:
        return False, "not_found"
    req_u = str(requester_username or "").strip().lower()
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT token, owner_username, revoked FROM public_shares WHERE token = ?",
            (clean_token,),
        ).fetchone()
        if not row:
            return False, "not_found"
        owner_u = str(row["owner_username"] or "").strip().lower()
        if not is_admin and owner_u != req_u:
            return False, "forbidden"
        conn.execute(
            "UPDATE public_shares SET revoked = 1 WHERE token = ?",
            (clean_token,),
        )
    return True, "revoked"


def increment_share_download_count(token: str, db_path: str = DB_PATH) -> int:
    """Menambah penghitung unduhan (download_count) secara atomik dan mengembalikan nilai terbaru."""
    clean_token = str(token or "").strip()
    if not clean_token:
        return 0
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE public_shares SET download_count = COALESCE(download_count, 0) + 1 WHERE token = ?",
            (clean_token,),
        )
        row = conn.execute(
            "SELECT download_count FROM public_shares WHERE token = ?",
            (clean_token,),
        ).fetchone()
        return int(row["download_count"] or 0) if row else 0


def _normalize_share_upload_rel(rel_path: str) -> str:
    return str(rel_path or "").strip().replace("\\", "/").strip("/")


def record_public_share_upload(
    share_token: str,
    rel_path: str,
    uploader_session_id: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> None:
    """Mencatat kepemilikan item yang diunggah/dibuat oleh sesi anonim tautan publik."""
    clean_tok = str(share_token or "").strip()
    norm_rel = _normalize_share_upload_rel(rel_path)
    clean_sid = str(uploader_session_id or "").strip().lower()
    if not clean_tok or not norm_rel or not clean_sid:
        return
    with get_db(db_path) as conn:
        conn.execute(
            "DELETE FROM public_share_uploads WHERE share_token = ? AND rel_path = ?",
            (clean_tok, norm_rel),
        )
        conn.execute(
            """
            INSERT INTO public_share_uploads (share_token, rel_path, is_dir, uploader_session_id)
            VALUES (?, ?, ?, ?)
            """,
            (clean_tok, norm_rel, 1 if is_dir else 0, clean_sid),
        )


def list_public_share_owned_paths(
    share_token: str,
    uploader_session_id: str,
    db_path: str = DB_PATH,
) -> set:
    """Mengembalikan himpunan rel_path yang dimiliki sesi pengunggah tertentu pada tautan publik."""
    clean_tok = str(share_token or "").strip()
    clean_sid = str(uploader_session_id or "").strip().lower()
    if not clean_tok or not clean_sid:
        return set()
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT rel_path FROM public_share_uploads WHERE share_token = ? AND LOWER(uploader_session_id) = ?",
            (clean_tok, clean_sid),
        ).fetchall()
    return {_normalize_share_upload_rel(r["rel_path"]) for r in rows if _normalize_share_upload_rel(r["rel_path"])}


def is_public_share_owned_by_session(
    share_token: str,
    rel_path: str,
    uploader_session_id: str,
    db_path: str = DB_PATH,
) -> bool:
    """Memeriksa apakah rel_path pada tautan publik dimiliki oleh sesi pengunggah tertentu."""
    clean_tok = str(share_token or "").strip()
    norm_rel = _normalize_share_upload_rel(rel_path)
    clean_sid = str(uploader_session_id or "").strip().lower()
    if not clean_tok or not norm_rel or not clean_sid:
        return False
    with get_db(db_path) as conn:
        row = conn.execute(
            """
            SELECT 1 FROM public_share_uploads
            WHERE share_token = ? AND rel_path = ? AND LOWER(uploader_session_id) = ?
            LIMIT 1
            """,
            (clean_tok, norm_rel, clean_sid),
        ).fetchone()
    return row is not None


def remove_public_share_upload_records(
    share_token: str,
    rel_path_prefix: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> int:
    """Menghapus catatan kepemilikan unggahan publik untuk item (serta turunannya bila folder)."""
    clean_tok = str(share_token or "").strip()
    norm_prefix = _normalize_share_upload_rel(rel_path_prefix)
    if not clean_tok or not norm_prefix:
        return 0
    with get_db(db_path) as conn:
        if is_dir:
            esc_prefix = norm_prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            cur = conn.execute(
                "DELETE FROM public_share_uploads WHERE share_token = ? AND (rel_path = ? OR rel_path LIKE ? ESCAPE '\\')",
                (clean_tok, norm_prefix, f"{esc_prefix}/%"),
            )
        else:
            cur = conn.execute(
                "DELETE FROM public_share_uploads WHERE share_token = ? AND rel_path = ?",
                (clean_tok, norm_prefix),
            )
        return int(cur.rowcount or 0)


def cleanup_database_retention(
    db_path: str = DB_PATH,
    log_max_age_days: int = 30,
    upload_max_age_hours: int = 24,
) -> Dict[str, int]:
    """Memangkas baris usang activity_logs, upload_sessions/chunks tak selesai, public_share_uploads yatim, dan _active_sessions."""
    log_cutoff = (datetime.now(timezone.utc) - timedelta(days=max(1, int(log_max_age_days)))).strftime("%Y-%m-%d %H:%M:%S")
    upload_cutoff = (datetime.now(timezone.utc) - timedelta(hours=max(1, int(upload_max_age_hours)))).strftime("%Y-%m-%d %H:%M:%S")
    deleted_logs = 0
    deleted_sessions = 0
    deleted_share_uploads = 0
    with get_db(db_path) as conn:
        cur1 = conn.execute("DELETE FROM activity_logs WHERE timestamp < ?", (log_cutoff,))
        deleted_logs = int(cur1.rowcount or 0)
        cur2 = conn.execute(
            "DELETE FROM upload_sessions WHERE status != 'completed' AND created_at < ?",
            (upload_cutoff,),
        )
        deleted_sessions = int(cur2.rowcount or 0)
        try:
            cur3 = conn.execute(
                """
                DELETE FROM public_share_uploads
                WHERE share_token NOT IN (
                    SELECT token FROM public_shares WHERE COALESCE(revoked, 0) = 0
                )
                """
            )
            deleted_share_uploads += int(cur3.rowcount or 0)
            exp_rows = conn.execute(
                "SELECT token, expires_at FROM public_shares WHERE expires_at IS NOT NULL AND TRIM(expires_at) != ''"
            ).fetchall()
            expired_tokens = [str(r["token"]) for r in exp_rows if is_share_expired(r["expires_at"])]
            for exp_tok in expired_tokens:
                cur_exp = conn.execute(
                    "DELETE FROM public_share_uploads WHERE share_token = ?",
                    (exp_tok,),
                )
                deleted_share_uploads += int(cur_exp.rowcount or 0)
        except sqlite3.OperationalError:
            pass
    pruned_mem_sessions = 0
    cutoff_dt = datetime.now(timezone.utc) - timedelta(seconds=900)
    with _sessions_lock:
        for sid, sess in list(_active_sessions.items()):
            try:
                raw_last = (sess or {}).get("last_active")
                if not raw_last:
                    continue
                last_dt = datetime.fromisoformat(str(raw_last).replace("Z", "+00:00"))
                if last_dt.tzinfo is None:
                    last_dt = last_dt.replace(tzinfo=timezone.utc)
                if last_dt < cutoff_dt:
                    _active_sessions.pop(sid, None)
                    pruned_mem_sessions += 1
            except Exception:
                pass
    return {
        "deleted_logs": deleted_logs,
        "deleted_upload_sessions": deleted_sessions,
        "deleted_public_share_uploads": deleted_share_uploads,
        "pruned_active_sessions": pruned_mem_sessions,
    }


def backup_sqlite_database(
    dest_dir: Optional[str] = None,
    db_path: str = DB_PATH,
    keep_backups: int = 3,
) -> str:
    """Melakukan online hot-backup SQLite menggunakan Connection.backup() dan merotasi arsip lama."""
    resolved = _resolve_db_path(db_path)
    target_dir = dest_dir or os.path.join(os.path.dirname(os.path.abspath(resolved)), "db_backups")
    os.makedirs(target_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    tmp_path = os.path.join(target_dir, f".backup_{ts}.db.tmp")
    final_path = os.path.join(target_dir, f"backup_meta_{ts}.db")
    src_conn = sqlite3.connect(resolved, timeout=15.0)
    dst_conn = sqlite3.connect(tmp_path, timeout=15.0)
    try:
        src_conn.backup(dst_conn)
        dst_conn.commit()
    finally:
        dst_conn.close()
        src_conn.close()
    os.replace(tmp_path, final_path)

    backups = sorted(
        [
            os.path.join(target_dir, fn)
            for fn in os.listdir(target_dir)
            if fn.startswith("backup_meta_") and fn.endswith(".db")
        ],
        key=lambda p: os.path.getmtime(p),
        reverse=True,
    )
    for stale in backups[max(1, int(keep_backups)):]:
        try:
            os.remove(stale)
        except OSError:
            pass
    return final_path


# ==============================================================================
# INTERNAL ACCOUNT SHARING HELPERS (SHRL-02)
# ==============================================================================

_VALID_INTERNAL_SHARE_ROLES = ("viewer", "editor", "administrator")


def _normalize_internal_rel_path(rel_path: str) -> str:
    return str(rel_path or "").strip().replace("\\", "/").strip("/")


def _format_internal_share_row(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "owner_user_id": int(row["owner_user_id"]) if row["owner_user_id"] is not None else None,
        "owner_username": str(row["owner_username"] or ""),
        "target_path": str(row["target_path"] or ""),
        "is_dir": bool(row["is_dir"]),
        "grantee_user_id": int(row["grantee_user_id"]),
        "grantee_username": str(row["grantee_username"] or ""),
        "role": str(row["role"] or "viewer").strip().lower(),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def upsert_internal_share(
    owner_user_id: Optional[int],
    owner_username: str,
    target_path: str,
    is_dir: bool,
    grantee_user_id: int,
    grantee_username: str,
    role: str = "viewer",
    db_path: str = DB_PATH,
) -> Dict[str, Any]:
    """Menyimpan atau memperbarui izin berbagi internal (internal_shares) untuk akun penerima."""
    clean_path = _normalize_internal_rel_path(target_path)
    if not clean_path:
        raise ValueError("Path target berbagi internal tidak boleh kosong.")
    clean_owner = str(owner_username or "").strip().lower()
    clean_grantee = str(grantee_username or "").strip().lower()
    if not clean_owner or not clean_grantee:
        raise ValueError("Username pemilik dan penerima wajib diisi.")
    norm_role = str(role or "viewer").strip().lower()
    if norm_role not in _VALID_INTERNAL_SHARE_ROLES:
        raise ValueError("Peran berbagi internal harus viewer, editor, atau administrator.")
    eff_role = norm_role if bool(is_dir) else "viewer"

    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO internal_shares (
                owner_user_id, owner_username, target_path, is_dir,
                grantee_user_id, grantee_username, role, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)
            ON CONFLICT(target_path, grantee_user_id) DO UPDATE SET
                owner_user_id = excluded.owner_user_id,
                owner_username = excluded.owner_username,
                is_dir = excluded.is_dir,
                grantee_username = excluded.grantee_username,
                role = excluded.role,
                updated_at = CURRENT_TIMESTAMP
            """,
            (
                int(owner_user_id) if owner_user_id is not None else None,
                clean_owner,
                clean_path,
                1 if is_dir else 0,
                int(grantee_user_id),
                clean_grantee,
                eff_role,
            ),
        )
        row = conn.execute(
            "SELECT * FROM internal_shares WHERE target_path = ? AND grantee_user_id = ?",
            (clean_path, int(grantee_user_id)),
        ).fetchone()
        if not row:
            raise RuntimeError("Gagal membaca entri berbagi internal setelah upsert.")
        return _format_internal_share_row(row)


def update_internal_share_role(
    grant_id: int,
    new_role: str,
    db_path: str = DB_PATH,
) -> Optional[Dict[str, Any]]:
    """Memperbarui peran izin berbagi internal berdasarkan grant_id."""
    norm_role = str(new_role or "viewer").strip().lower()
    if norm_role not in _VALID_INTERNAL_SHARE_ROLES:
        raise ValueError("Peran berbagi internal harus viewer, editor, atau administrator.")
    with get_db(db_path) as conn:
        existing = conn.execute(
            "SELECT * FROM internal_shares WHERE id = ?",
            (int(grant_id),),
        ).fetchone()
        if not existing:
            return None
        eff_role = norm_role if bool(existing["is_dir"]) else "viewer"
        conn.execute(
            "UPDATE internal_shares SET role = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (eff_role, int(grant_id)),
        )
        updated = conn.execute(
            "SELECT * FROM internal_shares WHERE id = ?",
            (int(grant_id),),
        ).fetchone()
        return _format_internal_share_row(updated) if updated else None


def get_internal_share_by_id(grant_id: int, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil satu baris internal_shares berdasarkan id."""
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM internal_shares WHERE id = ?",
            (int(grant_id),),
        ).fetchone()
        return _format_internal_share_row(row) if row else None


def list_internal_shares_for_path(target_path: str, db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    """Mengambil semua izin internal untuk target_path tertentu, diurutkan LOWER(grantee_username) ASC."""
    clean_path = _normalize_internal_rel_path(target_path)
    if not clean_path:
        return []
    with get_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM internal_shares
            WHERE target_path = ?
            ORDER BY LOWER(grantee_username) ASC, id ASC
            """,
            (clean_path,),
        ).fetchall()
        return [_format_internal_share_row(r) for r in rows]


def list_internal_shares_for_grantee(grantee_user_id: int, db_path: str = DB_PATH) -> List[Dict[str, Any]]:
    """Mengambil semua izin internal milik penerima, diurutkan is_dir DESC, LOWER(target_path) ASC."""
    with get_db(db_path) as conn:
        rows = conn.execute(
            """
            SELECT * FROM internal_shares
            WHERE grantee_user_id = ?
            ORDER BY is_dir DESC, LOWER(target_path) ASC, id DESC
            """,
            (int(grantee_user_id),),
        ).fetchall()
        return [_format_internal_share_row(r) for r in rows]


def delete_internal_share(grant_id: int, db_path: str = DB_PATH) -> bool:
    """Menghapus satu entri internal_shares berdasarkan grant_id."""
    with get_db(db_path) as conn:
        cur = conn.execute("DELETE FROM internal_shares WHERE id = ?", (int(grant_id),))
        return int(cur.rowcount or 0) > 0


def _escape_like_prefix(value: str) -> str:
    """Escape SQL LIKE wildcards (\\, %, _) for use with ESCAPE '\\'."""
    return str(value or "").replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def delete_internal_shares_under_path(
    rel_path_prefix: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> int:
    """Menghapus entri internal_shares yatim ketika berkas/direktori dihapus."""
    clean_path = _normalize_internal_rel_path(rel_path_prefix)
    if not clean_path:
        return 0
    with get_db(db_path) as conn:
        if is_dir:
            esc_path = _escape_like_prefix(clean_path)
            cur = conn.execute(
                "DELETE FROM internal_shares WHERE target_path = ? OR target_path LIKE ? ESCAPE '\\'",
                (clean_path, f"{esc_path}/%"),
            )
        else:
            cur = conn.execute(
                "DELETE FROM internal_shares WHERE target_path = ?",
                (clean_path,),
            )
        return int(cur.rowcount or 0)


def list_share_account_candidates(
    exclude_user_id: Optional[int] = None,
    db_path: str = DB_PATH,
) -> List[Dict[str, Any]]:
    """Mengembalikan daftar akun non-sensitif [{id, username}] terurut LOWER(username) ASC."""
    with get_db(db_path) as conn:
        if exclude_user_id is not None:
            rows = conn.execute(
                "SELECT id, username FROM users WHERE id != ? ORDER BY LOWER(username) ASC, id ASC",
                (int(exclude_user_id),),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT id, username FROM users ORDER BY LOWER(username) ASC, id ASC"
            ).fetchall()
        return [{"id": int(r["id"]), "username": str(r["username"] or "")} for r in rows]


def record_internal_share_upload(
    rel_path: str,
    uploaded_by_user_id: int,
    uploaded_by_username: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> None:
    """Mencatat kepemilikan unggahan/folder yang dibuat oleh Editor internal."""
    clean_path = _normalize_internal_rel_path(rel_path)
    clean_user = str(uploaded_by_username or "").strip().lower()
    if not clean_path or not clean_user:
        return
    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO internal_share_uploads (
                rel_path, is_dir, uploaded_by_user_id, uploaded_by_username, created_at
            ) VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(rel_path) DO UPDATE SET
                is_dir = excluded.is_dir,
                uploaded_by_user_id = excluded.uploaded_by_user_id,
                uploaded_by_username = excluded.uploaded_by_username,
                created_at = CURRENT_TIMESTAMP
            """,
            (clean_path, 1 if is_dir else 0, int(uploaded_by_user_id), clean_user),
        )


def get_internal_upload_owner(rel_path: str, db_path: str = DB_PATH) -> Optional[Dict[str, Any]]:
    """Mengambil catatan pemilik unggahan internal untuk rel_path."""
    clean_path = _normalize_internal_rel_path(rel_path)
    if not clean_path:
        return None
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM internal_share_uploads WHERE rel_path = ?",
            (clean_path,),
        ).fetchone()
        if not row:
            return None
        return {
            "id": int(row["id"]),
            "rel_path": str(row["rel_path"]),
            "is_dir": bool(row["is_dir"]),
            "uploaded_by_user_id": int(row["uploaded_by_user_id"]),
            "uploaded_by_username": str(row["uploaded_by_username"] or ""),
        }


def list_internal_owned_paths_in_dir(
    dir_rel: str,
    uploaded_by_user_id: int,
    db_path: str = DB_PATH,
) -> set:
    """Mengembalikan himpunan rel_path anak langsung di dalam dir_rel yang dibuat oleh user."""
    clean_dir = _normalize_internal_rel_path(dir_rel)
    with get_db(db_path) as conn:
        if clean_dir:
            esc_dir = _escape_like_prefix(clean_dir)
            rows = conn.execute(
                """
                SELECT rel_path FROM internal_share_uploads
                WHERE uploaded_by_user_id = ? AND rel_path LIKE ? ESCAPE '\\'
                """,
                (int(uploaded_by_user_id), f"{esc_dir}/%"),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT rel_path FROM internal_share_uploads WHERE uploaded_by_user_id = ?",
                (int(uploaded_by_user_id),),
            ).fetchall()
    result = set()
    prefix = f"{clean_dir}/" if clean_dir else ""
    for r in rows:
        rp = str(r["rel_path"] or "")
        if prefix:
            if not rp.startswith(prefix):
                continue
            rest = rp[len(prefix):]
        else:
            rest = rp
        if rest and "/" not in rest:
            result.add(rp)
    return result


def is_internal_dir_fully_owned_by_user(
    storage_root: str,
    dir_rel: str,
    dir_abs: str,
    uploaded_by_user_id: int,
    db_path: str = DB_PATH,
) -> bool:
    """Memastikan direktori dan seluruh turunannya dimiliki oleh uploaded_by_user_id sebelum dihapus Editor."""
    clean_dir = _normalize_internal_rel_path(dir_rel)
    if not clean_dir:
        return False
    owner_rec = get_internal_upload_owner(clean_dir, db_path=db_path)
    if not owner_rec or int(owner_rec["uploaded_by_user_id"]) != int(uploaded_by_user_id):
        return False

    with get_db(db_path) as conn:
        esc_dir = _escape_like_prefix(clean_dir)
        rows = conn.execute(
            """
            SELECT rel_path FROM internal_share_uploads
            WHERE uploaded_by_user_id = ? AND (rel_path = ? OR rel_path LIKE ? ESCAPE '\\')
            """,
            (int(uploaded_by_user_id), clean_dir, f"{esc_dir}/%"),
        ).fetchall()
    owned_set = {str(r["rel_path"]) for r in rows}

    root_real = os.path.realpath(os.path.abspath(storage_root))
    for cur_root, dirs, files in os.walk(dir_abs, followlinks=False):
        for d_name in dirs:
            d_abs = os.path.join(cur_root, d_name)
            if os.path.islink(d_abs):
                return False
            d_rel = os.path.relpath(os.path.realpath(d_abs), root_real).replace("\\", "/").strip("/")
            if d_rel not in owned_set:
                return False
        for f_name in files:
            f_abs = os.path.join(cur_root, f_name)
            if os.path.islink(f_abs):
                return False
            f_rel = os.path.relpath(os.path.realpath(f_abs), root_real).replace("\\", "/").strip("/")
            if f_rel not in owned_set:
                return False
    return True


def remove_internal_upload_records(
    rel_path_prefix: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> int:
    """Menghapus catatan internal_share_uploads untuk berkas/direktori yang dihapus."""
    clean_path = _normalize_internal_rel_path(rel_path_prefix)
    if not clean_path:
        return 0
    with get_db(db_path) as conn:
        if is_dir:
            esc_path = _escape_like_prefix(clean_path)
            cur = conn.execute(
                "DELETE FROM internal_share_uploads WHERE rel_path = ? OR rel_path LIKE ? ESCAPE '\\'",
                (clean_path, f"{esc_path}/%"),
            )
        else:
            cur = conn.execute(
                "DELETE FROM internal_share_uploads WHERE rel_path = ?",
                (clean_path,),
            )
        return int(cur.rowcount or 0)


def move_internal_upload_records(
    old_rel: str,
    new_rel: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> int:
    """Memperbarui rel_path di internal_share_uploads saat berkas/direktori dipindahkan atau diganti nama."""
    clean_old = _normalize_internal_rel_path(old_rel)
    clean_new = _normalize_internal_rel_path(new_rel)
    if not clean_old or not clean_new or clean_old == clean_new:
        return 0
    moved = 0
    with get_db(db_path) as conn:
        if is_dir:
            esc_old = _escape_like_prefix(clean_old)
            rows = conn.execute(
                "SELECT id, rel_path FROM internal_share_uploads WHERE rel_path = ? OR rel_path LIKE ? ESCAPE '\\'",
                (clean_old, f"{esc_old}/%"),
            ).fetchall()
            for r in rows:
                rp = str(r["rel_path"])
                suffix = rp[len(clean_old):]
                updated_rp = f"{clean_new}{suffix}"
                conn.execute(
                    "UPDATE internal_share_uploads SET rel_path = ? WHERE id = ?",
                    (updated_rp, int(r["id"])),
                )
                moved += 1
        else:
            cur = conn.execute(
                "UPDATE internal_share_uploads SET rel_path = ? WHERE rel_path = ?",
                (clean_new, clean_old),
            )
            moved = int(cur.rowcount or 0)
    return moved


def move_share_target_paths(
    old_rel: str,
    new_rel: str,
    is_dir: bool = False,
    db_path: str = DB_PATH,
) -> int:
    """Memperbarui target_path di public_shares dan internal_shares saat berkas/folder dipindah atau di-rename."""
    clean_old = _normalize_internal_rel_path(old_rel)
    clean_new = _normalize_internal_rel_path(new_rel)
    if not clean_old or not clean_new or clean_old == clean_new:
        return 0
    updated = 0
    esc_old = _escape_like_prefix(clean_old)
    with get_db(_resolve_db_path(db_path)) as conn:
        try:
            if is_dir:
                pub_rows = conn.execute(
                    "SELECT token, target_path FROM public_shares WHERE target_path = ? OR target_path LIKE ? ESCAPE '\\'",
                    (clean_old, f"{esc_old}/%"),
                ).fetchall()
            else:
                pub_rows = conn.execute(
                    "SELECT token, target_path FROM public_shares WHERE target_path = ?",
                    (clean_old,),
                ).fetchall()
            for r in pub_rows:
                tp = str(r["target_path"] or "")
                suffix = tp[len(clean_old):]
                updated_tp = f"{clean_new}{suffix}"
                conn.execute(
                    "UPDATE public_shares SET target_path = ? WHERE token = ?",
                    (updated_tp, str(r["token"])),
                )
                updated += 1
        except sqlite3.OperationalError:
            pass

        try:
            if is_dir:
                int_rows = conn.execute(
                    "SELECT id, target_path, grantee_user_id FROM internal_shares WHERE target_path = ? OR target_path LIKE ? ESCAPE '\\'",
                    (clean_old, f"{esc_old}/%"),
                ).fetchall()
            else:
                int_rows = conn.execute(
                    "SELECT id, target_path, grantee_user_id FROM internal_shares WHERE target_path = ?",
                    (clean_old,),
                ).fetchall()
            for r in int_rows:
                row_id = int(r["id"])
                tp = str(r["target_path"] or "")
                grantee_uid = int(r["grantee_user_id"])
                suffix = tp[len(clean_old):]
                updated_tp = f"{clean_new}{suffix}"
                conflict = conn.execute(
                    "SELECT id FROM internal_shares WHERE target_path = ? AND grantee_user_id = ? AND id != ?",
                    (updated_tp, grantee_uid, row_id),
                ).fetchone()
                if conflict is not None:
                    conn.execute("DELETE FROM internal_shares WHERE id = ?", (row_id,))
                else:
                    conn.execute(
                        "UPDATE internal_shares SET target_path = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
                        (updated_tp, row_id),
                    )
                updated += 1
        except sqlite3.OperationalError:
            pass
    return updated


def update_user_self_profile(
    user_id: int,
    new_username: Optional[str] = None,
    new_password: Optional[str] = None,
    new_display_name: Optional[str] = None,
    db_path: str = DB_PATH,
) -> Dict[str, Any]:
    """Memperbarui nama tampilan, username, dan/atau password milik pengguna sendiri secara atomik."""
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        existing = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if not existing:
            raise ValueError("Akun pengguna tidak ditemukan.")
        old_username = str(existing["username"] or "").strip().lower()
        eff_username = old_username

        updates: List[str] = []
        params: List[Any] = []

        if new_display_name is not None:
            clean_dn = str(new_display_name or "").strip()[:64]
            updates.append("display_name = ?")
            params.append(clean_dn)

        if new_username is not None:
            cand_u = str(new_username or "").strip().lower()
            if not cand_u:
                raise ValueError("Username tidak boleh kosong.")
            if cand_u != old_username:
                dup = conn.execute(
                    "SELECT id FROM users WHERE LOWER(username) = ? AND id != ?",
                    (cand_u, int(user_id)),
                ).fetchone()
                if dup:
                    raise ValueError(f"Username '{cand_u}' sudah digunakan akun lain.")
                updates.append("username = ?")
                params.append(cand_u)
                eff_username = cand_u

        if new_password:
            pwd_h = hash_password(new_password)
            smb_enc = encrypt_smb_password(new_password)
            updates.append("password_hash = ?")
            params.append(pwd_h)
            updates.append("smb_password_enc = ?")
            params.append(smb_enc)
            updates.append("token_version = COALESCE(token_version, 1) + 1")

        if updates:
            params.append(int(user_id))
            conn.execute(f"UPDATE users SET {', '.join(updates)} WHERE id = ?", params)

        if eff_username != old_username:
            for sql, sql_params in (
                ("UPDATE backup_tasks SET username = ? WHERE LOWER(username) = ?", (eff_username, old_username)),
                ("UPDATE public_shares SET owner_username = ? WHERE owner_user_id = ? OR LOWER(owner_username) = ?", (eff_username, int(user_id), old_username)),
                ("UPDATE internal_shares SET owner_username = ? WHERE owner_user_id = ? OR LOWER(owner_username) = ?", (eff_username, int(user_id), old_username)),
                ("UPDATE internal_shares SET grantee_username = ? WHERE grantee_user_id = ? OR LOWER(grantee_username) = ?", (eff_username, int(user_id), old_username)),
                ("UPDATE internal_share_uploads SET uploaded_by_username = ? WHERE uploaded_by_user_id = ?", (eff_username, int(user_id))),
                ("UPDATE remote_presets SET owner_username = ? WHERE LOWER(owner_username) = ?", (eff_username, old_username)),
                ("UPDATE music_saved_rooms SET username = ? WHERE user_id = ? OR LOWER(username) = ?", (eff_username, int(user_id), old_username)),
            ):
                try:
                    conn.execute(sql, sql_params)
                except sqlite3.OperationalError:
                    pass

        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        res = dict(row)
        res["role"] = normalize_user_role(res.get("role"))
        res["token_version"] = int(res.get("token_version") or 1)
        try:
            res["allowed_disks"] = json.loads(res["allowed_disks"]) if res.get("allowed_disks") else []
        except Exception:
            res["allowed_disks"] = []

    _invalidate_user_cache(resolved, user_id=int(user_id), username=old_username)
    _invalidate_user_cache(resolved, user_id=int(user_id), username=eff_username)
    res["_old_username"] = old_username
    return res


def set_user_avatar_path(user_id: int, avatar_path: str, db_path: str = DB_PATH) -> bool:
    """Menyimpan atau menghapus jalur avatar profil pengguna."""
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        cur = conn.execute(
            "UPDATE users SET avatar_path = ? WHERE id = ?",
            (str(avatar_path or ""), int(user_id)),
        )
        ok = int(cur.rowcount or 0) > 0
    _invalidate_user_cache(resolved, user_id=int(user_id))
    return ok


ALLOWED_DASHBOARD_WIDGET_IDS = frozenset({
    "cpu",
    "ram",
    "storage",
    "disks",
    "network",
    "transfer",
    "role_slot",
    "gallery_slideshow",
    "shared_summary",
    "trash_summary",
    "admin_status",
    "pinned_folders",
    "storage_breakdown",
    "recent_activity",
})

ALLOWED_DASHBOARD_SIZES = frozenset({"1x1", "2x1", "1x2", "2x2"})


def sanitize_dashboard_layout(raw: Any, is_admin: bool = False) -> Optional[Dict[str, Any]]:
    """Validates and sanitizes a per-user modular dashboard layout with SECH-03 RBAC filtering."""
    if not isinstance(raw, dict):
        return None
    widgets = raw.get("widgets")
    if not isinstance(widgets, list):
        return None
    cleaned: List[Dict[str, str]] = []
    seen = set()
    for item in widgets[:20]:
        if not isinstance(item, dict):
            continue
        wid = str(item.get("id") or "").strip().lower()
        if not wid or wid not in ALLOWED_DASHBOARD_WIDGET_IDS or wid in seen:
            continue
        if wid == "admin_status" and not is_admin:
            continue
        sz = str(item.get("size") or "1x1").strip().lower()
        if sz not in ALLOWED_DASHBOARD_SIZES:
            sz = "1x1"
        seen.add(wid)
        cleaned.append({"id": wid, "size": sz})
    if not cleaned:
        return None
    return {"version": 1, "widgets": cleaned}


def get_user_preference(user_id: int, pref_key: str, default: str = "", db_path: str = DB_PATH) -> str:
    """Mengambil preferensi per-user dari tabel user_preferences."""
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            row = conn.execute(
                "SELECT pref_value FROM user_preferences WHERE user_id = ? AND pref_key = ?",
                (int(user_id), str(pref_key)),
            ).fetchone()
            if row and row["pref_value"] is not None:
                return str(row["pref_value"])
    except Exception:
        pass



    return default


def set_user_preference(user_id: int, pref_key: str, pref_value: str, db_path: str = DB_PATH) -> None:
    """Menyimpan atau memperbarui preferensi per-user pada tabel user_preferences."""
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        conn.execute(
            """
            INSERT INTO user_preferences (user_id, pref_key, pref_value, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(user_id, pref_key) DO UPDATE SET
                pref_value = excluded.pref_value,
                updated_at = CURRENT_TIMESTAMP
            """,
            (int(user_id), str(pref_key), str(pref_value)),
        )


def list_all_gallery_folders(db_path: str = DB_PATH) -> List[str]:
    """Mengambil seluruh folder unik yang dipilih di menu Gallery oleh semua pengguna."""
    resolved = _resolve_db_path(db_path)
    out: List[str] = []
    seen = set()
    try:
        with get_db(resolved) as conn:
            rows = conn.execute(
                "SELECT pref_value FROM user_preferences WHERE pref_key = 'gallery_folders'"
            ).fetchall()
            for row in rows:
                raw = row["pref_value"] if row else ""
                if not raw:
                    continue
                try:
                    parsed = json.loads(raw)
                except Exception:
                    continue
                if not isinstance(parsed, list):
                    continue
                for item in parsed:
                    canon = str(item or "").strip().replace("\\", "/").strip("/")
                    if canon and canon not in seen:
                        seen.add(canon)
                        out.append(canon)
    except Exception:
        pass



    return out


def get_media_metadata_batch(
    rel_paths: List[str],
    db_path: Optional[str] = None,
) -> Dict[str, Tuple[int, int, Optional[int]]]:
    """Mengambil cache metadata EXIF/video secara batch berdasarkan rel_path."""
    if not rel_paths:
        return {}
    resolved = _resolve_db_path(db_path)
    result: Dict[str, Tuple[int, int, Optional[int]]] = {}
    unique_paths = list(dict.fromkeys(str(p) for p in rel_paths if p))
    if not unique_paths:
        return result
    try:
        with get_db(resolved) as conn:
            chunk_size = 400
            for idx in range(0, len(unique_paths), chunk_size):
                chunk = unique_paths[idx: idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"SELECT rel_path, mtime, file_size, taken_at FROM media_metadata WHERE rel_path IN ({placeholders})",
                    chunk,
                ).fetchall()
                for row in rows:
                    t_val = row["taken_at"]
                    result[str(row["rel_path"])] = (
                        int(row["mtime"]),
                        int(row["file_size"]),
                        int(t_val) if t_val is not None else None,
                    )
    except Exception:
        pass



    return result


def upsert_media_metadata_batch(
    rows: List[Tuple[str, int, int, Optional[int]]],
    db_path: Optional[str] = None,
) -> None:
    """Menyimpan atau memperbarui cache metadata media secara batch ke SQLite."""
    if not rows:
        return
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            conn.executemany(
                """
                INSERT INTO media_metadata (rel_path, mtime, file_size, taken_at, updated_at)
                VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP)
                ON CONFLICT(rel_path) DO UPDATE SET
                    mtime = excluded.mtime,
                    file_size = excluded.file_size,
                    taken_at = excluded.taken_at,
                    updated_at = CURRENT_TIMESTAMP
                """,
                [
                    (str(rel_path), int(mtime), int(file_size), int(taken_at) if taken_at is not None else None)
                    for rel_path, mtime, file_size, taken_at in rows
                ],
            )
    except Exception:
        pass



def _normalize_media_rel_path(rel_path: str) -> str:
    return str(rel_path or "").strip().replace("\\", "/").strip("/")


def toggle_media_favorite(
    user_id: int,
    rel_path: str,
    favorite: Optional[bool] = None,
    db_path: Optional[str] = None,
) -> bool:
    """Menambah, menghapus, atau men-toggle status favorit media untuk satu pengguna."""
    norm = _normalize_media_rel_path(rel_path)
    if not norm or user_id is None:
        return False
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        if favorite is None:
            row = conn.execute(
                "SELECT 1 FROM media_favorites WHERE user_id = ? AND rel_path = ?",
                (int(user_id), norm),
            ).fetchone()
            target_state = row is None
        else:
            target_state = bool(favorite)

        if target_state:
            conn.execute(
                "INSERT OR IGNORE INTO media_favorites (user_id, rel_path) VALUES (?, ?)",
                (int(user_id), norm),
            )
            return True
        conn.execute(
            "DELETE FROM media_favorites WHERE user_id = ? AND rel_path = ?",
            (int(user_id), norm),
        )
        return False


def get_user_favorite_paths(
    user_id: Optional[int],
    db_path: Optional[str] = None,
) -> Set[str]:
    """Mengambil seluruh rel_path media favorit milik user_id tertentu."""
    if user_id is None:
        return set()
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            rows = conn.execute(
                "SELECT rel_path FROM media_favorites WHERE user_id = ?",
                (int(user_id),),
            ).fetchall()
            return {str(row["rel_path"]) for row in rows if row["rel_path"]}
    except Exception:
        return set()


def move_media_metadata_and_favorites(
    old_rel: str,
    new_rel: str,
    is_dir: bool = False,
    db_path: Optional[str] = None,
) -> None:
    """Memperbarui rel_path pada media_metadata dan media_favorites saat berkas/folder diganti nama."""
    old_norm = _normalize_media_rel_path(old_rel)
    new_norm = _normalize_media_rel_path(new_rel)
    if not old_norm or not new_norm or old_norm == new_norm:
        return
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            # Exact file/dir entry
            conn.execute("DELETE FROM media_metadata WHERE rel_path = ?", (new_norm,))
            conn.execute(
                "UPDATE media_metadata SET rel_path = ?, updated_at = CURRENT_TIMESTAMP WHERE rel_path = ?",
                (new_norm, old_norm),
            )
            fav_rows = conn.execute(
                "SELECT user_id, created_at FROM media_favorites WHERE rel_path = ?",
                (old_norm,),
            ).fetchall()
            for r in fav_rows:
                conn.execute(
                    "INSERT OR IGNORE INTO media_favorites (user_id, rel_path, created_at) VALUES (?, ?, ?)",
                    (int(r["user_id"]), new_norm, r["created_at"]),
                )
            conn.execute("DELETE FROM media_favorites WHERE rel_path = ?", (old_norm,))

            if is_dir:
                prefix = f"{old_norm}/"
                like_pat = f"{_escape_like_prefix(old_norm)}/%"
                meta_desc = conn.execute(
                    "SELECT rel_path FROM media_metadata WHERE rel_path LIKE ? ESCAPE '\\'",
                    (like_pat,),
                ).fetchall()
                for r in meta_desc:
                    cur_p = str(r["rel_path"])
                    suffix = cur_p[len(prefix):]
                    dst_p = f"{new_norm}/{suffix}"
                    conn.execute("DELETE FROM media_metadata WHERE rel_path = ?", (dst_p,))
                    conn.execute(
                        "UPDATE media_metadata SET rel_path = ?, updated_at = CURRENT_TIMESTAMP WHERE rel_path = ?",
                        (dst_p, cur_p),
                    )

                fav_desc = conn.execute(
                    "SELECT user_id, rel_path, created_at FROM media_favorites WHERE rel_path LIKE ? ESCAPE '\\'",
                    (like_pat,),
                ).fetchall()
                for r in fav_desc:
                    cur_p = str(r["rel_path"])
                    suffix = cur_p[len(prefix):]
                    dst_p = f"{new_norm}/{suffix}"
                    conn.execute(
                        "INSERT OR IGNORE INTO media_favorites (user_id, rel_path, created_at) VALUES (?, ?, ?)",
                        (int(r["user_id"]), dst_p, r["created_at"]),
                    )
                conn.execute("DELETE FROM media_favorites WHERE rel_path LIKE ? ESCAPE '\\'", (like_pat,))
    except Exception:
        pass



def remove_media_metadata_and_favorites(
    rel_path: str,
    is_dir: bool = False,
    db_path: Optional[str] = None,
) -> None:
    """Menghapus baris media_metadata dan media_favorites saat berkas/folder dihapus."""
    norm = _normalize_media_rel_path(rel_path)
    if not norm:
        return
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            conn.execute("DELETE FROM media_metadata WHERE rel_path = ?", (norm,))
            conn.execute("DELETE FROM media_favorites WHERE rel_path = ?", (norm,))
            if is_dir:
                like_pat = f"{_escape_like_prefix(norm)}/%"
                conn.execute("DELETE FROM media_metadata WHERE rel_path LIKE ? ESCAPE '\\'", (like_pat,))
                conn.execute("DELETE FROM media_favorites WHERE rel_path LIKE ? ESCAPE '\\'", (like_pat,))
    except Exception:
        pass


def get_media_metadata_extended_batch(
    rel_paths: List[str],
    db_path: Optional[str] = None,
) -> Dict[str, Tuple[int, int, Optional[int], Optional[float], Optional[float], Optional[str], int]]:
    """Mengambil cache metadata lengkap (termasuk lat, lon, location_name, meta_version) secara batch."""
    if not rel_paths:
        return {}
    resolved = _resolve_db_path(db_path)
    result: Dict[str, Tuple[int, int, Optional[int], Optional[float], Optional[float], Optional[str], int]] = {}
    unique_paths = list(dict.fromkeys(str(p) for p in rel_paths if p))
    if not unique_paths:
        return result
    try:
        with get_db(resolved) as conn:
            chunk_size = 400
            for idx in range(0, len(unique_paths), chunk_size):
                chunk = unique_paths[idx: idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT rel_path, mtime, file_size, taken_at, lat, lon, location_name, meta_version
                    FROM media_metadata WHERE rel_path IN ({placeholders})
                    """,
                    chunk,
                ).fetchall()
                for row in rows:
                    t_val = row["taken_at"]
                    lat_val = row["lat"]
                    lon_val = row["lon"]
                    loc_val = row["location_name"]
                    mv_val = row["meta_version"]
                    result[str(row["rel_path"])] = (
                        int(row["mtime"]),
                        int(row["file_size"]),
                        int(t_val) if t_val is not None else None,
                        float(lat_val) if lat_val is not None else None,
                        float(lon_val) if lon_val is not None else None,
                        str(loc_val) if loc_val else None,
                        int(mv_val) if mv_val is not None else 1,
                    )
    except Exception:
        pass
    return result


def upsert_media_metadata_extended_batch(
    rows: List[Tuple[str, int, int, Optional[int], Optional[float], Optional[float], Optional[str]]],
    db_path: Optional[str] = None,
) -> None:
    """Menyimpan atau memperbarui cache metadata lengkap beserta GPS lokasi ke SQLite (meta_version=4)."""
    if not rows:
        return
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            conn.executemany(
                """
                INSERT INTO media_metadata (
                    rel_path, mtime, file_size, taken_at, lat, lon, location_name, meta_version, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 4, CURRENT_TIMESTAMP)
                ON CONFLICT(rel_path) DO UPDATE SET
                    mtime = excluded.mtime,
                    file_size = excluded.file_size,
                    taken_at = excluded.taken_at,
                    lat = excluded.lat,
                    lon = excluded.lon,
                    location_name = excluded.location_name,
                    meta_version = 4,
                    updated_at = CURRENT_TIMESTAMP
                """,
                [
                    (
                        str(rel_path),
                        int(mtime),
                        int(file_size),
                        int(taken_at) if taken_at is not None else None,
                        float(lat) if lat is not None else None,
                        float(lon) if lon is not None else None,
                        str(location_name) if location_name else None,
                    )
                    for rel_path, mtime, file_size, taken_at, lat, lon, location_name in rows
                ],
            )
    except Exception:
        pass


def get_media_metadata_rich_batch(
    rel_paths: List[str],
    db_path: Optional[str] = None,
) -> Dict[str, Dict[str, Any]]:
    """Read optional extended visual/EXIF dimensions (width, height, duration_sec, camera) for smart curation."""
    if not rel_paths:
        return {}
    resolved = _resolve_db_path(db_path)
    result: Dict[str, Dict[str, Any]] = {}
    unique_paths = list(dict.fromkeys(str(p) for p in rel_paths if p))
    if not unique_paths:
        return result
    try:
        with get_db(resolved) as conn:
            chunk_size = 400
            for idx in range(0, len(unique_paths), chunk_size):
                chunk = unique_paths[idx: idx + chunk_size]
                placeholders = ",".join("?" for _ in chunk)
                rows = conn.execute(
                    f"""
                    SELECT rel_path, width, height, duration_sec, camera_make, camera_model
                    FROM media_metadata WHERE rel_path IN ({placeholders})
                    """,
                    chunk,
                ).fetchall()
                for row in rows:
                    result[str(row["rel_path"])] = {
                        "width": int(row["width"]) if row["width"] is not None else None,
                        "height": int(row["height"]) if row["height"] is not None else None,
                        "duration_sec": float(row["duration_sec"]) if row["duration_sec"] is not None else None,
                        "camera_make": str(row["camera_make"]) if row["camera_make"] else None,
                        "camera_model": str(row["camera_model"]) if row["camera_model"] else None,
                    }
    except Exception:
        pass
    return result


def upsert_media_metadata_rich_batch(
    rows: List[Tuple[str, Optional[int], Optional[int], Optional[float], Optional[str], Optional[str]]],
    db_path: Optional[str] = None,
) -> None:
    """Update optional width, height, duration_sec, and camera metadata fields in media_metadata."""
    if not rows:
        return
    resolved = _resolve_db_path(db_path)
    try:
        with get_db(resolved) as conn:
            conn.executemany(
                """
                UPDATE media_metadata
                SET width = COALESCE(?, width),
                    height = COALESCE(?, height),
                    duration_sec = COALESCE(?, duration_sec),
                    camera_make = COALESCE(?, camera_make),
                    camera_model = COALESCE(?, camera_model),
                    updated_at = CURRENT_TIMESTAMP
                WHERE rel_path = ?
                """,
                [
                    (
                        int(width) if width is not None else None,
                        int(height) if height is not None else None,
                        float(duration_sec) if duration_sec is not None else None,
                        str(camera_make).strip() if camera_make else None,
                        str(camera_model).strip() if camera_model else None,
                        str(rel_path),
                    )
                    for rel_path, width, height, duration_sec, camera_make, camera_model in rows
                ],
            )
    except Exception:
        pass


def get_media_metadata_index_stats(
    db_path: Optional[str] = None,
) -> Dict[str, int]:
    """Mengambil statistik indeks metadata & lokasi GPS pada tabel media_metadata."""
    resolved = _resolve_db_path(db_path)
    out = {
        "total_cached": 0,
        "indexed_v2": 0,
        "with_location": 0,
        "pending_upgrade": 0,
    }
    try:
        with get_db(resolved) as conn:
            row = conn.execute(
                """
                SELECT
                    COUNT(*) AS total_cached,
                    SUM(CASE WHEN COALESCE(meta_version, 1) >= 2 THEN 1 ELSE 0 END) AS indexed_v2,
                    SUM(CASE WHEN location_name IS NOT NULL AND TRIM(location_name) != '' THEN 1 ELSE 0 END) AS with_location
                FROM media_metadata
                """
            ).fetchone()
            if row:
                total_cached = int(row["total_cached"] or 0)
                indexed_v2 = int(row["indexed_v2"] or 0)
                with_location = int(row["with_location"] or 0)
                out["total_cached"] = total_cached
                out["indexed_v2"] = indexed_v2
                out["with_location"] = with_location
                out["pending_upgrade"] = max(0, total_cached - indexed_v2)
    except Exception:
        pass
    return out


_MAX_SAVED_MUSIC_ROOMS_PER_USER = 30


def _sanitize_saved_room_code(raw: Any) -> str:
    cleaned = "".join(ch for ch in str(raw or "").upper().strip() if ch.isalnum())
    return cleaned[:6]


def _clamp_room_offset_ms(raw: Any) -> int:
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return 0
    return max(-500, min(500, val))


def _clamp_room_volume(raw: Any, default: int = 100) -> int:
    try:
        val = int(round(float(raw)))
    except (TypeError, ValueError):
        return max(0, min(100, int(default)))
    return max(0, min(100, val))


def _parse_device_volumes(raw_json: Any) -> Dict[str, Dict[str, Any]]:
    try:
        data = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, Dict[str, Any]] = {}
    for k, v in data.items():
        dk = "".join(ch for ch in str(k or "").strip() if ch.isalnum() or ch in ("_", "-"))[:64]
        if not dk:
            continue
        if isinstance(v, dict):
            out[dk] = {
                "volume": _clamp_room_volume(v.get("volume", 100), 100),
                "muted": bool(v.get("muted", False)),
            }
        else:
            out[dk] = {
                "volume": _clamp_room_volume(v, 100),
                "muted": False,
            }
    return out


def _ensure_music_saved_rooms_volume_cols(conn: Any) -> None:
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(music_saved_rooms)").fetchall()]
    if not cols:
        return
    if "master_volume" not in cols:
        conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN master_volume INTEGER NOT NULL DEFAULT 100")
    if "master_muted" not in cols:
        conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN master_muted INTEGER NOT NULL DEFAULT 0")
    if "device_volumes_json" not in cols:
        conn.execute("ALTER TABLE music_saved_rooms ADD COLUMN device_volumes_json TEXT NOT NULL DEFAULT '{}'")


def _parse_device_offsets(raw_json: Any) -> Dict[str, int]:
    try:
        data = json.loads(raw_json) if isinstance(raw_json, str) else raw_json
    except Exception:
        return {}
    if not isinstance(data, dict):
        return {}
    out: Dict[str, int] = {}
    for k, v in data.items():
        dk = "".join(ch for ch in str(k or "").strip() if ch.isalnum() or ch in ("_", "-"))[:64]
        if dk:
            out[dk] = _clamp_room_offset_ms(v)
    return out


def list_music_saved_rooms(
    user_id: int,
    db_path: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Daftar Saved Listen Together Rooms milik user, terbaru di atas."""
    resolved = _resolve_db_path(db_path)
    out: List[Dict[str, Any]] = []
    with get_db(resolved) as conn:
        _ensure_music_saved_rooms_volume_cols(conn)
        rows = conn.execute(
            """
            SELECT id, user_id, username, name, room_code, allow_guest_control,
                   device_offsets_json, master_volume, master_muted, device_volumes_json,
                   created_at, updated_at
            FROM music_saved_rooms
            WHERE user_id = ?
            ORDER BY updated_at DESC
            """,
            (int(user_id),),
        ).fetchall()
        for r in rows:
            out.append(
                {
                    "id": str(r["id"]),
                    "user_id": int(r["user_id"]),
                    "username": str(r["username"]),
                    "name": str(r["name"]),
                    "room_code": str(r["room_code"]),
                    "allow_guest_control": bool(r["allow_guest_control"]),
                    "device_offsets": _parse_device_offsets(r["device_offsets_json"]),
                    "master_volume": _clamp_room_volume(r["master_volume"], 100),
                    "master_muted": bool(r["master_muted"]),
                    "device_volumes": _parse_device_volumes(r["device_volumes_json"]),
                    "created_at": int(r["created_at"] or 0),
                    "updated_at": int(r["updated_at"] or 0),
                }
            )
    return out


def upsert_music_saved_room(
    user_id: int,
    username: str,
    room_code: str,
    name: str,
    allow_guest_control: Optional[bool] = None,
    device_id: str = "",
    offset_ms: Optional[int] = None,
    master_volume: Optional[int] = None,
    master_muted: Optional[bool] = None,
    device_volumes: Optional[Dict[str, Dict[str, Any]]] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Buat atau perbarui Saved Listen Together Room beserta delay offset & volume per device."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    uname = str(username or "").strip().lower()[:64]
    code = _sanitize_saved_room_code(room_code)
    clean_name = str(name or "").strip()[:48] or "Saved Room"
    clean_dev = "".join(ch for ch in str(device_id or "").strip() if ch.isalnum() or ch in ("_", "-"))[:64]
    now = int(time.time())
    if not code:
        raise ValueError("room_code is required")

    with get_db(resolved) as conn:
        _ensure_music_saved_rooms_volume_cols(conn)
        existing = conn.execute(
            """
            SELECT id, name, allow_guest_control, device_offsets_json,
                   master_volume, master_muted, device_volumes_json, created_at
            FROM music_saved_rooms
            WHERE user_id = ? AND room_code = ?
            """,
            (uid, code),
        ).fetchone()
        if existing:
            offsets = _parse_device_offsets(existing["device_offsets_json"])
            if clean_dev and offset_ms is not None:
                offsets[clean_dev] = _clamp_room_offset_ms(offset_ms)
            m_vol = _clamp_room_volume(existing["master_volume"], 100) if master_volume is None else _clamp_room_volume(master_volume, 100)
            m_mute = int(bool(existing["master_muted"])) if master_muted is None else int(bool(master_muted))
            d_vols = _parse_device_volumes(existing["device_volumes_json"])
            if device_volumes is not None:
                parsed_in = _parse_device_volumes(device_volumes)
                for dk, dv in parsed_in.items():
                    d_vols[dk] = dv
            agc = int(bool(existing["allow_guest_control"])) if allow_guest_control is None else int(bool(allow_guest_control))
            rec_id = str(existing["id"])
            created_at = int(existing["created_at"] or now)
            conn.execute(
                """
                UPDATE music_saved_rooms
                SET username = ?, name = ?, allow_guest_control = ?,
                    device_offsets_json = ?, master_volume = ?, master_muted = ?,
                    device_volumes_json = ?, updated_at = ?
                WHERE user_id = ? AND room_code = ?
                """,
                (uname, clean_name, agc, json.dumps(offsets), m_vol, m_mute, json.dumps(d_vols), now, uid, code),
            )
        else:
            offsets = {}
            if clean_dev and offset_ms is not None:
                offsets[clean_dev] = _clamp_room_offset_ms(offset_ms)
            m_vol = 100 if master_volume is None else _clamp_room_volume(master_volume, 100)
            m_mute = 0 if master_muted is None else int(bool(master_muted))
            d_vols = _parse_device_volumes(device_volumes) if device_volumes is not None else {}
            agc = int(bool(allow_guest_control)) if allow_guest_control is not None else 0
            rec_id = "msr_" + secrets.token_hex(6)
            created_at = now
            conn.execute(
                """
                INSERT INTO music_saved_rooms (
                    id, user_id, username, name, room_code, allow_guest_control,
                    device_offsets_json, master_volume, master_muted, device_volumes_json,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (rec_id, uid, uname, clean_name, code, agc, json.dumps(offsets), m_vol, m_mute, json.dumps(d_vols), created_at, now),
            )
            # Prune oldest beyond per-user cap
            stale_rows = conn.execute(
                """
                SELECT id FROM music_saved_rooms
                WHERE user_id = ?
                ORDER BY updated_at DESC, rowid DESC
                LIMIT -1 OFFSET ?
                """,
                (uid, _MAX_SAVED_MUSIC_ROOMS_PER_USER),
            ).fetchall()
            if stale_rows:
                stale_ids = [str(sr["id"]) for sr in stale_rows]
                placeholders = ",".join("?" for _ in stale_ids)
                conn.execute(f"DELETE FROM music_saved_rooms WHERE id IN ({placeholders})", stale_ids)

    return {
        "id": rec_id,
        "user_id": uid,
        "username": uname,
        "name": clean_name,
        "room_code": code,
        "allow_guest_control": bool(agc),
        "device_offsets": offsets,
        "master_volume": m_vol,
        "master_muted": bool(m_mute),
        "device_volumes": d_vols,
        "created_at": created_at,
        "updated_at": now,
    }


def update_music_saved_room_volumes(
    user_id: int,
    room_code: str,
    master_volume: Optional[int] = None,
    master_muted: Optional[bool] = None,
    device_id: str = "",
    device_volume: Optional[int] = None,
    device_muted: Optional[bool] = None,
    db_path: Optional[str] = None,
) -> bool:
    """Simpan volume/mute universal atau per-device untuk Saved Room tertentu."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    code = _sanitize_saved_room_code(room_code)
    clean_dev = "".join(ch for ch in str(device_id or "").strip() if ch.isalnum() or ch in ("_", "-"))[:64]
    if not code:
        return False
    now = int(time.time())
    with get_db(resolved) as conn:
        _ensure_music_saved_rooms_volume_cols(conn)
        row = conn.execute(
            "SELECT master_volume, master_muted, device_volumes_json FROM music_saved_rooms WHERE user_id = ? AND room_code = ?",
            (uid, code),
        ).fetchone()
        if not row:
            return False
        m_vol = _clamp_room_volume(row["master_volume"], 100) if master_volume is None else _clamp_room_volume(master_volume, 100)
        m_mute = int(bool(row["master_muted"])) if master_muted is None else int(bool(master_muted))
        d_vols = _parse_device_volumes(row["device_volumes_json"])
        if clean_dev and (device_volume is not None or device_muted is not None):
            cur = d_vols.get(clean_dev) or {"volume": 100, "muted": False}
            if device_volume is not None:
                cur["volume"] = _clamp_room_volume(device_volume, 100)
            if device_muted is not None:
                cur["muted"] = bool(device_muted)
            d_vols[clean_dev] = cur
        conn.execute(
            """
            UPDATE music_saved_rooms
            SET master_volume = ?, master_muted = ?, device_volumes_json = ?, updated_at = ?
            WHERE user_id = ? AND room_code = ?
            """,
            (m_vol, m_mute, json.dumps(d_vols), now, uid, code),
        )
        return True


def update_music_saved_room_device_offset(
    user_id: int,
    room_code: str,
    device_id: str,
    offset_ms: int,
    db_path: Optional[str] = None,
) -> bool:
    """Simpan delay offset (ms) spesifik perangkat untuk Saved Room tertentu."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    code = _sanitize_saved_room_code(room_code)
    clean_dev = "".join(ch for ch in str(device_id or "").strip() if ch.isalnum() or ch in ("_", "-"))[:64]
    if not code or not clean_dev:
        return False
    clamped = _clamp_room_offset_ms(offset_ms)
    now = int(time.time())
    with get_db(resolved) as conn:
        row = conn.execute(
            "SELECT device_offsets_json FROM music_saved_rooms WHERE user_id = ? AND room_code = ?",
            (uid, code),
        ).fetchone()
        if not row:
            return False
        offsets = _parse_device_offsets(row["device_offsets_json"])
        offsets[clean_dev] = clamped
        conn.execute(
            "UPDATE music_saved_rooms SET device_offsets_json = ?, updated_at = ? WHERE user_id = ? AND room_code = ?",
            (json.dumps(offsets), now, uid, code),
        )
        return True


def delete_music_saved_room(
    user_id: int,
    room_code: str,
    db_path: Optional[str] = None,
) -> bool:
    """Hapus Saved Listen Together Room milik user."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    code = _sanitize_saved_room_code(room_code)
    if not code:
        return False
    with get_db(resolved) as conn:
        cur = conn.execute(
            "DELETE FROM music_saved_rooms WHERE user_id = ? AND room_code = ?",
            (uid, code),
        )
        return bool(cur.rowcount and cur.rowcount > 0)


# ==============================================================================
# MUSIC LIBRARY ACCOUNT SYNC HELPERS (Favorites, Playlists, Stats, State)
# ==============================================================================

_MAX_MUSIC_FAVORITES_PER_USER = 5000
_MAX_MUSIC_PLAYLISTS_PER_USER = 100
_MAX_MUSIC_PLAYLIST_TRACKS = 2000
_MAX_MUSIC_STATS_PER_USER = 5000
_MAX_MUSIC_RECENT_ITEMS = 200
_MAX_MUSIC_SERVER_FOLDERS = 50
_VALID_EQ_PRESETS = ("Flat", "Warm", "Bass Boost", "Vocal", "Acoustic", "Electronic", "Late Night", "Custom")
_VALID_PLAYBACK_SPEEDS = (0.5, 0.75, 1.0, 1.25, 1.5, 2.0)
_MUSIC_AUDIO_PREFS_DEFAULTS: Dict[str, Any] = {
    "eq_enabled": True,
    "eq_preset": "Flat",
    "eq_bands": [0, 0, 0, 0, 0],
    "bass_boost": 0,
    "playback_speed": 1.0,
    "repeat_idx": 0,
    "is_shuffle": False,
    "quality_idx": 0,
    "replay_gain": True,
    "skip_silence": False,
    "gapless": True,
    "crossfade": False,
}
_MUSIC_STATE_UNSET = object()


def _sanitize_music_track_key(raw: Any, allow_phone: bool = False) -> str:
    """Validate and normalize a music track key (server:<rel_path> or optionally phone:<path>)."""
    s = "".join(ch for ch in str(raw or "").strip() if ord(ch) >= 32 and ord(ch) != 127)
    s = s.replace("\\", "/")
    if s.startswith("server:"):
        rel = s[len("server:"):].strip("/")
        if not rel:
            return ""
        parts = [p for p in rel.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            return ""
        return ("server:" + "/".join(parts))[:512]
    if allow_phone and s.startswith("phone:"):
        ph = s[len("phone:"):].strip()
        if not ph:
            return ""
        parts = [p for p in ph.split("/") if p]
        if not parts or any(p == ".." for p in parts):
            return ""
        prefix = "/" if ph.startswith("/") else ""
        return ("phone:" + prefix + "/".join(parts))[:512]
    return ""


def _sanitize_music_playlist_id(raw: Any) -> str:
    cleaned = "".join(ch for ch in str(raw or "").strip() if ch.isalnum() or ch in ("_", "-"))
    return cleaned[:64]


def _sanitize_music_playlist_tracks(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen: Set[str] = set()
    for item in raw:
        key = _sanitize_music_track_key(item, allow_phone=True)
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(key)
        if len(out) >= _MAX_MUSIC_PLAYLIST_TRACKS:
            break
    return out


def _sanitize_music_server_folders(raw: Any) -> List[str]:
    if not isinstance(raw, list):
        return []
    out: List[str] = []
    seen: Set[str] = set()
    for item in raw:
        s = "".join(ch for ch in str(item or "").strip() if ord(ch) >= 32 and ord(ch) != 127)
        s = s.replace("\\", "/").strip("/")
        if not s:
            continue
        parts = [p for p in s.split("/") if p]
        if not parts or any(p in (".", "..") for p in parts):
            continue
        norm = "/".join(parts)[:256]
        if norm in seen:
            continue
        seen.add(norm)
        out.append(norm)
        if len(out) >= _MAX_MUSIC_SERVER_FOLDERS:
            break
    return out


def _sanitize_music_last_played(raw: Any) -> Optional[Dict[str, Any]]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            return None
    if not isinstance(raw, dict):
        return None
    key = _sanitize_music_track_key(raw.get("key"), allow_phone=False)
    if not key:
        return None
    try:
        t_sec = max(0.0, min(86400.0, float(raw.get("time") or 0.0)))
    except (TypeError, ValueError):
        t_sec = 0.0
    try:
        upd = int(raw.get("updated_at") or int(time.time() * 1000))
    except (TypeError, ValueError):
        upd = int(time.time() * 1000)
    return {"key": key, "time": round(t_sec, 2), "updated_at": max(0, upd)}


def _sanitize_music_audio_prefs(raw: Any) -> Dict[str, Any]:
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except Exception:
            raw = {}
    src = raw if isinstance(raw, dict) else {}
    out = dict(_MUSIC_AUDIO_PREFS_DEFAULTS)
    out["eq_bands"] = list(_MUSIC_AUDIO_PREFS_DEFAULTS["eq_bands"])

    if "eq_enabled" in src:
        out["eq_enabled"] = bool(src.get("eq_enabled"))
    preset = str(src.get("eq_preset") or out["eq_preset"]).strip()
    out["eq_preset"] = preset if preset in _VALID_EQ_PRESETS else "Flat"
    bands_raw = src.get("eq_bands")
    if isinstance(bands_raw, list) and len(bands_raw) == 5:
        cleaned_bands: List[int] = []
        for b in bands_raw:
            try:
                cleaned_bands.append(max(-12, min(12, int(round(float(b))))))
            except (TypeError, ValueError):
                cleaned_bands.append(0)
        out["eq_bands"] = cleaned_bands
    if "bass_boost" in src:
        try:
            out["bass_boost"] = max(0, min(12, int(round(float(src.get("bass_boost") or 0)))))
        except (TypeError, ValueError):
            pass
    if "playback_speed" in src:
        try:
            sp = float(src.get("playback_speed") or 1.0)
            out["playback_speed"] = min(_VALID_PLAYBACK_SPEEDS, key=lambda v: abs(v - sp))
        except (TypeError, ValueError):
            pass
    if "repeat_idx" in src:
        try:
            out["repeat_idx"] = max(0, min(2, int(src.get("repeat_idx") or 0)))
        except (TypeError, ValueError):
            pass
    if "is_shuffle" in src:
        out["is_shuffle"] = bool(src.get("is_shuffle"))
    if "quality_idx" in src:
        try:
            out["quality_idx"] = max(0, min(2, int(src.get("quality_idx") or 0)))
        except (TypeError, ValueError):
            pass
    for bkey in ("replay_gain", "skip_silence", "gapless", "crossfade"):
        if bkey in src:
            out[bkey] = bool(src.get(bkey))
    return out


def get_music_library_state(
    user_id: int,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Mengambil seluruh state Music Library milik satu akun."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    with get_db(resolved) as conn:
        fav_rows = conn.execute(
            "SELECT track_key FROM music_favorites WHERE user_id = ? ORDER BY created_at DESC",
            (uid,),
        ).fetchall()
        favorites = [str(r["track_key"]) for r in fav_rows if r["track_key"]]

        pl_rows = conn.execute(
            """
            SELECT id, name, tracks_json, created_at, updated_at
            FROM music_playlists
            WHERE user_id = ?
            ORDER BY updated_at DESC, rowid DESC
            """,
            (uid,),
        ).fetchall()
        playlists: List[Dict[str, Any]] = []
        for r in pl_rows:
            try:
                tr_list = _sanitize_music_playlist_tracks(json.loads(r["tracks_json"] or "[]"))
            except Exception:
                tr_list = []
            playlists.append({
                "id": str(r["id"]),
                "name": str(r["name"]),
                "tracks": tr_list,
                "created_at": int(r["created_at"] or 0),
                "updated_at": int(r["updated_at"] or 0),
            })

        count_rows = conn.execute(
            "SELECT track_key, play_count FROM music_track_stats WHERE user_id = ? AND play_count > 0 ORDER BY play_count DESC",
            (uid,),
        ).fetchall()
        play_counts = {str(r["track_key"]): int(r["play_count"] or 0) for r in count_rows if r["track_key"]}

        rec_rows = conn.execute(
            """
            SELECT track_key, last_played_at
            FROM music_track_stats
            WHERE user_id = ? AND last_played_at > 0
            ORDER BY last_played_at DESC
            LIMIT ?
            """,
            (uid, _MAX_MUSIC_RECENT_ITEMS),
        ).fetchall()
        recently_played = [
            {"key": str(r["track_key"]), "played_at": int(r["last_played_at"] or 0)}
            for r in rec_rows
            if r["track_key"]
        ]

        st_row = conn.execute(
            "SELECT last_played_json, server_folders_json, audio_prefs_json, updated_at FROM music_user_state WHERE user_id = ?",
            (uid,),
        ).fetchone()
        if st_row:
            last_played = _sanitize_music_last_played(st_row["last_played_json"])
            try:
                server_folders = _sanitize_music_server_folders(json.loads(st_row["server_folders_json"] or "[]"))
            except Exception:
                server_folders = []
            audio_prefs = _sanitize_music_audio_prefs(st_row["audio_prefs_json"])
            updated_at = int(st_row["updated_at"] or 0)
        else:
            last_played = None
            server_folders = []
            audio_prefs = _sanitize_music_audio_prefs({})
            updated_at = 0

    return {
        "favorites": favorites,
        "playlists": playlists,
        "play_counts": play_counts,
        "recently_played": recently_played,
        "last_played": last_played,
        "server_folders": server_folders,
        "audio_prefs": audio_prefs,
        "updated_at": updated_at,
    }


def set_music_favorite(
    user_id: int,
    track_key: str,
    favorite: Optional[bool] = None,
    db_path: Optional[str] = None,
) -> Tuple[str, bool]:
    """Menambah, menghapus, atau toggle favorit musik server untuk satu akun."""
    key = _sanitize_music_track_key(track_key, allow_phone=False)
    if not key:
        raise ValueError("Invalid server track_key")
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    now_ms = int(time.time() * 1000)
    with get_db(resolved) as conn:
        if favorite is None:
            row = conn.execute(
                "SELECT 1 FROM music_favorites WHERE user_id = ? AND track_key = ?",
                (uid, key),
            ).fetchone()
            target = row is None
        else:
            target = bool(favorite)

        if target:
            conn.execute(
                "INSERT INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, ?) "
                "ON CONFLICT(user_id, track_key) DO UPDATE SET created_at = excluded.created_at",
                (uid, key, now_ms),
            )
            stale = conn.execute(
                "SELECT track_key FROM music_favorites WHERE user_id = ? ORDER BY created_at DESC LIMIT -1 OFFSET ?",
                (uid, _MAX_MUSIC_FAVORITES_PER_USER),
            ).fetchall()
            if stale:
                keys_del = [str(r["track_key"]) for r in stale]
                ph = ",".join("?" for _ in keys_del)
                conn.execute(f"DELETE FROM music_favorites WHERE user_id = ? AND track_key IN ({ph})", [uid, *keys_del])
            return key, True

        conn.execute("DELETE FROM music_favorites WHERE user_id = ? AND track_key = ?", (uid, key))
        return key, False


def upsert_music_playlist(
    user_id: int,
    name: Optional[str] = None,
    tracks: Optional[List[str]] = None,
    playlist_id: Optional[str] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Membuat atau memperbarui playlist musik milik satu akun."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    now_ms = int(time.time() * 1000)
    clean_id = _sanitize_music_playlist_id(playlist_id) if playlist_id else ""
    clean_name_in = "".join(ch for ch in str(name or "").strip() if ord(ch) >= 32 and ord(ch) != 127)[:60] if name is not None else None
    clean_tracks_in = _sanitize_music_playlist_tracks(tracks) if tracks is not None else None

    with get_db(resolved) as conn:
        if clean_id:
            existing = conn.execute(
                "SELECT id, user_id, name, tracks_json, created_at FROM music_playlists WHERE id = ?",
                (clean_id,),
            ).fetchone()
            if existing:
                if int(existing["user_id"]) != uid:
                    raise PermissionError("Playlist belongs to another user")
                eff_name = clean_name_in if (clean_name_in is not None and clean_name_in != "") else str(existing["name"])
                if clean_tracks_in is not None:
                    eff_tracks = clean_tracks_in
                else:
                    try:
                        eff_tracks = _sanitize_music_playlist_tracks(json.loads(existing["tracks_json"] or "[]"))
                    except Exception:
                        eff_tracks = []
                created_at = int(existing["created_at"] or now_ms)
                conn.execute(
                    "UPDATE music_playlists SET name = ?, tracks_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                    (eff_name, json.dumps(eff_tracks), now_ms, clean_id, uid),
                )
                return {
                    "id": clean_id,
                    "name": eff_name,
                    "tracks": eff_tracks,
                    "created_at": created_at,
                    "updated_at": now_ms,
                }

        cnt_row = conn.execute("SELECT COUNT(*) AS c FROM music_playlists WHERE user_id = ?", (uid,)).fetchone()
        if cnt_row and int(cnt_row["c"] or 0) >= _MAX_MUSIC_PLAYLISTS_PER_USER:
            raise ValueError("Playlist limit reached")

        eff_id = clean_id or ("pl_" + secrets.token_hex(6))
        eff_name = clean_name_in if (clean_name_in is not None and clean_name_in != "") else "Untitled Playlist"
        eff_tracks = clean_tracks_in if clean_tracks_in is not None else []
        conn.execute(
            "INSERT INTO music_playlists (id, user_id, name, tracks_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
            (eff_id, uid, eff_name, json.dumps(eff_tracks), now_ms, now_ms),
        )
        return {
            "id": eff_id,
            "name": eff_name,
            "tracks": eff_tracks,
            "created_at": now_ms,
            "updated_at": now_ms,
        }


def delete_music_playlist(
    user_id: int,
    playlist_id: str,
    db_path: Optional[str] = None,
) -> bool:
    """Menghapus playlist musik milik user."""
    clean_id = _sanitize_music_playlist_id(playlist_id)
    if not clean_id:
        return False
    resolved = _resolve_db_path(db_path)
    with get_db(resolved) as conn:
        cur = conn.execute("DELETE FROM music_playlists WHERE id = ? AND user_id = ?", (clean_id, int(user_id)))
        return bool(cur.rowcount and cur.rowcount > 0)


def record_music_play_event(
    user_id: int,
    track_key: str,
    played_at: Optional[int] = None,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Mencatat event putar (increment play_count & update last_played_at) secara atomik."""
    key = _sanitize_music_track_key(track_key, allow_phone=False)
    if not key:
        raise ValueError("Invalid server track_key")
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    try:
        ts_ms = int(played_at) if (played_at is not None and int(played_at) > 0) else int(time.time() * 1000)
    except (TypeError, ValueError):
        ts_ms = int(time.time() * 1000)

    with get_db(resolved) as conn:
        conn.execute(
            """
            INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at)
            VALUES (?, ?, 1, ?)
            ON CONFLICT(user_id, track_key) DO UPDATE SET
                play_count = play_count + 1,
                last_played_at = MAX(last_played_at, excluded.last_played_at)
            """,
            (uid, key, ts_ms),
        )
        row = conn.execute(
            "SELECT play_count, last_played_at FROM music_track_stats WHERE user_id = ? AND track_key = ?",
            (uid, key),
        ).fetchone()
        stale = conn.execute(
            """
            SELECT track_key FROM music_track_stats
            WHERE user_id = ?
            ORDER BY last_played_at DESC, play_count DESC
            LIMIT -1 OFFSET ?
            """,
            (uid, _MAX_MUSIC_STATS_PER_USER),
        ).fetchall()
        if stale:
            keys_del = [str(r["track_key"]) for r in stale]
            ph = ",".join("?" for _ in keys_del)
            conn.execute(f"DELETE FROM music_track_stats WHERE user_id = ? AND track_key IN ({ph})", [uid, *keys_del])

    return {
        "track_key": key,
        "play_count": int(row["play_count"] or 1) if row else 1,
        "last_played_at": int(row["last_played_at"] or ts_ms) if row else ts_ms,
    }


def update_music_user_state(
    user_id: int,
    last_played: Any = _MUSIC_STATE_UNSET,
    server_folders: Any = _MUSIC_STATE_UNSET,
    audio_prefs: Any = _MUSIC_STATE_UNSET,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Memperbarui sebagian state musik user (last_played, server_folders, audio_prefs)."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    now_ms = int(time.time() * 1000)
    with get_db(resolved) as conn:
        existing = conn.execute(
            "SELECT last_played_json, server_folders_json, audio_prefs_json FROM music_user_state WHERE user_id = ?",
            (uid,),
        ).fetchone()
        cur_lp = _sanitize_music_last_played(existing["last_played_json"]) if existing else None
        try:
            cur_sf = _sanitize_music_server_folders(json.loads(existing["server_folders_json"] or "[]")) if existing else []
        except Exception:
            cur_sf = []
        cur_ap = _sanitize_music_audio_prefs(existing["audio_prefs_json"]) if existing else _sanitize_music_audio_prefs({})

        if last_played is not _MUSIC_STATE_UNSET:
            cur_lp = None if last_played is None else _sanitize_music_last_played(last_played)
        if server_folders is not _MUSIC_STATE_UNSET:
            cur_sf = _sanitize_music_server_folders(server_folders or [])
        if audio_prefs is not _MUSIC_STATE_UNSET:
            merged_ap = dict(cur_ap)
            if isinstance(audio_prefs, dict):
                merged_ap.update(audio_prefs)
            cur_ap = _sanitize_music_audio_prefs(merged_ap)

        conn.execute(
            """
            INSERT INTO music_user_state (user_id, last_played_json, server_folders_json, audio_prefs_json, updated_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                last_played_json = excluded.last_played_json,
                server_folders_json = excluded.server_folders_json,
                audio_prefs_json = excluded.audio_prefs_json,
                updated_at = excluded.updated_at
            """,
            (uid, json.dumps(cur_lp or {}), json.dumps(cur_sf), json.dumps(cur_ap), now_ms),
        )

    return {
        "last_played": cur_lp,
        "server_folders": cur_sf,
        "audio_prefs": cur_ap,
        "updated_at": now_ms,
    }


def merge_music_library_legacy(
    user_id: int,
    payload: Dict[str, Any],
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    """Merge data musik lokal lama ke akun secara idempoten (one-time migration)."""
    resolved = _resolve_db_path(db_path)
    uid = int(user_id)
    now_ms = int(time.time() * 1000)
    data = payload if isinstance(payload, dict) else {}

    with get_db(resolved) as conn:
        # 1. Favorites (union)
        favs_in = data.get("favorites")
        if isinstance(favs_in, list):
            for raw_k in favs_in[:_MAX_MUSIC_FAVORITES_PER_USER]:
                k = _sanitize_music_track_key(raw_k, allow_phone=False)
                if k:
                    conn.execute(
                        "INSERT OR IGNORE INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, ?)",
                        (uid, k, now_ms),
                    )

        # 2. Playlists (union by owned id, or deduplicate by name+tracks)
        pls_in = data.get("playlists")
        if isinstance(pls_in, list):
            existing_rows = conn.execute(
                "SELECT id, name, tracks_json FROM music_playlists WHERE user_id = ?",
                (uid,),
            ).fetchall()
            owned_by_id: Dict[str, Tuple[str, List[str]]] = {}
            sigs: Set[Tuple[str, Tuple[str, ...]]] = set()
            for er in existing_rows:
                try:
                    t_list = _sanitize_music_playlist_tracks(json.loads(er["tracks_json"] or "[]"))
                except Exception:
                    t_list = []
                owned_by_id[str(er["id"])] = (str(er["name"]), t_list)
                sigs.add((str(er["name"]).strip().lower(), tuple(t_list)))

            for pl in pls_in[:_MAX_MUSIC_PLAYLISTS_PER_USER]:
                if not isinstance(pl, dict):
                    continue
                pl_name = "".join(ch for ch in str(pl.get("name") or "").strip() if ord(ch) >= 32 and ord(ch) != 127)[:60] or "Untitled Playlist"
                pl_tracks = _sanitize_music_playlist_tracks(pl.get("tracks") or [])
                raw_id = _sanitize_music_playlist_id(pl.get("id")) if pl.get("id") else ""
                if raw_id and raw_id in owned_by_id:
                    old_name, old_tracks = owned_by_id[raw_id]
                    merged_tracks = list(old_tracks)
                    seen_t = set(merged_tracks)
                    for tk in pl_tracks:
                        if tk not in seen_t:
                            merged_tracks.append(tk)
                            seen_t.add(tk)
                    conn.execute(
                        "UPDATE music_playlists SET tracks_json = ?, updated_at = ? WHERE id = ? AND user_id = ?",
                        (json.dumps(merged_tracks[:_MAX_MUSIC_PLAYLIST_TRACKS]), now_ms, raw_id, uid),
                    )
                    owned_by_id[raw_id] = (old_name, merged_tracks)
                    sigs.add((old_name.strip().lower(), tuple(merged_tracks)))
                    continue
                sig = (pl_name.strip().lower(), tuple(pl_tracks))
                if sig in sigs:
                    continue
                if len(owned_by_id) >= _MAX_MUSIC_PLAYLISTS_PER_USER:
                    break
                # Avoid colliding with another user's playlist id
                new_id = raw_id or ("pl_" + secrets.token_hex(6))
                clash = conn.execute("SELECT user_id FROM music_playlists WHERE id = ?", (new_id,)).fetchone()
                if clash and int(clash["user_id"]) != uid:
                    new_id = "pl_" + secrets.token_hex(6)
                conn.execute(
                    "INSERT INTO music_playlists (id, user_id, name, tracks_json, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (new_id, uid, pl_name, json.dumps(pl_tracks), now_ms, now_ms),
                )
                owned_by_id[new_id] = (pl_name, pl_tracks)
                sigs.add(sig)

        # 3. Play counts & recently played (MAX merge)
        pc_in = data.get("play_counts")
        rp_in = data.get("recently_played")
        stats_merged: Dict[str, Tuple[int, int]] = {}
        if isinstance(pc_in, dict):
            for rk, rv in list(pc_in.items())[:_MAX_MUSIC_STATS_PER_USER]:
                k = _sanitize_music_track_key(rk, allow_phone=False)
                if not k:
                    continue
                try:
                    c = max(0, int(rv or 0))
                except (TypeError, ValueError):
                    c = 0
                if c > 0:
                    prev_c, prev_t = stats_merged.get(k, (0, 0))
                    stats_merged[k] = (max(prev_c, c), prev_t)
        if isinstance(rp_in, dict):
            for rk, rv in list(rp_in.items())[:_MAX_MUSIC_STATS_PER_USER]:
                k = _sanitize_music_track_key(rk, allow_phone=False)
                if not k:
                    continue
                try:
                    t_ms = max(0, int(rv or 0))
                except (TypeError, ValueError):
                    t_ms = 0
                if t_ms > 0:
                    prev_c, prev_t = stats_merged.get(k, (0, 0))
                    stats_merged[k] = (prev_c, max(prev_t, t_ms))
        for k, (cnt, ts_ms) in stats_merged.items():
            conn.execute(
                """
                INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id, track_key) DO UPDATE SET
                    play_count = MAX(play_count, excluded.play_count),
                    last_played_at = MAX(last_played_at, excluded.last_played_at)
                """,
                (uid, k, cnt, ts_ms),
            )

        # 4. State fields: only fill when server currently empty/default
        existing_st = conn.execute(
            "SELECT last_played_json, server_folders_json, audio_prefs_json FROM music_user_state WHERE user_id = ?",
            (uid,),
        ).fetchone()
        cur_lp = _sanitize_music_last_played(existing_st["last_played_json"]) if existing_st else None
        try:
            cur_sf = _sanitize_music_server_folders(json.loads(existing_st["server_folders_json"] or "[]")) if existing_st else []
        except Exception:
            cur_sf = []
        cur_ap_raw = existing_st["audio_prefs_json"] if existing_st else ""
        cur_ap = _sanitize_music_audio_prefs(cur_ap_raw)

        dirty_st = False
        if cur_lp is None and data.get("last_played") is not None:
            cand_lp = _sanitize_music_last_played(data.get("last_played"))
            if cand_lp is not None:
                cur_lp = cand_lp
                dirty_st = True
        if not cur_sf and isinstance(data.get("server_folders"), list):
            cand_sf = _sanitize_music_server_folders(data.get("server_folders"))
            if cand_sf:
                cur_sf = cand_sf
                dirty_st = True
        if (not existing_st or cur_ap_raw in ("", "{}")) and isinstance(data.get("audio_prefs"), dict) and data.get("audio_prefs"):
            cur_ap = _sanitize_music_audio_prefs(data.get("audio_prefs"))
            dirty_st = True
        if dirty_st or not existing_st:
            conn.execute(
                """
                INSERT INTO music_user_state (user_id, last_played_json, server_folders_json, audio_prefs_json, updated_at)
                VALUES (?, ?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET
                    last_played_json = excluded.last_played_json,
                    server_folders_json = excluded.server_folders_json,
                    audio_prefs_json = excluded.audio_prefs_json,
                    updated_at = excluded.updated_at
                """,
                (uid, json.dumps(cur_lp or {}), json.dumps(cur_sf), json.dumps(cur_ap), now_ms),
            )

    return get_music_library_state(uid, db_path=resolved)


def move_music_library_paths(
    old_rel: str,
    new_rel: str,
    is_dir: bool = False,
    db_path: Optional[str] = None,
) -> None:
    """Memperbarui key server:<path> di seluruh tabel Music Library saat berkas/folder di-rename/pindah."""
    old_norm = _normalize_media_rel_path(old_rel)
    new_norm = _normalize_media_rel_path(new_rel)
    if not old_norm or not new_norm or old_norm == new_norm:
        return
    old_key = f"server:{old_norm}"
    new_key = f"server:{new_norm}"
    old_prefix = f"server:{old_norm}/"
    new_prefix = f"server:{new_norm}/"
    resolved = _resolve_db_path(db_path)

    def _remap_key(k: str) -> str:
        if k == old_key:
            return new_key
        if is_dir and k.startswith(old_prefix):
            return new_prefix + k[len(old_prefix):]
        return k

    try:
        with get_db(resolved) as conn:
            # Favorites
            like_old_prefix = f"{_escape_like_prefix(old_prefix)}%"
            fav_rows = conn.execute(
                "SELECT user_id, track_key, created_at FROM music_favorites WHERE track_key = ?"
                + (" OR track_key LIKE ? ESCAPE '\\'" if is_dir else ""),
                (old_key, like_old_prefix) if is_dir else (old_key,),
            ).fetchall()
            for r in fav_rows:
                dst = _remap_key(str(r["track_key"]))
                if dst != str(r["track_key"]):
                    conn.execute(
                        "INSERT OR IGNORE INTO music_favorites (user_id, track_key, created_at) VALUES (?, ?, ?)",
                        (int(r["user_id"]), dst, int(r["created_at"] or 0)),
                    )
                    conn.execute(
                        "DELETE FROM music_favorites WHERE user_id = ? AND track_key = ?",
                        (int(r["user_id"]), str(r["track_key"])),
                    )

            # Track stats
            st_rows = conn.execute(
                "SELECT user_id, track_key, play_count, last_played_at FROM music_track_stats WHERE track_key = ?"
                + (" OR track_key LIKE ? ESCAPE '\\'" if is_dir else ""),
                (old_key, like_old_prefix) if is_dir else (old_key,),
            ).fetchall()
            for r in st_rows:
                src_k = str(r["track_key"])
                dst_k = _remap_key(src_k)
                if dst_k != src_k:
                    conn.execute(
                        """
                        INSERT INTO music_track_stats (user_id, track_key, play_count, last_played_at)
                        VALUES (?, ?, ?, ?)
                        ON CONFLICT(user_id, track_key) DO UPDATE SET
                            play_count = play_count + excluded.play_count,
                            last_played_at = MAX(last_played_at, excluded.last_played_at)
                        """,
                        (int(r["user_id"]), dst_k, int(r["play_count"] or 0), int(r["last_played_at"] or 0)),
                    )
                    conn.execute(
                        "DELETE FROM music_track_stats WHERE user_id = ? AND track_key = ?",
                        (int(r["user_id"]), src_k),
                    )

            # Playlists
            pl_rows = conn.execute("SELECT id, tracks_json FROM music_playlists").fetchall()
            for r in pl_rows:
                try:
                    tracks = json.loads(r["tracks_json"] or "[]")
                except Exception:
                    continue
                if not isinstance(tracks, list):
                    continue
                changed = False
                new_tracks: List[str] = []
                seen_t: Set[str] = set()
                for tk in tracks:
                    s_tk = str(tk)
                    mapped = _remap_key(s_tk)
                    if mapped != s_tk:
                        changed = True
                    if mapped not in seen_t:
                        seen_t.add(mapped)
                        new_tracks.append(mapped)
                if changed:
                    conn.execute(
                        "UPDATE music_playlists SET tracks_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(new_tracks), int(time.time() * 1000), str(r["id"])),
                    )

            # User state (last_played & server_folders)
            us_rows = conn.execute("SELECT user_id, last_played_json, server_folders_json FROM music_user_state").fetchall()
            for r in us_rows:
                lp = _sanitize_music_last_played(r["last_played_json"])
                try:
                    sf = json.loads(r["server_folders_json"] or "[]")
                except Exception:
                    sf = []
                changed_us = False
                if lp:
                    mapped_lp = _remap_key(lp["key"])
                    if mapped_lp != lp["key"]:
                        lp["key"] = mapped_lp
                        changed_us = True
                new_sf: List[str] = []
                if isinstance(sf, list):
                    for fp in sf:
                        s_fp = _normalize_media_rel_path(str(fp))
                        if s_fp == old_norm:
                            s_fp = new_norm
                            changed_us = True
                        elif is_dir and s_fp.startswith(f"{old_norm}/"):
                            s_fp = f"{new_norm}/{s_fp[len(old_norm) + 1:]}"
                            changed_us = True
                        if s_fp and s_fp not in new_sf:
                            new_sf.append(s_fp)
                if changed_us:
                    conn.execute(
                        "UPDATE music_user_state SET last_played_json = ?, server_folders_json = ?, updated_at = ? WHERE user_id = ?",
                        (json.dumps(lp or {}), json.dumps(new_sf), int(time.time() * 1000), int(r["user_id"])),
                    )
    except Exception:
        pass


def remove_music_library_paths(
    rel_path: str,
    is_dir: bool = False,
    db_path: Optional[str] = None,
) -> None:
    """Menghapus referensi key server:<path> di tabel Music Library saat berkas/folder dihapus."""
    norm = _normalize_media_rel_path(rel_path)
    if not norm:
        return
    exact_key = f"server:{norm}"
    prefix_key = f"server:{norm}/"
    resolved = _resolve_db_path(db_path)

    def _matches(k: str) -> bool:
        return k == exact_key or (is_dir and k.startswith(prefix_key))

    try:
        with get_db(resolved) as conn:
            if is_dir:
                like_prefix_key = f"{_escape_like_prefix(prefix_key)}%"
                conn.execute("DELETE FROM music_favorites WHERE track_key = ? OR track_key LIKE ? ESCAPE '\\'", (exact_key, like_prefix_key))
                conn.execute("DELETE FROM music_track_stats WHERE track_key = ? OR track_key LIKE ? ESCAPE '\\'", (exact_key, like_prefix_key))
            else:
                conn.execute("DELETE FROM music_favorites WHERE track_key = ?", (exact_key,))
                conn.execute("DELETE FROM music_track_stats WHERE track_key = ?", (exact_key,))

            pl_rows = conn.execute("SELECT id, tracks_json FROM music_playlists").fetchall()
            for r in pl_rows:
                try:
                    tracks = json.loads(r["tracks_json"] or "[]")
                except Exception:
                    continue
                if not isinstance(tracks, list):
                    continue
                filtered = [str(tk) for tk in tracks if not _matches(str(tk))]
                if len(filtered) != len(tracks):
                    conn.execute(
                        "UPDATE music_playlists SET tracks_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(filtered), int(time.time() * 1000), str(r["id"])),
                    )

            us_rows = conn.execute("SELECT user_id, last_played_json, server_folders_json FROM music_user_state").fetchall()
            for r in us_rows:
                lp = _sanitize_music_last_played(r["last_played_json"])
                try:
                    sf = json.loads(r["server_folders_json"] or "[]")
                except Exception:
                    sf = []
                changed_us = False
                if lp and _matches(lp["key"]):
                    lp = None
                    changed_us = True
                new_sf: List[str] = []
                if isinstance(sf, list):
                    for fp in sf:
                        s_fp = _normalize_media_rel_path(str(fp))
                        if s_fp == norm or (is_dir and s_fp.startswith(f"{norm}/")):
                            changed_us = True
                        elif s_fp:
                            new_sf.append(s_fp)
                if changed_us:
                    conn.execute(
                        "UPDATE music_user_state SET last_played_json = ?, server_folders_json = ?, updated_at = ? WHERE user_id = ?",
                        (json.dumps(lp or {}), json.dumps(new_sf), int(time.time() * 1000), int(r["user_id"])),
                    )
    except Exception:
        pass










