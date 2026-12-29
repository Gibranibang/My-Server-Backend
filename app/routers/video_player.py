"""
Video Player Backend Router (Fase 3.1 & 3.2).

Features:
- Per-user SQLite resume playback tracking (`video_playback_progress`).
- `ffprobe` media metadata probe with audio/subtitle track enumeration and
  browser compatibility playback mode recommendation (`direct`, `remux`,
  `transcode_audio`, `transcode`).
- Combined subtitle engine: sidecar discovery (`.srt`, `.vtt`, `.ass`, `.ssa`,
  `.ttml`, `.dfxp`), pure-Python SRT -> WebVTT conversion, and cached `ffmpeg`
  embedded/ASS/SSA/TTML subtitle extraction to WebVTT.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

try:
    from fastapi import APIRouter, Depends, HTTPException, Query, Response
    from fastapi.responses import StreamingResponse
    from pydantic import BaseModel
    _HAS_FASTAPI = True
except ImportError:  # pragma: no cover - standalone pure-Python unit tests
    _HAS_FASTAPI = False
    Depends = lambda fn=None: fn

    def Query(default: Any = None, **kw: Any) -> Any:
        return default

    class Response:  # type: ignore
        def __init__(self, content: Any = b"", media_type: str = "", headers: Optional[Dict[str, str]] = None):
            self.content = content
            self.media_type = media_type
            self.headers = headers or {}

    class StreamingResponse(Response):  # type: ignore
        pass

    class HTTPException(Exception):
        def __init__(self, status_code: int = 400, detail: str = ""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class BaseModel:
        def __init__(self, **kw: Any):
            for k, v in kw.items():
                setattr(self, k, v)

    class APIRouter:
        def __init__(self, **kw: Any):
            pass

        def get(self, *a: Any, **kw: Any):
            return lambda f: f

        def post(self, *a: Any, **kw: Any):
            return lambda f: f

        def put(self, *a: Any, **kw: Any):
            return lambda f: f

        def delete(self, *a: Any, **kw: Any):
            return lambda f: f

import app.config as _app_config
from app.config import DB_PATH, DATA_DIR, STORAGE_DIR, is_admin_username
from app.database import get_db, normalize_user_role
from app.services.smb_manager import is_storage_path_forbidden, resolve_safe_storage_target

if _HAS_FASTAPI:
    from app.auth import get_current_user, verify_active_jwt_user
else:  # pragma: no cover
    def get_current_user():  # type: ignore
        return {}

    def verify_active_jwt_user(u: Any, allow_stream_scope: bool = False, target_path: Optional[str] = None):  # type: ignore
        return u or {}

logger = logging.getLogger("myserver.video_player")
router = APIRouter(prefix="/api/v1/video", tags=["Video Player"])

NATIVE_VIDEO_CONTAINERS = {".mp4", ".m4v", ".webm", ".mov", ".ogv"}
NATIVE_VIDEO_CODECS = {"h264", "avc", "avc1", "vp8", "vp9", "av1"}
NATIVE_AUDIO_CODECS = {"aac", "mp3", "opus", "vorbis", "flac"}
BITMAP_SUBTITLE_CODECS = {"hdmv_pgs_subtitle", "dvd_subtitle", "dvb_subtitle", "xsub", "pgssub"}
SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".ssa", ".ttml", ".dfxp"}
_SUB_LANG_CODES = {
    "id", "ind", "in", "en", "eng", "ja", "jpn", "ko", "kor",
    "zh", "chi", "zho", "es", "spa", "fr", "fra", "de", "deu",
    "pt", "por", "ru", "rus", "ar", "ara", "hi", "hin", "th", "tha",
    "vi", "vie", "ms", "msa", "may", "nl", "nld", "it", "ita",
}


class VideoProgressRequest(BaseModel):
    path: str = ""
    position_sec: float = 0.0
    duration_sec: float = 0.0


# ==============================================================================
# DB Helpers (Fase 3.1)
# ==============================================================================

def init_video_player_tables(db_path: Optional[str] = None) -> None:
    target_db = db_path or DB_PATH
    with get_db(target_db) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS video_playback_progress (
                user_id INTEGER NOT NULL,
                relative_path TEXT NOT NULL,
                position_sec REAL NOT NULL DEFAULT 0,
                duration_sec REAL NOT NULL DEFAULT 0,
                completed INTEGER NOT NULL DEFAULT 0,
                updated_at INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (user_id, relative_path)
            )
            """
        )
        conn.execute(
            """
            CREATE INDEX IF NOT EXISTS idx_video_progress_user_updated
                ON video_playback_progress(user_id, updated_at DESC)
            """
        )


