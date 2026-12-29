"""
Multi-Provider Automatic Synced Lyrics Router for My-Server Music Player.
Supports local embedded tags, sidecar .lrc files, SQLite cache (+ negative cache),
per-track timing offset, and parallel public provider lookup via httpx.
"""

from __future__ import annotations

import base64
import difflib
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Any, Dict, List, Optional, Tuple

from app.auth import HTTPException, get_current_user, status, verify_active_jwt_user
from app.config import DB_PATH, STORAGE_DIR
from app.database import get_db
from app.models import BaseModel, Field

try:
    import httpx
except ImportError:
    httpx = None

try:
    from fastapi import APIRouter, Depends
except ImportError:
    Depends = lambda fn=None: fn

    class APIRouter:
        def __init__(self, **kw): pass
        def get(self, *a, **kw): return lambda f: f
        def post(self, *a, **kw): return lambda f: f
        def put(self, *a, **kw): return lambda f: f
        def delete(self, *a, **kw): return lambda f: f


router = APIRouter(prefix="/api/v1/lyrics", tags=["lyrics"])

_ROMAN_INSTALL_LOCK = threading.Lock()
_ROMAN_INSTALL_ATTEMPTED = False
_KAKASI_INSTANCE = None
_KAKASI_LOAD_ATTEMPTED = False
_PYPINYIN_MOD = None
_PYPINYIN_LOAD_ATTEMPTED = False
_ANYASCII_FN = None
_ANYASCII_LOAD_ATTEMPTED = False

_HAS_KANA_RE = re.compile(r"[\u3040-\u30FF]")
_HAS_CJK_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF]")
_HAS_HANGUL_RE = re.compile(r"[\uAC00-\uD7A3]")
_HAS_CYRILLIC_RE = re.compile(r"[\u0400-\u04FF]")
_HAS_NON_LATIN_LETTER_RE = re.compile(
    r"[\u0370-\u03FF\u0400-\u052F\u0590-\u06FF\u0900-\u0E7F\u10A0-\u10FF\u3040-\u30FF\u3400-\u4DBF\u4E00-\u9FFF\uAC00-\uD7A3]"
)
_LRC_LEADING_TS_RE = re.compile(r"^((?:\[\d{1,3}:\d{2}(?:[.:]\d{1,3})?\])+)(.*)$")
_LRC_META_RE = re.compile(r"^\[(?:ar|ti|al|au|by|length|re|ve|id|offset):", re.IGNORECASE)
_CJK_RUN_RE = re.compile(r"[\u3400-\u4DBF\u4E00-\u9FFF]+")

_HG_L = ("g", "kk", "n", "d", "tt", "r", "m", "b", "pp", "s", "ss", "", "j", "jj", "ch", "k", "t", "p", "h")
_HG_V = ("a", "ae", "ya", "yae", "eo", "e", "yeo", "ye", "o", "wa", "wae", "oe", "yo", "u", "wo", "we", "wi", "yu", "eu", "ui", "i")
_HG_T = ("", "k", "k", "ks", "n", "nj", "nh", "d", "l", "lg", "lm", "lb", "ls", "lt", "lp", "lh", "m", "b", "bs", "s", "ss", "ng", "j", "ch", "k", "t", "p", "h")

_CYR_MAP = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "zh",
    "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o",
    "п": "p", "р": "r", "с": "s", "т": "t", "у": "u", "ф": "f", "х": "kh", "ц": "ts",
    "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu",
    "я": "ya", "і": "i", "ї": "yi", "є": "ye", "ґ": "g", "ў": "u",
    "ђ": "dj", "ј": "j", "љ": "lj", "њ": "nj", "ћ": "c", "џ": "dz", "ѕ": "dz",
}


def _ensure_romanizer_packages_bg() -> None:
    """Install paket romanisasi ringan di latar belakang untuk container OTA lama."""
    global _ROMAN_INSTALL_ATTEMPTED
    with _ROMAN_INSTALL_LOCK:
        if _ROMAN_INSTALL_ATTEMPTED:
            return
        _ROMAN_INSTALL_ATTEMPTED = True

    def _worker() -> None:
        global _KAKASI_LOAD_ATTEMPTED, _PYPINYIN_LOAD_ATTEMPTED, _ANYASCII_LOAD_ATTEMPTED
        missing: List[str] = []
        for mod_name, pkg_spec in (
            ("pykakasi", "pykakasi>=2.3.0"),
            ("pypinyin", "pypinyin>=0.51.0"),
            ("anyascii", "anyascii>=0.3.2"),
        ):
            try:
                __import__(mod_name)
            except ImportError:
                missing.append(pkg_spec)
        if not missing:
            return
        try:
            subprocess.run(
                [sys.executable, "-m", "pip", "install", "--no-cache-dir", "--quiet", *missing],
                check=False,
                timeout=120,
            )
            _KAKASI_LOAD_ATTEMPTED = False
            _PYPINYIN_LOAD_ATTEMPTED = False
            _ANYASCII_LOAD_ATTEMPTED = False
        except Exception:
            pass

    threading.Thread(target=_worker, name="lyrics-roman-installer", daemon=True).start()


def _get_kakasi():
    global _KAKASI_INSTANCE, _KAKASI_LOAD_ATTEMPTED
    if _KAKASI_LOAD_ATTEMPTED:
        return _KAKASI_INSTANCE
    _KAKASI_LOAD_ATTEMPTED = True
    try:
        import pykakasi
        _KAKASI_INSTANCE = pykakasi.kakasi()
    except Exception:
        _KAKASI_INSTANCE = None
        _ensure_romanizer_packages_bg()
    return _KAKASI_INSTANCE


def _get_pypinyin():
    global _PYPINYIN_MOD, _PYPINYIN_LOAD_ATTEMPTED
    if _PYPINYIN_LOAD_ATTEMPTED:
        return _PYPINYIN_MOD
    _PYPINYIN_LOAD_ATTEMPTED = True
    try:
        import pypinyin
        _PYPINYIN_MOD = pypinyin
    except Exception:
        _PYPINYIN_MOD = None
        _ensure_romanizer_packages_bg()
    return _PYPINYIN_MOD


def _get_anyascii():
    global _ANYASCII_FN, _ANYASCII_LOAD_ATTEMPTED
    if _ANYASCII_LOAD_ATTEMPTED:
        return _ANYASCII_FN
    _ANYASCII_LOAD_ATTEMPTED = True
    try:
        from anyascii import anyascii
        _ANYASCII_FN = anyascii
    except Exception:
        _ANYASCII_FN = None
        _ensure_romanizer_packages_bg()
    return _ANYASCII_FN


def _romanize_hangul(text: str) -> str:
    out: List[str] = []
    for ch in text:
        code = ord(ch)
        if 0xAC00 <= code <= 0xD7A3:
            idx = code - 0xAC00
            l = idx // 588
            v = (idx % 588) // 28
            t = idx % 28
            out.append(_HG_L[l] + _HG_V[v] + _HG_T[t])
        else:
            out.append(ch)
    return "".join(out)


def _romanize_cyrillic(text: str) -> str:
    out: List[str] = []
    for ch in text:
        low = ch.lower()
        tr = _CYR_MAP.get(low)
        if tr is not None:
            if ch != low and tr:
                out.append(tr[0].upper() + tr[1:])
            else:
                out.append(tr)
        else:
            out.append(ch)
    return "".join(out)


def _romanize_japanese(text: str) -> str:
    kks = _get_kakasi()
    if kks is None:
        return ""
    try:
        parts = kks.convert(text)
    except Exception:
        return ""
    tokens: List[str] = []
    for p in parts:
        orig = str(p.get("orig") or "")
        hep = str(p.get("hepburn") or "")
        tok = hep if hep else orig
        if not tok:
            continue
        if not tokens:
            tokens.append(tok)
        elif tok[0] in " ,.!?;:)]}」』】）〉》…・'" or tokens[-1][-1] in " ([{「『【（〈《":
            tokens[-1] += tok
        elif _HAS_KANA_RE.search(orig) or _HAS_CJK_RE.search(orig):
            tokens.append(tok)
        else:
            tokens.append(tok)
    joined = " ".join(t.strip() for t in tokens if t.strip())
    joined = re.sub(r"\s+([,.!?;:)\]」』】）〉》])", r"\1", joined)
    joined = re.sub(r"([(\[「『【（〈《])\s+", r"\1", joined)
    joined = re.sub(r"\s+", " ", joined).strip()
    return joined


def _romanize_mandarin(text: str) -> str:
    pp = _get_pypinyin()
    if pp is None:
        return ""
    try:
        style = pp.Style.NORMAL

        def _repl(m: re.Match) -> str:
            seg = m.group(0)
            pinyins = pp.lazy_pinyin(seg, style=style)
            return " " + " ".join(x for x in pinyins if x) + " "

        joined = _CJK_RUN_RE.sub(_repl, text)
        joined = re.sub(r"\s+([,.!?;:)\]」』】）〉》])", r"\1", joined)
        joined = re.sub(r"([(\[「『【（〈《])\s+", r"\1", joined)
        joined = re.sub(r"\s+", " ", joined).strip()
        return joined
    except Exception:
        return ""


