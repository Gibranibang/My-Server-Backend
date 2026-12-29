"""Deterministic offline builder for MyServer-Backend-ZimaOS.{zip,tar.gz} and Desktop resources sync."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import os
import shutil
import tarfile
import zipfile
from pathlib import Path
from typing import Dict, List, Tuple

FIXED_ZIP_DT = (2026, 11, 27, 0, 0, 0)
FIXED_TAR_MTIME = 1795737600  # 2026-11-27T00:00:00Z

ROOT_RUNTIME_FILES = (
    "Dockerfile",
    "README.md",
    "docker-compose.yml",
    "install_zimaos.sh",
    "requirements.txt",
    "run_server.bat",
)

EXCLUDED_DIR_NAMES = {
    "__pycache__",
    "tests",
    "scripts",
    "data",
    "storage",
    "backup",
    ".git",
    ".pytest_cache",
    "docs",
}

EXCLUDED_EXACT_NAMES = {
    "dev_server.py",
    "openapi_spec.json",
    "update_flat.zip",
}

REQUIRED_PHASE14_FILES = (
    "app/services/dashboard_service.py",
    "app/static/fonts/doto-latin.woff2",
    "app/static/fonts/doto-latin-ext.woff2",
    "app/static/icons/icon-192.png",
    "app/static/icons/icon-512.png",
    "app/static/icons/icon-maskable-512.png",
    "app/static/icons/logo-dark-mark.svg",
    "app/static/icons/logo-light-mark.svg",
    "app/static/vendor/myserver-ambient-bg.js",
    "app/routers/screen_stream.py",
    "app/static/vendor/screen-stream.js",
    "app/static/vendor/screen-stream.css",
)


def _is_excluded_rel(rel: str) -> bool:
    norm = rel.replace("\\", "/").lstrip("./")
    parts = norm.split("/")
    if any(p in EXCLUDED_DIR_NAMES for p in parts[:-1]):
        return True
    if parts[0] in EXCLUDED_DIR_NAMES:
        return True
    if norm in EXCLUDED_EXACT_NAMES:
        return True
    if norm.endswith((".pyc", ".pyo")):
        return True
    if "sync-conflict" in norm:
        return True
    return False


def collect_runtime_files(backend_dir: Path) -> List[str]:
    collected: List[str] = []
    for name in ROOT_RUNTIME_FILES:
        p = backend_dir / name
        if not p.is_file():
            raise FileNotFoundError(f"Missing required root runtime file: {p}")
        collected.append(name)

    app_dir = backend_dir / "app"
    if not app_dir.is_dir():
        raise FileNotFoundError(f"Missing required app directory: {app_dir}")

    for root, dirs, files in os.walk(app_dir):
        dirs[:] = sorted(d for d in dirs if d not in EXCLUDED_DIR_NAMES and "sync-conflict" not in d)
        for fn in sorted(files):
            if fn.endswith((".pyc", ".pyo")) or "sync-conflict" in fn:
                continue
            abs_path = Path(root) / fn
            rel = abs_path.relative_to(backend_dir).as_posix()
            if _is_excluded_rel(rel):
                continue
            collected.append(rel)

    return sorted(set(collected))


def _read_entry_bytes(backend_dir: Path, rel: str) -> bytes:
    raw = (backend_dir / rel).read_bytes()
    if rel == "install_zimaos.sh":
        raw = raw.replace(b"\r\n", b"\n")
    return raw


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def build_archives(
    backend_dir: Path,
    desktop_resources_dir: Path | None = None,
    expected_count: int = 61,
) -> Dict[str, object]:
    entries = collect_runtime_files(backend_dir)
    if expected_count > 0 and len(entries) != expected_count:
        raise RuntimeError(
            f"Expected {expected_count} runtime entries, found {len(entries)}: {entries}"
        )

    for req in REQUIRED_PHASE14_FILES:
        if req not in entries:
            raise RuntimeError(f"Missing required Phase 14 runtime entry: {req}")

    payloads: List[Tuple[str, bytes, int]] = []
    for rel in entries:
        mode = 0o755 if rel == "install_zimaos.sh" else 0o644
        payloads.append((rel, _read_entry_bytes(backend_dir, rel), mode))

    zip_path = backend_dir / "MyServer-Backend-ZimaOS.zip"
    tar_path = backend_dir / "MyServer-Backend-ZimaOS.tar.gz"

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        for rel, data, mode in payloads:
            zi = zipfile.ZipInfo(filename=rel, date_time=FIXED_ZIP_DT)
            zi.create_system = 3  # UNIX
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = ((0o100000 | mode) << 16)
            zf.writestr(zi, data)

    with tar_path.open("wb") as raw_f:
        with gzip.GzipFile(filename="", mode="wb", fileobj=raw_f, mtime=0) as gz_f:
            with tarfile.open(fileobj=gz_f, mode="w", format=tarfile.USTAR_FORMAT) as tf:
                for rel, data, mode in payloads:
                    ti = tarfile.TarInfo(name=rel)
                    ti.size = len(data)
                    ti.mtime = FIXED_TAR_MTIME
                    ti.mode = mode
                    ti.uid = 0
                    ti.gid = 0
                    ti.uname = "root"
                    ti.gname = "root"
                    tf.addfile(ti, io.BytesIO(data))

    verify_archives(zip_path, tar_path, expected_count=expected_count)

    result: Dict[str, object] = {
        "entry_count": len(entries),
        "entries": entries,
        "zip_path": str(zip_path),
        "tar_path": str(tar_path),
        "zip_sha256": _sha256_file(zip_path),
        "tar_sha256": _sha256_file(tar_path),
        "synced_resources": False,
    }

    if desktop_resources_dir is not None:
        desktop_resources_dir.mkdir(parents=True, exist_ok=True)
        res_zip = desktop_resources_dir / "MyServer-Backend-ZimaOS.zip"
        res_tar = desktop_resources_dir / "MyServer-Backend-ZimaOS.tar.gz"
        shutil.copy2(zip_path, res_zip)
        shutil.copy2(tar_path, res_tar)

        res_zip_sha = _sha256_file(res_zip)
        res_tar_sha = _sha256_file(res_tar)
        if res_zip_sha != result["zip_sha256"]:
            raise RuntimeError(f"ZIP SHA-256 mismatch after copy2: {res_zip_sha} != {result['zip_sha256']}")
        if res_tar_sha != result["tar_sha256"]:
            raise RuntimeError(f"TAR.GZ SHA-256 mismatch after copy2: {res_tar_sha} != {result['tar_sha256']}")
        result["synced_resources"] = True
        result["res_zip_path"] = str(res_zip)
        result["res_tar_path"] = str(res_tar)

    return result


def verify_archives(zip_path: Path, tar_path: Path, expected_count: int = 35) -> None:
    with zipfile.ZipFile(zip_path, "r") as zf:
        zip_entries = sorted(zf.namelist())
        sh_info = zf.getinfo("install_zimaos.sh")
        zip_sh_mode = (sh_info.external_attr >> 16) & 0o777
        zip_sh_bytes = zf.read("install_zimaos.sh")
        zip_cfg_text = zf.read("app/config.py").decode("utf-8")
        zip_html_text = zf.read("app/templates/explorer.html").decode("utf-8")

    with tarfile.open(tar_path, "r:gz") as tf:
        tar_members = [m for m in tf.getmembers() if m.isfile()]
        tar_entries = sorted(m.name for m in tar_members)
        tar_sh_member = tf.getmember("install_zimaos.sh")
        tar_sh_mode = tar_sh_member.mode & 0o777
        tar_sh_file = tf.extractfile(tar_sh_member)
        assert tar_sh_file is not None
        tar_sh_bytes = tar_sh_file.read()

    if zip_entries != tar_entries:
        raise RuntimeError("Archive parity failure: zip_entries != tar_entries")
    if expected_count > 0 and len(zip_entries) != expected_count:
        raise RuntimeError(f"Expected {expected_count} archive entries, got {len(zip_entries)}")
    for entry in zip_entries:
        if _is_excluded_rel(entry):
            raise RuntimeError(f"Excluded entry leaked into archive: {entry}")
    for req in REQUIRED_PHASE14_FILES:
        if req not in zip_entries:
            raise RuntimeError(f"Required entry missing from archive: {req}")

    if zip_sh_mode != 0o755 or tar_sh_mode != 0o755:
        raise RuntimeError(f"install_zimaos.sh must be 0o755 (zip={oct(zip_sh_mode)}, tar={oct(tar_sh_mode)})")
    if b"\r\n" in zip_sh_bytes or b"\r\n" in tar_sh_bytes:
        raise RuntimeError("install_zimaos.sh contains CRLF line endings")
    import sys
    repo_root = str(Path(__file__).resolve().parent.parent)
    if repo_root not in sys.path:
        sys.path.insert(0, repo_root)
    from app.config import SERVER_VERSION
    if SERVER_VERSION.encode("utf-8") not in zip_sh_bytes:
        raise RuntimeError(f"install_zimaos.sh does not contain {SERVER_VERSION}")
    if f'SERVER_VERSION = "{SERVER_VERSION}"' not in zip_cfg_text:
        raise RuntimeError(f'app/config.py does not contain SERVER_VERSION = "{SERVER_VERSION}"')
    if "dashboardView" not in zip_html_text:
        raise RuntimeError("app/templates/explorer.html missing Phase 14 dashboardView")


def main() -> int:
    default_backend = Path(__file__).resolve().parent.parent
    default_desktop_res = default_backend.parent / "My-Server Desktop" / "Beta" / "resources"

    parser = argparse.ArgumentParser(description="Build deterministic ZimaOS Backend archives.")
    parser.add_argument("--backend-dir", type=Path, default=default_backend)
    parser.add_argument("--resources-dir", type=Path, default=default_desktop_res)
    parser.add_argument("--no-sync", action="store_true", help="Skip syncing to Desktop resources/")
    parser.add_argument("--expected-count", type=int, default=61)
    args = parser.parse_args()

    res_dir = None if args.no_sync else args.resources_dir
    summary = build_archives(
        backend_dir=args.backend_dir.resolve(),
        desktop_resources_dir=res_dir.resolve() if res_dir is not None else None,
        expected_count=args.expected_count,
    )
    print(f"Built {summary['entry_count']} entries:")
    print(f"  ZIP:    {summary['zip_path']} (sha256={summary['zip_sha256']})")
    print(f"  TAR.GZ: {summary['tar_path']} (sha256={summary['tar_sha256']})")
    if summary["synced_resources"]:
        print(f"  Synced to {args.resources_dir} (SHA-256 verified identical)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
