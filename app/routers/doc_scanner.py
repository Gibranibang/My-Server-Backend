"""
Document Scanner Engine & Router (CamScanner-style studio backend).

Features:
- Per-account scanner preferences (server_folder, save_mode, format, page_size,
  quality, filter, optional server-side OCR toggle ON/OFF) persisted in SQLite.
- Recent scans history (pruned to last 10 per user).
- High-resolution Pillow + pillow-heif perspective warp (pure-Python 8-coeff
  homography solve, zero numpy/opencv dependency), 5 industry filters
  (original, magic, document, grayscale, bw), brightness/contrast/sharpness tune.
- Multi-page PDF (Auto Fit / A4 / Letter, Compact / Balanced / High) & JPG/PNG.
- Non-colliding ACL-enforced server saves (_2, _3 suffixing) with atomic writes.
- Optional server-side OCR via tesseract-ocr (ind+eng) guarded by Semaphore(1):
  Searchable PDF for PDF output, extracted copyable text for all outputs.
  Gracefully reports ocr_available=False when tesseract is not installed.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple

try:
    from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
    from pydantic import BaseModel
except ImportError:  # pragma: no cover - standalone pure-Python unit tests
    Depends = lambda fn=None: fn

    class HTTPException(Exception):
        def __init__(self, status_code: int = 400, detail: str = ""):
            super().__init__(detail)
            self.status_code = status_code
            self.detail = detail

    class BaseModel:
        def __init__(self, **kw: Any):
            for k, v in kw.items():
                setattr(self, k, v)

    class UploadFile:  # type: ignore
        pass

    def File(default: Any = None, **kw: Any) -> Any:
        return default

    def Form(default: Any = None, **kw: Any) -> Any:
        return default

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

try:
    from PIL import Image, ImageEnhance, ImageFilter, ImageOps
except ImportError:  # pragma: no cover
    Image = None  # type: ignore

try:  # Optional HEIC/HEIF support
    from pillow_heif import register_heif_opener
    register_heif_opener()
except Exception:
    pass

from app import config as app_config
from app.auth import get_current_user, verify_active_jwt_user
from app.database import get_db
from app.services.smb_manager import (
    is_storage_path_forbidden,
    resolve_non_colliding_target,
    resolve_safe_storage_target,
)

logger = logging.getLogger("myserver.doc_scanner")

router = APIRouter(prefix="/api/v1/doc-scanner", tags=["doc-scanner"])

MAX_PAGES = 30
MAX_HISTORY_PER_USER = 10
MAX_UPLOAD_BYTES_PER_PAGE = 25 * 1024 * 1024
ALLOWED_SAVE_MODES = ("server", "local", "both")
ALLOWED_FORMATS = ("pdf", "jpg", "png")
ALLOWED_PAGE_SIZES = ("auto", "a4", "letter")
ALLOWED_QUALITIES = ("compact", "balanced", "high")
ALLOWED_FILTERS = ("original", "magic", "document", "grayscale", "bw")
ALLOWED_OCR_LANGS = ("ind+eng", "eng", "ind")

QUALITY_SPECS: Dict[str, Tuple[int, int]] = {
    "compact": (1200, 72),
    "balanced": (1800, 84),
    "high": (2400, 92),
}

# Aspect ratios (width / height) for portrait standard sheets
PAGE_RATIOS: Dict[str, Tuple[int, int]] = {
    "a4": (1240, 1754),
    "letter": (1275, 1650),
}

_OCR_SEM = threading.Semaphore(1)
_OCR_CAP_LOCK = threading.Lock()
_OCR_CAP_CACHE: Optional[Dict[str, Any]] = None
_OCR_INSTALL_LOCK = threading.Lock()
_OCR_INSTALL_ATTEMPTED = False
_OCR_INSTALL_STATUS = "idle"  # idle | installing | ready | failed
_OCR_INSTALL_ERROR = ""
_FILENAME_BAD_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


def _db_path() -> str:
    return str(getattr(app_config, "DB_PATH", app_config.DB_PATH))


def _storage_dir() -> str:
    return str(getattr(app_config, "STORAGE_DIR", app_config.STORAGE_DIR))


def _parse_allowed_disks(raw: Any) -> Optional[List[str]]:
    if raw is None:
        return None
    if isinstance(raw, list):
        vals = [str(x).strip() for x in raw if str(x).strip()]
        return vals or None
    if isinstance(raw, str):
        s = raw.strip()
        if not s:
            return None
        try:
            parsed = json.loads(s)
            if isinstance(parsed, list):
                vals = [str(x).strip() for x in parsed if str(x).strip()]
                return vals or None
        except Exception:
            vals = [x.strip() for x in s.split(",") if x.strip()]
            return vals or None
    return None


def _caller_acl(current_user: Dict[str, Any]) -> Tuple[int, str, Optional[List[str]], bool]:
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    uname = str(user_rec.get("username") or "").strip().lower()
    role = str(user_rec.get("role") or "").strip().lower()
    is_admin = bool(role in ("admin", "root") or app_config.is_admin_username(uname))
    allowed = _parse_allowed_disks(user_rec.get("allowed_disks"))
    return uid, uname, allowed, is_admin


def _validate_server_folder(raw_folder: str, uname: str, allowed: Optional[List[str]], is_admin: bool) -> Tuple[str, str]:
    clean = str(raw_folder or "").strip().replace("\\", "/").strip("/")
    root = _storage_dir()
    try:
        canon_rel, abs_dir = resolve_safe_storage_target(root, clean)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    if not is_admin:
        low_rel = canon_rel.lower()
        if low_rel == ".trash" or low_rel.startswith(".trash/"):
            raise HTTPException(status_code=403, detail="Folder tujuan server tidak diizinkan untuk akun ini.")
        if allowed and not canon_rel:
            raise HTTPException(status_code=403, detail="Folder tujuan server tidak diizinkan untuk akun ini.")
    if canon_rel and is_storage_path_forbidden(canon_rel, uname, allowed, is_admin=is_admin):
        raise HTTPException(status_code=403, detail="Folder tujuan server tidak diizinkan untuk akun ini.")
    return canon_rel, abs_dir


def _sanitize_doc_name(raw_name: str) -> str:
    s = _FILENAME_BAD_RE.sub("_", str(raw_name or "").strip()).strip(" .")
    if s.lower().endswith((".pdf", ".jpg", ".jpeg", ".png")):
        s = os.path.splitext(s)[0].strip(" .")
    if not s:
        s = time.strftime("Scan_%Y%m%d_%H%M")
    return s[:96]


def init_doc_scanner_tables(db_path: Optional[str] = None) -> None:
    resolved = db_path or _db_path()
    with get_db(resolved) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS doc_scanner_prefs (
                user_id INTEGER PRIMARY KEY,
                server_folder TEXT NOT NULL DEFAULT '',
                default_save_mode TEXT NOT NULL DEFAULT 'server',
                default_format TEXT NOT NULL DEFAULT 'pdf',
                default_page_size TEXT NOT NULL DEFAULT 'auto',
                default_quality TEXT NOT NULL DEFAULT 'balanced',
                default_filter TEXT NOT NULL DEFAULT 'magic',
                ocr_enabled INTEGER NOT NULL DEFAULT 0,
                ocr_lang TEXT NOT NULL DEFAULT 'ind+eng',
                updated_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS doc_scanner_history (
                id TEXT PRIMARY KEY,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                format TEXT NOT NULL,
                page_count INTEGER NOT NULL DEFAULT 1,
                save_mode TEXT NOT NULL DEFAULT 'server',
                server_paths_json TEXT NOT NULL DEFAULT '[]',
                local_paths_json TEXT NOT NULL DEFAULT '[]',
                ocr_used INTEGER NOT NULL DEFAULT 0,
                ocr_text_preview TEXT NOT NULL DEFAULT '',
                total_bytes INTEGER NOT NULL DEFAULT 0,
                created_at INTEGER NOT NULL DEFAULT 0
            )
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_doc_scanner_hist_user_ts ON doc_scanner_history (user_id, created_at DESC)"
        )


def _detect_ocr_capabilities(force: bool = False) -> Dict[str, Any]:
    global _OCR_CAP_CACHE
    with _OCR_CAP_LOCK:
        if _OCR_CAP_CACHE is not None and not force:
            return dict(_OCR_CAP_CACHE)
        can_auto = bool(shutil.which("apt-get"))
        bin_path = shutil.which("tesseract")
        if not bin_path:
            cap = {
                "available": False,
                "langs": [],
                "default_lang": "ind+eng",
                "can_auto_install": can_auto,
                "install_status": _OCR_INSTALL_STATUS,
            }
            _OCR_CAP_CACHE = cap
            return dict(cap)
        langs: List[str] = []
        try:
            proc = subprocess.run(
                [bin_path, "--list-langs"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for ln in (proc.stdout or "").splitlines():
                t = ln.strip().lower()
                if t and not t.startswith("list of available"):
                    langs.append(t)
        except Exception:
            langs = []
        if "ind" in langs and "eng" in langs:
            def_lang = "ind+eng"
        elif "eng" in langs:
            def_lang = "eng"
        elif "ind" in langs:
            def_lang = "ind"
        else:
            def_lang = langs[0] if langs else "eng"
        cap = {
            "available": True,
            "langs": langs,
            "default_lang": def_lang,
            "can_auto_install": can_auto,
            "install_status": "ready",
        }
        _OCR_CAP_CACHE = cap
        return dict(cap)


def _is_test_runtime() -> bool:
    return (
        os.environ.get("MYSERVER_DISABLE_AUTO_OCR_INSTALL", "").strip() == "1"
        or "unittest" in sys.modules
        or "pytest" in sys.modules
    )


def _ensure_ocr_runtime_installed(force_retry: bool = False) -> Dict[str, Any]:
    """Thread-safe on-demand installer for tesseract-ocr (ind+eng) and pypdf on OTA-updated Debian containers."""
    global _OCR_INSTALL_ATTEMPTED, _OCR_INSTALL_STATUS, _OCR_INSTALL_ERROR, _OCR_CAP_CACHE
    cur = _detect_ocr_capabilities(force=True)
    if cur["available"]:
        _OCR_INSTALL_STATUS = "ready"
        _OCR_INSTALL_ERROR = ""
        # Best-effort check for pypdf if missing
        if not _is_test_runtime():
            try:
                import pypdf  # noqa: F401
            except Exception:
                try:
                    subprocess.run(
                        [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", "pypdf>=4.0.0"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=60,
                        check=False,
                    )
                except Exception:
                    pass
        return cur

    with _OCR_INSTALL_LOCK:
        cur2 = _detect_ocr_capabilities(force=True)
        if cur2["available"]:
            _OCR_INSTALL_STATUS = "ready"
            _OCR_INSTALL_ERROR = ""
            return cur2
        if _OCR_INSTALL_ATTEMPTED and not force_retry:
            return cur2
        if _is_test_runtime() and not force_retry:
            return cur2
        _OCR_INSTALL_ATTEMPTED = True
        apt_bin = shutil.which("apt-get")
        if not apt_bin:
            _OCR_INSTALL_STATUS = "failed"
            _OCR_INSTALL_ERROR = "apt-get is not available on this host; please rebuild the Docker container or install tesseract-ocr."
            with _OCR_CAP_LOCK:
                _OCR_CAP_CACHE = None
            return _detect_ocr_capabilities(force=True)

        _OCR_INSTALL_STATUS = "installing"
        _OCR_INSTALL_ERROR = ""
        env = dict(os.environ)
        env["DEBIAN_FRONTEND"] = "noninteractive"
        try:
            logger.info("Auto-installing tesseract-ocr (ind+eng) for Document Scanner OCR...")
            p_upd = subprocess.run(
                [apt_bin, "update", "-qq"],
                env=env,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            if p_upd.returncode != 0:
                raise RuntimeError((p_upd.stderr or p_upd.stdout or "apt-get update failed").strip()[:300])
            p_inst = subprocess.run(
                [apt_bin, "install", "-y", "--no-install-recommends", "tesseract-ocr", "tesseract-ocr-eng", "tesseract-ocr-ind"],
                env=env,
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
            if p_inst.returncode != 0:
                raise RuntimeError((p_inst.stderr or p_inst.stdout or "apt-get install failed").strip()[:300])
            try:
                if os.path.isdir("/var/lib/apt/lists"):
                    for entry in os.listdir("/var/lib/apt/lists"):
                        full = os.path.join("/var/lib/apt/lists", entry)
                        if os.path.isfile(full) or os.path.islink(full):
                            os.unlink(full)
                        elif os.path.isdir(full):
                            shutil.rmtree(full, ignore_errors=True)
            except Exception:
                pass
            try:
                import pypdf  # noqa: F401
            except Exception:
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", "pypdf>=4.0.0"],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=60,
                    check=False,
                )
            with _OCR_CAP_LOCK:
                _OCR_CAP_CACHE = None
            after = _detect_ocr_capabilities(force=True)
            if after["available"]:
                _OCR_INSTALL_STATUS = "ready"
                _OCR_INSTALL_ERROR = ""
            else:
                _OCR_INSTALL_STATUS = "failed"
                _OCR_INSTALL_ERROR = "tesseract binary still not found after apt-get install."
            return _detect_ocr_capabilities(force=True)
        except Exception as exc:
            logger.warning("Auto-install tesseract-ocr gagal: %s", exc)
            _OCR_INSTALL_STATUS = "failed"
            _OCR_INSTALL_ERROR = str(exc)[:300]
            with _OCR_CAP_LOCK:
                _OCR_CAP_CACHE = None
            return _detect_ocr_capabilities(force=True)


def _pick_effective_ocr_lang(requested: str, cap: Dict[str, Any]) -> str:
    req = str(requested or "").strip().lower()
    available = set(cap.get("langs") or [])
    if not available:
        return "eng"
    parts = [p.strip() for p in req.split("+") if p.strip() in available]
    if parts:
        return "+".join(parts)
    return str(cap.get("default_lang") or "eng")


def _solve_linear_8x8(matrix: List[List[float]], rhs: List[float]) -> Optional[List[float]]:
    """Gaussian elimination with partial pivoting for 8x8 homography system."""
    n = 8
    aug = [matrix[i][:] + [rhs[i]] for i in range(n)]
    for col in range(n):
        pivot = max(range(col, n), key=lambda r: abs(aug[r][col]))
        if abs(aug[pivot][col]) < 1e-12:
            return None
        if pivot != col:
            aug[col], aug[pivot] = aug[pivot], aug[col]
        div = aug[col][col]
        for j in range(col, n + 1):
            aug[col][j] /= div
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor == 0.0:
                continue
            for j in range(col, n + 1):
                aug[r][j] -= factor * aug[col][j]
    return [aug[i][n] for i in range(n)]


def _solve_perspective_coeffs(
    dst_pts: List[Tuple[float, float]],
    src_pts: List[Tuple[float, float]],
) -> Optional[List[float]]:
    """Compute Pillow Image.Transform.PERSPECTIVE coefficients mapping dst -> src."""
    matrix: List[List[float]] = []
    rhs: List[float] = []
    for (dx, dy), (sx, sy) in zip(dst_pts, src_pts):
        matrix.append([dx, dy, 1.0, 0.0, 0.0, 0.0, -sx * dx, -sx * dy])
        rhs.append(sx)
        matrix.append([0.0, 0.0, 0.0, dx, dy, 1.0, -sy * dx, -sy * dy])
        rhs.append(sy)
    return _solve_linear_8x8(matrix, rhs)


def _norm_quad_valid(quad: Any) -> Optional[List[Tuple[float, float]]]:
    if not isinstance(quad, list) or len(quad) != 4:
        return None
    pts: List[Tuple[float, float]] = []
    for p in quad:
        if isinstance(p, dict):
            x = float(p.get("x", 0.0))
            y = float(p.get("y", 0.0))
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            x = float(p[0])
            y = float(p[1])
        else:
            return None
        pts.append((max(0.0, min(1.0, x)), max(0.0, min(1.0, y))))
    return pts


def _is_full_frame_quad(pts: List[Tuple[float, float]]) -> bool:
    targets = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    return all(abs(pts[i][0] - targets[i][0]) < 0.01 and abs(pts[i][1] - targets[i][1]) < 0.01 for i in range(4))


def _apply_perspective_crop(img: "Image.Image", norm_quad: Optional[List[Tuple[float, float]]]) -> "Image.Image":
    if not norm_quad or _is_full_frame_quad(norm_quad):
        return img
    w, h = img.size
    tl, tr, br, bl = [(p[0] * w, p[1] * h) for p in norm_quad]

    def _dist(a: Tuple[float, float], b: Tuple[float, float]) -> float:
        return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5

    out_w = max(64, int(round(max(_dist(tl, tr), _dist(bl, br)))))
    out_h = max(64, int(round(max(_dist(tl, bl), _dist(tr, br)))))
    dst_pts = [(0.0, 0.0), (float(out_w), 0.0), (float(out_w), float(out_h)), (0.0, float(out_h))]
    coeffs = _solve_perspective_coeffs(dst_pts, [tl, tr, br, bl])
    if not coeffs:
        return img
    return img.transform(
        (out_w, out_h),
        Image.Transform.PERSPECTIVE,
        coeffs,
        Image.Resampling.BICUBIC,
    )


def _apply_doc_filter(
    img: "Image.Image",
    preset: str,
    brightness: float = 0.0,
    contrast: float = 0.0,
    sharpness: float = 0.0,
) -> "Image.Image":
    """
    Apply industry-standard document filter preset + manual tuning in Pillow.
    preset: original | magic | document | grayscale | bw
    brightness/contrast/sharpness: -1.0 .. +1.0
    """
    out = img.convert("RGB")
    mode = preset if preset in ALLOWED_FILTERS else "original"

    if mode == "magic":
        # True CamScanner-style Magic Color: hybrid white-balance + luminance normalization,
        # smooth paper white-clip, and selective saturation boost without shifting dark text.
        bg_small = out.resize((max(24, out.width // 18), max(24, out.height // 18)), Image.Resampling.BILINEAR)
        bg = bg_small.filter(ImageFilter.MaxFilter(size=5)).filter(ImageFilter.GaussianBlur(radius=4)).resize(out.size, Image.Resampling.BILINEAR)
        o_bytes = out.tobytes()
        b_bytes = bg.tobytes()
        lum_samples = sorted(
            0.299 * b_bytes[i] + 0.587 * b_bytes[i + 1] + 0.114 * b_bytes[i + 2]
            for i in range(0, len(b_bytes), 3 * max(1, len(b_bytes) // 3000))
        )
        p75 = lum_samples[int(len(lum_samples) * 0.75)] if lum_samples else 220.0
        floor_bg = max(85.0, p75 * 0.55)
        res = bytearray(len(o_bytes))
        for i in range(0, len(o_bytes), 3):
            b_r = b_bytes[i]
            b_g = b_bytes[i + 1]
            b_b = b_bytes[i + 2]
            b_lum = 0.299 * b_r + 0.587 * b_g + 0.114 * b_b
            r = min(255.0, (o_bytes[i] * 255.0) / max(floor_bg, 0.72 * b_r + 0.28 * b_lum))
            g = min(255.0, (o_bytes[i + 1] * 255.0) / max(floor_bg, 0.72 * b_g + 0.28 * b_lum))
            b = min(255.0, (o_bytes[i + 2] * 255.0) / max(floor_bg, 0.72 * b_b + 0.28 * b_lum))

            lum = 0.299 * r + 0.587 * g + 0.114 * b
            sat = max(r, g, b) - min(r, g, b)
            t = (lum - 20.0) / (236.0 - 20.0)
            if t < 0.0:
                t = 0.0
            elif t > 1.0:
                t = 1.0
            lum2 = 255.0 * ((t * t * (3.0 - 2.0 * t)) * 0.35 + t * 0.65)
            sat_boost = 1.24 if sat > 18.0 else 1.0
            rr = lum2 + (r - lum) * sat_boost
            gg = lum2 + (g - lum) * sat_boost
            bb = lum2 + (b - lum) * sat_boost
            if lum > 218.0 and sat < 34.0:
                w_blend = min(1.0, (lum - 218.0) / 22.0)
                s_blend = min(1.0, (34.0 - sat) / 20.0)
                wb = w_blend * s_blend
                rr += (255.0 - rr) * wb
                gg += (255.0 - gg) * wb
                bb += (255.0 - bb) * wb
            res[i] = 0 if rr < 0.0 else (255 if rr > 255.0 else int(round(rr)))
            res[i + 1] = 0 if gg < 0.0 else (255 if gg > 255.0 else int(round(gg)))
            res[i + 2] = 0 if bb < 0.0 else (255 if bb > 255.0 else int(round(bb)))
        out = Image.frombytes("RGB", out.size, bytes(res))
        out = ImageEnhance.Sharpness(out).enhance(1.28)
    elif mode == "document":
        gray = out.convert("L")
        bg_small = gray.resize((max(24, gray.width // 18), max(24, gray.height // 18)), Image.Resampling.BILINEAR)
        bg = bg_small.filter(ImageFilter.MaxFilter(size=5)).filter(ImageFilter.GaussianBlur(radius=4)).resize(gray.size, Image.Resampling.BILINEAR)
        o_b = gray.tobytes()
        b_b = bg.tobytes()
        res = bytearray(len(o_b))
        for i in range(len(o_b)):
            denom = max(90, b_b[i])
            val = int((o_b[i] * 252.0) / denom)
            if val > 234:
                val = 255
            elif val < 0:
                val = 0
            res[i] = val
        clean_l = Image.frombytes("L", gray.size, bytes(res))
        clean_l = ImageEnhance.Contrast(clean_l).enhance(1.18)
        out = clean_l.convert("RGB")
        out = ImageEnhance.Sharpness(out).enhance(1.2)
    elif mode == "grayscale":
        out = ImageOps.autocontrast(out.convert("L"), cutoff=1).convert("RGB")
    elif mode == "bw":
        # Crisp adaptive soft-threshold B&W: morphological illumination normalization + unsharp + histogram ramp
        gray = out.convert("L")
        bg_small = gray.resize((max(24, gray.width // 18), max(24, gray.height // 18)), Image.Resampling.BILINEAR)
        bg = bg_small.filter(ImageFilter.MaxFilter(size=5)).filter(ImageFilter.GaussianBlur(radius=4)).resize(gray.size, Image.Resampling.BILINEAR)
        g_b = gray.tobytes()
        b_b = bg.tobytes()
        b_samples = sorted(b_b[i] for i in range(0, len(b_b), max(1, len(b_b) // 3000)))
        p75 = b_samples[int(len(b_samples) * 0.75)] if b_samples else 220
        floor_bg = max(85.0, p75 * 0.55)
        norm_b = bytearray(len(g_b))
        for i in range(len(g_b)):
            val = int(round((g_b[i] * 255.0) / max(floor_bg, b_b[i])))
            norm_b[i] = 0 if val < 0 else (255 if val > 255 else val)
        norm_img = Image.frombytes("L", gray.size, bytes(norm_b))
        norm_img = ImageEnhance.Sharpness(norm_img).enhance(1.3)
        sn_b = norm_img.tobytes()
        hist = [0] * 256
        for v in sn_b:
            hist[v] += 1
        target85 = int(len(sn_b) * 0.85)
        acc = 0
        p85 = 240
        for hi in range(256):
            acc += hist[hi]
            if acc >= target85:
                p85 = hi
                break
        white_pt = min(230.0, max(185.0, p85 * 0.91))
        black_pt = max(50.0, white_pt - 82.0)
        inv_span = 1.0 / max(1.0, white_pt - black_pt)
        lut = [
            0 if lv <= black_pt else (255 if lv >= white_pt else int(round((((lv - black_pt) * inv_span) ** 1.15) * 255.0)))
            for lv in range(256)
        ]
        res_bw = bytes(lut[v] for v in sn_b)
        out = Image.frombytes("L", gray.size, res_bw).convert("RGB")

    # Apply manual adjustments (-1..+1)
    bri = max(-1.0, min(1.0, float(brightness or 0.0)))
    con = max(-1.0, min(1.0, float(contrast or 0.0)))
    shp = max(-1.0, min(1.0, float(sharpness or 0.0)))
    if abs(bri) > 0.01:
        out = ImageEnhance.Brightness(out).enhance(1.0 + bri * 0.65)
    if abs(con) > 0.01:
        out = ImageEnhance.Contrast(out).enhance(1.0 + con * 0.75)
    if abs(shp) > 0.01:
        out = ImageEnhance.Sharpness(out).enhance(max(0.1, 1.0 + shp * 1.4))
    return out


def _resize_max_dim(img: "Image.Image", max_dim: int) -> "Image.Image":
    w, h = img.size
    longest = max(w, h)
    if longest <= max_dim:
        return img
    scale = float(max_dim) / float(longest)
    return img.resize((max(1, int(round(w * scale))), max(1, int(round(h * scale)))), Image.Resampling.LANCZOS)


def _frame_pdf_page(img: "Image.Image", page_size: str, quality: str) -> "Image.Image":
    if page_size not in PAGE_RATIOS:
        return img
    tw, th = PAGE_RATIOS[page_size]
    if quality == "high":
        tw, th = int(tw * 1.4), int(th * 1.4)
    elif quality == "compact":
        tw, th = int(tw * 0.85), int(th * 0.85)
    # Match sheet orientation to image orientation
    if img.width > img.height:
        tw, th = th, tw
    margin = int(round(min(tw, th) * 0.03))
    box_w = max(1, tw - margin * 2)
    box_h = max(1, th - margin * 2)
    scale = min(box_w / float(img.width), box_h / float(img.height))
    nw = max(1, int(round(img.width * scale)))
    nh = max(1, int(round(img.height * scale)))
    resized = img.resize((nw, nh), Image.Resampling.LANCZOS)
    sheet = Image.new("RGB", (tw, th), (255, 255, 255))
    sheet.paste(resized, ((tw - nw) // 2, (th - nh) // 2))
    return sheet


def _save_atomic_bytes(dest_abs: str, data: bytes) -> None:
    parent = os.path.dirname(dest_abs)
    os.makedirs(parent, exist_ok=True)
    tmp_path = os.path.join(parent, f".__ds_tmp_{uuid.uuid4().hex}")
    try:
        with open(tmp_path, "wb") as fh:
            fh.write(data)
            fh.flush()
            try:
                os.fsync(fh.fileno())
            except OSError:
                pass
        os.replace(tmp_path, dest_abs)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def _run_ocr_on_images(
    images: List["Image.Image"],
    fmt: str,
    lang: str,
) -> Tuple[Optional[bytes], str, bool]:
    """Run Tesseract OCR guarded by Semaphore(1). Returns (searchable_pdf_bytes, text, ocr_used)."""
    cap = _detect_ocr_capabilities()
    if not cap["available"]:
        return None, "", False
    eff_lang = _pick_effective_ocr_lang(lang, cap)
    bin_path = shutil.which("tesseract")
    if not bin_path:
        return None, "", False

    acquired = _OCR_SEM.acquire(timeout=30)
    if not acquired:
        return None, "", False
    try:
        with tempfile.TemporaryDirectory(prefix="myserver_ocr_") as td:
            pdf_parts: List[bytes] = []
            texts: List[str] = []
            for idx, im in enumerate(images):
                img_path = os.path.join(td, f"p{idx}.png")
                im.save(img_path, format="PNG")
                out_base = os.path.join(td, f"out{idx}")
                if fmt == "pdf":
                    subprocess.run(
                        [bin_path, img_path, out_base, "-l", eff_lang, "pdf", "txt"],
                        capture_output=True,
                        timeout=30,
                        check=False,
                    )
                    pdf_file = out_base + ".pdf"
                    txt_file = out_base + ".txt"
                    if os.path.isfile(pdf_file):
                        with open(pdf_file, "rb") as pf:
                            pdf_parts.append(pf.read())
                    if os.path.isfile(txt_file):
                        with open(txt_file, "r", encoding="utf-8", errors="replace") as tf:
                            texts.append(tf.read().strip())
                else:
                    proc = subprocess.run(
                        [bin_path, img_path, "stdout", "-l", eff_lang],
                        capture_output=True,
                        text=True,
                        timeout=25,
                        check=False,
                    )
                    t_out = (proc.stdout or "").strip()
                    if t_out:
                        texts.append(t_out)

            joined_text = "\n\n---\n\n".join([t for t in texts if t]).strip()
            if fmt == "pdf" and len(pdf_parts) == len(images) and pdf_parts:
                if len(pdf_parts) == 1:
                    return pdf_parts[0], joined_text, True
                try:
                    from pypdf import PdfWriter  # type: ignore

                    writer = PdfWriter()
                    for part in pdf_parts:
                        writer.append(io.BytesIO(part))
                    buf = io.BytesIO()
                    writer.write(buf)
                    return buf.getvalue(), joined_text, True
                except Exception as exc:
                    logger.warning("pypdf merge fallback to Pillow PDF: %s", exc)
                    return None, joined_text, bool(joined_text)
            return None, joined_text, bool(joined_text)
    except Exception as exc:
        logger.warning("OCR run failed gracefully: %s", exc)
        return None, "", False
    finally:
        _OCR_SEM.release()


def _load_prefs(uid: int, db_path: Optional[str] = None) -> Dict[str, Any]:
    resolved = db_path or _db_path()
    with get_db(resolved) as conn:
        row = conn.execute(
            "SELECT * FROM doc_scanner_prefs WHERE user_id = ?",
            (uid,),
        ).fetchone()
    if not row:
        return {
            "server_folder": "Scans",
            "default_save_mode": "server",
            "default_format": "pdf",
            "default_page_size": "auto",
            "default_quality": "balanced",
            "default_filter": "magic",
            "ocr_enabled": False,
            "ocr_lang": "ind+eng",
            "updated_at": 0,
        }
    return {
        "server_folder": str(row["server_folder"] or ""),
        "default_save_mode": str(row["default_save_mode"] or "server"),
        "default_format": str(row["default_format"] or "pdf"),
        "default_page_size": str(row["default_page_size"] or "auto"),
        "default_quality": str(row["default_quality"] or "balanced"),
        "default_filter": str(row["default_filter"] or "magic"),
        "ocr_enabled": bool(row["ocr_enabled"]),
        "ocr_lang": str(row["ocr_lang"] or "ind+eng"),
        "updated_at": int(row["updated_at"] or 0),
    }


def _load_history(uid: int, db_path: Optional[str] = None) -> List[Dict[str, Any]]:
    resolved = db_path or _db_path()
    with get_db(resolved) as conn:
        rows = conn.execute(
            "SELECT * FROM doc_scanner_history WHERE user_id = ? ORDER BY created_at DESC LIMIT ?",
            (uid, MAX_HISTORY_PER_USER),
        ).fetchall()
    out: List[Dict[str, Any]] = []
    for r in rows:
        try:
            srv_p = json.loads(r["server_paths_json"] or "[]")
        except Exception:
            srv_p = []
        try:
            loc_p = json.loads(r["local_paths_json"] or "[]")
        except Exception:
            loc_p = []
        out.append({
            "id": str(r["id"]),
            "title": str(r["title"]),
            "format": str(r["format"]),
            "page_count": int(r["page_count"] or 1),
            "save_mode": str(r["save_mode"] or "server"),
            "server_paths": srv_p if isinstance(srv_p, list) else [],
            "local_paths": loc_p if isinstance(loc_p, list) else [],
            "ocr_used": bool(r["ocr_used"]),
            "ocr_text_preview": str(r["ocr_text_preview"] or ""),
            "total_bytes": int(r["total_bytes"] or 0),
            "created_at": int(r["created_at"] or 0),
        })
    return out


class DocScannerPrefsUpdate(BaseModel):
    server_folder: Optional[str] = None
    default_save_mode: Optional[str] = None
    default_format: Optional[str] = None
    default_page_size: Optional[str] = None
    default_quality: Optional[str] = None
    default_filter: Optional[str] = None
    ocr_enabled: Optional[bool] = None
    ocr_lang: Optional[str] = None


class DocScannerImportRequest(BaseModel):
    path: str


@router.get("/config")
def get_doc_scanner_config(current_user: Dict[str, Any] = Depends(get_current_user)):
    init_doc_scanner_tables()
    uid, _uname, _allowed, _is_admin = _caller_acl(current_user)
    return {
        "status": "ok",
        "prefs": _load_prefs(uid),
        "history": _load_history(uid),
        "ocr": _detect_ocr_capabilities(),
        "max_pages": MAX_PAGES,
    }


@router.post("/ocr/install")
def install_doc_scanner_ocr(current_user: Dict[str, Any] = Depends(get_current_user)):
    _uid, _uname, _allowed, is_admin = _caller_acl(current_user)
    if not is_admin:
        raise HTTPException(status_code=403, detail="Hanya admin yang dapat menginstal mesin OCR.")
    cap = _ensure_ocr_runtime_installed(force_retry=True)
    return {
        "status": "ok" if cap.get("available") else "error",
        "ocr": cap,
        "install_status": _OCR_INSTALL_STATUS,
        "error": _OCR_INSTALL_ERROR,
    }


@router.put("/config")
def update_doc_scanner_config(
    req: DocScannerPrefsUpdate,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    init_doc_scanner_tables()
    uid, uname, allowed, is_admin = _caller_acl(current_user)
    cur = _load_prefs(uid)

    if req.server_folder is not None:
        canon_rel, _ = _validate_server_folder(req.server_folder, uname, allowed, is_admin)
        cur["server_folder"] = canon_rel
    if req.default_save_mode in ALLOWED_SAVE_MODES:
        cur["default_save_mode"] = req.default_save_mode
    if req.default_format in ALLOWED_FORMATS:
        cur["default_format"] = req.default_format
    if req.default_page_size in ALLOWED_PAGE_SIZES:
        cur["default_page_size"] = req.default_page_size
    if req.default_quality in ALLOWED_QUALITIES:
        cur["default_quality"] = req.default_quality
    if req.default_filter in ALLOWED_FILTERS:
        cur["default_filter"] = req.default_filter
    if req.ocr_enabled is not None:
        cur["ocr_enabled"] = bool(req.ocr_enabled)
    if req.ocr_lang in ALLOWED_OCR_LANGS:
        cur["ocr_lang"] = req.ocr_lang
    now_ms = int(time.time() * 1000)
    cur["updated_at"] = now_ms

    with get_db(_db_path()) as conn:
        conn.execute(
            """
            INSERT INTO doc_scanner_prefs (
                user_id, server_folder, default_save_mode, default_format,
                default_page_size, default_quality, default_filter,
                ocr_enabled, ocr_lang, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                server_folder = excluded.server_folder,
                default_save_mode = excluded.default_save_mode,
                default_format = excluded.default_format,
                default_page_size = excluded.default_page_size,
                default_quality = excluded.default_quality,
                default_filter = excluded.default_filter,
                ocr_enabled = excluded.ocr_enabled,
                ocr_lang = excluded.ocr_lang,
                updated_at = excluded.updated_at
            """,
            (
                uid,
                cur["server_folder"],
                cur["default_save_mode"],
                cur["default_format"],
                cur["default_page_size"],
                cur["default_quality"],
                cur["default_filter"],
                1 if cur["ocr_enabled"] else 0,
                cur["ocr_lang"],
                now_ms,
            ),
        )
    return {"status": "ok", "prefs": cur}


@router.delete("/history")
def clear_doc_scanner_history(current_user: Dict[str, Any] = Depends(get_current_user)):
    init_doc_scanner_tables()
    uid, _uname, _allowed, _is_admin = _caller_acl(current_user)
    with get_db(_db_path()) as conn:
        conn.execute("DELETE FROM doc_scanner_history WHERE user_id = ?", (uid,))
    return {"status": "ok", "history": []}


@router.delete("/history/{item_id}")
def delete_doc_scanner_history_item(
    item_id: str,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    init_doc_scanner_tables()
    uid, _uname, _allowed, _is_admin = _caller_acl(current_user)
    with get_db(_db_path()) as conn:
        conn.execute("DELETE FROM doc_scanner_history WHERE user_id = ? AND id = ?", (uid, str(item_id)))
    return {"status": "ok", "history": _load_history(uid)}


@router.post("/import-server-image")
def import_server_image(
    req: DocScannerImportRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    if Image is None:
        raise HTTPException(status_code=500, detail="Pillow is not available on this server.")
    _uid, uname, allowed, is_admin = _caller_acl(current_user)
    root = _storage_dir()
    canon_rel, abs_path = resolve_safe_storage_target(root, req.path)
    if not canon_rel or is_storage_path_forbidden(canon_rel, uname, allowed, is_admin=is_admin):
        raise HTTPException(status_code=403, detail="Tidak diizinkan mengakses berkas ini.")
    if not os.path.isfile(abs_path):
        raise HTTPException(status_code=404, detail="Berkas gambar tidak ditemukan.")
    try:
        with Image.open(abs_path) as raw:
            img = ImageOps.exif_transpose(raw).convert("RGB")
            orig_w, orig_h = img.size
            preview = _resize_max_dim(img, 1800)
            buf = io.BytesIO()
            preview.save(buf, format="JPEG", quality=88, optimize=True)
            b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return {
            "status": "ok",
            "path": canon_rel,
            "name": os.path.basename(abs_path),
            "width": orig_w,
            "height": orig_h,
            "data_url": f"data:image/jpeg;base64,{b64}",
        }
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"Gagal membaca gambar: {exc}")


def _record_history_item(
    uid: int,
    title: str,
    fmt: str,
    page_count: int,
    save_mode: str,
    server_paths: List[str],
    local_paths: List[str],
    ocr_used: bool,
    ocr_text: str,
    total_bytes: int,
    db_path: Optional[str] = None,
) -> Dict[str, Any]:
    resolved = db_path or _db_path()
    item_id = f"ds_{uuid.uuid4().hex[:12]}"
    now_ms = int(time.time() * 1000)
    preview_txt = str(ocr_text or "")[:1200]
    with get_db(resolved) as conn:
        conn.execute(
            """
            INSERT INTO doc_scanner_history (
                id, user_id, title, format, page_count, save_mode,
                server_paths_json, local_paths_json, ocr_used, ocr_text_preview,
                total_bytes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                item_id,
                uid,
                title,
                fmt,
                int(page_count),
                save_mode,
                json.dumps(server_paths),
                json.dumps(local_paths),
                1 if ocr_used else 0,
                preview_txt,
                int(total_bytes),
                now_ms,
            ),
        )
        stale = conn.execute(
            """
            SELECT id FROM doc_scanner_history
            WHERE user_id = ?
            ORDER BY created_at DESC
            LIMIT -1 OFFSET ?
            """,
            (uid, MAX_HISTORY_PER_USER),
        ).fetchall()
        for r in stale:
            conn.execute("DELETE FROM doc_scanner_history WHERE id = ?", (r["id"],))
    return {
        "id": item_id,
        "title": title,
        "format": fmt,
        "page_count": int(page_count),
        "save_mode": save_mode,
        "server_paths": server_paths,
        "local_paths": local_paths,
        "ocr_used": bool(ocr_used),
        "ocr_text_preview": preview_txt,
        "total_bytes": int(total_bytes),
        "created_at": now_ms,
    }