def _romanize_line_body(text: str, doc_is_japanese: bool) -> str:
    s = str(text or "").strip()
    if not s or not _HAS_NON_LATIN_LETTER_RE.search(s):
        return ""
    cur = s
    if _HAS_KANA_RE.search(cur) or (_HAS_CJK_RE.search(cur) and doc_is_japanese):
        jp = _romanize_japanese(cur)
        if not jp:
            return ""
        cur = jp
    elif _HAS_CJK_RE.search(cur):
        zh = _romanize_mandarin(cur)
        if not zh:
            return ""
        cur = zh
    if _HAS_HANGUL_RE.search(cur):
        cur = _romanize_hangul(cur)
    if _HAS_CYRILLIC_RE.search(cur):
        cur = _romanize_cyrillic(cur)
    if _HAS_NON_LATIN_LETTER_RE.search(cur):
        aa = _get_anyascii()
        if aa is not None:
            try:
                cur = aa(cur)
            except Exception:
                pass
    cur = re.sub(r"\s+", " ", cur).strip()
    if not cur or cur.lower() == s.lower():
        return ""
    if _HAS_CJK_RE.search(cur) or _HAS_KANA_RE.search(cur) or _HAS_HANGUL_RE.search(cur) or _HAS_CYRILLIC_RE.search(cur):
        return ""
    return cur


def _romanize_lyrics_text(lyrics_text: str) -> str:
    raw = str(lyrics_text or "")
    if not raw or not _HAS_NON_LATIN_LETTER_RE.search(raw):
        return ""
    doc_is_japanese = bool(_HAS_KANA_RE.search(raw))
    out_lines: List[str] = []
    any_rom = False
    for line in raw.splitlines():
        trimmed = line.strip()
        if not trimmed or _LRC_META_RE.match(trimmed):
            out_lines.append("")
            continue
        m = _LRC_LEADING_TS_RE.match(trimmed)
        if m:
            ts_prefix, body = m.group(1), m.group(2)
            rom_body = _romanize_line_body(body, doc_is_japanese)
            if rom_body:
                any_rom = True
            out_lines.append(f"{ts_prefix}{rom_body}" if rom_body else f"{ts_prefix}")
        else:
            rom_body = _romanize_line_body(trimmed, doc_is_japanese)
            if rom_body:
                any_rom = True
            out_lines.append(rom_body)
    return "\n".join(out_lines) if any_rom else ""


def _ensure_roman_text(lyrics_text: str, existing_roman: str = "") -> str:
    ex = str(existing_roman or "").strip()
    if ex and not _HAS_CJK_RE.search(ex) and not _HAS_KANA_RE.search(ex):
        return ex
    return _romanize_lyrics_text(lyrics_text)


def _backfill_cached_roman(db_path: str, track_key: str, provider: str, roman_text: str) -> None:
    if not track_key or not provider or not roman_text:
        return
    try:
        with get_db(db_path) as conn:
            conn.execute(
                "UPDATE music_lyrics_cache SET roman_text = ? WHERE track_key = ? AND provider = ?",
                (roman_text, track_key, provider),
            )
            conn.commit()
    except Exception:
        pass

_LYRICS_DB_LOCK = threading.Lock()
_LYRICS_DB_READY: set = set()
_MAX_HTTP_BYTES = 256 * 1024
_DEFAULT_TIMEOUT = 5.0
_CACHE_TTL_FOUND_MS = 90 * 24 * 3600 * 1000
_CACHE_TTL_MISS_MS = 14 * 24 * 3600 * 1000
_USER_AGENT = "MyServerMusic/1.0 (+https://github.com/Gibranibang/My-Server-Backend)"

PROVIDER_SPECS: List[Dict[str, Any]] = [
    {"id": "lrclib", "name": "LRCLIB", "desc": "Open synced .lrc database", "default": True, "requires_token": False},
    {"id": "lyricsplus", "name": "LyricsPlus", "desc": "Multi-source aggregator (Apple/Spotify/MXM)", "default": True, "requires_token": False},
    {"id": "lrc_red", "name": "lrc.red", "desc": "Community TTML & synced lyrics", "default": True, "requires_token": False},
    {"id": "betterlyrics", "name": "BetterLyrics", "desc": "Time-synced TTML/LRC API", "default": True, "requires_token": False},
    {"id": "unison", "name": "Unison", "desc": "Crowdsourced BetterLyrics database", "default": True, "requires_token": False},
    {"id": "kugou", "name": "KuGou", "desc": "Asian, Anime & Game OST synced .lrc", "default": True, "requires_token": False},
    {"id": "netease", "name": "NetEase", "desc": "J-Pop, K-Pop, C-Pop & OST synced .lrc", "default": True, "requires_token": False},
    {"id": "lyrics_ovh", "name": "Lyrics.ovh", "desc": "Plain text fallback", "default": True, "requires_token": False},
    {"id": "genius", "name": "Genius", "desc": "Optional search (requires API token)", "default": False, "requires_token": True},
]

_PROVIDER_ID_SET = {p["id"] for p in PROVIDER_SPECS}
_DEFAULT_ENABLED_PROVIDERS = [p["id"] for p in PROVIDER_SPECS if p["default"]]

_LYRICSPLUS_MIRRORS = (
    "https://lyricsplus.binimum.org",
    "https://lyricsplus.atomix.one",
    "https://lyricsplus-seven.vercel.app",
    "https://lyricsplus.prjktla.workers.dev",
)

_UNISON_MIRRORS = (
    "https://unison.betterlyrics.org",
    "https://unison.boidu.dev",
)

_LRC_LINE_RE = re.compile(r"\[(\d{1,3}):(\d{2})(?:[.:](\d{1,3}))?\]")
_NOISE_RE = re.compile(
    r"(\(\s*\d{2,3}\s*k(?:bps)?\s*\)|\[\s*\d{2,3}\s*k(?:bps)?\s*\]|"
    r"\(\s*(?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?|visualizer|mv)|lyric(?:s)?|audio|hd|hq|4k|remaster(?:ed)?|explicit|clean|ver\.?|version)\s*\)|"
    r"\[\s*(?:official\s*(?:music\s*)?(?:video|audio|lyric(?:s)?|visualizer|mv)|lyric(?:s)?|audio|hd|hq|4k|mv)\s*\])",
    re.IGNORECASE,
)
_FEAT_RE = re.compile(r"\s*(?:\(|\[)?(?:feat\.?|ft\.?|featuring)\s+[^)\]]+(?:\)|\])?", re.IGNORECASE)


class LyricsLookupRequest(BaseModel):
    track_key: str = ""
    path: str = ""
    title: str = ""
    artist: str = ""
    album: str = ""
    duration: float = 0.0
    query: str = ""
    force: bool = False
    save_lrc: Optional[bool] = None
    enabled_providers: Optional[List[str]] = None


class LyricsSelectRequest(BaseModel):
    track_key: str = ""
    path: str = ""
    provider: str = ""
    save_lrc: Optional[bool] = None


class LyricsTimingRequest(BaseModel):
    track_key: str = ""
    offset_ms: int = 0


class LyricsConfigUpdateRequest(BaseModel):
    auto_fetch: Optional[bool] = None
    save_lrc_sidecar: Optional[bool] = None
    enabled_providers: Optional[List[str]] = None
    genius_token: Optional[str] = None
    clear_genius_token: bool = False


class LyricsClearCacheRequest(BaseModel):
    track_key: str = ""


def _db_path() -> str:
    return str(DB_PATH)


def _storage_dir() -> str:
    return str(STORAGE_DIR)


def _ensure_lyrics_tables(db_path: str) -> None:
    if db_path in _LYRICS_DB_READY:
        return
    with _LYRICS_DB_LOCK:
        if db_path in _LYRICS_DB_READY:
            return
        with get_db(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_lyrics_cache (
                    track_key TEXT NOT NULL,
                    provider TEXT NOT NULL,
                    query_text TEXT NOT NULL DEFAULT '',
                    status TEXT NOT NULL DEFAULT 'not_found',
                    is_synced INTEGER NOT NULL DEFAULT 0,
                    lrc_text TEXT NOT NULL DEFAULT '',
                    plain_text TEXT NOT NULL DEFAULT '',
                    matched_title TEXT NOT NULL DEFAULT '',
                    matched_artist TEXT NOT NULL DEFAULT '',
                    matched_duration REAL NOT NULL DEFAULT 0,
                    roman_text TEXT NOT NULL DEFAULT '',
                    is_selected INTEGER NOT NULL DEFAULT 0,
                    is_manual INTEGER NOT NULL DEFAULT 0,
                    fetched_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    PRIMARY KEY (track_key, provider)
                )
                """
            )
            cols = {str(r[1]).lower() for r in conn.execute("PRAGMA table_info(music_lyrics_cache)").fetchall()}
            if "roman_text" not in cols:
                conn.execute("ALTER TABLE music_lyrics_cache ADD COLUMN roman_text TEXT NOT NULL DEFAULT ''")
            if "is_manual" not in cols:
                conn.execute("ALTER TABLE music_lyrics_cache ADD COLUMN is_manual INTEGER NOT NULL DEFAULT 0")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_lyrics_timing (
                    track_key TEXT PRIMARY KEY,
                    offset_ms INTEGER NOT NULL DEFAULT 0,
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS music_lyrics_prefs (
                    user_id INTEGER PRIMARY KEY,
                    auto_fetch INTEGER NOT NULL DEFAULT 1,
                    save_lrc_sidecar INTEGER NOT NULL DEFAULT 0,
                    enabled_providers TEXT NOT NULL DEFAULT '[]',
                    genius_token TEXT NOT NULL DEFAULT '',
                    updated_at INTEGER NOT NULL
                )
                """
            )
            conn.commit()
        _LYRICS_DB_READY.add(db_path)


def _clean_text(val: Any, max_len: int = 240) -> str:
    s = str(val or "").replace("\x00", " ").strip()
    return s[:max_len].strip() if len(s) > max_len else s