def get_video_progress(
    user_id: int,
    relative_path: str,
    db_path: Optional[str] = None,
) -> Optional[Dict[str, Any]]:
    target_db = db_path or DB_PATH
    rel = str(relative_path or "").strip()
    if not user_id or not rel:
        return None
    init_video_player_tables(target_db)
    with get_db(target_db) as conn:
        row = conn.execute(
            """
            SELECT user_id, relative_path, position_sec, duration_sec, completed, updated_at
            FROM video_playback_progress
            WHERE user_id = ? AND relative_path = ?
            LIMIT 1
            """,
            (int(user_id), rel),
        ).fetchone()
    if not row:
        return None
    return {
        "user_id": int(row["user_id"]),
        "relative_path": str(row["relative_path"]),
        "position_sec": float(row["position_sec"] or 0.0),
        "duration_sec": float(row["duration_sec"] or 0.0),
        "completed": bool(row["completed"]),
        "updated_at": int(row["updated_at"] or 0),
    }


def upsert_video_progress(
    user_id: int,
    relative_path: str,
    position_sec: float,
    duration_sec: float = 0.0,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    target_db = db_path or DB_PATH
    rel = str(relative_path or "").strip()
    uid = int(user_id)
    pos = max(0.0, float(position_sec or 0.0))
    dur = max(0.0, float(duration_sec or 0.0))
    completed = 0
    if dur > 0.0 and (pos / dur) >= 0.95:
        completed = 1
        pos = 0.0
    elif pos < 3.0:
        pos = 0.0
    now_ts = int(time.time())
    init_video_player_tables(target_db)
    with get_db(target_db) as conn:
        conn.execute(
            """
            INSERT INTO video_playback_progress (user_id, relative_path, position_sec, duration_sec, completed, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id, relative_path) DO UPDATE SET
                position_sec = excluded.position_sec,
                duration_sec = excluded.duration_sec,
                completed = excluded.completed,
                updated_at = excluded.updated_at
            """,
            (uid, rel, round(pos, 2), round(dur, 2), completed, now_ts),
        )
    return {
        "user_id": uid,
        "relative_path": rel,
        "position_sec": round(pos, 2),
        "duration_sec": round(dur, 2),
        "completed": bool(completed),
        "updated_at": now_ts,
    }


def delete_video_progress(
    user_id: int,
    relative_path: str,
    db_path: Optional[str] = None,
) -> bool:
    target_db = db_path or DB_PATH
    rel = str(relative_path or "").strip()
    if not user_id or not rel:
        return False
    init_video_player_tables(target_db)
    with get_db(target_db) as conn:
        cur = conn.execute(
            "DELETE FROM video_playback_progress WHERE user_id = ? AND relative_path = ?",
            (int(user_id), rel),
        )
        return bool(cur.rowcount and cur.rowcount > 0)


# ==============================================================================
# ACL & Path Resolution
# ==============================================================================

def _parse_allowed_disks(raw: Any) -> List[str]:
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


def _resolve_authorized_video_path(
    current_user: Dict[str, Any],
    raw_path: str,
    *,
    require_exists: bool = False,
) -> Tuple[Dict[str, Any], str, str]:
    storage_root = str(getattr(_app_config, "STORAGE_DIR", STORAGE_DIR))
    try:
        canonical_rel, abs_path = resolve_safe_storage_target(storage_root, raw_path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))

    if not canonical_rel:
        raise HTTPException(status_code=400, detail="Path berkas tidak boleh kosong.")

    user_rec = verify_active_jwt_user(
        current_user,
        allow_stream_scope=True,
        target_path=canonical_rel,
    )
    username = str(user_rec.get("username") or "").strip().lower()
    role = normalize_user_role(user_rec.get("role"))
    is_admin = bool(role in ("admin", "root") or is_admin_username(username))
    allowed_disks = None if (is_admin and not _parse_allowed_disks(user_rec.get("allowed_disks", "[]"))) else _parse_allowed_disks(user_rec.get("allowed_disks", "[]"))

    low_rel = canonical_rel.lower()
    if low_rel == ".trash" or low_rel.startswith(".trash/"):
        if not is_admin:
            from app.routers.storage import _can_access_trash_entry
            if not _can_access_trash_entry(storage_root, canonical_rel, username, is_admin=False):
                raise HTTPException(status_code=403, detail="Akses ke berkas ini tidak diizinkan.")
    elif is_storage_path_forbidden(canonical_rel, username, allowed_disks, is_admin=is_admin):
        from app.routers.storage import resolve_effective_path_permission
        perm = resolve_effective_path_permission(
            canonical_rel,
            user_rec,
            allowed_disks,
            is_admin=is_admin,
            db_path=str(getattr(_app_config, "DB_PATH", DB_PATH)),
        )
        if perm.get("level") == "none":
            raise HTTPException(status_code=403, detail="Akses ke berkas ini tidak diizinkan.")

    if require_exists and not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Berkas video atau subtitle tidak ditemukan.")

    return user_rec, canonical_rel, abs_path