def process_scan_pages(
    raw_pages: List[bytes],
    page_specs: List[Dict[str, Any]],
    fmt: str,
    page_size: str,
    quality: str,
    ocr_enabled: bool,
    ocr_lang: str,
) -> Tuple[List[Tuple[str, bytes, str]], bool, str, str]:
    """
    Pure rendering helper usable by both the HTTP endpoint and unit tests.
    Returns ([(ext, data_bytes, mime), ...], ocr_used, ocr_text, ocr_note).
    """
    if Image is None:
        raise RuntimeError("Pillow is not installed")
    max_dim, jpeg_q = QUALITY_SPECS.get(quality, QUALITY_SPECS["balanced"])
    rendered: List["Image.Image"] = []
    for idx, raw_bytes in enumerate(raw_pages):
        spec = page_specs[idx] if idx < len(page_specs) and isinstance(page_specs[idx], dict) else {}
        with Image.open(io.BytesIO(raw_bytes)) as src:
            img = ImageOps.exif_transpose(src).convert("RGB")
            quad = _norm_quad_valid(spec.get("quad"))
            img = _apply_perspective_crop(img, quad)
            rot = int(spec.get("rotation") or 0) % 360
            if rot in (90, 180, 270):
                # Clockwise rotation matches CSS/UI rotate(deg)
                img = img.rotate(-rot, expand=True)
            img = _resize_max_dim(img, max_dim)
            img = _apply_doc_filter(
                img,
                str(spec.get("filter") or "original"),
                float(spec.get("brightness") or 0.0),
                float(spec.get("contrast") or 0.0),
                float(spec.get("sharpness") or 0.0),
            )
            if fmt == "pdf":
                img = _frame_pdf_page(img, page_size, quality)
            rendered.append(img)

    ocr_used = False
    ocr_text = ""
    ocr_note = ""
    searchable_pdf: Optional[bytes] = None
    if ocr_enabled:
        cap = _detect_ocr_capabilities()
        if not cap["available"]:
            cap = _ensure_ocr_runtime_installed()
        if not cap["available"]:
            ocr_note = "OCR engine could not be auto-installed on this host. Please rebuild/update the Docker container or install tesseract-ocr."
        else:
            searchable_pdf, ocr_text, ocr_used = _run_ocr_on_images(rendered, fmt, ocr_lang)
            if not ocr_used and not ocr_note:
                ocr_note = "OCR completed with no text detected."

    outputs: List[Tuple[str, bytes, str]] = []
    if fmt == "pdf":
        if searchable_pdf:
            outputs.append(("pdf", searchable_pdf, "application/pdf"))
        else:
            buf = io.BytesIO()
            if len(rendered) == 1:
                rendered[0].save(buf, format="PDF", resolution=150.0, quality=jpeg_q)
            else:
                rendered[0].save(
                    buf,
                    format="PDF",
                    save_all=True,
                    append_images=rendered[1:],
                    resolution=150.0,
                    quality=jpeg_q,
                )
            outputs.append(("pdf", buf.getvalue(), "application/pdf"))
    elif fmt == "png":
        for im in rendered:
            buf = io.BytesIO()
            im.save(buf, format="PNG", optimize=True)
            outputs.append(("png", buf.getvalue(), "image/png"))
    else:
        for im in rendered:
            buf = io.BytesIO()
            im.save(buf, format="JPEG", quality=jpeg_q, optimize=True)
            outputs.append(("jpg", buf.getvalue(), "image/jpeg"))

    return outputs, ocr_used, ocr_text, ocr_note


