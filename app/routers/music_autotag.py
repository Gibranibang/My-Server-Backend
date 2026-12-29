import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from app.auth import get_control_plane_user
from app.database import get_db

router = APIRouter(prefix="/api/v1/music-autotag", tags=["music-autotag"])

_DB_INIT_LOCK = threading.Lock()
_DB_READY: set = set()
_JOBS_LOCK = threading.Lock()
_ACTIVE_JOB_THREADS: Dict[str, threading.Thread] = {}

_UNREADABLE_RE = re.compile(
    r"^(?:audio|track|recording|voice|record|song|music|file|untitled|clip|sound|rec|aud|tmp|unknown|new\s*recording)"
    r"(?:\s*[-_#]?\s*\d+)?$",
    re.IGNORECASE,
)
_ONLY_NUM_OR_SYM_RE = re.compile(r"^[\d\s\-_#()\[\].]+$")
_GENERIC_ARTISTS = {"", "unknown artist", "unknown", "various artists", "server storage", "phone storage", "all music"}
_HARD_RISK_FLAGS = {"duration_mismatch", "large_change", "duplicate_match", "close_candidates", "unreadable_name"}
_MAX_LIBRARY_SCAN = 5000
_MAX_BATCH_PATHS = 500
_RATE_LIMIT_DELAY_SEC = 0.75