# ==============================================================================
# ffprobe Parser & Probe (Fase 3.1)
# ==============================================================================

def parse_ffprobe_payload(probe_data: Dict[str, Any], ext: str = "") -> Dict[str, Any]:
    fmt = probe_data.get("format") if isinstance(probe_data.get("format"), dict) else {}
    streams = probe_data.get("streams") if isinstance(probe_data.get("streams"), list) else []

    duration_sec = 0.0
    try:
        raw_dur = fmt.get("duration")
        if raw_dur is not None:
            duration_sec = max(0.0, float(raw_dur))
    except (TypeError, ValueError):
        duration_sec = 0.0

    container_format = str(fmt.get("format_name") or "").strip().lower()
    video_codec = ""
    width = 0
    height = 0
    audio_tracks: List[Dict[str, Any]] = []
    subtitle_tracks: List[Dict[str, Any]] = []

    audio_idx = 0
    sub_idx = 0
    for st in streams:
        if not isinstance(st, dict):
            continue
        codec_type = str(st.get("codec_type") or "").strip().lower()
        codec_name = str(st.get("codec_name") or "").strip().lower()
        tags = st.get("tags") if isinstance(st.get("tags"), dict) else {}
        disp = st.get("disposition") if isinstance(st.get("disposition"), dict) else {}
        lang = str(tags.get("language") or tags.get("LANGUAGE") or "und").strip().lower()
        title = str(tags.get("title") or tags.get("TITLE") or "").strip()
        is_default = bool(disp.get("default"))
        stream_index = int(st.get("index", 0) or 0)

        if codec_type == "video":
            # Skip attached cover art pictures (e.g. mjpeg thumbnail stream inside mp4/mkv)
            if disp.get("attached_pic"):
                continue
            if not video_codec:
                video_codec = codec_name
                width = int(st.get("width") or 0)
                height = int(st.get("height") or 0)
                if duration_sec <= 0.0:
                    try:
                        if st.get("duration") is not None:
                            duration_sec = max(0.0, float(st.get("duration")))
                    except (TypeError, ValueError):
                        pass
        elif codec_type == "audio":
            audio_tracks.append(
                {
                    "stream_index": stream_index,
                    "audio_index": audio_idx,
                    "codec": codec_name,
                    "language": lang or "und",
                    "title": title,
                    "channels": int(st.get("channels") or 0),
                    "default": is_default,
                }
            )
            audio_idx += 1
        elif codec_type == "subtitle":
            subtitle_tracks.append(
                {
                    "stream_index": stream_index,
                    "sub_index": sub_idx,
                    "codec": codec_name,
                    "language": lang or "und",
                    "title": title,
                    "default": is_default,
                    "is_bitmap": codec_name in BITMAP_SUBTITLE_CODECS,
                }
            )
            sub_idx += 1

    ext_low = str(ext or "").strip().lower()
    if ext_low and not ext_low.startswith("."):
        ext_low = f".{ext_low}"

    container_native = ext_low in NATIVE_VIDEO_CONTAINERS
    video_native = (not video_codec) or (video_codec in NATIVE_VIDEO_CODECS)

    default_audio = None
    for tr in audio_tracks:
        if tr.get("default"):
            default_audio = tr
            break
    if default_audio is None and audio_tracks:
        default_audio = audio_tracks[0]
    audio_native = (default_audio is None) or (default_audio.get("codec") in NATIVE_AUDIO_CODECS)

    if container_native and video_native and audio_native:
        playback_mode = "direct"
    elif video_native and audio_native:
        playback_mode = "remux"
    elif video_native and not audio_native:
        playback_mode = "transcode_audio"
    else:
        playback_mode = "transcode"

    return {
        "duration_sec": round(duration_sec, 2),
        "width": width,
        "height": height,
        "video_codec": video_codec,
        "container_format": container_format,
        "audio_tracks": audio_tracks,
        "subtitle_tracks": subtitle_tracks,
        "playback_mode": playback_mode,
    }


