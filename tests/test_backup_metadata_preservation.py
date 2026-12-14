import hashlib
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))


def _load_backup_module(temp_root: str):
    """Import app.routers.backup safely with lightweight FastAPI/Pydantic stubs if needed."""
    try:
        from app.routers import backup as b_mod
        return b_mod
    except ModuleNotFoundError:
        if "pydantic" not in sys.modules:
            pyd = types.ModuleType("pydantic")

            class _BaseModel:
                def __init__(self, **kwargs):
                    for k, v in kwargs.items():
                        setattr(self, k, v)

                def model_dump(self):
                    return dict(self.__dict__)

            pyd.BaseModel = _BaseModel
            pyd.Field = lambda default=..., **kw: None if default is ... else default
            pyd.ConfigDict = lambda **kw: dict(kw)
            pyd.model_validator = lambda **kw: (lambda fn: fn)
            sys.modules["pydantic"] = pyd

        if "fastapi" not in sys.modules:
            fa = types.ModuleType("fastapi")
            fa_resp = types.ModuleType("fastapi.responses")

            class _HTTPException(Exception):
                def __init__(self, status_code=400, detail=""):
                    super().__init__(detail)
                    self.status_code = status_code
                    self.detail = detail

            class _APIRouter:
                def __init__(self, *args, **kwargs):
                    pass

                def _dec(self, *args, **kwargs):
                    return lambda fn: fn

                get = post = put = delete = _dec

            fa.APIRouter = _APIRouter
            fa.HTTPException = _HTTPException
            fa.status = types.SimpleNamespace(
                HTTP_400_BAD_REQUEST=400,
                HTTP_401_UNAUTHORIZED=401,
                HTTP_403_FORBIDDEN=403,
                HTTP_404_NOT_FOUND=404,
                HTTP_503_SERVICE_UNAVAILABLE=503,
                HTTP_507_INSUFFICIENT_STORAGE=507,
            )
            fa.UploadFile = object
            fa.File = lambda default=..., **kw: default
            fa.Form = lambda default=..., **kw: default
            fa.Query = lambda default=..., **kw: default
            fa.Depends = lambda fn=None: fn
            fa.Body = lambda default=..., **kw: default
            fa_resp.FileResponse = lambda **kw: kw
            sys.modules["fastapi"] = fa
            sys.modules["fastapi.responses"] = fa_resp

        if "app.auth" not in sys.modules:
            auth_m = types.ModuleType("app.auth")
            auth_m.get_current_user = lambda: {"username": "backuptester", "role": "user"}
            auth_m.get_control_plane_user = lambda: {"user_id": 1, "username": "backuptester", "role": "user", "is_admin": False}
            auth_m.verify_active_jwt_user = lambda rec, allow_stream_scope=False: rec
            sys.modules["app.auth"] = auth_m

        if "app.services.smb_manager" not in sys.modules:
            smb_m = types.ModuleType("app.services.smb_manager")

            def _resolve_safe_storage_target(storage_root, rel_path):
                norm = os.path.normpath(str(rel_path or "")).replace("\\", "/").lstrip("/")
                if norm.startswith("..") or os.path.isabs(norm):
                    raise ValueError("Invalid path")
                full = os.path.abspath(os.path.join(storage_root, norm))
                root_abs = os.path.abspath(storage_root)
                if os.path.commonpath([root_abs, full]) != root_abs:
                    raise ValueError("Path traversal")
                return norm, full

            def _is_storage_path_forbidden(rel_path, username, allowed_disks=None, is_admin=False):
                if is_admin:
                    return False
                parts = [p.lower() for p in str(rel_path or "").replace("\\", "/").strip("/").split("/") if p]
                if any(p == ".." for p in parts):
                    return True
                if not parts:
                    return False
                if allowed_disks is None:
                    return True
                norms = [str(d).strip().lower() for d in allowed_disks if str(d).strip()]
                return parts[0] not in norms

            smb_m.resolve_safe_storage_target = _resolve_safe_storage_target
            smb_m.is_storage_path_forbidden = _is_storage_path_forbidden
            sys.modules["app.services.smb_manager"] = smb_m

        if "app.models" not in sys.modules:
            mm = types.ModuleType("app.models")
            for cls_name in (
                "CheckHashesRequest",
                "CheckHashesResponse",
                "InitUploadRequest",
                "InitUploadResponse",
                "UploadChunkResponse",
                "CommitFileRequest",
                "CommitFileResponse",
                "FileListResponse",
                "FileItemResponse",
                "TaskCreateRequest",
                "TaskResponse",
            ):
                setattr(
                    mm,
                    cls_name,
                    type(
                        cls_name,
                        (),
                        {
                            "__init__": lambda self, **kw: self.__dict__.update(kw),
                            "model_dump": lambda self: dict(self.__dict__),
                        },
                    ),
                )
            sys.modules["app.models"] = mm

        if "app.routers.storage" not in sys.modules:
            st_m = types.ModuleType("app.routers.storage")
            st_m._enqueue_file_prewarm_if_media = lambda rel, path: 1
            sys.modules["app.routers.storage"] = st_m

        from app.routers import backup as b_mod
        return b_mod