def _clean_query_piece(val: str) -> str:
    s = str(val or "").replace("_", " ")
    s = re.sub(r"\.(?:mp3|flac|m4a|m4b|ogg|oga|opus|wav|wma|aac|aiff|aif)$", "", s, flags=re.IGNORECASE)
    s = _NOISE_RE.sub(" ", s)
    s = _FEAT_RE.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" -·|")
    return s


def _build_default_query(title: str, artist: str) -> str:
    ct = _clean_query_piece(title)
    ca = _clean_query_piece(artist)
    if ca and ca.lower() in ("unknown artist", "server storage", "phone storage", "all music"):
        ca = ""
    if ca and ct and ca.lower() not in ct.lower():
        return f"{ca} {ct}".strip()
    return (ct or ca).strip()


def _sim(a: str, b: str) -> float:
    aa = _clean_query_piece(a).lower()
    bb = _clean_query_piece(b).lower()
    if not aa or not bb:
        return 0.0
    if aa == bb:
        return 1.0
    if aa in bb or bb in aa:
        return 0.85
    return difflib.SequenceMatcher(None, aa, bb).ratio()


def _score_candidate(
    title: str,
    artist: str,
    duration: float,
    cand_title: str,
    cand_artist: str,
    cand_duration: float,
    is_synced: bool,
) -> float:
    sc = _sim(title, cand_title) * 0.50 + _sim(artist, cand_artist) * 0.30
    if duration > 0 and cand_duration > 0:
        diff = abs(duration - cand_duration)
        if diff <= 3:
            sc += 0.20
        elif diff <= 8:
            sc += 0.12
        elif diff <= 20:
            sc += 0.03
        else:
            sc -= 0.12
    else:
        sc += 0.05
    if is_synced:
        sc += 0.15
    return sc


def _is_lrc_synced(text: str) -> bool:
    if not text:
        return False
    return bool(_LRC_LINE_RE.search(text))


def _fmt_lrc_ts(ms: int) -> str:
    safe = max(0, int(ms))
    m = safe // 60000
    s = (safe % 60000) // 1000
    cs = (safe % 1000) // 10
    return f"[{m:02d}:{s:02d}.{cs:02d}]"


def _parse_ttml_time_ms(val: str) -> Optional[int]:
    s = str(val or "").strip()
    if not s:
        return None
    if s.endswith("ms"):
        try:
            return int(round(float(s[:-2])))
        except Exception:
            return None
    if s.endswith("s"):
        try:
            return int(round(float(s[:-1]) * 1000.0))
        except Exception:
            return None
    parts = s.split(":")
    try:
        if len(parts) == 3:
            return int(round((int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])) * 1000.0))
        if len(parts) == 2:
            return int(round((int(parts[0]) * 60 + float(parts[1])) * 1000.0))
        return int(round(float(s) * 1000.0))
    except Exception:
        return None


def _ttml_to_lrc(xml_text: str) -> Tuple[str, bool]:
    raw = str(xml_text or "").strip()
    if not raw or "<" not in raw:
        return "", False
    low = raw.lower()
    if "<!doctype" in low or "<!entity" in low:
        return "", False
    try:
        root = ET.fromstring(raw)
    except ET.ParseError:
        return "", False
    lines: List[Tuple[int, str]] = []
    plain_lines: List[str] = []
    for elem in root.iter():
        tag = elem.tag.split("}", 1)[-1].lower()
        if tag != "p":
            continue
        text = " ".join("".join(elem.itertext()).split()).strip()
        if not text:
            continue
        begin = elem.attrib.get("begin", "")
        ms = _parse_ttml_time_ms(begin)
        plain_lines.append(text)
        if ms is not None:
            lines.append((ms, text))
    if lines:
        lines.sort(key=lambda x: x[0])
        return "\n".join(f"{_fmt_lrc_ts(ms)}{txt}" for ms, txt in lines), True
    if plain_lines:
        return "\n".join(plain_lines), False
    return "", False


def _http_get(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = _DEFAULT_TIMEOUT) -> Tuple[int, str]:
    req_headers = {"User-Agent": _USER_AGENT, "Accept": "application/json, text/plain, application/xml, */*"}
    if headers:
        req_headers.update(headers)
    if httpx is not None:
        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            with client.stream("GET", url, headers=req_headers) as resp:
                buf = bytearray()
                for chunk in resp.iter_bytes():
                    buf.extend(chunk)
                    if len(buf) >= _MAX_HTTP_BYTES:
                        break
                return resp.status_code, bytes(buf[:_MAX_HTTP_BYTES]).decode("utf-8", errors="ignore")
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        data = resp.read(_MAX_HTTP_BYTES)
        return getattr(resp, "status", 200), data.decode("utf-8", errors="ignore")


def _http_get_json(url: str, headers: Optional[Dict[str, str]] = None, timeout: float = _DEFAULT_TIMEOUT) -> Tuple[int, Any]:
    code, body = _http_get(url, headers=headers, timeout=timeout)
    if code != 200 or not body:
        return code, None
    try:
        return code, json.loads(body)
    except Exception:
        return code, None


def _normalize_lyrics_payload(raw_text: str) -> Tuple[str, str, bool]:
    txt = str(raw_text or "").strip()
    if not txt:
        return "", "", False
    if len(txt) > 64000:
        txt = txt[:64000]
    if "<tt" in txt[:400].lower() or "<p " in txt[:800].lower():
        converted, synced = _ttml_to_lrc(txt)
        if converted:
            plain = _LRC_LINE_RE.sub("", converted).strip() if synced else converted
            return (converted if synced else ""), plain, synced
    if _is_lrc_synced(txt):
        plain = "\n".join(_LRC_LINE_RE.sub("", ln).strip() for ln in txt.splitlines()).strip()
        return txt, plain, True
    return "", txt, False


def _miss(provider_id: str, note: str = "Lyrics not found") -> Dict[str, Any]:
    return {
        "provider": provider_id,
        "status": "not_found",
        "is_synced": False,
        "lrc_text": "",
        "plain_text": "",
        "matched_title": "",
        "matched_artist": "",
        "matched_duration": 0.0,
        "note": note,
    }


def _found(
    provider_id: str,
    lrc_text: str,
    plain_text: str,
    is_synced: bool,
    matched_title: str = "",
    matched_artist: str = "",
    matched_duration: float = 0.0,
) -> Dict[str, Any]:
    return {
        "provider": provider_id,
        "status": "found",
        "is_synced": bool(is_synced and lrc_text),
        "lrc_text": lrc_text if is_synced else "",
        "plain_text": plain_text,
        "roman_text": "",
        "matched_title": _clean_text(matched_title, 200),
        "matched_artist": _clean_text(matched_artist, 200),
        "matched_duration": float(matched_duration or 0.0),
        "note": "",
    }