def probe_video_file(abs_path: str, ext: str = "") -> Dict[str, Any]:
    ffprobe_bin = shutil.which("ffprobe")
    eff_ext = ext or os.path.splitext(abs_path)[1].lower()
    if not ffprobe_bin:
        return {
            **parse_ffprobe_payload({}, ext=eff_ext),
            "probe_available": False,
        }
    try:
        proc = subprocess.run(
            [
                ffprobe_bin,
                "-v", "quiet",
                "-print_format", "json",
                "-show_format",
                "-show_streams",
                abs_path,
            ],
            capture_output=True,
            text=True,
            timeout=12,
            check=False,
        )
        if proc.returncode != 0 or not (proc.stdout or "").strip():
            return {
                **parse_ffprobe_payload({}, ext=eff_ext),
                "probe_available": False,
            }
        data = json.loads(proc.stdout)
        return {
            **parse_ffprobe_payload(data, ext=eff_ext),
            "probe_available": True,
        }
    except Exception as exc:
        logger.debug("ffprobe failed for %s: %s", abs_path, exc)
        return {
            **parse_ffprobe_payload({}, ext=eff_ext),
            "probe_available": False,
        }


# ==============================================================================
# Subtitle Engine (Fase 3.2)
# ==============================================================================

_SRT_SHORT_TS_RE = re.compile(
    r"(?<!\d)(\d{2}):(\d{2}),(\d{3})(\s*-->\s*)(\d{2}):(\d{2}),(\d{3})(?!\d)"
)
_SRT_FULL_TS_RE = re.compile(
    r"(?<!\d)(\d{1,2}:\d{2}:\d{2}),(\d{3})(\s*-->\s*)(\d{1,2}:\d{2}:\d{2}),(\d{3})(?!\d)"
)


def convert_srt_to_vtt(raw_text: str) -> str:
    text = str(raw_text or "")
    if text.startswith("\ufeff"):
        text = text[1:]
    text = text.replace("\r\n", "\n").replace("\r", "\n")

    def _fix_full(m: re.Match) -> str:
        t1 = m.group(1)
        if len(t1.split(":")[0]) == 1:
            t1 = f"0{t1}"
        t2 = m.group(4)
        if len(t2.split(":")[0]) == 1:
            t2 = f"0{t2}"
        return f"{t1}.{m.group(2)}{m.group(3)}{t2}.{m.group(5)}"

    text = _SRT_FULL_TS_RE.sub(_fix_full, text)
    text = _SRT_SHORT_TS_RE.sub(r"00:\1:\2.\3\g<4>00:\5:\6.\7", text)
    text = text.lstrip("\n")
    if not text.startswith("WEBVTT"):
        return f"WEBVTT\n\n{text}"
    return text


def _infer_subtitle_language(stem: str, video_stem: str) -> str:
    low_stem = stem.lower()
    low_vid = video_stem.lower()
    tail = low_stem
    if low_stem.startswith(low_vid) and len(low_stem) > len(low_vid):
        tail = low_stem[len(low_vid):].lstrip("._- ")
    parts = [p for p in re.split(r"[._\-\s]+", tail) if p]
    for token in reversed(parts):
        if token in _SUB_LANG_CODES:
            return token
    return "und"