class BackupMetadataPreservationTests(unittest.TestCase):
    def test_commit_file_preserves_mtime_seconds_and_millis_and_exif_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            storage_dir = os.path.join(tmp, "storage")
            temp_dir = os.path.join(tmp, "temp")
            os.makedirs(storage_dir, exist_ok=True)
            os.makedirs(temp_dir, exist_ok=True)

            jpeg_bytes = (
                b"\xff\xd8\xff\xe1\x00\x24Exif\x00\x00II*\x00\x08\x00\x00\x00"
                b"\x01\x00\x00\x00\x00\x00\x00\x002024:07:15 10:20:30\xff\xd9"
            )
            file_hash = hashlib.sha256(jpeg_bytes).hexdigest()
            upload_id = "uploadtestmeta01"
            chunk_dir = os.path.join(temp_dir, upload_id)
            os.makedirs(chunk_dir, exist_ok=True)
            with open(os.path.join(chunk_dir, "chunk_000000.part"), "wb") as f:
                f.write(jpeg_bytes)

            expected_mtime = 1721038830
            fake_session = {
                "upload_id": upload_id,
                "task_id": "task_01",
                "relative_path": "DCIM/Camera/IMG_20240715.jpg",
                "file_size": len(jpeg_bytes),
                "file_hash": file_hash,
                "total_chunks": 1,
            }
            fake_task = {
                "task_id": "task_01",
                "device_id": "dev_01",
                "target_folder": "Backups/Phone",
                "username": "backuptester",
            }

            class _FakeConn:
                def execute(self, sql, params=()):
                    class _R:
                        def fetchone(self_inner):
                            return fake_session if "upload_sessions" in sql else fake_task

                    return _R()

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

            prewarm_calls = []
            with (
                mock.patch.object(b_mod, "STORAGE_DIR", storage_dir),
                mock.patch.object(b_mod, "TEMP_DIR", temp_dir),
                mock.patch.object(b_mod, "verify_active_jwt_user", return_value={"username": "backuptester", "role": "user", "allowed_disks": ["Backups"]}),
                mock.patch.object(b_mod, "get_db", return_value=_FakeConn()),
                mock.patch.object(b_mod, "_assert_task_ownership_or_403", return_value=fake_task),
                mock.patch.object(b_mod, "log_activity"),
                mock.patch.object(
                    b_mod,
                    "commit_file_record",
                    side_effect=lambda uid, sp, mt: {
                        "file_id": 1,
                        "task_id": "task_01",
                        "relative_path": fake_session["relative_path"],
                        "file_size": len(jpeg_bytes),
                        "file_hash": file_hash,
                        "storage_path": sp,
                        "version": 1,
                    },
                ),
            ):
                # Mock storage prewarm hook dynamically
                if "app.routers.storage" in sys.modules:
                    sys.modules["app.routers.storage"]._enqueue_file_prewarm_if_media = (
                        lambda rel, p: prewarm_calls.append((rel, p)) or 1
                    )
                req = types.SimpleNamespace(upload_id=upload_id, modified_time=expected_mtime * 1000)
                user_rec = {"username": "backuptester", "role": "user", "allowed_disks": ["Backups"]}
                res = b_mod.commit_file(req, user_rec)
                final_disk = os.path.join(storage_dir, res.storage_path)
                self.assertTrue(os.path.exists(final_disk))
                self.assertEqual(int(os.stat(final_disk).st_mtime), expected_mtime)
                with open(final_disk, "rb") as rf:
                    self.assertEqual(rf.read(), jpeg_bytes)

    def test_upsert_task_creates_device_if_missing_and_check_hashes_format(self):
        import sqlite3
        from app.database import init_db, upsert_device, upsert_task, check_hashes_bulk, get_db

        with tempfile.TemporaryDirectory() as tmp:
            db_p = os.path.join(tmp, "test_bkp.db")
            init_db(db_p)
            with get_db(db_p) as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                    ("testuser", "hash", "user"),
                )
                uid = int(conn.execute("SELECT id FROM users WHERE username = 'testuser'").fetchone()[0])

            # Ensure upsert_device + upsert_task works even with canonical device_id
            dev = upsert_device(
                device_id="and_local_1234",
                user_id=uid,
                device_name="Phone",
                device_type="android",
                app_version="0.2.31",
                db_path=db_p,
            )
            task = upsert_task(
                task_id="android_backup_test",
                device_id=dev["device_id"],
                task_name="Phone Backup",
                target_folder="testuser/Backup/MobileBackup",
                sync_mode="one_way",
                username="testuser",
                db_path=db_p,
            )
            self.assertEqual(task["device_id"], dev["device_id"])

            res = check_hashes_bulk(
                "android_backup_test",
                [{"relative_path": "DCIM/Camera/a.jpg", "file_size": 10, "file_hash": "abc", "modified_time": 1700000000}],
                db_path=db_p,
            )
            self.assertEqual(len(res["needed_files"]), 1)
            self.assertEqual(res["needed_files"][0]["relative_path"], "DCIM/Camera/a.jpg")

    def test_live_backup_progress_account_isolation(self):
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            db_p = os.path.join(tmp, "test_live.db")
            from app.database import init_db
            init_db(db_p)

            with mock.patch.object(b_mod, "DB_PATH", db_p), \
                 mock.patch.object(b_mod, "verify_active_jwt_user", side_effect=lambda rec, allow_stream_scope=False: rec):
                user_a = {"username": "alice", "role": "user"}
                user_b = {"username": "bob", "role": "user"}

                b_mod.report_backup_progress(
                    {
                        "device_id": "and_alice_1",
                        "device_name": "Pixel Alice",
                        "task_id": "t_alice",
                        "state": "uploading",
                        "progress_pct": 64,
                        "files_uploaded": 8,
                        "files_total": 12,
                        "speed_bps": 2048000,
                        "current_file": "DCIM/Camera/IMG_20261213.jpg",
                    },
                    user_a,
                )
                b_mod.report_backup_progress(
                    {
                        "device_id": "and_bob_1",
                        "device_name": "Pixel Bob",
                        "task_id": "t_bob",
                        "state": "uploading",
                        "progress_pct": 25,
                    },
                    user_b,
                )

                res_a = b_mod.list_active_transfers(user_a)
                self.assertEqual(len(res_a["transfers"]), 1)
                self.assertEqual(res_a["transfers"][0]["device_id"], "and_alice_1")
                self.assertEqual(res_a["transfers"][0]["progress_pct"], 64)
                self.assertEqual(res_a["transfers"][0]["current_file"], "IMG_20261213.jpg")

                # Stopping clears entry immediately
                b_mod.report_backup_progress({"device_id": "and_alice_1", "state": "idle"}, user_a)
                res_a_after = b_mod.list_active_transfers(user_a)
                self.assertEqual(res_a_after["transfers"], [])

    def test_init_upload_reconciles_missing_temp_chunks_and_force_reset(self):
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            db_p = os.path.join(tmp, "test_reconcile.db")
            temp_root = os.path.join(tmp, "tmp")
            storage_root = os.path.join(tmp, "storage")
            os.makedirs(temp_root, exist_ok=True)
            os.makedirs(storage_root, exist_ok=True)

            from app.database import init_db, upsert_device, upsert_task, save_chunk_record, get_db
            from app.models import InitUploadRequest

            init_db(db_p)
            with get_db(db_p) as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                    ("tester", "hash", "user"),
                )
                uid_user = int(conn.execute("SELECT id FROM users WHERE username = 'tester'").fetchone()[0])
            upsert_device("dev_rec_1", uid_user, "Pixel", "android", "0.2.33", db_path=db_p)
            upsert_task("task_rec_1", "dev_rec_1", "Backup", "tester/Mobile", "one_way", "tester", db_path=db_p)

            payload = b"hello backup world"
            fhash = hashlib.sha256(payload).hexdigest()
            uid = hashlib.sha256(f"task_rec_1:DCIM/a.jpg:{fhash}".encode("utf-8")).hexdigest()[:32]

            with mock.patch.object(b_mod, "DB_PATH", db_p), \
                 mock.patch.object(b_mod, "TEMP_DIR", temp_root), \
                 mock.patch.object(b_mod, "STORAGE_DIR", storage_root), \
                 mock.patch.object(b_mod, "verify_active_jwt_user", side_effect=lambda rec, allow_stream_scope=False: rec):
                req = InitUploadRequest(
                    task_id="task_rec_1",
                    relative_path="DCIM/a.jpg",
                    file_size=len(payload),
                    file_hash=fhash,
                    total_chunks=2,
                )
                user_rec = {"username": "tester", "role": "user", "allowed_disks": ["tester"]}
                b_mod.init_upload(req, user_rec)

                # Simulate stale SQLite chunk 0 with NO .part file on disk, and chunk 1 WITH a real .part file
                save_chunk_record(uid, 0, "abc", 10, db_path=db_p)
                save_chunk_record(uid, 1, "def", 8, db_path=db_p)
                with open(os.path.join(temp_root, uid, "chunk_000001.part"), "wb") as fp:
                    fp.write(b"part1")

                res = b_mod.init_upload(req, user_rec)
                self.assertEqual(res.uploaded_chunks, [1])
                self.assertEqual(res.missing_chunks, [0])

                # force_reset wipes both DB chunks and temp dir cleanly
                req_reset = InitUploadRequest(
                    task_id="task_rec_1",
                    relative_path="DCIM/a.jpg",
                    file_size=len(payload),
                    file_hash=fhash,
                    total_chunks=2,
                    force_reset=True,
                )
                res_reset = b_mod.init_upload(req_reset, user_rec)
                self.assertEqual(res_reset.uploaded_chunks, [])
                self.assertEqual(res_reset.missing_chunks, [0, 1])

                # Switching chunk size (e.g. 2MB -> 4MB LAN) changes total_chunks and auto-resets stale session
                with open(os.path.join(temp_root, uid, "chunk_000000.part"), "wb") as fp:
                    fp.write(b"old2mb")
                save_chunk_record(uid, 0, "h0", 6, db_path=db_p)
                req_resplit = InitUploadRequest(
                    task_id="task_rec_1",
                    relative_path="DCIM/a.jpg",
                    file_size=len(payload),
                    file_hash=fhash,
                    total_chunks=1,
                )
                res_resplit = b_mod.init_upload(req_resplit, user_rec)
                self.assertEqual(res_resplit.total_chunks, 1)
                self.assertEqual(res_resplit.uploaded_chunks, [])
                self.assertEqual(res_resplit.missing_chunks, [0])

    def test_commit_file_disk_full_507_and_size_mismatch_400(self):
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            db_p = os.path.join(tmp, "test_guards.db")
            temp_root = os.path.join(tmp, "tmp")
            storage_root = os.path.join(tmp, "storage")
            os.makedirs(temp_root, exist_ok=True)
            os.makedirs(storage_root, exist_ok=True)

            from app.database import init_db, upsert_device, upsert_task, check_hashes_bulk, get_db
            from app.models import InitUploadRequest, CommitFileRequest

            init_db(db_p)
            with get_db(db_p) as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role) VALUES (?, ?, ?)",
                    ("tester", "hash", "user"),
                )
                uid_user = int(conn.execute("SELECT id FROM users WHERE username = 'tester'").fetchone()[0])
            upsert_device("dev_g_1", uid_user, "Pixel", "android", "0.2.33", db_path=db_p)
            upsert_task("task_g_1", "dev_g_1", "Backup", "tester/Mobile", "one_way", "tester", db_path=db_p)

            payload = b"exact_ten!"
            fhash = hashlib.sha256(payload).hexdigest()

            with mock.patch.object(b_mod, "DB_PATH", db_p), \
                 mock.patch.object(b_mod, "TEMP_DIR", temp_root), \
                 mock.patch.object(b_mod, "STORAGE_DIR", storage_root), \
                 mock.patch.object(b_mod, "verify_active_jwt_user", side_effect=lambda rec, allow_stream_scope=False: rec):
                user_rec = {"username": "tester", "role": "user", "allowed_disks": ["tester"]}
                init_res = b_mod.init_upload(
                    InitUploadRequest(
                        task_id="task_g_1",
                        relative_path="DCIM/g.jpg",
                        file_size=len(payload),
                        file_hash=fhash,
                        total_chunks=1,
                    ),
                    user_rec,
                )
                uid = init_res.upload_id
                with open(os.path.join(temp_root, uid, "chunk_000000.part"), "wb") as fp:
                    fp.write(b"short")

                fake_usage = types.SimpleNamespace(total=1000, used=999, free=1024)
                with mock.patch.object(b_mod.shutil, "disk_usage", return_value=fake_usage):
                    with self.assertRaises(b_mod.HTTPException) as ctx507:
                        b_mod.commit_file(CommitFileRequest(upload_id=uid, modified_time=1700000000), user_rec)
                    self.assertEqual(ctx507.exception.status_code, 507)

                plenty_usage = types.SimpleNamespace(total=10**10, used=0, free=10**10)
                with mock.patch.object(b_mod.shutil, "disk_usage", return_value=plenty_usage):
                    with self.assertRaises(b_mod.HTTPException) as ctx400:
                        b_mod.commit_file(CommitFileRequest(upload_id=uid, modified_time=1700000000), user_rec)
                    self.assertEqual(ctx400.exception.status_code, 400)
                    self.assertTrue(os.path.isdir(os.path.join(temp_root, uid)))

                # Scoped hash check handles empty & valid entries cleanly
                scoped = check_hashes_bulk(
                    "task_g_1",
                    [{"relative_path": "DCIM/g.jpg", "file_size": len(payload), "file_hash": fhash}],
                    db_path=db_p,
                    target_folder="tester/Mobile",
                    storage_dir=storage_root,
                )
                self.assertEqual(len(scoped["needed_files"]), 1)

    def test_allowed_disks_acl_enforced_and_disk_aware_dedup(self):
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            db_p = os.path.join(tmp, "test_acl.db")
            temp_root = os.path.join(tmp, "tmp")
            storage_root = os.path.join(tmp, "storage")
            os.makedirs(temp_root, exist_ok=True)
            os.makedirs(storage_root, exist_ok=True)

            from app.database import (
                init_db, upsert_device, upsert_task, create_upload_session,
                save_chunk_record, commit_file_record, check_hashes_bulk, get_db
            )
            from app.models import InitUploadRequest, CommitFileRequest

            init_db(db_p)
            with get_db(db_p) as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)",
                    ("bob", "hash", "user", '["DiskB"]'),
                )
                uid_bob = int(conn.execute("SELECT id FROM users WHERE username = 'bob'").fetchone()[0])
            upsert_device("dev_bob_acl", uid_bob, "Phone", "android", "0.2.38", db_path=db_p)
            upsert_task("task_bad_disk", "dev_bob_acl", "Bad", "DiskA/Secret", "one_way", "bob", db_path=db_p)
            upsert_task("task_good_disk", "dev_bob_acl", "Good", "DiskB/Phone", "one_way", "bob", db_path=db_p)

            data = b"secret-photo"
            fhash = hashlib.sha256(data).hexdigest()
            bob_rec = {"username": "bob", "role": "user", "allowed_disks": ["DiskB"]}

            with mock.patch.object(b_mod, "DB_PATH", db_p), \
                 mock.patch.object(b_mod, "TEMP_DIR", temp_root), \
                 mock.patch.object(b_mod, "STORAGE_DIR", storage_root), \
                 mock.patch.object(b_mod, "verify_active_jwt_user", return_value=bob_rec):
                # Forbidden disk blocked with 403 on init_upload
                with self.assertRaises(b_mod.HTTPException) as ctx_acl:
                    b_mod.init_upload(
                        InitUploadRequest(
                            task_id="task_bad_disk",
                            relative_path="DCIM/p.jpg",
                            file_size=len(data),
                            file_hash=fhash,
                            total_chunks=1,
                        ),
                        bob_rec,
                    )
                self.assertEqual(ctx_acl.exception.status_code, 403)

                # Even if an upload_session pre-existed, commit_file blocks forbidden disk with 403
                bad_uid = "badacluid12345"
                create_upload_session(bad_uid, "task_bad_disk", "DCIM/p.jpg", len(data), fhash, 1, db_path=db_p)
                save_chunk_record(bad_uid, 0, fhash, len(data), db_path=db_p)
                os.makedirs(os.path.join(temp_root, bad_uid), exist_ok=True)
                with open(os.path.join(temp_root, bad_uid, "chunk_000000.part"), "wb") as fp:
                    fp.write(data)
                with self.assertRaises(b_mod.HTTPException) as ctx_commit_acl:
                    b_mod.commit_file(CommitFileRequest(upload_id=bad_uid, modified_time=1700000000), bob_rec)
                self.assertEqual(ctx_commit_acl.exception.status_code, 403)

                # Allowed disk succeeds and disk-aware dedup verifies target_folder + physical file
                good_uid = "gooduid123456"
                create_upload_session(good_uid, "task_good_disk", "DCIM/p.jpg", len(data), fhash, 1, db_path=db_p)
                save_chunk_record(good_uid, 0, fhash, len(data), db_path=db_p)
                rel_sp = "DiskB/Phone/DCIM/p.jpg"
                full_sp = os.path.join(storage_root, rel_sp)
                os.makedirs(os.path.dirname(full_sp), exist_ok=True)
                with open(full_sp, "wb") as fp:
                    fp.write(data)
                commit_file_record(good_uid, rel_sp, 1700000000, db_path=db_p)

                entry = [{"relative_path": "DCIM/p.jpg", "file_size": len(data), "file_hash": fhash}]
                hit = check_hashes_bulk("task_good_disk", entry, db_path=db_p, target_folder="DiskB/Phone", storage_dir=storage_root)
                self.assertEqual(hit["skipped_count"], 1)

                # Changing destination folder forces re-upload into new folder
                moved = check_hashes_bulk("task_good_disk", entry, db_path=db_p, target_folder="DiskB/NewPhone", storage_dir=storage_root)
                self.assertEqual(len(moved["needed_files"]), 1)

                # Deleting physical file from server forces re-upload
                os.remove(full_sp)
                deleted = check_hashes_bulk("task_good_disk", entry, db_path=db_p, target_folder="DiskB/Phone", storage_dir=storage_root)
                self.assertEqual(len(deleted["needed_files"]), 1)

    def test_canonical_task_merges_v0238_duplicate_safely(self):
        with tempfile.TemporaryDirectory() as tmp:
            _load_backup_module(tmp)
            from app.routers import tasks as t_mod
            from app.database import init_db, upsert_device, upsert_task, get_db
            from app.models import TaskCreateRequest

            db_p = os.path.join(tmp, "test_merge.db")
            storage_root = os.path.join(tmp, "storage")
            os.makedirs(storage_root, exist_ok=True)
            init_db(db_p)

            with get_db(db_p) as conn:
                conn.execute("INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)", ("alice", "h", "user", '["DiskA"]'))
                conn.execute("INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)", ("other", "h", "user", '["DiskA"]'))
                uid_alice = int(conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0])
                uid_other = int(conn.execute("SELECT id FROM users WHERE username = 'other'").fetchone()[0])

            dev_id = "and_22021211rg"
            primary_16 = "android_backup_and_22021211rg"
            dup_v0238 = "android_backup_and_22021211_abcd1234"
            dup_v0239 = "android_backup_and_22021211"
            diff_folder_id = f"{primary_16}_11223344"
            other_user_id = f"{primary_16}_55667788"

            # Legacy backup directory already exists on disk
            os.makedirs(os.path.join(storage_root, "DiskA", "Backup", "MobileBackup", "DCIM"), exist_ok=True)
            with open(os.path.join(storage_root, "DiskA", "Backup", "MobileBackup", "DCIM", "orig_1.jpg"), "wb") as wf:
                wf.write(b"x")

            upsert_device(dev_id, uid_alice, "Phone", "android", "0.2.39", db_path=db_p)
            upsert_device("and_other", uid_other, "Other", "android", "0.2.39", db_path=db_p)
            upsert_task(primary_16, dev_id, "Phone Backup", "DiskA/Backup/MobileBackup", "one_way", "alice", db_path=db_p)
            upsert_task(dup_v0238, dev_id, "Phone Backup", "DiskA/Backup/MobileBackup", "one_way", "alice", db_path=db_p)
            upsert_task(dup_v0239, dev_id, "Phone Backup", "DiskA/Backup/MobileBackup", "one_way", "alice", db_path=db_p)
            upsert_task(diff_folder_id, dev_id, "Phone Backup", "DiskA/Backup/OtherFolder", "one_way", "alice", db_path=db_p)
            upsert_task(other_user_id, "and_other", "Phone Backup", "DiskA/Backup/MobileBackup", "one_way", "other", db_path=db_p)

            with get_db(db_p) as conn:
                conn.execute("UPDATE backup_tasks SET total_files = 3, total_bytes = 300 WHERE task_id = ?", (primary_16,))
                conn.execute("UPDATE backup_tasks SET total_files = 2, total_bytes = 350 WHERE task_id = ?", (dup_v0238,))
                conn.execute("UPDATE backup_tasks SET total_files = 1, total_bytes = 150 WHERE task_id = ?", (dup_v0239,))
                for idx in range(1, 4):
                    conn.execute(
                        "INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status) VALUES (?, ?, ?, ?, ?, ?, 'active')",
                        (primary_16, f"DCIM/orig_{idx}.jpg", 100, f"ho{idx}", 1700000000 + idx, f"DiskA/Backup/MobileBackup/DCIM/orig_{idx}.jpg"),
                    )
                conn.execute(
                    "INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status) VALUES (?, ?, ?, ?, ?, ?, 'active')",
                    (dup_v0238, "DCIM/orig_1.jpg", 100, "ho1", 1700000001, "DiskA/Backup/MobileBackup/DCIM/orig_1.jpg"),
                )
                conn.execute(
                    "INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status) VALUES (?, ?, ?, ?, ?, ?, 'active')",
                    (dup_v0238, "DCIM/new_from_v0238.jpg", 250, "h2", 1700000100, "DiskA/Backup/MobileBackup/DCIM/new_from_v0238.jpg"),
                )
                conn.execute(
                    "INSERT INTO files (task_id, relative_path, file_size, file_hash, modified_time, storage_path, status) VALUES (?, ?, ?, ?, ?, ?, 'active')",
                    (dup_v0239, "DCIM/new_from_v0239.jpg", 150, "h3", 1700000200, "DiskA/Backup/MobileBackup/DCIM/new_from_v0239.jpg"),
                )

            alice_caller = {"user_id": uid_alice, "username": "alice", "role": "user", "is_admin": False, "allowed_disks": ["DiskA"]}
            with mock.patch.object(t_mod, "DB_PATH", db_p), mock.patch.object(t_mod, "STORAGE_DIR", storage_root):
                # Even if client submits an arbitrary new/different task_id for same (device, user, target_folder),
                # server returns the primary canonical task and merges both duplicates into it.
                resp = t_mod.create_or_update_task(
                    TaskCreateRequest(
                        task_id="android_backup_arbitrary_new_id",
                        device_id=dev_id,
                        task_name="Phone Backup",
                        target_folder="DiskA/Backup/MobileBackup",
                        sync_mode="one_way",
                    ),
                    alice_caller,
                )

            self.assertEqual(resp.task_id, primary_16)
            self.assertEqual(resp.total_files, 5)
            self.assertEqual(resp.total_bytes, 700)
            with get_db(db_p) as conn:
                tasks = {r["task_id"] for r in conn.execute("SELECT task_id FROM backup_tasks").fetchall()}
                self.assertIn(primary_16, tasks)
                self.assertNotIn(dup_v0238, tasks)
                self.assertNotIn(dup_v0239, tasks)
                self.assertNotIn("android_backup_arbitrary_new_id", tasks)
                self.assertIn(diff_folder_id, tasks)
                self.assertIn(other_user_id, tasks)
                merged_paths = {r["relative_path"] for r in conn.execute("SELECT relative_path FROM files WHERE task_id = ?", (primary_16,)).fetchall()}
                self.assertEqual(
                    merged_paths,
                    {"DCIM/orig_1.jpg", "DCIM/orig_2.jpg", "DCIM/orig_3.jpg", "DCIM/new_from_v0238.jpg", "DCIM/new_from_v0239.jpg"},
                )

            with mock.patch.object(t_mod, "DB_PATH", db_p):
                del_res = t_mod.delete_task(diff_folder_id, alice_caller)
                self.assertEqual(del_res["status"], "deleted")
                with get_db(db_p) as conn:
                    rem = {r["task_id"] for r in conn.execute("SELECT task_id FROM backup_tasks").fetchall()}
                    self.assertNotIn(diff_folder_id, rem)

    def test_backup_folder_marker_created_and_blocks_unmounted_empty_target(self):
        import json
        import shutil
        with tempfile.TemporaryDirectory() as tmp:
            b_mod = _load_backup_module(tmp)
            from app.routers import tasks as t_mod
            from app.database import init_db, upsert_device, get_db
            from app.models import TaskCreateRequest, InitUploadRequest
            from app.services.backup_marker import BACKUP_MARKER_DIR_NAME, BACKUP_MARKER_FILE_NAME

            db_p = os.path.join(tmp, "test_marker.db")
            storage_root = os.path.join(tmp, "storage")
            os.makedirs(storage_root, exist_ok=True)
            init_db(db_p)

            with get_db(db_p) as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, allowed_disks) VALUES (?, ?, ?, ?)",
                    ("alice", "h", "user", '["DiskA"]'),
                )
                uid_alice = int(conn.execute("SELECT id FROM users WHERE username = 'alice'").fetchone()[0])

            dev_id = "and_marker_dev1"
            task_id = "android_backup_and_marker_dev1"
            upsert_device(dev_id, uid_alice, "Phone", "android", "0.2.40", db_path=db_p)
            caller = {"user_id": uid_alice, "username": "alice", "role": "user", "is_admin": False, "allowed_disks": ["DiskA"]}
            user_rec = {"username": "alice", "role": "user", "allowed_disks": ["DiskA"]}

            with mock.patch.object(t_mod, "DB_PATH", db_p), \
                 mock.patch.object(t_mod, "STORAGE_DIR", storage_root), \
                 mock.patch.object(b_mod, "DB_PATH", db_p), \
                 mock.patch.object(b_mod, "STORAGE_DIR", storage_root), \
                 mock.patch.object(b_mod, "verify_active_jwt_user", return_value=user_rec):
                # 1. Brand-new backup task creates .myserver-backup/marker.json
                t_mod.create_or_update_task(
                    TaskCreateRequest(
                        task_id=task_id,
                        device_id=dev_id,
                        task_name="Phone Backup",
                        target_folder="DiskA/Backup/MobileBackup",
                        sync_mode="one_way",
                    ),
                    caller,
                )
                target_abs = os.path.join(storage_root, "DiskA", "Backup", "MobileBackup")
                marker_file = os.path.join(target_abs, BACKUP_MARKER_DIR_NAME, BACKUP_MARKER_FILE_NAME)
                self.assertTrue(os.path.isfile(marker_file))
                with open(marker_file, "r", encoding="utf-8") as rf:
                    meta = json.load(rf)
                self.assertEqual(meta["task_id"], task_id)
                self.assertEqual(meta["username"], "alice")
                self.assertEqual(meta["target_folder"], "DiskA/Backup/MobileBackup")

                # Simulate an already populated backup task whose marker & files disappeared (e.g. unmounted disk)
                with get_db(db_p) as conn:
                    conn.execute("UPDATE backup_tasks SET total_files = 100 WHERE task_id = ?", (task_id,))
                shutil.rmtree(os.path.join(target_abs, BACKUP_MARKER_DIR_NAME))

                # 2. Empty directory + missing marker with total_files > 0 -> blocked with 503
                with self.assertRaises(b_mod.HTTPException) as ctx_t:
                    t_mod.create_or_update_task(
                        TaskCreateRequest(
                            task_id=task_id,
                            device_id=dev_id,
                            task_name="Phone Backup",
                            target_folder="DiskA/Backup/MobileBackup",
                            sync_mode="one_way",
                        ),
                        caller,
                    )
                self.assertEqual(ctx_t.exception.status_code, 503)

                with self.assertRaises(b_mod.HTTPException) as ctx_u:
                    b_mod.init_upload(
                        InitUploadRequest(
                            task_id=task_id,
                            relative_path="DCIM/a.jpg",
                            file_size=10,
                            file_hash=hashlib.sha256(b"0123456789").hexdigest(),
                            total_chunks=1,
                        ),
                        user_rec,
                    )
                self.assertEqual(ctx_u.exception.status_code, 503)

                # 3. Non-empty legacy folder without marker -> safely bootstraps marker.json
                os.makedirs(os.path.join(target_abs, "DCIM"), exist_ok=True)
                with open(os.path.join(target_abs, "DCIM", "existing.jpg"), "wb") as wf:
                    wf.write(b"legacy")
                resp_legacy = t_mod.create_or_update_task(
                    TaskCreateRequest(
                        task_id=task_id,
                        device_id=dev_id,
                        task_name="Phone Backup",
                        target_folder="DiskA/Backup/MobileBackup",
                        sync_mode="one_way",
                    ),
                    caller,
                )
                self.assertEqual(resp_legacy.task_id, task_id)
                self.assertTrue(os.path.isfile(marker_file))


if __name__ == "__main__":
    unittest.main()