def _ensure_autotag_tables(db_path: str) -> None:
    if db_path in _DB_READY:
        return
    with _DB_INIT_LOCK:
        if db_path in _DB_READY:
            return
        with get_db(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_autotag_jobs (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    scope_type TEXT NOT NULL,
                    scope_label TEXT NOT NULL,
                    options_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    total_count INTEGER NOT NULL DEFAULT 0,
                    processed_count INTEGER NOT NULL DEFAULT 0,
                    ready_count INTEGER NOT NULL DEFAULT 0,
                    review_count INTEGER NOT NULL DEFAULT 0,
                    skipped_count INTEGER NOT NULL DEFAULT 0,
                    applied_count INTEGER NOT NULL DEFAULT 0,
                    error_msg TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_autotag_job_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    confidence INTEGER NOT NULL DEFAULT 0,
                    risk_flags_json TEXT NOT NULL DEFAULT '[]',
                    current_meta_json TEXT NOT NULL DEFAULT '{}',
                    best_candidate_json TEXT NOT NULL DEFAULT '{}',
                    candidates_json TEXT NOT NULL DEFAULT '[]',
                    selected_candidate_idx INTEGER NOT NULL DEFAULT 0,
                    checked INTEGER NOT NULL DEFAULT 0,
                    duration_sec REAL NOT NULL DEFAULT 0,
                    duration_diff_sec REAL,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_autotag_items_job ON music_autotag_job_items(job_id, status, confidence)"
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_meta_batches (
                    id TEXT PRIMARY KEY,
                    user_id INTEGER NOT NULL,
                    batch_type TEXT NOT NULL,
                    label TEXT NOT NULL,
                    item_count INTEGER NOT NULL DEFAULT 0,
                    undone INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    undone_at INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_meta_batch_items (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    batch_id TEXT NOT NULL,
                    rel_path TEXT NOT NULL,
                    before_meta_json TEXT NOT NULL,
                    after_meta_json TEXT NOT NULL,
                    before_cover_snapshot TEXT NOT NULL DEFAULT '',
                    had_cover_before INTEGER NOT NULL DEFAULT 0,
                    changed_cover INTEGER NOT NULL DEFAULT 0,
                    reverted INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_meta_batch_items_batch ON music_meta_batch_items(batch_id)"
            )
            conn.commit()
        _DB_READY.add(db_path)


def _st():
    from app.routers import storage as storage_mod
    return storage_mod


def _uid_from_user(current_user: Dict[str, Any]) -> int:
    try:
        return int(
            current_user.get("user_id")
            or current_user.get("uid")
            or current_user.get("id")
            or 0
        )
    except Exception:
        return 0


def _cover_snapshot_dir(db_path: str) -> str:
    return os.path.join(os.path.dirname(db_path), "audio_cover_snapshots")


def _snapshot_existing_cover(db_path: str, batch_id: str, canonical_rel: str) -> Tuple[str, int]:
    st_mod = _st()
    ovr_path = st_mod._audio_cover_override_path(canonical_rel)
    if not os.path.isfile(ovr_path):
        return "", 0
    snap_dir = _cover_snapshot_dir(db_path)
    os.makedirs(snap_dir, exist_ok=True)
    digest = hashlib.sha256(canonical_rel.encode("utf-8", errors="ignore")).hexdigest()[:16]
    snap_name = f"{batch_id}_{digest}.jpg"
    snap_path = os.path.join(snap_dir, snap_name)
    try:
        shutil.copy2(ovr_path, snap_path)
        return snap_path, 1
    except Exception:
        return "", 0


def _restore_cover_snapshot(canonical_rel: str, snap_path: str, had_cover_before: int) -> None:
    st_mod = _st()
    ovr_path = st_mod._audio_cover_override_path(canonical_rel)
    if had_cover_before and snap_path and os.path.isfile(snap_path):
        os.makedirs(os.path.dirname(ovr_path), exist_ok=True)
        tmp = ovr_path + ".restore.tmp"
        shutil.copy2(snap_path, tmp)
        os.replace(tmp, ovr_path)
    elif not had_cover_before and os.path.isfile(ovr_path):
        try:
            os.unlink(ovr_path)
        except OSError:
            pass


def _save_cover_bytes(canonical_rel: str, raw_bytes: bytes) -> bool:
    st_mod = _st()
    mime = st_mod._validate_image_magic(raw_bytes)
    if not mime:
        return False
    ovr_path = st_mod._audio_cover_override_path(canonical_rel)
    os.makedirs(os.path.dirname(ovr_path), exist_ok=True)
    tmp_img = ovr_path + ".tmp"
    try:
        try:
            from PIL import Image
            import io as _io
            with Image.open(_io.BytesIO(raw_bytes)) as im:
                im = im.convert("RGB")
                im.thumbnail((800, 800))
                im.save(tmp_img, format="JPEG", quality=88)
        except Exception:
            with open(tmp_img, "wb") as f:
                f.write(raw_bytes)
        os.replace(tmp_img, ovr_path)
        return True
    finally:
        if os.path.exists(tmp_img):
            try:
                os.unlink(tmp_img)
            except OSError:
                pass


def _probe_audio_duration(abs_path: str) -> float:
    ffprobe_bin = shutil.which("ffprobe")
    if not ffprobe_bin or not os.path.isfile(abs_path):
        return 0.0
    try:
        proc = subprocess.run(
            [
                ffprobe_bin, "-v", "error",
                "-show_entries", "format=duration",
                "-of", "default=noprint_wrappers=1:nokey=1",
                abs_path,
            ],
            capture_output=True,
            text=True,
            timeout=8,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            d = float(proc.stdout.strip())
            return round(d, 1) if d > 0 else 0.0
    except Exception:
        pass
    return 0.0


def is_unreadable_track_name(cleaned_title: str) -> bool:
    t = str(cleaned_title or "").strip()
    if not t:
        return True
    alnum = re.sub(r"[^a-zA-Z0-9\u00c0-\u024f\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", "", t)
    if len(alnum) < 2:
        return True
    if _ONLY_NUM_OR_SYM_RE.match(t):
        return True
    if _UNREADABLE_RE.match(t):
        return True
    return False


def normalize_track_query(
    rel_path: str,
    cur_meta: Dict[str, Any],
    group_context: Optional[Dict[str, Any]] = None,
) -> Dict[str, str]:
    st_mod = _st()
    hints = st_mod._extract_path_hints(rel_path)
    grp = group_context or {}
    raw_title = str(cur_meta.get("title") or "").strip() or hints["filename"]
    cleaned_title = st_mod._clean_search_term(raw_title)
    raw_artist = str(cur_meta.get("artist") or "").strip()
    if raw_artist.lower() in _GENERIC_ARTISTS:
        raw_artist = ""
    if not raw_artist:
        raw_artist = str(grp.get("dominant_artist") or hints.get("folder_artist") or "").strip()
        if raw_artist.lower() in _GENERIC_ARTISTS:
            raw_artist = ""
    cleaned_artist = st_mod._clean_search_term(raw_artist) if raw_artist else ""
    cleaned_album = st_mod._clean_search_term(
        str(cur_meta.get("album") or grp.get("album") or hints.get("folder_album") or "").strip()
    )
    return {
        "title": cleaned_title,
        "artist": cleaned_artist,
        "album": cleaned_album,
        "folder_artist": hints.get("folder_artist", ""),
        "folder_album": hints.get("folder_album", ""),
    }


def score_candidate(
    cur_meta: Dict[str, Any],
    cand: Dict[str, Any],
    duration_sec: float = 0.0,
    group_context: Optional[Dict[str, Any]] = None,
) -> Tuple[int, List[str], Optional[float]]:
    st_mod = _st()
    grp = group_context or {}
    flags: List[str] = []
    t_ref = str(cur_meta.get("title") or "").strip()
    a_ref_raw = str(cur_meta.get("artist") or "").strip()
    a_ref = "" if a_ref_raw.lower() in _GENERIC_ARTISTS else a_ref_raw
    a_hint = a_ref or str(grp.get("dominant_artist") or "").strip()
    if a_hint.lower() in _GENERIC_ARTISTS:
        a_hint = ""
    alb_ref = str(cur_meta.get("album") or grp.get("album") or "").strip()

    t_sim = st_mod._text_similarity(t_ref, cand.get("title") or "") if t_ref else 0.5
    a_sim = st_mod._text_similarity(a_hint, cand.get("artist") or "") if a_hint else -1.0
    alb_sim = st_mod._text_similarity(alb_ref, cand.get("album") or "") if alb_ref else -1.0

    c_dur = float(cand.get("duration") or 0.0)
    dur_diff: Optional[float] = None
    has_dur = duration_sec > 0 and c_dur > 0
    if has_dur:
        dur_diff = round(abs(duration_sec - c_dur), 1)
        if dur_diff <= 2.5:
            d_pts = 30.0
        elif dur_diff <= 5.0:
            d_pts = 18.0
        elif dur_diff <= 10.0:
            d_pts = 6.0
        elif dur_diff <= 15.0:
            d_pts = -4.0
        else:
            d_pts = -16.0
            flags.append("duration_mismatch")
        score = t_sim * 45.0 + d_pts + (a_sim * 18.0 if a_sim >= 0 else 9.0) + (alb_sim * 7.0 if alb_sim >= 0 else 3.5)
    else:
        score = t_sim * 56.0 + (a_sim * 20.0 if a_sim >= 0 else 10.0) + (alb_sim * 8.0 if alb_sim >= 0 else 4.0)
        score = min(84.0, score)

    if a_ref:
        existing_a_sim = st_mod._text_similarity(a_ref, cand.get("artist") or "")
        if existing_a_sim < 0.25:
            score -= 14.0
            flags.append("large_change")
    elif t_ref and t_sim < 0.30 and not cand.get("fingerprint_match"):
        flags.append("large_change")

    if cand.get("fingerprint_match"):
        score = max(score, 88.0)

    final_score = max(0, min(100, int(round(score))))
    return final_score, flags, dur_diff


def classify_item(
    scored_candidates: List[Dict[str, Any]],
    unreadable_name: bool = False,
) -> Tuple[str, int, List[str], Optional[float]]:
    if not scored_candidates:
        return "skipped", 0, (["unreadable_name"] if unreadable_name else ["not_found"]), None
    top = scored_candidates[0]
    top_score = int(top.get("confidence") or 0)
    flags = list(top.get("risk_flags") or [])
    dur_diff = top.get("duration_diff_sec")
    is_fp = bool(top.get("fingerprint_match"))

    if top_score < 45:
        return "skipped", 0, (flags + ["low_confidence"]), dur_diff

    if len(scored_candidates) >= 2:
        st_mod = _st()
        c1 = scored_candidates[1]
        s1 = int(c1.get("confidence") or 0)
        sig0 = (st_mod._norm_compare_text(top.get("title") or ""), st_mod._norm_compare_text(top.get("artist") or ""))
        sig1 = (st_mod._norm_compare_text(c1.get("title") or ""), st_mod._norm_compare_text(c1.get("artist") or ""))
        if (top_score - s1) <= 5 and sig0 != sig1:
            if "close_candidates" not in flags:
                flags.append("close_candidates")

    if unreadable_name and not is_fp and "unreadable_name" not in flags:
        flags.append("unreadable_name")

    has_hard_risk = any(f in _HARD_RISK_FLAGS for f in flags)
    if top_score >= 78 and not has_hard_risk:
        return "high", 1, flags, dur_diff
    return "review", 0, flags, dur_diff


def flag_duplicate_job_matches(conn: Any, job_id: str) -> None:
    st_mod = _st()
    rows = conn.execute(
        "SELECT id, rel_path, status, best_candidate_json, risk_flags_json FROM music_autotag_job_items WHERE job_id = ? AND status IN ('high', 'review')",
        (job_id,),
    ).fetchall()
    groups: Dict[Tuple[str, str], List[Any]] = {}
    for r in rows:
        try:
            best = json.loads(r[3] or "{}")
        except Exception:
            best = {}
        t_sig = st_mod._norm_compare_text(best.get("title") or "")
        a_sig = st_mod._norm_compare_text(best.get("artist") or "")
        if not t_sig:
            continue
        groups.setdefault((t_sig, a_sig), []).append(r)

    now_ms = int(time.time() * 1000)
    for sig, grp_rows in groups.items():
        distinct_paths = {r[1] for r in grp_rows}
        if len(distinct_paths) < 2:
            continue
        for r in grp_rows:
            try:
                flags = json.loads(r[4] or "[]")
            except Exception:
                flags = []
            if "duplicate_match" not in flags:
                flags.append("duplicate_match")
            conn.execute(
                "UPDATE music_autotag_job_items SET status = 'review', checked = 0, risk_flags_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(flags), now_ms, r[0]),
            )


def try_acoustid_fingerprint(abs_path: str) -> Optional[Dict[str, Any]]:
    fpcalc_bin = shutil.which("fpcalc")
    api_key = os.environ.get("ACOUSTID_API_KEY", "").strip()
    if not fpcalc_bin or not api_key or not os.path.isfile(abs_path):
        return None
    try:
        proc = subprocess.run(
            [fpcalc_bin, "-json", abs_path],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        fp_data = json.loads(proc.stdout)
        duration = int(round(float(fp_data.get("duration") or 0)))
        fingerprint = str(fp_data.get("fingerprint") or "").strip()
        if duration <= 0 or not fingerprint:
            return None
        from urllib.parse import urlencode
        st_mod = _st()
        url = "https://api.acoustid.org/v2/lookup?" + urlencode({
            "client": api_key,
            "meta": "recordings+releases+compress",
            "duration": str(duration),
            "fingerprint": fingerprint,
        })
        code, body = st_mod._http_get_bytes_safe(url, timeout=8.0, max_bytes=256 * 1024)
        if code != 200 or not body:
            return None
        data = json.loads(body.decode("utf-8", errors="ignore"))
        results = data.get("results") or []
        if not results:
            return None
        best = sorted(results, key=lambda x: float(x.get("score") or 0), reverse=True)[0]
        if float(best.get("score") or 0) < 0.72:
            return None
        recs = best.get("recordings") or []
        if not recs:
            return None
        rec = recs[0]
        artists = [str(a.get("name") or "") for a in (rec.get("artists") or []) if isinstance(a, dict) and a.get("name")]
        rels = rec.get("releases") or []
        rel = rels[0] if rels and isinstance(rels[0], dict) else {}
        rel_id = str(rel.get("id") or "")
        art_url = f"https://coverartarchive.org/release/{rel_id}/front-500" if rel_id else ""
        return {
            "source": "AcoustID",
            "title": st_mod._clean_tag_text(rec.get("title") or "", 240),
            "artist": st_mod._clean_tag_text(", ".join(artists), 240),
            "album": st_mod._clean_tag_text(rel.get("title") or "", 240),
            "album_artist": st_mod._clean_tag_text(", ".join(artists), 240),
            "genre": "",
            "year": 0,
            "track_no": 0,
            "disc_no": 0,
            "duration": round(float(rec.get("duration") or duration), 1),
            "artwork_thumb_url": art_url,
            "artwork_url": art_url,
            "fingerprint_match": True,
        }
    except Exception:
        return None


def _recalc_job_counts(conn: Any, job_id: str) -> Dict[str, int]:
    rows = conn.execute(
        "SELECT status, COUNT(*) FROM music_autotag_job_items WHERE job_id = ? GROUP BY status",
        (job_id,),
    ).fetchall()
    counts = {r[0]: int(r[1]) for r in rows}
    total = sum(counts.values())
    pending = counts.get("pending", 0)
    ready = counts.get("high", 0)
    review = counts.get("review", 0)
    skipped = counts.get("skipped", 0)
    applied = counts.get("applied", 0)
    processed = total - pending
    now_ms = int(time.time() * 1000)
    conn.execute(
        """
        UPDATE music_autotag_jobs
        SET total_count = ?, processed_count = ?, ready_count = ?, review_count = ?,
            skipped_count = ?, applied_count = ?, updated_at = ?
        WHERE id = ?
        """,
        (total, processed, ready, review, skipped, applied, now_ms, job_id),
    )
    return {
        "total_count": total,
        "processed_count": processed,
        "ready_count": ready,
        "review_count": review,
        "skipped_count": skipped,
        "applied_count": applied,
    }


def _run_autotag_job_worker(job_id: str, db_path: str) -> None:
    st_mod = _st()
    try:
        while True:
            with get_db(db_path) as conn:
                jrow = conn.execute(
                    "SELECT status, options_json FROM music_autotag_jobs WHERE id = ?",
                    (job_id,),
                ).fetchone()
                if not jrow or jrow[0] in ("paused", "cancelled", "completed", "failed"):
                    return
                try:
                    opts = json.loads(jrow[1] or "{}")
                except Exception:
                    opts = {}
                irow = conn.execute(
                    "SELECT id, rel_path, current_meta_json, duration_sec FROM music_autotag_job_items WHERE job_id = ? AND status = 'pending' ORDER BY id ASC LIMIT 1",
                    (job_id,),
                ).fetchone()
                if not irow:
                    flag_duplicate_job_matches(conn, job_id)
                    _recalc_job_counts(conn, job_id)
                    conn.execute(
                        "UPDATE music_autotag_jobs SET status = 'completed', updated_at = ? WHERE id = ?",
                        (int(time.time() * 1000), job_id),
                    )
                    conn.commit()
                    return
                item_id, rel_path, cur_meta_raw, dur_sec = irow
                try:
                    cur_meta = json.loads(cur_meta_raw or "{}")
                except Exception:
                    cur_meta = {}

            grp_ctx = opts.get("group_context") if isinstance(opts.get("group_context"), dict) else None
            use_fp = bool(opts.get("use_fingerprint", True))
            q_info = normalize_track_query(rel_path, cur_meta, grp_ctx)
            unreadable = is_unreadable_track_name(q_info["title"])

            storage_root = st_mod._storage_dir()
            try:
                _, abs_path = st_mod._resolve_storage_or_400(storage_root, rel_path)
            except Exception:
                abs_path = ""

            dur_val = float(dur_sec or 0.0)
            if dur_val <= 0 and abs_path and os.path.isfile(abs_path):
                dur_val = _probe_audio_duration(abs_path)

            raw_candidates: List[Dict[str, Any]] = []
            if not unreadable and q_info["title"]:
                _, raw_candidates = st_mod._lookup_audio_candidates_core(
                    title=q_info["title"],
                    artist=q_info["artist"],
                    album=q_info["album"],
                    duration=dur_val,
                    album_hint=q_info.get("folder_album", ""),
                    artist_hint=q_info.get("folder_artist", ""),
                    timeout=5.0,
                )

            if (not raw_candidates or unreadable) and use_fp and abs_path:
                fp_cand = try_acoustid_fingerprint(abs_path)
                if fp_cand:
                    raw_candidates.insert(0, fp_cand)

            scored_list: List[Dict[str, Any]] = []
            for c in raw_candidates[:6]:
                c_copy = dict(c)
                sc, flags, dd = score_candidate(
                    {"title": q_info["title"], "artist": cur_meta.get("artist", ""), "album": cur_meta.get("album", "")},
                    c_copy,
                    duration_sec=dur_val,
                    group_context=grp_ctx,
                )
                c_copy["confidence"] = sc
                c_copy["risk_flags"] = flags
                c_copy["duration_diff_sec"] = dd
                scored_list.append(c_copy)
            scored_list.sort(key=lambda x: (x.get("confidence", 0), 1 if x.get("artwork_url") else 0), reverse=True)

            item_status, checked, item_flags, best_dur_diff = classify_item(scored_list, unreadable_name=unreadable)
            best_cand = scored_list[0] if scored_list else {}
            best_conf = int(best_cand.get("confidence") or 0)

            now_ms = int(time.time() * 1000)
            with get_db(db_path) as conn:
                conn.execute(
                    """
                    UPDATE music_autotag_job_items
                    SET status = ?, confidence = ?, risk_flags_json = ?, best_candidate_json = ?,
                        candidates_json = ?, selected_candidate_idx = 0, checked = ?,
                        duration_sec = ?, duration_diff_sec = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        item_status, best_conf, json.dumps(item_flags),
                        json.dumps(best_cand), json.dumps(scored_list), checked,
                        dur_val, best_dur_diff, now_ms, item_id,
                    ),
                )
                _recalc_job_counts(conn, job_id)
                conn.commit()

            time.sleep(_RATE_LIMIT_DELAY_SEC)
    except Exception as exc:
        try:
            with get_db(db_path) as conn:
                conn.execute(
                    "UPDATE music_autotag_jobs SET status = 'failed', error_msg = ?, updated_at = ? WHERE id = ?",
                    (str(exc)[:240], int(time.time() * 1000), job_id),
                )
                conn.commit()
        except Exception:
            pass
    finally:
        with _JOBS_LOCK:
            _ACTIVE_JOB_THREADS.pop(job_id, None)


def _spawn_worker_if_needed(job_id: str, db_path: str) -> None:
    with _JOBS_LOCK:
        existing = _ACTIVE_JOB_THREADS.get(job_id)
        if existing and existing.is_alive():
            return
        t = threading.Thread(
            target=_run_autotag_job_worker,
            args=(job_id, db_path),
            name=f"myserver-autotag-{job_id[:8]}",
            daemon=True,
        )
        _ACTIVE_JOB_THREADS[job_id] = t
        t.start()


def _serialize_job(row: Any) -> Dict[str, Any]:
    return {
        "id": row[0],
        "scope_type": row[2],
        "scope_label": row[3],
        "status": row[5],
        "total_count": int(row[6] or 0),
        "processed_count": int(row[7] or 0),
        "ready_count": int(row[8] or 0),
        "review_count": int(row[9] or 0),
        "skipped_count": int(row[10] or 0),
        "applied_count": int(row[11] or 0),
        "error_msg": row[12] or "",
        "created_at": int(row[13] or 0),
        "updated_at": int(row[14] or 0),
    }


def _read_current_tag_row(conn: Any, canonical_rel: str, abs_path: str) -> Dict[str, Any]:
    st_mod = _st()
    row = conn.execute(
        "SELECT title, artist, album, album_artist, track_no, disc_no, year, genre, composer, comment, lyrics, is_override, is_auto_tagged "
        "FROM audio_track_tags WHERE rel_path = ?",
        (canonical_rel,),
    ).fetchone()
    if row:
        return {
            "title": row[0] or "",
            "artist": row[1] or "",
            "album": row[2] or "",
            "album_artist": row[3] or "",
            "track_no": int(row[4] or 0),
            "disc_no": int(row[5] or 0),
            "year": int(row[6] or 0),
            "genre": row[7] or "",
            "composer": row[8] or "",
            "comment": row[9] or "",
            "lyrics": row[10] or "",
            "is_override": bool(row[11] or 0),
            "is_auto_tagged": bool(row[12] or 0),
        }
    extracted = st_mod._extract_audio_text_tags(abs_path) if os.path.isfile(abs_path) else {}
    return {
        "title": extracted.get("title", ""),
        "artist": extracted.get("artist", ""),
        "album": extracted.get("album", ""),
        "album_artist": extracted.get("album_artist", ""),
        "track_no": int(extracted.get("track_no") or 0),
        "disc_no": int(extracted.get("disc_no") or 0),
        "year": int(extracted.get("year") or 0),
        "genre": extracted.get("genre", ""),
        "composer": extracted.get("composer", ""),
        "comment": extracted.get("comment", ""),
        "lyrics": extracted.get("lyrics", ""),
        "is_override": False,
        "is_auto_tagged": False,
    }


def _upsert_tag_row(conn: Any, canonical_rel: str, abs_path: str, tags: Dict[str, Any], is_override: int, is_auto_tagged: int, now_ms: int) -> None:
    try:
        st_stat = os.stat(abs_path)
        fsize, mtime_ms = int(st_stat.st_size), int(st_stat.st_mtime * 1000)
    except OSError:
        fsize, mtime_ms = 0, now_ms
    conn.execute(
        """
        INSERT INTO audio_track_tags
            (rel_path, file_size, mtime_ms, title, artist, album, album_artist,
             track_no, disc_no, year, genre, composer, comment, lyrics, is_override, is_auto_tagged, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(rel_path) DO UPDATE SET
            file_size=excluded.file_size,
            mtime_ms=excluded.mtime_ms,
            title=excluded.title,
            artist=excluded.artist,
            album=excluded.album,
            album_artist=excluded.album_artist,
            track_no=excluded.track_no,
            disc_no=excluded.disc_no,
            year=excluded.year,
            genre=excluded.genre,
            composer=excluded.composer,
            comment=excluded.comment,
            lyrics=excluded.lyrics,
            is_override=excluded.is_override,
            is_auto_tagged=excluded.is_auto_tagged,
            updated_at=excluded.updated_at
        """,
        (
            canonical_rel, fsize, mtime_ms,
            str(tags.get("title") or ""),
            str(tags.get("artist") or ""),
            str(tags.get("album") or ""),
            str(tags.get("album_artist") or ""),
            int(tags.get("track_no") or 0),
            int(tags.get("disc_no") or 0),
            int(tags.get("year") or 0),
            str(tags.get("genre") or ""),
            str(tags.get("composer") or ""),
            str(tags.get("comment") or ""),
            str(tags.get("lyrics") or ""),
            int(is_override),
            int(is_auto_tagged),
            now_ms,
        ),
    )


def _check_write_perm(canonical_rel: str, current_user: Dict[str, Any]) -> bool:
    st_mod = _st()
    eff_user, allowed_list, is_admin = st_mod._resolve_authenticated_acl(current_user, None, None)
    user_rec = st_mod._resolve_caller_user_record(current_user, eff_user)
    db_path = st_mod._db_path()
    perm = st_mod.resolve_effective_path_permission(canonical_rel, user_rec, allowed_list, is_admin, db_path=db_path)
    return bool(is_admin or perm["level"] in ("system_admin", "owner", "administrator", "editor", "write", "admin"))


def _scan_server_audio_paths(current_user: Dict[str, Any]) -> List[str]:
    st_mod = _st()
    storage_root = st_mod._storage_dir()
    eff_user, allowed_list, is_admin = st_mod._resolve_authenticated_acl(current_user, None, None)
    found: List[str] = []
    for root, dirs, files in os.walk(storage_root):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for fname in files:
            if fname.startswith("."):
                continue
            ext = os.path.splitext(fname)[1].lower()
            if ext not in st_mod._WRITABLE_AUDIO_EXTS:
                continue
            full = os.path.join(root, fname)
            rel = os.path.relpath(full, storage_root).replace("\\", "/")
            if not st_mod._resolve_thumb_permission_cached(rel, eff_user, allowed_list, is_admin, current_user):
                continue
            found.append(rel)
            if len(found) >= _MAX_LIBRARY_SCAN:
                return found
    return found


class JobTrackRef(BaseModel):
    path: str
    duration: float = 0.0


class CreateAutoTagJobRequest(BaseModel):
    scope_type: str = "library"
    scope_label: str = ""
    tracks: List[JobTrackRef] = Field(default_factory=list)
    group_context: Dict[str, Any] = Field(default_factory=dict)
    missing_only: Optional[bool] = None
    skip_manual_overrides: bool = True
    use_fingerprint: bool = True


class SelectJobItemRequest(BaseModel):
    checked: Optional[bool] = None
    selected_candidate_idx: Optional[int] = None


class ApplyJobRequest(BaseModel):
    fill_empty_only: bool = True
    embed_into_file: bool = False


class BatchEditRequest(BaseModel):
    paths: List[str] = Field(default_factory=list)
    label: str = ""
    fields: Dict[str, Any] = Field(default_factory=dict)
    fill_empty_only: bool = False
    skip_manual_overrides: bool = False
    embed_into_file: bool = False
    artwork_base64: str = ""
    artwork_url: str = ""
    remove_artwork: bool = False


class DismissAutoTagRequest(BaseModel):
    path: str = ""
    clear_all: bool = False


@router.get("/capabilities")
def get_autotag_capabilities(current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    return {
        "status": "ok",
        "fpcalc_available": bool(shutil.which("fpcalc")),
        "acoustid_configured": bool(os.environ.get("ACOUSTID_API_KEY", "").strip()),
        "ffmpeg_available": bool(shutil.which("ffmpeg")),
    }


@router.post("/jobs")
def create_autotag_job(
    payload: CreateAutoTagJobRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    _ensure_autotag_tables(db_path)

    scope_type = str(payload.scope_type or "library").strip().lower()
    if scope_type not in ("library", "album", "artist", "folder", "playlist"):
        scope_type = "library"
    missing_only = (scope_type == "library") if payload.missing_only is None else bool(payload.missing_only)
    scope_label = str(payload.scope_label or scope_type.title()).strip()[:80]
    storage_root = st_mod._storage_dir()
    uid = _uid_from_user(current_user)

    track_refs: List[Tuple[str, str, float]] = []
    seen: set = set()
    raw_refs = payload.tracks if payload.tracks else [
        JobTrackRef(path=p, duration=0.0) for p in _scan_server_audio_paths(current_user)
    ]
    for ref in raw_refs[:_MAX_LIBRARY_SCAN]:
        try:
            canonical_rel, abs_path = st_mod._resolve_storage_or_400(storage_root, ref.path)
        except HTTPException:
            continue
        if not canonical_rel or canonical_rel in seen or not os.path.isfile(abs_path):
            continue
        if not _check_write_perm(canonical_rel, current_user):
            continue
        seen.add(canonical_rel)
        track_refs.append((canonical_rel, abs_path, max(0.0, float(ref.duration or 0.0))))

    if not track_refs:
        raise HTTPException(status_code=400, detail="No eligible server audio tracks found.")

    job_id = "atj_" + uuid.uuid4().hex[:12]
    now_ms = int(time.time() * 1000)
    opts = {
        "group_context": payload.group_context or {},
        "missing_only": missing_only,
        "skip_manual_overrides": bool(payload.skip_manual_overrides),
        "use_fingerprint": bool(payload.use_fingerprint),
    }

    queued_rows: List[Tuple[Any, ...]] = []
    with get_db(db_path) as conn:
        for canonical_rel, abs_path, dur_val in track_refs:
            cur_meta = _read_current_tag_row(conn, canonical_rel, abs_path)
            if payload.skip_manual_overrides and cur_meta.get("is_override") and not cur_meta.get("is_auto_tagged"):
                continue
            if missing_only:
                has_cover = os.path.isfile(st_mod._audio_cover_override_path(canonical_rel))
                has_artist = bool(cur_meta.get("artist")) and cur_meta.get("artist", "").lower() not in _GENERIC_ARTISTS
                has_album = bool(cur_meta.get("album"))
                has_year = int(cur_meta.get("year") or 0) > 0
                if has_artist and has_album and has_year and has_cover:
                    continue
            queued_rows.append((
                job_id, canonical_rel, "pending", 0, "[]",
                json.dumps(cur_meta), "{}", "[]", 0, 0, dur_val, None, now_ms,
            ))

        if not queued_rows:
            raise HTTPException(status_code=400, detail="All selected tracks are already complete or manually edited.")

        conn.execute(
            """
            INSERT INTO music_autotag_jobs
                (id, user_id, scope_type, scope_label, options_json, status,
                 total_count, processed_count, ready_count, review_count, skipped_count, applied_count,
                 error_msg, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, 'running', ?, 0, 0, 0, 0, 0, '', ?, ?)
            """,
            (job_id, uid, scope_type, scope_label, json.dumps(opts), len(queued_rows), now_ms, now_ms),
        )
        conn.executemany(
            """
            INSERT INTO music_autotag_job_items
                (job_id, rel_path, status, confidence, risk_flags_json,
                 current_meta_json, best_candidate_json, candidates_json, selected_candidate_idx,
                 checked, duration_sec, duration_diff_sec, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            queued_rows,
        )
        conn.commit()
        jrow = conn.execute("SELECT * FROM music_autotag_jobs WHERE id = ?", (job_id,)).fetchone()

    _spawn_worker_if_needed(job_id, db_path)
    return {"status": "ok", "job": _serialize_job(jrow)}


@router.get("/jobs")
def list_autotag_jobs(current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM music_autotag_jobs WHERE user_id = ? ORDER BY created_at DESC LIMIT 20",
            (uid,),
        ).fetchall()
    return {"status": "ok", "jobs": [_serialize_job(r) for r in rows]}


@router.get("/jobs/{job_id}")
def get_autotag_job(job_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT * FROM music_autotag_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Auto-tag job not found.")
    return {"status": "ok", "job": _serialize_job(row)}


@router.get("/jobs/{job_id}/items")
def get_autotag_job_items(
    job_id: str,
    bucket: str = Query(default="all"),
    sort: str = Query(default="risk"),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=100),
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        owner = conn.execute("SELECT id FROM music_autotag_jobs WHERE id = ? AND user_id = ?", (job_id, uid)).fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Auto-tag job not found.")
        where = "job_id = ?"
        params: List[Any] = [job_id]
        if bucket in ("high", "review", "skipped", "applied", "pending"):
            where += " AND status = ?"
            params.append(bucket)
        order_sql = "confidence ASC, id ASC" if sort == "risk" else ("confidence DESC, id ASC" if sort == "confidence" else "id ASC")
        rows = conn.execute(
            f"SELECT id, rel_path, status, confidence, risk_flags_json, current_meta_json, "
            f"best_candidate_json, candidates_json, selected_candidate_idx, checked, duration_sec, duration_diff_sec "
            f"FROM music_autotag_job_items WHERE {where} ORDER BY {order_sql} LIMIT ? OFFSET ?",
            [*params, limit, offset],
        ).fetchall()
    items = []
    for r in rows:
        try:
            cands = json.loads(r[7] or "[]")
        except Exception:
            cands = []
        try:
            best = json.loads(r[6] or "{}")
        except Exception:
            best = {}
        try:
            cur_m = json.loads(r[5] or "{}")
        except Exception:
            cur_m = {}
        try:
            flags = json.loads(r[4] or "[]")
        except Exception:
            flags = []
        items.append({
            "id": r[0],
            "path": r[1],
            "status": r[2],
            "confidence": int(r[3] or 0),
            "risk_flags": flags,
            "current_meta": cur_m,
            "best_candidate": best,
            "candidates": cands,
            "selected_candidate_idx": int(r[8] or 0),
            "checked": bool(r[9] or 0),
            "duration_sec": float(r[10] or 0.0),
            "duration_diff_sec": r[11],
        })
    return {"status": "ok", "items": items}


@router.post("/jobs/{job_id}/pause")
def pause_autotag_job(job_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE music_autotag_jobs SET status = 'paused', updated_at = ? WHERE id = ? AND user_id = ? AND status = 'running'",
            (int(time.time() * 1000), job_id, uid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM music_autotag_jobs WHERE id = ? AND user_id = ?", (job_id, uid)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Auto-tag job not found.")
    return {"status": "ok", "job": _serialize_job(row)}


@router.post("/jobs/{job_id}/resume")
def resume_autotag_job(job_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE music_autotag_jobs SET status = 'running', updated_at = ? WHERE id = ? AND user_id = ? AND status IN ('paused', 'running')",
            (int(time.time() * 1000), job_id, uid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM music_autotag_jobs WHERE id = ? AND user_id = ?", (job_id, uid)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Auto-tag job not found.")
    if row[5] == "running":
        _spawn_worker_if_needed(job_id, db_path)
    return {"status": "ok", "job": _serialize_job(row)}


@router.post("/jobs/{job_id}/cancel")
def cancel_autotag_job(job_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE music_autotag_jobs SET status = 'cancelled', updated_at = ? WHERE id = ? AND user_id = ?",
            (int(time.time() * 1000), job_id, uid),
        )
        conn.commit()
        row = conn.execute("SELECT * FROM music_autotag_jobs WHERE id = ? AND user_id = ?", (job_id, uid)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Auto-tag job not found.")
    return {"status": "ok", "job": _serialize_job(row)}


@router.post("/jobs/{job_id}/items/{item_id}/select")
def select_autotag_job_item(
    job_id: str,
    item_id: int,
    payload: SelectJobItemRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        owner = conn.execute("SELECT id FROM music_autotag_jobs WHERE id = ? AND user_id = ?", (job_id, uid)).fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Auto-tag job not found.")
        irow = conn.execute(
            "SELECT candidates_json, checked, selected_candidate_idx FROM music_autotag_job_items WHERE id = ? AND job_id = ?",
            (item_id, job_id),
        ).fetchone()
        if not irow:
            raise HTTPException(status_code=404, detail="Job item not found.")
        try:
            cands = json.loads(irow[0] or "[]")
        except Exception:
            cands = []
        new_checked = int(irow[1] or 0) if payload.checked is None else (1 if payload.checked else 0)
        new_sel = int(irow[2] or 0)
        if payload.selected_candidate_idx is not None and 0 <= payload.selected_candidate_idx < len(cands):
            new_sel = int(payload.selected_candidate_idx)
        new_best = cands[new_sel] if (0 <= new_sel < len(cands)) else {}
        conn.execute(
            "UPDATE music_autotag_job_items SET checked = ?, selected_candidate_idx = ?, best_candidate_json = ?, updated_at = ? WHERE id = ?",
            (new_checked, new_sel, json.dumps(new_best), int(time.time() * 1000), item_id),
        )
        conn.commit()
    return {"status": "ok", "checked": bool(new_checked), "selected_candidate_idx": new_sel}


@router.post("/jobs/{job_id}/apply")
def apply_autotag_job(
    job_id: str,
    payload: ApplyJobRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    storage_root = st_mod._storage_dir()
    now_ms = int(time.time() * 1000)
    batch_id = "bat_" + uuid.uuid4().hex[:12]
    updated_items: Dict[str, Dict[str, Any]] = {}

    with get_db(db_path) as conn:
        jrow = conn.execute(
            "SELECT scope_label FROM music_autotag_jobs WHERE id = ? AND user_id = ?",
            (job_id, uid),
        ).fetchone()
        if not jrow:
            raise HTTPException(status_code=404, detail="Auto-tag job not found.")
        rows = conn.execute(
            "SELECT id, rel_path, best_candidate_json FROM music_autotag_job_items WHERE job_id = ? AND checked = 1 AND status IN ('high', 'review')",
            (job_id,),
        ).fetchall()
    if not rows:
        return {"status": "ok", "batch_id": "", "applied_count": 0, "updated_items": {}, "cover_version": now_ms}

    prepared_items: List[Tuple[int, str, str, Dict[str, Any], Dict[str, Any], str, int, int, int]] = []
    # Phase 1: resolve paths, check ACL, and read current tags in a brief read-only DB session.
    candidates: List[Tuple[int, str, str, Dict[str, Any]]] = []
    for item_id, rel_path, best_raw in rows:
        try:
            cand = json.loads(best_raw or "{}")
        except Exception:
            cand = {}
        if not cand:
            continue
        try:
            canonical_rel, abs_path = st_mod._resolve_storage_or_400(storage_root, rel_path)
        except HTTPException:
            continue
        if not _check_write_perm(canonical_rel, current_user) or not os.path.isfile(abs_path):
            continue
        candidates.append((item_id, canonical_rel, abs_path, cand))

    if not candidates:
        return {"status": "ok", "batch_id": "", "applied_count": 0, "updated_items": {}, "cover_version": now_ms}

    before_map: Dict[str, Dict[str, Any]] = {}
    with get_db(db_path) as conn:
        for _item_id, canonical_rel, abs_path, _cand in candidates:
            before_map[canonical_rel] = _read_current_tag_row(conn, canonical_rel, abs_path)

    # Phase 2: perform cover HTTP download and ffmpeg writes outside any SQLite transaction.
    for item_id, canonical_rel, abs_path, cand in candidates:
        before_meta = before_map[canonical_rel]
        after_meta = dict(before_meta)
        fill_only = bool(payload.fill_empty_only)

        for field in ("title", "artist", "album", "album_artist", "genre"):
            val = str(cand.get(field) or "").strip()
            if not val:
                continue
            cur_val = str(before_meta.get(field) or "").strip()
            if fill_only and cur_val and cur_val.lower() not in _GENERIC_ARTISTS:
                continue
            after_meta[field] = val
        for int_field in ("year", "track_no", "disc_no"):
            val = int(cand.get(int_field) or 0)
            if val <= 0:
                continue
            if fill_only and int(before_meta.get(int_field) or 0) > 0:
                continue
            after_meta[int_field] = val

        snap_path, had_cov = _snapshot_existing_cover(db_path, batch_id, canonical_rel)
        changed_cov = 0
        art_url = str(cand.get("artwork_url") or "").strip()
        if art_url and (not fill_only or not had_cov) and st_mod._is_allowed_artwork_url(art_url):
            code, raw_img = st_mod._http_get_bytes_safe(
                art_url, timeout=8.0, max_bytes=st_mod._MAX_ARTWORK_BYTES, restrict_artwork_hosts=True
            )
            if code == 200 and raw_img and _save_cover_bytes(canonical_rel, raw_img):
                changed_cov = 1
                if payload.embed_into_file:
                    st_mod._embed_cover_via_ffmpeg(abs_path, st_mod._audio_cover_override_path(canonical_rel))

        wrote_file = False
        if payload.embed_into_file:
            wrote_file, _ = st_mod._write_audio_tags_via_ffmpeg(abs_path, after_meta)
        after_meta["is_override"] = not wrote_file
        after_meta["is_auto_tagged"] = True
        after_meta["cover_changed"] = bool(changed_cov)
        updated_items[canonical_rel] = after_meta
        prepared_items.append((
            item_id, canonical_rel, abs_path, before_meta, after_meta,
            snap_path, had_cov, changed_cov, 0 if wrote_file else 1,
        ))

    # Phase 3: commit all DB updates in a single short write transaction.
    with get_db(db_path) as conn:
        batch_rows = []
        for item_id, canonical_rel, abs_path, before_meta, after_meta, snap_path, had_cov, changed_cov, is_ovr in prepared_items:
            _upsert_tag_row(conn, canonical_rel, abs_path, after_meta, is_ovr, 1, now_ms)
            batch_rows.append((
                batch_id, canonical_rel, json.dumps(before_meta), json.dumps(after_meta),
                snap_path, had_cov, changed_cov, 0,
            ))
            conn.execute(
                "UPDATE music_autotag_job_items SET status = 'applied', checked = 0, updated_at = ? WHERE id = ?",
                (now_ms, item_id),
            )

        if batch_rows:
            conn.execute(
                "INSERT INTO music_meta_batches (id, user_id, batch_type, label, item_count, undone, created_at, undone_at) VALUES (?, ?, 'autotag', ?, ?, 0, ?, 0)",
                (batch_id, uid, f"Auto-Tag: {jrow[0]}", len(batch_rows), now_ms),
            )
            conn.executemany(
                "INSERT INTO music_meta_batch_items (batch_id, rel_path, before_meta_json, after_meta_json, before_cover_snapshot, had_cover_before, changed_cover, reverted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                batch_rows,
            )
        _recalc_job_counts(conn, job_id)
        conn.commit()

    return {
        "status": "ok",
        "batch_id": batch_id if updated_items else "",
        "applied_count": len(updated_items),
        "updated_items": updated_items,
        "cover_version": now_ms,
    }


@router.post("/batch-edit")
def batch_edit_metadata(
    payload: BatchEditRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    storage_root = st_mod._storage_dir()
    now_ms = int(time.time() * 1000)

    allowed_text_fields = ("artist", "album", "album_artist", "genre")
    fields = payload.fields if isinstance(payload.fields, dict) else {}
    clean_patch: Dict[str, Any] = {}
    for f in allowed_text_fields:
        if f in fields:
            clean_patch[f] = st_mod._clean_tag_text(fields.get(f) or "", 240 if f != "genre" else 120)
    if "year" in fields:
        try:
            yr = int(fields.get("year") or 0)
        except Exception:
            yr = 0
        if yr != 0 and (yr < 1900 or yr > 2100):
            raise HTTPException(status_code=400, detail="Year must be between 1900 and 2100.")
        clean_patch["year"] = yr

    art_bytes = b""
    art_mode = "keep"
    if payload.remove_artwork:
        art_mode = "remove"
    elif payload.artwork_base64:
        b64_str = str(payload.artwork_base64).strip()
        if "," in b64_str and b64_str.startswith("data:"):
            b64_str = b64_str.split(",", 1)[1]
        try:
            art_bytes = base64.b64decode(b64_str, validate=False)
        except Exception:
            raise HTTPException(status_code=400, detail="Invalid album art image data.")
        if not st_mod._validate_image_magic(art_bytes):
            raise HTTPException(status_code=400, detail="Unsupported image format.")
        if len(art_bytes) > st_mod._MAX_ARTWORK_BYTES:
            raise HTTPException(status_code=413, detail="Image size exceeds 4 MB limit.")
        art_mode = "set"
    elif payload.artwork_url:
        if not st_mod._is_allowed_artwork_url(payload.artwork_url):
            raise HTTPException(status_code=400, detail="Artwork URL host is not allowed.")
        code, art_bytes = st_mod._http_get_bytes_safe(
            payload.artwork_url, timeout=8.0, max_bytes=st_mod._MAX_ARTWORK_BYTES, restrict_artwork_hosts=True
        )
        if code != 200 or not art_bytes or not st_mod._validate_image_magic(art_bytes):
            raise HTTPException(status_code=400, detail="Failed to download album art.")
        art_mode = "set"

    if not clean_patch and art_mode == "keep":
        raise HTTPException(status_code=400, detail="Select at least one field or cover art change.")

    batch_id = "bat_" + uuid.uuid4().hex[:12]
    updated_items: Dict[str, Dict[str, Any]] = {}
    skipped_count = 0
    batch_rows = []
    seen: set = set()

    # Phase 1: resolve paths and verify write ACL before touching SQLite.
    candidates: List[Tuple[str, str]] = []
    for raw_p in (payload.paths or [])[:_MAX_BATCH_PATHS]:
        try:
            canonical_rel, abs_path = st_mod._resolve_storage_or_400(storage_root, raw_p)
        except HTTPException:
            skipped_count += 1
            continue
        if not canonical_rel or canonical_rel in seen or not os.path.isfile(abs_path):
            continue
        seen.add(canonical_rel)
        if not _check_write_perm(canonical_rel, current_user):
            skipped_count += 1
            continue
        candidates.append((canonical_rel, abs_path))

    before_map: Dict[str, Dict[str, Any]] = {}
    if candidates:
        with get_db(db_path) as conn:
            for canonical_rel, abs_path in candidates:
                before_map[canonical_rel] = _read_current_tag_row(conn, canonical_rel, abs_path)

    # Phase 2: perform cover file operations and ffmpeg writes outside any SQLite transaction.
    prepared_items: List[Tuple[str, str, Dict[str, Any], Dict[str, Any], str, int, int, int]] = []
    for canonical_rel, abs_path in candidates:
        before_meta = before_map[canonical_rel]
        if payload.skip_manual_overrides and before_meta.get("is_override") and not before_meta.get("is_auto_tagged"):
            skipped_count += 1
            continue

        after_meta = dict(before_meta)
        changed_any = False
        for k, v in clean_patch.items():
            if k == "year":
                if payload.fill_empty_only and int(before_meta.get("year") or 0) > 0:
                    continue
                if int(before_meta.get("year") or 0) != int(v):
                    after_meta["year"] = int(v)
                    changed_any = True
            else:
                cur_v = str(before_meta.get(k) or "").strip()
                if payload.fill_empty_only and cur_v and cur_v.lower() not in _GENERIC_ARTISTS:
                    continue
                if cur_v != str(v):
                    after_meta[k] = str(v)
                    changed_any = True

        snap_path, had_cov = _snapshot_existing_cover(db_path, batch_id, canonical_rel)
        changed_cov = 0
        if art_mode == "remove":
            ovr_path = st_mod._audio_cover_override_path(canonical_rel)
            if os.path.isfile(ovr_path):
                try:
                    os.unlink(ovr_path)
                    changed_cov = 1
                    changed_any = True
                except OSError:
                    pass
        elif art_mode == "set":
            if not payload.fill_empty_only or not had_cov:
                if _save_cover_bytes(canonical_rel, art_bytes):
                    changed_cov = 1
                    changed_any = True
                    if payload.embed_into_file:
                        st_mod._embed_cover_via_ffmpeg(abs_path, st_mod._audio_cover_override_path(canonical_rel))

        if not changed_any:
            skipped_count += 1
            continue

        wrote_file = False
        if payload.embed_into_file and any(k in clean_patch for k in clean_patch):
            wrote_file, _ = st_mod._write_audio_tags_via_ffmpeg(abs_path, after_meta)
        after_meta["is_override"] = not wrote_file
        after_meta["is_auto_tagged"] = False
        after_meta["cover_changed"] = bool(changed_cov)
        updated_items[canonical_rel] = after_meta
        prepared_items.append((
            canonical_rel, abs_path, before_meta, after_meta,
            snap_path, had_cov, changed_cov, 0 if wrote_file else 1,
        ))

    # Phase 3: persist all DB rows in a single brief transaction.
    if prepared_items:
        with get_db(db_path) as conn:
            for canonical_rel, abs_path, before_meta, after_meta, snap_path, had_cov, changed_cov, is_ovr in prepared_items:
                _upsert_tag_row(conn, canonical_rel, abs_path, after_meta, is_ovr, 0, now_ms)
                batch_rows.append((
                    batch_id, canonical_rel, json.dumps(before_meta), json.dumps(after_meta),
                    snap_path, had_cov, changed_cov, 0,
                ))
            label = str(payload.label or "Shared Edit").strip()[:80]
            conn.execute(
                "INSERT INTO music_meta_batches (id, user_id, batch_type, label, item_count, undone, created_at, undone_at) VALUES (?, ?, 'shared_edit', ?, ?, 0, ?, 0)",
                (batch_id, uid, label, len(batch_rows), now_ms),
            )
            conn.executemany(
                "INSERT INTO music_meta_batch_items (batch_id, rel_path, before_meta_json, after_meta_json, before_cover_snapshot, had_cover_before, changed_cover, reverted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                batch_rows,
            )
            conn.commit()

    return {
        "status": "ok",
        "batch_id": batch_id if updated_items else "",
        "applied_count": len(updated_items),
        "skipped_count": skipped_count,
        "updated_items": updated_items,
        "cover_version": now_ms,
    }


@router.get("/batches")
def list_meta_batches(current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT id, batch_type, label, item_count, undone, created_at, undone_at FROM music_meta_batches WHERE user_id = ? ORDER BY created_at DESC LIMIT 30",
            (uid,),
        ).fetchall()
    return {
        "status": "ok",
        "batches": [
            {
                "id": r[0],
                "batch_type": r[1],
                "label": r[2],
                "item_count": int(r[3] or 0),
                "undone": bool(r[4] or 0),
                "created_at": int(r[5] or 0),
                "undone_at": int(r[6] or 0),
            }
            for r in rows
        ],
    }


@router.get("/batches/{batch_id}/items")
def get_meta_batch_items(batch_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    db_path = _st()._db_path()
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    with get_db(db_path) as conn:
        owner = conn.execute("SELECT id FROM music_meta_batches WHERE id = ? AND user_id = ?", (batch_id, uid)).fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Batch not found.")
        rows = conn.execute(
            "SELECT id, rel_path, before_meta_json, after_meta_json, changed_cover, reverted FROM music_meta_batch_items WHERE batch_id = ? ORDER BY id ASC",
            (batch_id,),
        ).fetchall()
    items = []
    for r in rows:
        try:
            bef = json.loads(r[2] or "{}")
        except Exception:
            bef = {}
        try:
            aft = json.loads(r[3] or "{}")
        except Exception:
            aft = {}
        items.append({
            "id": r[0],
            "path": r[1],
            "before": bef,
            "after": aft,
            "changed_cover": bool(r[4] or 0),
            "reverted": bool(r[5] or 0),
        })
    return {"status": "ok", "items": items}


@router.post("/batches/{batch_id}/undo")
def undo_meta_batch(batch_id: str, current_user: Dict[str, Any] = Depends(get_control_plane_user)):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    storage_root = st_mod._storage_dir()
    now_ms = int(time.time() * 1000)
    restored_items: Dict[str, Dict[str, Any]] = {}

    with get_db(db_path) as conn:
        brow = conn.execute(
            "SELECT id, undone FROM music_meta_batches WHERE id = ? AND user_id = ?",
            (batch_id, uid),
        ).fetchone()
        if not brow:
            raise HTTPException(status_code=404, detail="Batch not found.")
        rows = conn.execute(
            "SELECT id, rel_path, before_meta_json, before_cover_snapshot, had_cover_before, changed_cover, reverted "
            "FROM music_meta_batch_items WHERE batch_id = ? AND reverted = 0",
            (batch_id,),
        ).fetchall()
        denied_count = 0
        for item_id, rel_path, bef_raw, snap_path, had_cov, changed_cov, _ in rows:
            try:
                bef_meta = json.loads(bef_raw or "{}")
            except Exception:
                bef_meta = {}
            try:
                canonical_rel, abs_path = st_mod._resolve_storage_or_400(storage_root, rel_path)
            except HTTPException:
                continue
            if not _check_write_perm(canonical_rel, current_user):
                denied_count += 1
                continue
            if changed_cov:
                _restore_cover_snapshot(canonical_rel, snap_path or "", int(had_cov or 0))
            _upsert_tag_row(
                conn, canonical_rel, abs_path, bef_meta,
                1 if bef_meta.get("is_override") else 0,
                1 if bef_meta.get("is_auto_tagged") else 0,
                now_ms,
            )
            bef_meta["cover_changed"] = bool(changed_cov)
            restored_items[canonical_rel] = bef_meta
            conn.execute("UPDATE music_meta_batch_items SET reverted = 1 WHERE id = ?", (item_id,))
        if not restored_items and denied_count > 0:
            raise HTTPException(status_code=403, detail="Write permission required to undo this batch.")
        if denied_count == 0:
            conn.execute(
                "UPDATE music_meta_batches SET undone = 1, undone_at = ? WHERE id = ?",
                (now_ms, batch_id),
            )
        conn.commit()

    return {
        "status": "ok",
        "batch_id": batch_id,
        "restored_count": len(restored_items),
        "restored_items": restored_items,
        "cover_version": now_ms,
    }


@router.post("/batches/{batch_id}/items/{item_id}/revert")
def revert_meta_batch_item(
    batch_id: str,
    item_id: int,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    _ensure_autotag_tables(db_path)
    uid = _uid_from_user(current_user)
    storage_root = st_mod._storage_dir()
    now_ms = int(time.time() * 1000)

    with get_db(db_path) as conn:
        owner = conn.execute("SELECT id FROM music_meta_batches WHERE id = ? AND user_id = ?", (batch_id, uid)).fetchone()
        if not owner:
            raise HTTPException(status_code=404, detail="Batch not found.")
        r = conn.execute(
            "SELECT rel_path, before_meta_json, before_cover_snapshot, had_cover_before, changed_cover, reverted "
            "FROM music_meta_batch_items WHERE id = ? AND batch_id = ?",
            (item_id, batch_id),
        ).fetchone()
        if not r:
            raise HTTPException(status_code=404, detail="Batch item not found.")
        rel_path, bef_raw, snap_path, had_cov, changed_cov, _ = r
        try:
            bef_meta = json.loads(bef_raw or "{}")
        except Exception:
            bef_meta = {}
        canonical_rel, abs_path = st_mod._resolve_storage_or_400(storage_root, rel_path)
        if not _check_write_perm(canonical_rel, current_user):
            raise HTTPException(status_code=403, detail="Write permission required to revert this item.")
        if changed_cov:
            _restore_cover_snapshot(canonical_rel, snap_path or "", int(had_cov or 0))
        _upsert_tag_row(
            conn, canonical_rel, abs_path, bef_meta,
            1 if bef_meta.get("is_override") else 0,
            1 if bef_meta.get("is_auto_tagged") else 0,
            now_ms,
        )
        conn.execute("UPDATE music_meta_batch_items SET reverted = 1 WHERE id = ?", (item_id,))
        remaining = conn.execute(
            "SELECT COUNT(*) FROM music_meta_batch_items WHERE batch_id = ? AND reverted = 0",
            (batch_id,),
        ).fetchone()[0]
        if int(remaining or 0) == 0:
            conn.execute("UPDATE music_meta_batches SET undone = 1, undone_at = ? WHERE id = ?", (now_ms, batch_id))
        conn.commit()
    bef_meta["cover_changed"] = bool(changed_cov)
    return {
        "status": "ok",
        "path": canonical_rel,
        "restored_meta": bef_meta,
        "cover_version": now_ms,
    }


@router.post("/dismiss-auto-tag")
def dismiss_auto_tag_badge(
    payload: DismissAutoTagRequest,
    current_user: Dict[str, Any] = Depends(get_control_plane_user),
):
    st_mod = _st()
    db_path = st_mod._db_path()
    st_mod._ensure_audio_tags_table(db_path)
    now_ms = int(time.time() * 1000)
    if payload.clear_all:
        _eff_user, _allowed_list, is_admin = st_mod._resolve_authenticated_acl(current_user, None, None)
        if not is_admin:
            raise HTTPException(status_code=403, detail="Only admin can clear all auto-tag badges.")
        with get_db(db_path) as conn:
            conn.execute("UPDATE audio_track_tags SET is_auto_tagged = 0, updated_at = ? WHERE is_auto_tagged = 1", (now_ms,))
            conn.commit()
    elif payload.path:
        canonical_rel, _ = st_mod._resolve_storage_or_400(st_mod._storage_dir(), payload.path)
        if not _check_write_perm(canonical_rel, current_user):
            raise HTTPException(status_code=403, detail="Write permission required to dismiss badge for this file.")
        with get_db(db_path) as conn:
            conn.execute("UPDATE audio_track_tags SET is_auto_tagged = 0, updated_at = ? WHERE rel_path = ?", (now_ms, canonical_rel))
            conn.commit()
    return {"status": "ok"}