def discover_sidecar_subtitles(storage_root: str, canonical_video_rel: str) -> List[Dict[str, Any]]:
    norm_rel = str(canonical_video_rel or "").replace("\\", "/").strip("/")
    if not norm_rel:
        return []
    parent_rel = norm_rel.rsplit("/", 1)[0] if "/" in norm_rel else ""
    video_name = norm_rel.rsplit("/", 1)[-1]
    video_stem = os.path.splitext(video_name)[0]
    video_stem_low = video_stem.lower()

    parent_abs = os.path.join(storage_root, parent_rel) if parent_rel else storage_root
    if not os.path.isdir(parent_abs):
        return []

    found: List[Dict[str, Any]] = []
    try:
        with os.scandir(parent_abs) as it:
            for entry in it:
                if not entry.is_file():
                    continue
                stem, ext = os.path.splitext(entry.name)
                ext_low = ext.lower()
                if ext_low not in SUBTITLE_EXTS:
                    continue
                stem_low = stem.lower()
                if stem_low == video_stem_low:
                    rank = 0
                elif (
                    stem_low.startswith(f"{video_stem_low}.")
                    or stem_low.startswith(f"{video_stem_low}_")
                    or stem_low.startswith(f"{video_stem_low}-")
                ):
                    rank = 1
                else:
                    rank = 2
                lang = _infer_subtitle_language(stem, video_stem)
                sub_rel = f"{parent_rel}/{entry.name}" if parent_rel else entry.name
                found.append(
                    {
                        "id": f"sidecar:{hashlib.sha1(sub_rel.encode('utf-8')).hexdigest()[:12]}",
                        "source": "sidecar",
                        "label": entry.name,
                        "language": lang,
                        "codec": ext_low.lstrip("."),
                        "relative_path": sub_rel,
                        "match_rank": rank,
                        "is_bitmap": False,
                    }
                )
    except OSError:
        return []

    found.sort(key=lambda item: (item["match_rank"], item["label"].lower()))
    return found


def _subtitle_cache_dir() -> str:
    data_dir = str(getattr(_app_config, "DATA_DIR", DATA_DIR))
    cache_dir = os.path.join(data_dir, "video_sub_cache")
    os.makedirs(cache_dir, exist_ok=True)
    return cache_dir


def _subtitle_cache_path(canonical_path: str, abs_path: str, track_index: Optional[int] = None) -> str:
    st = os.stat(abs_path)
    key_raw = f"{canonical_path}|{int(st.st_mtime)}|{st.st_size}|{'' if track_index is None else track_index}"
    digest = hashlib.sha256(key_raw.encode("utf-8")).hexdigest()[:32]
    return os.path.join(_subtitle_cache_dir(), f"{digest}.vtt")


def _read_text_with_fallback(abs_path: str) -> str:
    with open(abs_path, "rb") as f:
        raw = f.read(16 * 1024 * 1024)
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _extract_to_vtt_ffmpeg(abs_path: str, out_vtt_path: str, sub_track_index: Optional[int] = None) -> bool:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        return False
    tmp_path = f"{out_vtt_path}.tmp.{os.getpid()}"
    cmd = [ffmpeg_bin, "-y", "-v", "error", "-i", abs_path]
    if sub_track_index is not None:
        cmd += ["-map", f"0:s:{int(sub_track_index)}"]
    cmd += ["-f", "webvtt", tmp_path]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=20, check=False)
        if proc.returncode == 0 and os.path.isfile(tmp_path) and os.path.getsize(tmp_path) > 0:
            os.replace(tmp_path, out_vtt_path)
            return True
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False
    except Exception as exc:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        logger.debug("ffmpeg subtitle extract failed for %s: %s", abs_path, exc)
        return False


# ==============================================================================
# HTTP Endpoints
# ==============================================================================