@router.post("/export")
async def export_scanned_document(
    meta_json: str = Form(...),
    pages: List[UploadFile] = File(...),
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    init_doc_scanner_tables()
    uid, uname, allowed, is_admin = _caller_acl(current_user)
    if not pages or len(pages) > MAX_PAGES:
        raise HTTPException(status_code=400, detail=f"Jumlah halaman harus 1 hingga {MAX_PAGES}.")
    try:
        meta = json.loads(meta_json)
    except Exception:
        raise HTTPException(status_code=400, detail="Metadata ekspor tidak valid.")

    base_name = _sanitize_doc_name(meta.get("filename") or "")
    fmt = str(meta.get("format") or "pdf").lower()
    if fmt not in ALLOWED_FORMATS:
        fmt = "pdf"
    page_size = str(meta.get("page_size") or "auto").lower()
    if page_size not in ALLOWED_PAGE_SIZES:
        page_size = "auto"
    quality = str(meta.get("quality") or "balanced").lower()
    if quality not in ALLOWED_QUALITIES:
        quality = "balanced"
    save_mode = str(meta.get("save_mode") or "server").lower()
    if save_mode not in ALLOWED_SAVE_MODES:
        save_mode = "server"
    ocr_enabled = bool(meta.get("ocr_enabled"))
    ocr_lang = str(meta.get("ocr_lang") or "ind+eng").lower()
    if ocr_lang not in ALLOWED_OCR_LANGS:
        ocr_lang = "ind+eng"
    page_specs = meta.get("pages") if isinstance(meta.get("pages"), list) else []

    server_folder_rel = ""
    server_folder_abs = ""
    if save_mode in ("server", "both"):
        raw_srv_folder = meta.get("server_folder")
        if raw_srv_folder is None:
            raw_srv_folder = _load_prefs(uid).get("server_folder") or "Scans"
        server_folder_rel, server_folder_abs = _validate_server_folder(str(raw_srv_folder), uname, allowed, is_admin)

    raw_bytes_list: List[bytes] = []
    for up in pages:
        chunks: List[bytes] = []
        total_read = 0
        while True:
            read_lim = min(64 * 1024, (MAX_UPLOAD_BYTES_PER_PAGE + 1) - total_read)
            chunk = await up.read(read_lim)
            if not chunk:
                break
            total_read += len(chunk)
            if total_read > MAX_UPLOAD_BYTES_PER_PAGE:
                raise HTTPException(status_code=400, detail="Ukuran berkas halaman tidak valid (maks 25 MB).")
            chunks.append(chunk)
        data = b"".join(chunks)
        if not data:
            raise HTTPException(status_code=400, detail="Ukuran berkas halaman tidak valid (maks 25 MB).")
        raw_bytes_list.append(data)

    try:
        outputs, ocr_used, ocr_text, ocr_note = await asyncio.to_thread(
            process_scan_pages,
            raw_bytes_list,
            page_specs,
            fmt=fmt,
            page_size=page_size,
            quality=quality,
            ocr_enabled=ocr_enabled,
            ocr_lang=ocr_lang,
        )
    except Exception as exc:
        logger.exception("Document scan render failed")
        raise HTTPException(status_code=400, detail=f"Gagal memproses dokumen: {exc}")

    saved_server_paths: List[str] = []
    download_files: List[Dict[str, Any]] = []
    total_bytes = 0
    multi = len(outputs) > 1
    root = os.path.realpath(_storage_dir())

    for idx, (ext, blob, mime) in enumerate(outputs, start=1):
        fname = f"{base_name}_{idx:02d}.{ext}" if multi else f"{base_name}.{ext}"
        total_bytes += len(blob)
        if save_mode in ("server", "both"):
            os.makedirs(server_folder_abs, exist_ok=True)
            final_name, dest_abs, _ = resolve_non_colliding_target(server_folder_abs, fname, is_dir=False)
            _save_atomic_bytes(dest_abs, blob)
            rel_saved = os.path.relpath(os.path.realpath(dest_abs), root).replace("\\", "/")
            saved_server_paths.append(rel_saved)
            fname = final_name
        if save_mode in ("local", "both"):
            download_files.append({
                "name": fname,
                "mime": mime,
                "size": len(blob),
                "base64": base64.b64encode(blob).decode("ascii"),
            })

    if saved_server_paths:
        try:
            from app.routers.storage import invalidate_disk_usage_cache
            invalidate_disk_usage_cache(server_folder_abs)
        except Exception:
            pass

    hist_item = _record_history_item(
        uid=uid,
        title=base_name,
        fmt=fmt,
        page_count=len(raw_bytes_list),
        save_mode=save_mode,
        server_paths=saved_server_paths,
        local_paths=[d["name"] for d in download_files] if save_mode == "local" else [],
        ocr_used=ocr_used,
        ocr_text=ocr_text,
        total_bytes=total_bytes,
    )

    return {
        "status": "ok",
        "title": base_name,
        "format": fmt,
        "page_count": len(raw_bytes_list),
        "save_mode": save_mode,
        "server_folder": server_folder_rel,
        "saved_server_paths": saved_server_paths,
        "download_files": download_files,
        "total_bytes": total_bytes,
        "ocr_used": ocr_used,
        "ocr_text": ocr_text,
        "ocr_note": ocr_note,
        "history_item": hist_item,
    }