def _fetch_lrclib(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    try:
        if title and artist and not query:
            params = {"track_name": title, "artist_name": artist}
            if album:
                params["album_name"] = album
            if duration > 0:
                params["duration"] = str(int(round(duration)))
            url = "https://lrclib.net/api/get?" + urllib.parse.urlencode(params)
            code, data = _http_get_json(url)
            if code == 200 and isinstance(data, dict):
                lrc = str(data.get("syncedLyrics") or "").strip()
                plain = str(data.get("plainLyrics") or "").strip()
                if lrc or plain:
                    return _found(
                        "lrclib", lrc, plain or _LRC_LINE_RE.sub("", lrc).strip(),
                        bool(lrc), data.get("trackName", title), data.get("artistName", artist),
                        float(data.get("duration") or 0.0),
                    )
        q = query or _build_default_query(title, artist)
        if not q:
            return _miss("lrclib")
        url = "https://lrclib.net/api/search?" + urllib.parse.urlencode({"q": q})
        code, items = _http_get_json(url)
        if code != 200 or not isinstance(items, list) or not items:
            return _miss("lrclib")
        best = None
        best_sc = -999.0
        for it in items[:15]:
            if not isinstance(it, dict):
                continue
            lrc = str(it.get("syncedLyrics") or "").strip()
            plain = str(it.get("plainLyrics") or "").strip()
            if not lrc and not plain:
                continue
            sc = _score_candidate(
                title or q, artist, duration,
                str(it.get("trackName") or ""), str(it.get("artistName") or ""),
                float(it.get("duration") or 0.0), bool(lrc),
            )
            if sc > best_sc:
                best_sc = sc
                best = it
        if not best:
            return _miss("lrclib")
        lrc = str(best.get("syncedLyrics") or "").strip()
        plain = str(best.get("plainLyrics") or "").strip()
        return _found(
            "lrclib", lrc, plain or _LRC_LINE_RE.sub("", lrc).strip(),
            bool(lrc), best.get("trackName", ""), best.get("artistName", ""),
            float(best.get("duration") or 0.0),
        )
    except Exception:
        return _miss("lrclib")


def _fetch_lyricsplus(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    q_title = title or query
    if not q_title:
        return _miss("lyricsplus")
    params: Dict[str, str] = {
        "title": q_title,
        "artist": artist or "",
        "source": "apple,lyricsplus,musixmatch,spotify",
    }
    if album:
        params["album"] = album
    if duration > 0:
        params["duration"] = str(int(round(duration)))
    qs = urllib.parse.urlencode(params)
    for base in _LYRICSPLUS_MIRRORS:
        try:
            code, data = _http_get_json(f"{base}/v2/lyrics/get?{qs}", timeout=4.5)
            if code != 200 or not isinstance(data, dict):
                continue
            entries = data.get("lyrics")
            if not isinstance(entries, list) or not entries:
                continue
            synced_lines: List[str] = []
            plain_lines: List[str] = []
            has_ts = False
            for ln in entries:
                if not isinstance(ln, dict):
                    continue
                txt = str(ln.get("text") or "").strip()
                if not txt:
                    continue
                plain_lines.append(txt)
                t_val = ln.get("time")
                if t_val is not None:
                    try:
                        ms = int(float(t_val))
                        synced_lines.append(f"{_fmt_lrc_ts(ms)}{txt}")
                        has_ts = True
                    except Exception:
                        pass
            if synced_lines or plain_lines:
                meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
                return _found(
                    "lyricsplus",
                    "\n".join(synced_lines) if has_ts else "",
                    "\n".join(plain_lines),
                    has_ts,
                    str(meta.get("title") or q_title),
                    str(meta.get("artist") or artist),
                    duration,
                )
        except Exception:
            continue
    return _miss("lyricsplus")


def _fetch_lrc_red(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    q_title = title or query
    if not q_title:
        return _miss("lrc_red")
    params = {"s": q_title, "a": artist or ""}
    if album:
        params["al"] = album
    if duration > 0:
        params["d"] = str(int(round(duration)))
    try:
        url = "https://lyrics-api.binimum.org/getLyrics?" + urllib.parse.urlencode(params)
        code, body = _http_get(url, timeout=4.5)
        if code != 200 or not body:
            return _miss("lrc_red")
        stripped = body.strip()
        if stripped.startswith("{"):
            data = json.loads(stripped)
            raw = str(data.get("ttml") or data.get("lyrics") or data.get("lrc") or "")
        else:
            raw = stripped
        lrc, plain, synced = _normalize_lyrics_payload(raw)
        if lrc or plain:
            return _found("lrc_red", lrc, plain, synced, q_title, artist, duration)
    except Exception:
        pass
    return _miss("lrc_red")


def _fetch_betterlyrics(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    q_title = title or query
    if not q_title:
        return _miss("betterlyrics")
    params = {"s": q_title, "a": artist or ""}
    if album:
        params["al"] = album
    if duration > 0:
        params["d"] = str(int(round(duration)))
    try:
        url = "https://lyrics-api.boidu.dev/getLyrics?" + urllib.parse.urlencode(params)
        code, body = _http_get(url, timeout=4.5)
        if code != 200 or not body:
            return _miss("betterlyrics")
        stripped = body.strip()
        if stripped.startswith("{"):
            data = json.loads(stripped)
            raw = str(data.get("ttml") or data.get("lyrics") or data.get("lrc") or "")
        else:
            raw = stripped
        lrc, plain, synced = _normalize_lyrics_payload(raw)
        if lrc or plain:
            return _found("betterlyrics", lrc, plain, synced, q_title, artist, duration)
    except Exception:
        pass
    return _miss("betterlyrics")


def _fetch_unison(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    q_title = title or query
    if not q_title:
        return _miss("unison")
    params = {"song": q_title, "artist": artist or ""}
    qs = urllib.parse.urlencode(params)
    for base in _UNISON_MIRRORS:
        try:
            code, data = _http_get_json(f"{base}/lyrics?{qs}", timeout=4.5)
            if code != 200 or not isinstance(data, dict):
                continue
            raw = str(data.get("ttml") or data.get("lrc") or data.get("lyrics") or "")
            lrc, plain, synced = _normalize_lyrics_payload(raw)
            if lrc or plain:
                return _found(
                    "unison", lrc, plain, synced,
                    str(data.get("song") or data.get("title") or q_title),
                    str(data.get("artist") or artist),
                    duration,
                )
        except Exception:
            continue
    return _miss("unison")


def _fetch_kugou(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    kw = query or _build_default_query(title, artist)
    if not kw:
        return _miss("kugou")
    try:
        s_params = {"keyword": kw, "page": "1", "pagesize": "5", "format": "json"}
        if duration > 0:
            s_params["duration"] = str(int(round(duration * 1000)))
        code, sdata = _http_get_json(
            "https://lyrics.kugou.com/search?" + urllib.parse.urlencode({"ver": "1", "man": "yes", "client": "pc", "keyword": kw, "duration": str(int(round(duration * 1000))) if duration > 0 else "0"}),
            timeout=4.5,
        )
        cands = (sdata.get("candidates") if isinstance(sdata, dict) else None) or []
        if not cands:
            code2, mdata = _http_get_json("https://mobilecdn.kugou.com/api/v3/search/song?" + urllib.parse.urlencode(s_params), timeout=4.5)
            info = (((mdata or {}).get("data") or {}).get("info") if isinstance(mdata, dict) else None) or []
            if info:
                top = info[0]
                shash = str(top.get("hash") or "")
                dur_ms = int(float(top.get("duration") or 0) * 1000)
                if shash:
                    _, sdata2 = _http_get_json(
                        "https://lyrics.kugou.com/search?" + urllib.parse.urlencode({"ver": "1", "man": "yes", "client": "pc", "hash": shash, "duration": str(dur_ms)}),
                        timeout=4.5,
                    )
                    cands = (sdata2.get("candidates") if isinstance(sdata2, dict) else None) or []
        if not cands:
            return _miss("kugou")
        top_c = cands[0]
        cid = str(top_c.get("id") or "")
        akey = str(top_c.get("accesskey") or "")
        if not cid or not akey:
            return _miss("kugou")
        dl_url = "https://lyrics.kugou.com/download?" + urllib.parse.urlencode({"ver": "1", "client": "pc", "id": cid, "accesskey": akey, "fmt": "lrc", "charset": "utf8"})
        code3, ddata = _http_get_json(dl_url, timeout=4.5)
        b64 = str((ddata or {}).get("content") or "")
        if code3 != 200 or not b64:
            return _miss("kugou")
        raw = base64.b64decode(b64).decode("utf-8", errors="ignore")
        lrc, plain, synced = _normalize_lyrics_payload(raw)
        if lrc or plain:
            return _found(
                "kugou", lrc, plain, synced,
                str(top_c.get("song") or title),
                str(top_c.get("singer") or artist),
                float(top_c.get("duration") or 0) / 1000.0,
            )
    except Exception:
        pass
    return _miss("kugou")


def _fetch_netease(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    kw = query or _build_default_query(title, artist)
    if not kw:
        return _miss("netease")
    try:
        headers = {"Referer": "https://music.163.com/"}
        s_url = "https://music.163.com/api/search/get?" + urllib.parse.urlencode({"s": kw, "type": "1", "limit": "5"})
        code, sdata = _http_get_json(s_url, headers=headers, timeout=4.5)
        songs = (((sdata or {}).get("result") or {}).get("songs") if isinstance(sdata, dict) else None) or []
        if code != 200 or not songs:
            return _miss("netease")
        best_song = None
        best_sc = -999.0
        for sg in songs[:5]:
            if not isinstance(sg, dict):
                continue
            s_name = str(sg.get("name") or "")
            s_artists = ", ".join(str(a.get("name") or "") for a in (sg.get("artists") or []) if isinstance(a, dict))
            s_dur = float(sg.get("duration") or 0) / 1000.0
            sc = _score_candidate(title or kw, artist, duration, s_name, s_artists, s_dur, True)
            if sc > best_sc:
                best_sc = sc
                best_song = (sg, s_name, s_artists, s_dur)
        if not best_song:
            return _miss("netease")
        sg, s_name, s_artists, s_dur = best_song
        sid = sg.get("id")
        if not sid:
            return _miss("netease")
        l_url = f"https://music.163.com/api/song/lyric?id={urllib.parse.quote(str(sid))}&lv=1&tv=1&rv=1"
        code2, ldata = _http_get_json(l_url, headers=headers, timeout=4.5)
        raw = str((((ldata or {}).get("lrc") or {}).get("lyric")) if isinstance(ldata, dict) else "" or "")
        rom_raw = str((((ldata or {}).get("romalrc") or {}).get("lyric")) if isinstance(ldata, dict) else "" or "")
        lrc, plain, synced = _normalize_lyrics_payload(raw)
        if code2 == 200 and (lrc or plain):
            res = _found("netease", lrc, plain, synced, s_name, s_artists, s_dur)
            res["roman_text"] = rom_raw.strip()
            return res
    except Exception:
        pass
    return _miss("netease")


def _fetch_lyrics_ovh(title: str, artist: str, album: str, duration: float, query: str) -> Dict[str, Any]:
    if not artist or not title:
        return _miss("lyrics_ovh")
    try:
        url = f"https://api.lyrics.ovh/v1/{urllib.parse.quote(artist, safe='')}/{urllib.parse.quote(title, safe='')}"
        code, data = _http_get_json(url, timeout=4.5)
        raw = str((data or {}).get("lyrics") or "").strip() if isinstance(data, dict) else ""
        if code == 200 and raw:
            return _found("lyrics_ovh", "", raw, False, title, artist, duration)
    except Exception:
        pass
    return _miss("lyrics_ovh")


def _fetch_genius(title: str, artist: str, album: str, duration: float, query: str, token: str = "") -> Dict[str, Any]:
    if not token:
        res = _miss("genius", "API token required")
        res["status"] = "needs_token"
        return res
    kw = query or _build_default_query(title, artist)
    if not kw:
        return _miss("genius")
    try:
        url = "https://api.genius.com/search?" + urllib.parse.urlencode({"q": kw})
        code, data = _http_get_json(url, headers={"Authorization": f"Bearer {token}"}, timeout=5.0)
        hits = (((data or {}).get("response") or {}).get("hits") if isinstance(data, dict) else None) or []
        if code != 200 or not hits:
            return _miss("genius")
        top = hits[0].get("result") if isinstance(hits[0], dict) else None
        if not isinstance(top, dict):
            return _miss("genius")
        song_url = str(top.get("url") or "")
        if not song_url.startswith("https://genius.com/"):
            return _miss("genius")
        pcode, html = _http_get(song_url, timeout=5.0)
        if pcode != 200 or not html:
            return _miss("genius")
        blocks = re.findall(r'data-lyrics-container="true"[^>]*>(.*?)</div>', html, flags=re.IGNORECASE | re.DOTALL)
        if not blocks:
            return _miss("genius")
        text_parts: List[str] = []
        for blk in blocks:
            clean = re.sub(r"<br\s*/?>", "\n", blk, flags=re.IGNORECASE)
            clean = re.sub(r"<[^>]+>", "", clean)
            clean = clean.replace("&amp;", "&").replace("&quot;", '"').replace("&#x27;", "'").replace("&#39;", "'").strip()
            if clean:
                text_parts.append(clean)
        plain = "\n\n".join(text_parts).strip()
        if plain:
            return _found(
                "genius", "", plain, False,
                str(top.get("title") or title),
                str(((top.get("primary_artist") or {}).get("name")) or artist),
                duration,
            )
    except Exception:
        pass
    return _miss("genius")


def _dispatch_provider(pid: str, title: str, artist: str, album: str, duration: float, query: str, genius_token: str) -> Dict[str, Any]:
    if pid == "lrclib":
        return _fetch_lrclib(title, artist, album, duration, query)
    if pid == "lyricsplus":
        return _fetch_lyricsplus(title, artist, album, duration, query)
    if pid == "lrc_red":
        return _fetch_lrc_red(title, artist, album, duration, query)
    if pid == "betterlyrics":
        return _fetch_betterlyrics(title, artist, album, duration, query)
    if pid == "unison":
        return _fetch_unison(title, artist, album, duration, query)
    if pid == "kugou":
        return _fetch_kugou(title, artist, album, duration, query)
    if pid == "netease":
        return _fetch_netease(title, artist, album, duration, query)
    if pid == "lyrics_ovh":
        return _fetch_lyrics_ovh(title, artist, album, duration, query)
    if pid == "genius":
        return _fetch_genius(title, artist, album, duration, query, token=genius_token)
    return _miss(pid)


def _get_user_prefs(db_path: str, user_id: int) -> Dict[str, Any]:
    _ensure_lyrics_tables(db_path)
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT auto_fetch, save_lrc_sidecar, enabled_providers, genius_token FROM music_lyrics_prefs WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
    if not row:
        return {
            "auto_fetch": True,
            "save_lrc_sidecar": False,
            "enabled_providers": list(_DEFAULT_ENABLED_PROVIDERS),
            "genius_token": "",
        }
    try:
        raw_list = json.loads(row[2] or "[]")
        enabled = [p for p in raw_list if isinstance(p, str) and p in _PROVIDER_ID_SET]
    except Exception:
        enabled = list(_DEFAULT_ENABLED_PROVIDERS)
    if not enabled:
        enabled = list(_DEFAULT_ENABLED_PROVIDERS)
    return {
        "auto_fetch": bool(row[0]),
        "save_lrc_sidecar": bool(row[1]),
        "enabled_providers": enabled,
        "genius_token": str(row[3] or ""),
    }


def _get_timing_offset(db_path: str, track_key: str) -> int:
    if not track_key:
        return 0
    _ensure_lyrics_tables(db_path)
    with get_db(db_path) as conn:
        row = conn.execute("SELECT offset_ms FROM music_lyrics_timing WHERE track_key = ?", (track_key,)).fetchone()
    return int(row[0]) if row else 0


def _read_embedded_lyrics(db_path: str, canonical_rel: str) -> str:
    if not canonical_rel:
        return ""
    try:
        with get_db(db_path) as conn:
            row = conn.execute("SELECT lyrics FROM audio_track_tags WHERE rel_path = ?", (canonical_rel,)).fetchone()
        return str(row[0] or "").strip() if row else ""
    except Exception:
        return ""


def _sidecar_lrc_path(abs_audio_path: str) -> str:
    base, _ = os.path.splitext(abs_audio_path)
    return base + ".lrc"


def _read_sidecar_lrc(abs_audio_path: str) -> str:
    if not abs_audio_path:
        return ""
    lrc_path = _sidecar_lrc_path(abs_audio_path)
    if not os.path.isfile(lrc_path):
        return ""
    try:
        with open(lrc_path, "r", encoding="utf-8", errors="ignore") as f:
            return f.read(128 * 1024).strip()
    except Exception:
        return ""


def _write_sidecar_lrc_safe(abs_audio_path: str, content: str) -> bool:
    if not abs_audio_path or not content:
        return False
    lrc_path = _sidecar_lrc_path(abs_audio_path)
    tmp_path = lrc_path + ".tmp_ms"
    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.write(content)
        os.replace(tmp_path, lrc_path)
        return True
    except Exception:
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
        return False


_LYRICS_META_TAG_RE = re.compile(r"^\s*\[(?:ar|ti|al|by|offset|re|ve|length|id|hash|sign|qq|total):.*\]\s*$", re.IGNORECASE)
_LYRICS_CREDIT_RE = re.compile(r"^\s*(?:作词|作曲|编曲|制作人|混音|词|曲|lyricist|lyrics\s+by|composer|music\s+by|arranged\s+by|produced\s+by|written\s+by)\s*[:：]", re.IGNORECASE)
_LYRICS_TRUNC_RE = re.compile(
    r"(?:\[\s*\.\.\.\s*\]|not\s+licensed|lyrics\s+licensed|preview\s+only|commercial\s+use|this\s+lyrics\s+is\s+not\s+available|for\s+more\s+lyrics|\*{3,}\s*$|\.\.\.\s*$)",
    re.IGNORECASE,
)


def _evaluate_lyrics_quality(lrc_text: str, plain_text: str, is_synced: bool, duration: float = 0.0) -> Dict[str, Any]:
    """
    Heuristic quality scorer for embedded, sidecar, and online lyrics candidates.
    Distinguishes complete synced lyrics from truncated/incomplete snippets and plain text.
    """
    raw = str(lrc_text if (is_synced and lrc_text) else (plain_text or lrc_text or "")).strip()
    if not raw:
        return {
            "is_complete_synced": False,
            "quality_tier": 0,
            "quality_score": 0.0,
            "meaningful_lines": 0,
            "distinct_ts": 0,
            "end_ratio": 0.0,
            "truncated": True,
            "reason": "Empty",
        }
    lines = [ln.strip() for ln in raw.splitlines() if ln.strip()]
    meaningful = 0
    ts_values: List[float] = []
    content_lines: List[str] = []
    for ln in lines:
        if _LYRICS_META_TAG_RE.match(ln):
            continue
        if is_synced:
            for mm, ss, frac in re.findall(r"\[(\d{1,3}):(\d{2})(?:\.(\d{1,3}))?\]", ln):
                try:
                    f_val = float(f"0.{frac}") if frac else 0.0
                    ts_values.append(int(mm) * 60.0 + int(ss) + f_val)
                except Exception:
                    pass
        stripped = _LRC_LINE_RE.sub("", ln).strip()
        if not stripped:
            continue
        if _LYRICS_CREDIT_RE.match(stripped):
            continue
        meaningful += 1
        content_lines.append(stripped)

    tail_sample = "\n".join(content_lines[-2:]) if content_lines else ""
    truncated = bool(_LYRICS_TRUNC_RE.search(tail_sample)) or bool(re.search(r"(?:not\s+licensed|lyrics\s+licensed|preview\s+only|commercial\s+use)", raw[:1200], re.IGNORECASE))
    dur = float(duration or 0.0)
    if is_synced and ts_values:
        distinct_ts = len({round(t, 1) for t in ts_values})
        span_sec = max(ts_values) - min(ts_values)
        end_ratio = (max(ts_values) / dur) if dur >= 45.0 else 1.0
        min_lines = 5 if (0.0 < dur < 75.0) else 8
        coverage_ok = (dur < 45.0) or (end_ratio >= 0.48 and span_sec >= dur * 0.35)
        is_complete_synced = bool((not truncated) and meaningful >= min_lines and distinct_ts >= 6 and coverage_ok)
        if is_complete_synced:
            tier = 3
            reason = ""
        elif distinct_ts >= 3 and meaningful >= 3:
            tier = 2
            reason = "Incomplete"
        else:
            tier = 0
            reason = "Incomplete"
        score = tier * 10.0 + min(1.0, end_ratio) * 3.0 + min(4.0, meaningful / 10.0) - (3.5 if truncated else 0.0)
        return {
            "is_complete_synced": is_complete_synced,
            "quality_tier": tier,
            "quality_score": round(score, 3),
            "meaningful_lines": meaningful,
            "distinct_ts": distinct_ts,
            "end_ratio": round(end_ratio, 3),
            "truncated": truncated,
            "reason": reason,
        }

    # Unsynced plain lyrics
    is_complete_plain = bool((not truncated) and meaningful >= 8)
    tier = 1 if is_complete_plain else 0
    score = tier * 10.0 + min(3.0, meaningful / 12.0) - (3.5 if truncated else 0.0)
    return {
        "is_complete_synced": False,
        "quality_tier": tier,
        "quality_score": round(score, 3),
        "meaningful_lines": meaningful,
        "distinct_ts": 0,
        "end_ratio": 0.0,
        "truncated": truncated,
        "reason": "Unsynced" if is_complete_plain else "Incomplete",
    }


def _save_cache_entries(db_path: str, track_key: str, query_text: str, results: List[Dict[str, Any]], selected_provider: str, is_manual: bool = False) -> None:
    if not track_key or not results:
        return
    now_ms = int(time.time() * 1000)
    rows = []
    for r in results:
        pid = str(r.get("provider") or "")
        if not pid:
            continue
        st = str(r.get("status") or "not_found")
        ttl = _CACHE_TTL_FOUND_MS if st == "found" else _CACHE_TTL_MISS_MS
        rows.append((
            track_key, pid, query_text, st,
            1 if r.get("is_synced") else 0,
            str(r.get("lrc_text") or ""),
            str(r.get("plain_text") or ""),
            str(r.get("matched_title") or ""),
            str(r.get("matched_artist") or ""),
            float(r.get("matched_duration") or 0.0),
            str(r.get("roman_text") or ""),
            1 if pid == selected_provider else 0,
            1 if (is_manual and pid == selected_provider) else 0,
            now_ms, now_ms + ttl,
        ))
    if not rows:
        return
    with get_db(db_path) as conn:
        conn.executemany(
            """
            INSERT INTO music_lyrics_cache
                (track_key, provider, query_text, status, is_synced, lrc_text, plain_text,
                 matched_title, matched_artist, matched_duration, roman_text, is_selected, is_manual, fetched_at, expires_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(track_key, provider) DO UPDATE SET
                query_text=excluded.query_text,
                status=excluded.status,
                is_synced=excluded.is_synced,
                lrc_text=excluded.lrc_text,
                plain_text=excluded.plain_text,
                matched_title=excluded.matched_title,
                matched_artist=excluded.matched_artist,
                matched_duration=excluded.matched_duration,
                roman_text=excluded.roman_text,
                is_selected=excluded.is_selected,
                is_manual=excluded.is_manual,
                fetched_at=excluded.fetched_at,
                expires_at=excluded.expires_at
            """,
            rows,
        )
        conn.commit()


def _save_local_manual_pin(db_path: str, track_key: str, query_text: str, provider_id: str) -> None:
    """Persist user manual selection of 'embedded' or 'sidecar_lrc' so auto-fetch respects it."""
    now_ms = int(time.time() * 1000)
    with get_db(db_path) as conn:
        conn.execute("UPDATE music_lyrics_cache SET is_selected = 0, is_manual = 0 WHERE track_key = ?", (track_key,))
        conn.execute(
            """
            INSERT INTO music_lyrics_cache
                (track_key, provider, query_text, status, is_synced, lrc_text, plain_text,
                 matched_title, matched_artist, matched_duration, roman_text, is_selected, is_manual, fetched_at, expires_at)
            VALUES (?, ?, ?, 'pinned', 0, '', '', '', '', 0, '', 1, 1, ?, ?)
            ON CONFLICT(track_key, provider) DO UPDATE SET
                status='pinned', is_selected=1, is_manual=1, fetched_at=excluded.fetched_at, expires_at=excluded.expires_at
            """,
            (track_key, provider_id, query_text, now_ms, now_ms + _CACHE_TTL_FOUND_MS),
        )
        conn.commit()


def _load_cache_map(db_path: str, track_key: str) -> Dict[str, Dict[str, Any]]:
    if not track_key:
        return {}
    now_ms = int(time.time() * 1000)
    out: Dict[str, Dict[str, Any]] = {}
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT provider, query_text, status, is_synced, lrc_text, plain_text, "
            "matched_title, matched_artist, matched_duration, roman_text, is_selected, is_manual, expires_at "
            "FROM music_lyrics_cache WHERE track_key = ?",
            (track_key,),
        ).fetchall()
    for r in rows:
        if int(r[12] or 0) < now_ms:
            continue
        out[r[0]] = {
            "provider": r[0],
            "query_text": r[1] or "",
            "status": r[2] or "not_found",
            "is_synced": bool(r[3]),
            "lrc_text": r[4] or "",
            "plain_text": r[5] or "",
            "matched_title": r[6] or "",
            "matched_artist": r[7] or "",
            "matched_duration": float(r[8] or 0.0),
            "roman_text": r[9] or "",
            "is_selected": bool(r[10]),
            "is_manual": bool(r[11]),
        }
    return out


def _build_providers_response(
    enabled: List[str],
    cache_map: Dict[str, Dict[str, Any]],
    active_provider: str,
    embedded_entry: Optional[Dict[str, Any]] = None,
    sidecar_entry: Optional[Dict[str, Any]] = None,
    has_genius_token: bool = False,
) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if embedded_entry:
        emb_q = embedded_entry.get("quality") or {}
        emb_note = str(emb_q.get("reason") or "") if active_provider != "embedded" else ""
        out.append({
            "id": "embedded",
            "name": "Embedded / Manual",
            "status": "found",
            "is_synced": bool(embedded_entry["is_synced"]),
            "is_current": active_provider == "embedded",
            "note": emb_note,
        })
    if sidecar_entry:
        sc_q = sidecar_entry.get("quality") or {}
        sc_note = str(sc_q.get("reason") or "") if active_provider != "sidecar_lrc" else ""
        out.append({
            "id": "sidecar_lrc",
            "name": "Local .lrc File",
            "status": "found",
            "is_synced": bool(sidecar_entry["is_synced"]),
            "is_current": active_provider == "sidecar_lrc",
            "note": sc_note,
        })
    for spec in PROVIDER_SPECS:
        pid = spec["id"]
        if pid not in enabled:
            continue
        c = cache_map.get(pid)
        st = c["status"] if c else ("needs_token" if (spec["requires_token"] and not has_genius_token) else "not_found")
        note = "API token required" if st == "needs_token" else ("Lyrics not found" if st != "found" else "")
        out.append({
            "id": pid,
            "name": spec["name"],
            "status": st,
            "is_synced": bool(c["is_synced"]) if c else False,
            "is_current": active_provider == pid and st == "found",
            "matched_title": c["matched_title"] if c else "",
            "matched_artist": c["matched_artist"] if c else "",
            "note": note,
        })
    return out


@router.get("/config")
def get_lyrics_config(current_user: Dict[str, Any] = Depends(get_current_user)):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    db_path = _db_path()
    prefs = _get_user_prefs(db_path, uid)
    return {
        "status": "ok",
        "auto_fetch": prefs["auto_fetch"],
        "save_lrc_sidecar": prefs["save_lrc_sidecar"],
        "enabled_providers": prefs["enabled_providers"],
        "has_genius_token": bool(prefs["genius_token"]),
        "available_providers": PROVIDER_SPECS,
    }


@router.put("/config")
def update_lyrics_config(
    req: LyricsConfigUpdateRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    db_path = _db_path()
    cur = _get_user_prefs(db_path, uid)
    auto_fetch = cur["auto_fetch"] if req.auto_fetch is None else bool(req.auto_fetch)
    save_sidecar = cur["save_lrc_sidecar"] if req.save_lrc_sidecar is None else bool(req.save_lrc_sidecar)
    if req.enabled_providers is not None:
        enabled = [p for p in req.enabled_providers if isinstance(p, str) and p in _PROVIDER_ID_SET]
        if not enabled:
            enabled = list(_DEFAULT_ENABLED_PROVIDERS)
    else:
        enabled = cur["enabled_providers"]
    token = cur["genius_token"]
    if req.clear_genius_token:
        token = ""
    elif req.genius_token is not None:
        token = _clean_text(req.genius_token, 512)
    now_ms = int(time.time() * 1000)
    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO music_lyrics_prefs (user_id, auto_fetch, save_lrc_sidecar, enabled_providers, genius_token, updated_at)
            VALUES (?, ?, ?, ?, ?, ?)
            ON CONFLICT(user_id) DO UPDATE SET
                auto_fetch=excluded.auto_fetch,
                save_lrc_sidecar=excluded.save_lrc_sidecar,
                enabled_providers=excluded.enabled_providers,
                genius_token=excluded.genius_token,
                updated_at=excluded.updated_at
            """,
            (uid, 1 if auto_fetch else 0, 1 if save_sidecar else 0, json.dumps(enabled), token, now_ms),
        )
        conn.commit()
    return {
        "status": "ok",
        "auto_fetch": auto_fetch,
        "save_lrc_sidecar": save_sidecar,
        "enabled_providers": enabled,
        "has_genius_token": bool(token),
        "available_providers": PROVIDER_SPECS,
    }


@router.post("/timing")
def save_lyrics_timing(
    req: LyricsTimingRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    track_key = _clean_text(req.track_key, 512)
    if not track_key:
        raise HTTPException(status_code=400, detail="track_key is required")
    offset_ms = max(-5000, min(5000, int(req.offset_ms or 0)))
    db_path = _db_path()
    _ensure_lyrics_tables(db_path)
    now_ms = int(time.time() * 1000)
    with get_db(db_path) as conn:
        conn.execute(
            """
            INSERT INTO music_lyrics_timing (track_key, offset_ms, updated_at)
            VALUES (?, ?, ?)
            ON CONFLICT(track_key) DO UPDATE SET offset_ms=excluded.offset_ms, updated_at=excluded.updated_at
            """,
            (track_key, offset_ms, now_ms),
        )
        conn.commit()
    return {"status": "ok", "track_key": track_key, "offset_ms": offset_ms}


@router.post("/clear-cache")
def clear_lyrics_cache(
    req: LyricsClearCacheRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    verify_active_jwt_user(current_user, allow_stream_scope=False)
    db_path = _db_path()
    _ensure_lyrics_tables(db_path)
    tk = _clean_text(req.track_key, 512)
    with get_db(db_path) as conn:
        if tk:
            conn.execute("DELETE FROM music_lyrics_cache WHERE track_key = ?", (tk,))
        else:
            conn.execute("DELETE FROM music_lyrics_cache")
        conn.commit()
    return {"status": "ok"}


@router.post("/lookup")
def lookup_lyrics(
    req: LyricsLookupRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    from app.routers.storage import _resolve_authenticated_acl, _resolve_storage_or_400, _resolve_thumb_permission_cached, _resolve_caller_user_record, resolve_effective_path_permission

    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    db_path = _db_path()
    _ensure_lyrics_tables(db_path)
    prefs = _get_user_prefs(db_path, uid)
    track_key = _clean_text(req.track_key, 512) or _clean_text(req.path, 512) or _clean_text(req.title, 200)
    if not track_key:
        raise HTTPException(status_code=400, detail="track_key or title is required")

    raw_title = _clean_text(req.title, 240)
    raw_artist = _clean_text(req.artist, 240)
    raw_album = _clean_text(req.album, 240)
    duration = float(req.duration or 0.0)
    custom_query = _clean_text(req.query, 240)
    title_clean = _clean_query_piece(raw_title)
    artist_clean = _clean_query_piece(raw_artist)
    if artist_clean.lower() in ("unknown artist", "server storage", "phone storage", "all music"):
        artist_clean = ""
    query_used = custom_query or _build_default_query(title_clean, artist_clean)

    canonical_rel = ""
    abs_path = ""
    can_write_sidecar = False
    if req.path:
        storage_root = _storage_dir()
        eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
        try:
            canonical_rel, abs_path = _resolve_storage_or_400(storage_root, req.path)
            if not _resolve_thumb_permission_cached(canonical_rel, eff_user, allowed_list, is_admin, current_user):
                canonical_rel = ""
                abs_path = ""
            else:
                caller_rec = _resolve_caller_user_record(current_user, eff_user)
                perm = resolve_effective_path_permission(canonical_rel, caller_rec, allowed_list, is_admin, db_path=db_path)
                can_write_sidecar = is_admin or perm["level"] in ("system_admin", "owner", "administrator", "editor", "write", "admin")
        except HTTPException:
            canonical_rel = ""
            abs_path = ""

    timing_offset_ms = _get_timing_offset(db_path, track_key)
    enabled = [p for p in (req.enabled_providers or prefs["enabled_providers"]) if p in _PROVIDER_ID_SET]
    if not enabled:
        enabled = list(_DEFAULT_ENABLED_PROVIDERS)
    save_sidecar = prefs["save_lrc_sidecar"] if req.save_lrc is None else bool(req.save_lrc)

    embedded_entry = None
    if canonical_rel:
        emb_raw = _read_embedded_lyrics(db_path, canonical_rel)
        if emb_raw:
            lrc, plain, synced = _normalize_lyrics_payload(emb_raw)
            if lrc or plain:
                embedded_entry = {
                    "lrc_text": lrc,
                    "plain_text": plain,
                    "is_synced": synced,
                    "quality": _evaluate_lyrics_quality(lrc, plain, synced, duration),
                }

    sidecar_entry = None
    if abs_path:
        sc_raw = _read_sidecar_lrc(abs_path)
        if sc_raw:
            lrc, plain, synced = _normalize_lyrics_payload(sc_raw)
            if lrc or plain:
                sidecar_entry = {
                    "lrc_text": lrc,
                    "plain_text": plain,
                    "is_synced": synced,
                    "quality": _evaluate_lyrics_quality(lrc, plain, synced, duration),
                }

    cache_map = _load_cache_map(db_path, track_key)
    manual_pinned = next((v for v in cache_map.values() if v.get("is_manual") and v.get("is_selected")), None)
    selected_cached = next((v for v in cache_map.values() if v.get("is_selected") and v.get("status") == "found"), None)

    if not req.force and not custom_query:
        # 1. Respect explicit user manual pick first (including pinned embedded/sidecar_lrc)
        if manual_pinned:
            mp_id = manual_pinned["provider"]
            if mp_id == "embedded" and embedded_entry:
                emb_text = embedded_entry["lrc_text"] if embedded_entry["is_synced"] else embedded_entry["plain_text"]
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": query_used,
                    "source_type": "embedded",
                    "active_provider": "embedded",
                    "is_synced": embedded_entry["is_synced"],
                    "lyrics_text": emb_text,
                    "roman_text": _ensure_roman_text(emb_text),
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, "embedded", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }
            if mp_id == "sidecar_lrc" and sidecar_entry:
                sc_text = sidecar_entry["lrc_text"] if sidecar_entry["is_synced"] else sidecar_entry["plain_text"]
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": query_used,
                    "source_type": "sidecar",
                    "active_provider": "sidecar_lrc",
                    "is_synced": sidecar_entry["is_synced"],
                    "lyrics_text": sc_text,
                    "roman_text": _ensure_roman_text(sc_text),
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, "sidecar_lrc", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }
            if manual_pinned.get("status") == "found":
                sel_text = manual_pinned["lrc_text"] if manual_pinned["is_synced"] else manual_pinned["plain_text"]
                sel_roman_orig = manual_pinned.get("roman_text") or ""
                sel_roman = _ensure_roman_text(sel_text, sel_roman_orig)
                if sel_roman and sel_roman != sel_roman_orig:
                    _backfill_cached_roman(db_path, track_key, mp_id, sel_roman)
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": manual_pinned.get("query_text") or query_used,
                    "source_type": "provider",
                    "active_provider": mp_id,
                    "is_synced": manual_pinned["is_synced"],
                    "lyrics_text": sel_text,
                    "roman_text": sel_roman,
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, mp_id, embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }

        # 2. Fast-path local synced lyrics ONLY when they pass completeness checks
        if sidecar_entry and (sidecar_entry.get("quality") or {}).get("is_complete_synced"):
            sc_text = sidecar_entry["lrc_text"]
            return {
                "status": "ok",
                "track_key": track_key,
                "query_used": query_used,
                "source_type": "sidecar",
                "active_provider": "sidecar_lrc",
                "is_synced": True,
                "lyrics_text": sc_text,
                "roman_text": _ensure_roman_text(sc_text),
                "timing_offset_ms": timing_offset_ms,
                "providers": _build_providers_response(enabled, cache_map, "sidecar_lrc", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
            }
        if embedded_entry and (embedded_entry.get("quality") or {}).get("is_complete_synced"):
            emb_text = embedded_entry["lrc_text"]
            return {
                "status": "ok",
                "track_key": track_key,
                "query_used": query_used,
                "source_type": "embedded",
                "active_provider": "embedded",
                "is_synced": True,
                "lyrics_text": emb_text,
                "roman_text": _ensure_roman_text(emb_text),
                "timing_offset_ms": timing_offset_ms,
                "providers": _build_providers_response(enabled, cache_map, "embedded", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
            }

        # 3. Fast-path previously auto-selected provider ONLY if complete synced (or auto_fetch is off)
        if selected_cached:
            sel_q = _evaluate_lyrics_quality(selected_cached["lrc_text"], selected_cached["plain_text"], selected_cached["is_synced"], duration)
            if sel_q["is_complete_synced"] or not prefs["auto_fetch"]:
                sel_text = selected_cached["lrc_text"] if selected_cached["is_synced"] else selected_cached["plain_text"]
                sel_roman_orig = selected_cached.get("roman_text") or ""
                sel_roman = _ensure_roman_text(sel_text, sel_roman_orig)
                if sel_roman and sel_roman != sel_roman_orig:
                    _backfill_cached_roman(db_path, track_key, selected_cached["provider"], sel_roman)
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": selected_cached.get("query_text") or query_used,
                    "source_type": "provider",
                    "active_provider": selected_cached["provider"],
                    "is_synced": selected_cached["is_synced"],
                    "lyrics_text": sel_text,
                    "roman_text": sel_roman,
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, selected_cached["provider"], embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }

        # 4. If auto_fetch is OFF, fall back locally without hitting online providers
        if not prefs["auto_fetch"]:
            if embedded_entry:
                emb_text = embedded_entry["lrc_text"] if embedded_entry["is_synced"] else embedded_entry["plain_text"]
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": query_used,
                    "source_type": "embedded",
                    "active_provider": "embedded",
                    "is_synced": embedded_entry["is_synced"],
                    "lyrics_text": emb_text,
                    "roman_text": _ensure_roman_text(emb_text),
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, "embedded", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }
            if sidecar_entry:
                sc_text = sidecar_entry["lrc_text"] if sidecar_entry["is_synced"] else sidecar_entry["plain_text"]
                return {
                    "status": "ok",
                    "track_key": track_key,
                    "query_used": query_used,
                    "source_type": "sidecar",
                    "active_provider": "sidecar_lrc",
                    "is_synced": sidecar_entry["is_synced"],
                    "lyrics_text": sc_text,
                    "roman_text": _ensure_roman_text(sc_text),
                    "timing_offset_ms": timing_offset_ms,
                    "providers": _build_providers_response(enabled, cache_map, "sidecar_lrc", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
                }
            return {
                "status": "ok",
                "track_key": track_key,
                "query_used": query_used,
                "source_type": "none",
                "active_provider": "",
                "is_synced": False,
                "lyrics_text": "",
                "timing_offset_ms": timing_offset_ms,
                "providers": _build_providers_response(enabled, cache_map, "", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
            }

    # Fetch missing online providers in parallel (or all when force/custom_query)
    to_query = enabled if (req.force or custom_query) else [p for p in enabled if p not in cache_map]
    results: List[Dict[str, Any]] = []
    if to_query:
        with ThreadPoolExecutor(max_workers=min(6, len(to_query))) as pool:
            futs = {
                pool.submit(_dispatch_provider, pid, title_clean, artist_clean, raw_album, duration, custom_query, prefs["genius_token"]): pid
                for pid in to_query
            }
            for fut in as_completed(futs):
                try:
                    results.append(fut.result())
                except Exception:
                    results.append(_miss(futs[fut]))

    for r in results:
        if r.get("status") == "found":
            r_body = r["lrc_text"] if r.get("is_synced") else r["plain_text"]
            r["roman_text"] = _ensure_roman_text(r_body, r.get("roman_text") or "")
        cache_map[r["provider"]] = {
            "provider": r["provider"],
            "query_text": query_used,
            "status": r["status"],
            "is_synced": r["is_synced"],
            "lrc_text": r["lrc_text"],
            "plain_text": r["plain_text"],
            "matched_title": r["matched_title"],
            "matched_artist": r["matched_artist"],
            "matched_duration": r["matched_duration"],
            "roman_text": r.get("roman_text") or "",
            "is_selected": False,
            "is_manual": False,
        }

    # Rank ALL candidates (online providers + sidecar_lrc + embedded) by smart quality score
    ranked: List[Tuple[Tuple[int, float, int], str, str, Dict[str, Any]]] = []
    for pid in enabled:
        c = cache_map.get(pid)
        if not c or c.get("status") != "found":
            continue
        q = _evaluate_lyrics_quality(c["lrc_text"], c["plain_text"], c["is_synced"], duration)
        m_sc = _score_candidate(title_clean or query_used, artist_clean, duration, c["matched_title"], c["matched_artist"], c["matched_duration"], c["is_synced"])
        rank_key = (int(q["quality_tier"]), float(q["quality_score"]) + m_sc * 4.0, -enabled.index(pid))
        ranked.append((rank_key, "provider", pid, c))
    if not custom_query:
        if sidecar_entry:
            sq = sidecar_entry.get("quality") or {}
            # Small tie-break bonus for local synced file if equal tier/score
            ranked.append(((int(sq.get("quality_tier", 0)), float(sq.get("quality_score", 0.0)) + 0.15, 1), "sidecar", "sidecar_lrc", sidecar_entry))
        if embedded_entry:
            eq = embedded_entry.get("quality") or {}
            ranked.append(((int(eq.get("quality_tier", 0)), float(eq.get("quality_score", 0.0)) + 0.10, 0), "embedded", "embedded", embedded_entry))

    best_provider = ""
    best_source = "none"
    best_entry = None
    if ranked:
        ranked.sort(key=lambda item: item[0], reverse=True)
        _, best_source, best_provider, best_entry = ranked[0]
        for c in cache_map.values():
            c["is_selected"] = (best_source == "provider" and c["provider"] == best_provider)
            c["is_manual"] = False

    if results:
        _save_cache_entries(db_path, track_key, query_used, results, best_provider if best_source == "provider" else "", is_manual=False)

    if best_source == "provider" and best_entry and save_sidecar and can_write_sidecar and abs_path:
        body = best_entry["lrc_text"] if best_entry["is_synced"] else best_entry["plain_text"]
        _write_sidecar_lrc_safe(abs_path, body)

    if not best_entry:
        return {
            "status": "ok",
            "track_key": track_key,
            "query_used": query_used,
            "source_type": "none",
            "active_provider": "",
            "is_synced": False,
            "lyrics_text": "",
            "timing_offset_ms": timing_offset_ms,
            "providers": _build_providers_response(enabled, cache_map, "", embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
        }

    best_body = best_entry["lrc_text"] if best_entry["is_synced"] else best_entry["plain_text"]
    best_roman_orig = best_entry.get("roman_text") or "" if best_source == "provider" else ""
    best_roman = _ensure_roman_text(best_body, best_roman_orig)
    if best_source == "provider" and best_roman and best_roman != best_roman_orig:
        best_entry["roman_text"] = best_roman
        _backfill_cached_roman(db_path, track_key, best_provider, best_roman)
    return {
        "status": "ok",
        "track_key": track_key,
        "query_used": query_used,
        "source_type": best_source,
        "active_provider": best_provider,
        "is_synced": bool(best_entry["is_synced"]),
        "lyrics_text": best_body,
        "roman_text": best_roman,
        "timing_offset_ms": timing_offset_ms,
        "providers": _build_providers_response(enabled, cache_map, best_provider, embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
    }


@router.post("/select")
def select_lyrics_provider(
    req: LyricsSelectRequest,
    current_user: Dict[str, Any] = Depends(get_current_user),
):
    from app.routers.storage import _resolve_authenticated_acl, _resolve_storage_or_400, _resolve_thumb_permission_cached, _resolve_caller_user_record, resolve_effective_path_permission

    user_rec = verify_active_jwt_user(current_user, allow_stream_scope=False)
    uid = int(user_rec["id"])
    db_path = _db_path()
    _ensure_lyrics_tables(db_path)
    prefs = _get_user_prefs(db_path, uid)
    track_key = _clean_text(req.track_key, 512)
    pid = _clean_text(req.provider, 64)
    if not track_key or not pid:
        raise HTTPException(status_code=400, detail="track_key and provider are required")

    canonical_rel = ""
    abs_path = ""
    can_write_sidecar = False
    if req.path:
        storage_root = _storage_dir()
        eff_user, allowed_list, is_admin = _resolve_authenticated_acl(current_user, None, None)
        try:
            canonical_rel, abs_path = _resolve_storage_or_400(storage_root, req.path)
            if _resolve_thumb_permission_cached(canonical_rel, eff_user, allowed_list, is_admin, current_user):
                caller_rec = _resolve_caller_user_record(current_user, eff_user)
                perm = resolve_effective_path_permission(canonical_rel, caller_rec, allowed_list, is_admin, db_path=db_path)
                can_write_sidecar = is_admin or perm["level"] in ("system_admin", "owner", "administrator", "editor", "write", "admin")
            else:
                canonical_rel = ""
                abs_path = ""
        except HTTPException:
            canonical_rel = ""
            abs_path = ""

    embedded_entry = None
    if canonical_rel:
        emb_raw = _read_embedded_lyrics(db_path, canonical_rel)
        if emb_raw:
            lrc, plain, synced = _normalize_lyrics_payload(emb_raw)
            if lrc or plain:
                embedded_entry = {"lrc_text": lrc, "plain_text": plain, "is_synced": synced}

    sidecar_entry = None
    if abs_path:
        sc_raw = _read_sidecar_lrc(abs_path)
        if sc_raw:
            lrc, plain, synced = _normalize_lyrics_payload(sc_raw)
            if lrc or plain:
                sidecar_entry = {"lrc_text": lrc, "plain_text": plain, "is_synced": synced}

    cache_map = _load_cache_map(db_path, track_key)
    lyrics_text = ""
    is_synced = False
    source_type = "provider"
    if pid == "embedded" and embedded_entry:
        lyrics_text = embedded_entry["lrc_text"] if embedded_entry["is_synced"] else embedded_entry["plain_text"]
        is_synced = embedded_entry["is_synced"]
        source_type = "embedded"
        _save_local_manual_pin(db_path, track_key, "", "embedded")
    elif pid == "sidecar_lrc" and sidecar_entry:
        lyrics_text = sidecar_entry["lrc_text"] if sidecar_entry["is_synced"] else sidecar_entry["plain_text"]
        is_synced = sidecar_entry["is_synced"]
        source_type = "sidecar"
        _save_local_manual_pin(db_path, track_key, "", "sidecar_lrc")
    else:
        entry = cache_map.get(pid)
        if not entry or entry.get("status") != "found":
            raise HTTPException(status_code=404, detail="Lyrics not available from that provider")
        lyrics_text = entry["lrc_text"] if entry["is_synced"] else entry["plain_text"]
        is_synced = entry["is_synced"]
        with get_db(db_path) as conn:
            conn.execute(
                "UPDATE music_lyrics_cache SET is_selected = CASE WHEN provider = ? THEN 1 ELSE 0 END, "
                "is_manual = CASE WHEN provider = ? THEN 1 ELSE 0 END WHERE track_key = ?",
                (pid, pid, track_key),
            )
            conn.commit()
        for k, v in cache_map.items():
            v["is_selected"] = (k == pid)
            v["is_manual"] = (k == pid)
        save_sidecar = prefs["save_lrc_sidecar"] if req.save_lrc is None else bool(req.save_lrc)
        if save_sidecar and can_write_sidecar and abs_path and lyrics_text:
            _write_sidecar_lrc_safe(abs_path, lyrics_text)

    sel_roman_orig = (cache_map.get(pid) or {}).get("roman_text", "") if source_type == "provider" else ""
    sel_roman = _ensure_roman_text(lyrics_text, sel_roman_orig)
    if source_type == "provider" and sel_roman and sel_roman != sel_roman_orig:
        _backfill_cached_roman(db_path, track_key, pid, sel_roman)
    return {
        "status": "ok",
        "track_key": track_key,
        "source_type": source_type,
        "active_provider": pid,
        "is_synced": is_synced,
        "lyrics_text": lyrics_text,
        "roman_text": sel_roman,
        "timing_offset_ms": _get_timing_offset(db_path, track_key),
        "providers": _build_providers_response(prefs["enabled_providers"], cache_map, pid, embedded_entry, sidecar_entry, bool(prefs["genius_token"])),
    }