@router.get("/progress")
def api_get_video_progress(
    path: str = Query(..., description="Relative video path"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec, canonical_rel, _ = _resolve_authorized_video_path(current_user, path)
    rec = get_video_progress(int(user_rec["id"]), canonical_rel)
    return {
        "success": True,
        "path": canonical_rel,
        "progress": rec or {
            "user_id": int(user_rec["id"]),
            "relative_path": canonical_rel,
            "position_sec": 0.0,
            "duration_sec": 0.0,
            "completed": False,
            "updated_at": 0,
        },
    }


@router.put("/progress")
def api_put_video_progress(
    req: VideoProgressRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec, canonical_rel, _ = _resolve_authorized_video_path(current_user, req.path)
    rec = upsert_video_progress(
        user_id=int(user_rec["id"]),
        relative_path=canonical_rel,
        position_sec=req.position_sec,
        duration_sec=req.duration_sec,
    )
    return {"success": True, "path": canonical_rel, "progress": rec}


@router.delete("/progress")
def api_delete_video_progress(
    path: str = Query(..., description="Relative video path"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec, canonical_rel, _ = _resolve_authorized_video_path(current_user, path)
    deleted = delete_video_progress(int(user_rec["id"]), canonical_rel)
    return {"success": True, "path": canonical_rel, "deleted": deleted}


@router.get("/probe")
def api_probe_video(
    path: str = Query(..., description="Relative video path"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _, canonical_rel, abs_path = _resolve_authorized_video_path(current_user, path, require_exists=True)
    ext = os.path.splitext(canonical_rel)[1].lower()
    info = probe_video_file(abs_path, ext=ext)
    return {"success": True, "path": canonical_rel, **info}


@router.get("/subtitles")
def api_list_video_subtitles(
    path: str = Query(..., description="Relative video path"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _, canonical_rel, abs_path = _resolve_authorized_video_path(current_user, path, require_exists=True)
    storage_root = str(getattr(_app_config, "STORAGE_DIR", STORAGE_DIR))
    ext = os.path.splitext(canonical_rel)[1].lower()
    probe_info = probe_video_file(abs_path, ext=ext)

    embedded: List[Dict[str, Any]] = []
    for tr in probe_info.get("subtitle_tracks", []):
        lang = str(tr.get("language") or "und")
        title = str(tr.get("title") or "").strip()
        label = title or (lang.upper() if lang and lang != "und" else f"Track {tr['sub_index'] + 1}")
        embedded.append(
            {
                "id": f"embedded:{tr['sub_index']}",
                "source": "embedded",
                "sub_index": int(tr["sub_index"]),
                "stream_index": int(tr.get("stream_index", 0)),
                "label": label,
                "language": lang,
                "codec": str(tr.get("codec") or ""),
                "default": bool(tr.get("default")),
                "is_bitmap": bool(tr.get("is_bitmap")),
            }
        )

    sidecar = discover_sidecar_subtitles(storage_root, canonical_rel)
    return {
        "success": True,
        "path": canonical_rel,
        "embedded": embedded,
        "sidecar": sidecar,
        "tracks": embedded + sidecar,
    }


@router.get("/subtitle/vtt")
def api_get_subtitle_vtt(
    path: str = Query(default="", description="Relative video path (required for embedded tracks)"),
    track_index: Optional[int] = Query(default=None, description="Embedded subtitle sub_index"),
    subtitle_path: str = Query(default="", description="Relative sidecar subtitle path"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    vtt_headers = {"Cache-Control": "private, max-age=3600"}

    if subtitle_path:
        _, sub_rel, sub_abs = _resolve_authorized_video_path(current_user, subtitle_path, require_exists=True)
        ext = os.path.splitext(sub_abs)[1].lower()
        if ext not in SUBTITLE_EXTS:
            raise HTTPException(status_code=400, detail="Format subtitle tidak didukung.")
        if ext == ".vtt":
            return Response(
                content=_read_text_with_fallback(sub_abs).encode("utf-8"),
                media_type="text/vtt; charset=utf-8",
                headers=vtt_headers,
            )
        cache_file = _subtitle_cache_path(sub_rel, sub_abs, track_index=None)
        if os.path.isfile(cache_file) and os.path.getsize(cache_file) > 0:
            with open(cache_file, "rb") as f:
                return Response(content=f.read(), media_type="text/vtt; charset=utf-8", headers=vtt_headers)
        if ext == ".srt":
            vtt_text = convert_srt_to_vtt(_read_text_with_fallback(sub_abs))
            tmp_file = f"{cache_file}.tmp"
            with open(tmp_file, "w", encoding="utf-8") as f:
                f.write(vtt_text)
            os.replace(tmp_file, cache_file)
            return Response(content=vtt_text.encode("utf-8"), media_type="text/vtt; charset=utf-8", headers=vtt_headers)
        if not _extract_to_vtt_ffmpeg(sub_abs, cache_file, sub_track_index=None):
            raise HTTPException(status_code=500, detail="Gagal mengonversi subtitle ke WebVTT.")
        with open(cache_file, "rb") as f:
            return Response(content=f.read(), media_type="text/vtt; charset=utf-8", headers=vtt_headers)

    if path and track_index is not None:
        if int(track_index) < 0:
            raise HTTPException(status_code=400, detail="track_index tidak valid.")
        _, vid_rel, vid_abs = _resolve_authorized_video_path(current_user, path, require_exists=True)
        cache_file = _subtitle_cache_path(vid_rel, vid_abs, track_index=int(track_index))
        if os.path.isfile(cache_file) and os.path.getsize(cache_file) > 0:
            with open(cache_file, "rb") as f:
                return Response(content=f.read(), media_type="text/vtt; charset=utf-8", headers=vtt_headers)
        if not _extract_to_vtt_ffmpeg(vid_abs, cache_file, sub_track_index=int(track_index)):
            raise HTTPException(status_code=500, detail="Gagal mengekstrak subtitle embedded ke WebVTT.")
        with open(cache_file, "rb") as f:
            return Response(content=f.read(), media_type="text/vtt; charset=utf-8", headers=vtt_headers)

    raise HTTPException(status_code=400, detail="Berikan subtitle_path atau pasangan path + track_index.")


# ==============================================================================
# Smart Hybrid Streaming (Fase 3.6)
# ==============================================================================

_TRANSCODE_SEMAPHORE = threading.BoundedSemaphore(2)
_VALID_STREAM_MODES = {"remux", "transcode_audio", "transcode"}


def build_ffmpeg_stream_args(
    abs_path: str,
    mode: str = "transcode_audio",
    audio_index: int = 0,
    start_sec: float = 0.0,
    ffmpeg_bin: str = "ffmpeg",
) -> List[str]:
    eff_mode = str(mode or "transcode").strip().lower()
    if eff_mode not in _VALID_STREAM_MODES:
        eff_mode = "transcode"
    cmd: List[str] = [ffmpeg_bin, "-hide_banner", "-loglevel", "error"]
    safe_start = max(0.0, float(start_sec or 0.0))
    if safe_start > 0.0:
        cmd += ["-ss", f"{safe_start:.2f}"]
    cmd += [
        "-i", abs_path,
        "-map", "0:v:0",
        "-map", f"0:a:{max(0, int(audio_index or 0))}?",
    ]
    if eff_mode == "remux":
        cmd += ["-c:v", "copy", "-c:a", "copy"]
    elif eff_mode == "transcode_audio":
        cmd += ["-c:v", "copy", "-c:a", "aac", "-b:a", "192k", "-ac", "2"]
    else:
        cmd += [
            "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
            "-vf", "scale=trunc(iw/2)*2:trunc(ih/2)*2",
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ac", "2",
        ]
    cmd += [
        "-f", "mp4",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "pipe:1",
    ]
    return cmd


@router.get("/stream-hybrid")
def api_stream_hybrid(
    path: str = Query(..., description="Relative video path"),
    mode: str = Query(default="transcode_audio", description="remux | transcode_audio | transcode"),
    audio_index: int = Query(default=0, description="Audio track index"),
    start_sec: float = Query(default=0.0, description="Seek offset in seconds"),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    _, canonical_rel, abs_path = _resolve_authorized_video_path(current_user, path, require_exists=True)
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise HTTPException(status_code=503, detail="ffmpeg tidak tersedia di server.")
    if not _TRANSCODE_SEMAPHORE.acquire(blocking=False):
        raise HTTPException(status_code=429, detail="Server transcode limit reached (max 2 streams).")

    cmd = build_ffmpeg_stream_args(
        abs_path=abs_path,
        mode=mode,
        audio_index=audio_index,
        start_sec=start_sec,
        ffmpeg_bin=ffmpeg_bin,
    )
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=65536,
        )
    except Exception as exc:
        _TRANSCODE_SEMAPHORE.release()
        raise HTTPException(status_code=500, detail=f"Gagal memulai ffmpeg: {exc}")

    sem_released = False

    def _cleanup_proc_and_sem() -> None:
        nonlocal sem_released
        try:
            if proc.stdout is not None:
                proc.stdout.close()
        except Exception:
            pass
        if proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        if not sem_released:
            sem_released = True
            _TRANSCODE_SEMAPHORE.release()

    def _iter_chunks():
        try:
            stdout = proc.stdout
            if stdout is None:
                return
            while True:
                chunk = stdout.read(65536)
                if not chunk:
                    break
                yield chunk
        finally:
            _cleanup_proc_and_sem()

    try:
        return StreamingResponse(
            _iter_chunks(),
            media_type="video/mp4",
            headers={
                "Cache-Control": "no-store",
                "X-MyServer-Stream-Mode": str(mode or "transcode_audio").strip().lower(),
                "X-MyServer-Stream-Path": quote(canonical_rel, safe="/"),
            },
        )
    except Exception:
        _cleanup_proc_and_sem()
        raise
