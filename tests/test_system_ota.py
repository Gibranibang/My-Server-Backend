"""
Unit & Regression Tests for MyServer Native Backend OTA Update Engine (v1.2.7).
Covers staged extraction, stale file cleanup, installer/compose isolation,
Dockerfile/requirements rebuild detection, backup retention pruning, rollback on
sync failure, thread-safe VM scheduler shutdown, and non-zero exit (code 1) restart.
"""

import asyncio
import io
import os
import shutil
import sys
import tempfile
import threading
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from app.services import ota_utils
from app.services import vm_scheduler


def _build_zip_bytes(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for name, data in entries.items():
            zf.writestr(name, data)
    return buf.getvalue()


def _make_stub_system_module():
    """Mengimpor app.routers.system dengan stub ringan jika fastapi/pydantic belum terpasang."""
    added_or_replaced = {}
    orig_modules = {
        k: sys.modules.get(k)
        for k in ("fastapi", "pydantic", "app.models", "app.auth", "app.routers.auth", "app.routers.system")
    }

    if "pydantic" not in sys.modules:
        pydantic_mod = types.ModuleType("pydantic")

        class _BaseModel:
            def __init__(self, **kwargs):
                for k, v in kwargs.items():
                    setattr(self, k, v)

        def _Field(default=..., **kwargs):
            return None if default is ... else default

        def _ConfigDict(**kwargs):
            return dict(kwargs)

        def _model_validator(**kwargs):
            return lambda fn: fn

        pydantic_mod.BaseModel = _BaseModel
        pydantic_mod.Field = _Field
        pydantic_mod.ConfigDict = _ConfigDict
        pydantic_mod.model_validator = _model_validator
        sys.modules["pydantic"] = pydantic_mod
        added_or_replaced["pydantic"] = pydantic_mod

    if "fastapi" not in sys.modules:
        fastapi_mod = types.ModuleType("fastapi")

        class _APIRouter:
            def __init__(self, **kwargs):
                pass

            def get(self, *args, **kwargs):
                return lambda fn: fn

            def post(self, *args, **kwargs):
                return lambda fn: fn

            def put(self, *args, **kwargs):
                return lambda fn: fn

            def delete(self, *args, **kwargs):
                return lambda fn: fn

        class _HTTPException(Exception):
            def __init__(self, status_code=400, detail=""):
                super().__init__(detail)
                self.status_code = status_code
                self.detail = detail

        class _status:
            HTTP_400_BAD_REQUEST = 400
            HTTP_401_UNAUTHORIZED = 401
            HTTP_403_FORBIDDEN = 403

        class _UploadFile:
            def __init__(self, filename="update.zip", data=b""):
                self.filename = filename
                self._data = data

            async def read(self):
                return self._data

        fastapi_mod.APIRouter = _APIRouter
        fastapi_mod.UploadFile = _UploadFile
        fastapi_mod.File = lambda default=..., **kw: default
        fastapi_mod.Form = lambda default=..., **kw: default
        fastapi_mod.Header = lambda default=None, **kw: default
        fastapi_mod.Query = lambda default=None, **kw: default
        fastapi_mod.Depends = lambda fn=None: fn
        fastapi_mod.HTTPException = _HTTPException
        fastapi_mod.status = _status
        sys.modules["fastapi"] = fastapi_mod
        added_or_replaced["fastapi"] = fastapi_mod

    sys.modules.pop("app.routers.system", None)
    sys.modules.pop("app.routers.auth", None)
    sys.modules.pop("app.auth", None)
    sys.modules.pop("app.models", None)
    import importlib
    sys_mod = importlib.import_module("app.routers.system")
    return sys_mod, orig_modules


def _restore_modules(orig_modules: dict):
    for name, mod in orig_modules.items():
        if mod is None:
            sys.modules.pop(name, None)
        else:
            sys.modules[name] = mod


class TestBackendOtaEngine(unittest.TestCase):
    def test_clean_sync_removes_orphans_and_isolates_root_scripts(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(os.path.join(app_dir, "routers"), exist_ok=True)
            os.makedirs(os.path.join(app_dir, "__pycache__"), exist_ok=True)
            os.makedirs(data_dir, exist_ok=True)

            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.2.6"\n')
            with open(os.path.join(app_dir, "old_deleted_module.py"), "w", encoding="utf-8") as f:
                f.write("# legacy file that must be pruned\n")
            with open(os.path.join(app_dir, "routers", "legacy.py"), "w", encoding="utf-8") as f:
                f.write("# removed router\n")
            with open(os.path.join(app_dir, "__pycache__", "old.cpython-313.pyc"), "wb") as f:
                f.write(b"stale-pyc")

            zip_path = os.path.join(tmp, "update.zip")
            with open(zip_path, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.2.7"\n',
                    "app/main.py": "# main v1.2.7\n",
                    "app/routers/system.py": "# system v1.2.7\n",
                    "install_zimaos.sh": "#!/bin/bash\necho installer\n",
                    "docker-compose.yml": "services:\n  api:\n",
                    "run_server.bat": "@echo off\n",
                    "README.md": "# readme\n",
                }))

            res = ota_utils.apply_ota_zip(
                temp_zip=zip_path,
                app_dir=app_dir,
                base_dir=base_dir,
                data_dir=data_dir,
                current_version="1.2.6",
            )

            self.assertEqual(res["new_version"], "1.2.7")
            self.assertEqual(res["files_extracted"], 3)
            self.assertEqual(res["files_removed"], 2)
            self.assertEqual(res["boot_id"], ota_utils.get_process_boot_id())
            self.assertTrue(res["rebuild_required"])
            self.assertFalse(os.path.exists(os.path.join(app_dir, "old_deleted_module.py")))
            self.assertFalse(os.path.exists(os.path.join(app_dir, "routers", "legacy.py")))
            self.assertFalse(os.path.exists(os.path.join(app_dir, "__pycache__", "old.cpython-313.pyc")))
            self.assertTrue(os.path.isfile(os.path.join(app_dir, "main.py")))
            self.assertFalse(os.path.exists(os.path.join(base_dir, "install_zimaos.sh")))
            self.assertFalse(os.path.exists(os.path.join(base_dir, "docker-compose.yml")))
            self.assertFalse(os.path.exists(os.path.join(base_dir, "run_server.bat")))

    def test_flat_archive_supported_and_zipslip_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)

            zip_path = os.path.join(tmp, "flat.zip")
            with open(zip_path, "wb") as f:
                f.write(_build_zip_bytes({
                    "config.py": 'SERVER_VERSION = "1.2.8"\n',
                    "../../escape.txt": "pwned",
                }))

            res = ota_utils.apply_ota_zip(
                temp_zip=zip_path,
                app_dir=app_dir,
                base_dir=base_dir,
                data_dir=data_dir,
                current_version="1.2.7",
            )
            self.assertEqual(res["new_version"], "1.2.8")
            self.assertFalse(os.path.exists(os.path.join(tmp, "escape.txt")))

            empty_zip = os.path.join(tmp, "empty_traversal.zip")
            with open(empty_zip, "wb") as f:
                f.write(_build_zip_bytes({"../../only_bad.txt": "bad"}))

            with self.assertRaises(ValueError):
                ota_utils.apply_ota_zip(
                    temp_zip=empty_zip,
                    app_dir=app_dir,
                    base_dir=base_dir,
                    data_dir=data_dir,
                    current_version="1.2.8",
                )

    def test_detects_rebuild_required_when_requirements_or_dockerfile_change(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.2.6"\n')
            with open(os.path.join(base_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                f.write("fastapi==0.115.0\n")
            with open(os.path.join(base_dir, "Dockerfile"), "w", encoding="utf-8") as f:
                f.write("FROM python:3.11-slim\n")

            same_zip = os.path.join(tmp, "same.zip")
            with open(same_zip, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.2.7"\n',
                    "requirements.txt": "fastapi==0.115.0\r\n",
                    "Dockerfile": "FROM python:3.11-slim\n",
                }))
            res_same = ota_utils.apply_ota_zip(same_zip, app_dir, base_dir, data_dir, "1.2.6")
            self.assertFalse(res_same["rebuild_required"])

            req_zip = os.path.join(tmp, "req_changed.zip")
            with open(req_zip, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.2.8"\n',
                    "requirements.txt": "fastapi==0.115.0\nhttpx==0.27.0\n",
                    "Dockerfile": "FROM python:3.11-slim\n",
                }))
            res_req = ota_utils.apply_ota_zip(req_zip, app_dir, base_dir, data_dir, "1.2.7")
            self.assertTrue(res_req["rebuild_required"])
            # Pastikan requirements.txt container berjalan tidak ditimpa palsu
            with open(os.path.join(base_dir, "requirements.txt"), "r", encoding="utf-8") as f:
                self.assertEqual(f.read(), "fastapi==0.115.0\n")

    def test_apply_ota_zip_sets_rebuild_required_when_dockerfile_missing_in_old_container(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.3.0"\n')
            # Simulasi container v1.3.0: hanya memiliki requirements.txt, tanpa Dockerfile & docker-compose.yml
            with open(os.path.join(base_dir, "requirements.txt"), "w", encoding="utf-8") as f:
                f.write("fastapi==0.115.0\n")

            zip_path = os.path.join(tmp, "upgrade_v140.zip")
            with open(zip_path, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.4.0"\n',
                    "requirements.txt": "fastapi==0.115.0\n",
                    "Dockerfile": "FROM python:3.11-slim\n",
                    "docker-compose.yml": "name: myserver-backend\n",
                }))

            res = ota_utils.apply_ota_zip(zip_path, app_dir, base_dir, data_dir, "1.3.0")
            self.assertTrue(res["rebuild_required"])

    def test_apply_ota_zip_sets_rebuild_required_on_compose_change_and_normalizes_crlf(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.4.0"\n')
            with open(os.path.join(base_dir, "requirements.txt"), "wb") as f:
                f.write(b"fastapi==0.115.0\n")
            with open(os.path.join(base_dir, "Dockerfile"), "wb") as f:
                f.write(b"FROM python:3.11-slim\nRUN echo ok\n")
            with open(os.path.join(base_dir, "docker-compose.yml"), "wb") as f:
                f.write(b"name: myserver-backend\nservices:\n  myserver-backend:\n    network_mode: host\n")

            same_crlf_zip = os.path.join(tmp, "same_crlf.zip")
            with open(same_crlf_zip, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.4.1"\n',
                    "requirements.txt": "fastapi==0.115.0\r\n",
                    "Dockerfile": "FROM python:3.11-slim\r\nRUN echo ok\r\n",
                    "docker-compose.yml": "name: myserver-backend\r\nservices:\r\n  myserver-backend:\r\n    network_mode: host\r\n",
                }))
            res_same = ota_utils.apply_ota_zip(same_crlf_zip, app_dir, base_dir, data_dir, "1.4.0")
            self.assertFalse(res_same["rebuild_required"])

            compose_changed_zip = os.path.join(tmp, "compose_changed.zip")
            with open(compose_changed_zip, "wb") as f:
                f.write(_build_zip_bytes({
                    "app/config.py": 'SERVER_VERSION = "1.4.4"\n',
                    "requirements.txt": "fastapi==0.115.0\r\n",
                    "Dockerfile": "FROM python:3.11-slim\r\nRUN echo ok\r\n",
                    "docker-compose.yml": "name: myserver-backend\nservices:\n  myserver-backend:\n    network_mode: host\n    privileged: true\n",
                }))
            res_changed = ota_utils.apply_ota_zip(compose_changed_zip, app_dir, base_dir, data_dir, "1.4.1")
            self.assertTrue(res_changed["rebuild_required"])

    def test_prunes_old_backups_keeping_latest_three(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)
            os.makedirs(data_dir, exist_ok=True)
            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.2.6"\n')

            for idx in range(1, 5):
                bdir = os.path.join(data_dir, f"backup_app_20261114_00000{idx}")
                os.makedirs(bdir, exist_ok=True)
                os.utime(bdir, (1700000000 + idx, 1700000000 + idx))

            zip_path = os.path.join(tmp, "ota.zip")
            with open(zip_path, "wb") as f:
                f.write(_build_zip_bytes({"app/config.py": 'SERVER_VERSION = "1.2.7"\n'}))

            res = ota_utils.apply_ota_zip(zip_path, app_dir, base_dir, data_dir, "1.2.6", keep_backups=3)
            self.assertEqual(res["backups_pruned"], 2)
            remaining = sorted(d for d in os.listdir(data_dir) if d.startswith("backup_app_"))
            self.assertEqual(len(remaining), 3)
            self.assertNotIn("backup_app_20261114_000001", remaining)
            self.assertNotIn("backup_app_20261114_000002", remaining)

    def test_rollback_restores_previous_app_when_sync_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            base_dir = os.path.join(tmp, "srv")
            app_dir = os.path.join(base_dir, "app")
            data_dir = os.path.join(base_dir, "data")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "config.py"), "w", encoding="utf-8") as f:
                f.write('SERVER_VERSION = "1.2.6"\n')
            with open(os.path.join(app_dir, "keep_me.py"), "w", encoding="utf-8") as f:
                f.write("ORIGINAL = True\n")

            zip_path = os.path.join(tmp, "ota.zip")
            with open(zip_path, "wb") as f:
                f.write(_build_zip_bytes({"app/config.py": 'SERVER_VERSION = "1.2.7"\n'}))

            real_sync = ota_utils.sync_directory_clean
            calls = {"n": 0}

            def _flaky_sync(src_dir, dst_dir):
                calls["n"] += 1
                if calls["n"] == 1:
                    with open(os.path.join(dst_dir, "config.py"), "w", encoding="utf-8") as f:
                        f.write('SERVER_VERSION = "BROKEN"\n')
                    raise RuntimeError("simulated IO error")
                return real_sync(src_dir, dst_dir)

            with mock.patch.object(ota_utils, "sync_directory_clean", side_effect=_flaky_sync):
                with self.assertRaises(RuntimeError):
                    ota_utils.apply_ota_zip(zip_path, app_dir, base_dir, data_dir, "1.2.6")

            with open(os.path.join(app_dir, "config.py"), "r", encoding="utf-8") as f:
                self.assertIn("1.2.6", f.read())
            self.assertTrue(os.path.isfile(os.path.join(app_dir, "keep_me.py")))

    def test_vm_scheduler_stop_threadsafe_from_worker_thread(self):
        async def _exercise():
            async def _dummy_loop():
                try:
                    while True:
                        await asyncio.sleep(5.0)
                except asyncio.CancelledError:
                    raise

            orig_loop = vm_scheduler.vm_scheduler_worker_loop
            vm_scheduler._scheduler_running = False
            vm_scheduler._scheduler_task = None
            vm_scheduler._scheduler_loop = None

            with mock.patch.object(vm_scheduler, "vm_scheduler_worker_loop", side_effect=_dummy_loop):
                vm_scheduler.start_vm_scheduler()
                task_ref = vm_scheduler._scheduler_task
                self.assertIsNotNone(task_ref)
                err_box = []

                def _stopper():
                    try:
                        vm_scheduler.stop_vm_scheduler()
                    except Exception as e:
                        err_box.append(e)

                t = threading.Thread(target=_stopper)
                t.start()
                t.join(timeout=2.0)
                await asyncio.sleep(0.05)
                self.assertFalse(err_box)
                self.assertFalse(vm_scheduler._scheduler_running)
                self.assertTrue(task_ref.cancelled() or task_ref.done())
            vm_scheduler.vm_scheduler_worker_loop = orig_loop

        asyncio.run(_exercise())

    def test_system_router_health_and_ota_exit_code_1_and_scheduler_stop(self):
        import app.config as app_config
        import app.database as app_db

        sys_mod, orig_modules = _make_stub_system_module()
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH
        orig_data_dir = app_config.DATA_DIR
        try:
            with tempfile.TemporaryDirectory() as tmp:
                test_db = os.path.join(tmp, "ota_test.db")
                app_config.DATA_DIR = tmp
                app_config.DB_PATH = test_db
                app_db.DB_PATH = test_db
                app_db.init_db(test_db)

                admin_u = app_db.create_or_update_user(
                    username="ops_admin",
                    password="AdminPassword!1",
                    role="admin",
                    allowed_disks=[],
                    db_path=test_db,
                )
                temp_admin = app_db.create_or_update_user(
                    username="temp_admin",
                    password="TempPassword!1",
                    role="admin",
                    allowed_disks=[],
                    db_path=test_db,
                )
                std_u = app_db.create_or_update_user(
                    username="standard_user",
                    password="UserPassword!1",
                    role="user",
                    allowed_disks=["Media"],
                    db_path=test_db,
                )

                import app.auth as app_auth

                admin_jwt = {"sub": "ops_admin", "uid": admin_u["id"], "role": "admin"}
                std_jwt = {"sub": "standard_user", "uid": std_u["id"], "role": "user"}
                stream_tok_payload = app_auth.verify_access_token(
                    app_auth.create_stream_token("ops_admin", admin_u["id"], "Media/clip.mp4")
                )
                deleted_admin_jwt = {"sub": "temp_admin", "uid": temp_admin["id"], "role": "admin"}
                app_db.delete_user_by_id(temp_admin["id"], db_path=test_db)

                health = sys_mod.get_health()
                self.assertEqual(health.status, "ok")
                from app.config import SERVER_VERSION
                self.assertEqual(health.version, SERVER_VERSION)
                self.assertEqual(health.boot_id, ota_utils.get_process_boot_id())

                fake_ota_result = {
                    "new_version": "1.2.7",
                    "backup_dir": "/tmp/backup_app_1",
                    "extracted_files": ["config.py"],
                    "files_extracted": 1,
                    "files_removed": 2,
                    "rebuild_required": True,
                    "backups_pruned": 1,
                    "boot_id": ota_utils.get_process_boot_id(),
                }

                class _FakeUpload:
                    filename = "MyServer-Backend-ZimaOS.zip"

                    async def read(self):
                        return _build_zip_bytes({"app/config.py": 'SERVER_VERSION = "1.2.7"\n'})

                # CR-03 & CR-04 negative checks before executing OTA
                with self.assertRaises(sys_mod.HTTPException) as ctx_unauth:
                    asyncio.run(sys_mod.update_system_backend(file=_FakeUpload(), username="admin", password=None, zimaos_token=None, current_user=None))
                self.assertEqual(ctx_unauth.exception.status_code, 401)

                with self.assertRaises(sys_mod.HTTPException) as ctx_std:
                    asyncio.run(sys_mod.update_system_backend(file=_FakeUpload(), username=None, password=None, zimaos_token=None, current_user=std_jwt))
                self.assertEqual(ctx_std.exception.status_code, 403)

                with self.assertRaises(sys_mod.HTTPException) as ctx_stream:
                    asyncio.run(sys_mod.update_system_backend(file=_FakeUpload(), username=None, password=None, zimaos_token=None, current_user=stream_tok_payload))
                self.assertEqual(ctx_stream.exception.status_code, 403)

                with self.assertRaises(sys_mod.HTTPException) as ctx_deleted:
                    asyncio.run(sys_mod.update_system_backend(file=_FakeUpload(), username=None, password=None, zimaos_token=None, current_user=deleted_admin_jwt))
                self.assertEqual(ctx_deleted.exception.status_code, 401)

                # CR-04: control_system_power must fail closed for missing role / standard user / deleted admin
                with self.assertRaises(sys_mod.HTTPException) as ctx_pwr_std:
                    sys_mod.control_system_power(
                        sys_mod.PowerControlRequest(action="restart"),
                        current_user={"sub": "standard_user", "uid": std_u["id"]},
                    )
                self.assertEqual(ctx_pwr_std.exception.status_code, 403)

                with self.assertRaises(sys_mod.HTTPException) as ctx_pwr_del:
                    sys_mod.control_system_power(
                        sys_mod.PowerControlRequest(action="restart"),
                        current_user=deleted_admin_jwt,
                    )
                self.assertEqual(ctx_pwr_del.exception.status_code, 401)

                recorded = {"exit_code": None, "stopped": False}
                exit_event = threading.Event()
                created_threads = []

                def _capture_exit(code):
                    recorded["exit_code"] = code
                    exit_event.set()

                def _capture_stop():
                    recorded["stopped"] = True

                real_thread = threading.Thread

                def _sync_fast_thread(*args, **kwargs):
                    t = real_thread(*args, **kwargs)
                    created_threads.append(t)
                    return t

                with (
                    mock.patch("zipfile.is_zipfile", return_value=True),
                    mock.patch.object(sys_mod, "DATA_DIR", tmp),
                    mock.patch.object(sys_mod, "apply_ota_zip", return_value=fake_ota_result),
                    mock.patch.object(sys_mod, "log_activity", return_value=None),
                    mock.patch.object(sys_mod.os, "_exit", side_effect=_capture_exit),
                    mock.patch.object(sys_mod.time, "sleep", return_value=None),
                    mock.patch.object(sys_mod.threading, "Thread", side_effect=_sync_fast_thread),
                    mock.patch.object(vm_scheduler, "stop_vm_scheduler", side_effect=_capture_stop),
                ):
                    resp = asyncio.run(
                        sys_mod.update_system_backend(
                            file=_FakeUpload(),
                            username=None,
                            password=None,
                            zimaos_token=None,
                            current_user=admin_jwt,
                        )
                    )
                    self.assertEqual(resp.status, "success")
                    self.assertEqual(resp.files_removed, 2)
                    self.assertTrue(resp.rebuild_required)
                    self.assertEqual(resp.backups_pruned, 1)
                    self.assertEqual(resp.boot_id, ota_utils.get_process_boot_id())
                    for t in created_threads:
                        t.join(timeout=2.0)

                self.assertTrue(exit_event.is_set())
                self.assertTrue(recorded["stopped"])
                self.assertEqual(recorded["exit_code"], 1)
        finally:
            app_config.DATA_DIR = orig_data_dir
            app_config.DB_PATH = orig_cfg_db
            app_db.DB_PATH = orig_mod_db
            _restore_modules(orig_modules)

    def test_dev_server_ota_requires_admin_auth_and_rejects_unauth_or_non_admin(self):
        import json
        import urllib.error
        import urllib.request
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db
        import dev_server

        orig_data = app_config.DATA_DIR
        orig_storage = app_config.STORAGE_DIR
        orig_cfg_db = app_config.DB_PATH
        orig_mod_db = app_db.DB_PATH

        def _multipart_body(fields: dict, file_bytes: bytes):
            boundary = "----MyServerOtaTestBoundary"
            chunks = []
            for k, v in fields.items():
                chunks.append(
                    f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n".encode("utf-8")
                )
            chunks.append(
                f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"ota.zip\"\r\n"
                f"Content-Type: application/zip\r\n\r\n".encode("utf-8")
                + file_bytes
                + f"\r\n--{boundary}--\r\n".encode("utf-8")
            )
            return boundary, b"".join(chunks)

        with tempfile.TemporaryDirectory() as tmp:
            data_dir = os.path.join(tmp, "data")
            storage_dir = os.path.join(tmp, "storage")
            db_path = os.path.join(data_dir, "backup_meta.db")
            os.makedirs(data_dir, exist_ok=True)
            os.makedirs(storage_dir, exist_ok=True)
            app_config.DATA_DIR = data_dir
            app_config.STORAGE_DIR = storage_dir
            app_config.DB_PATH = db_path
            app_db.DB_PATH = db_path
            app_db.init_db(db_path)

            adm = app_db.create_or_update_user("admin", "AdminSecret!9", role="admin", allowed_disks=[], db_path=db_path)
            std_u = app_db.create_or_update_user("standard_user", "UserSecret!9", role="user", allowed_disks=["Media"], db_path=db_path)
            adm_tok = app_auth.create_access_token("admin", adm["id"], role="admin")
            std_tok = app_auth.create_access_token("standard_user", std_u["id"], role="user")

            srv = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                zip_payload = _build_zip_bytes({"app/config.py": 'SERVER_VERSION = "1.4.1"\n'})

                def _post_ota(fields, token=None):
                    boundary, body = _multipart_body(fields, zip_payload)
                    hdrs = {"Content-Type": f"multipart/form-data; boundary={boundary}"}
                    if token:
                        hdrs["Authorization"] = f"Bearer {token}"
                    req = urllib.request.Request(
                        f"http://127.0.0.1:{port}/api/v1/system/update",
                        data=body,
                        headers=hdrs,
                        method="POST",
                    )
                    try:
                        with urllib.request.urlopen(req, timeout=5.0) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                    except urllib.error.HTTPError as e:
                        return e.code, json.loads(e.read().decode("utf-8"))

                # Unauthenticated / spoofed username-only rejected 401
                st1, _ = _post_ota({})
                self.assertEqual(st1, 401)
                st2, _ = _post_ota({"username": "admin"})
                self.assertEqual(st2, 401)
                st3, _ = _post_ota({"username": "admin", "password": "wrong"})
                self.assertEqual(st3, 401)

                # Non-admin user JWT rejected 403
                st4, _ = _post_ota({}, token=std_tok)
                self.assertEqual(st4, 403)

                # Admin Bearer JWT accepted cleanly
                fake_res = {
                    "new_version": "1.4.1",
                    "backup_dir": os.path.join(data_dir, "bak"),
                    "extracted_files": ["config.py"],
                    "files_extracted": 1,
                    "files_removed": 0,
                    "rebuild_required": False,
                    "backups_pruned": 0,
                    "boot_id": ota_utils.get_process_boot_id(),
                }
                orig_thread_cls = threading.Thread
                started_restart = []

                def _fake_thread(*args, **kwargs):
                    target = kwargs.get("target")
                    if target and getattr(target, "__name__", "") == "_delayed_restart":
                        started_restart.append(target)
                        return mock.MagicMock()
                    return orig_thread_cls(*args, **kwargs)

                with (
                    mock.patch("zipfile.is_zipfile", return_value=True),
                    mock.patch.object(dev_server, "apply_ota_zip", return_value=fake_res),
                    mock.patch.object(dev_server.threading, "Thread", side_effect=_fake_thread),
                ):
                    st5, body5 = _post_ota({}, token=adm_tok)
                    self.assertEqual(st5, 200)
                    self.assertEqual(body5["status"], "success")
                    self.assertEqual(len(started_restart), 1)
            finally:
                srv.shutdown()
                srv.server_close()
                t.join(timeout=2.0)
                app_config.DATA_DIR = orig_data
                app_config.STORAGE_DIR = orig_storage
                app_config.DB_PATH = orig_cfg_db
                app_db.DB_PATH = orig_mod_db

    def test_dev_server_health_exposes_boot_id_and_version(self):
        import json
        import urllib.request
        import dev_server

        srv = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2.0) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            self.assertEqual(data["status"], "ok")
            from app.config import SERVER_VERSION
            self.assertEqual(data["version"], SERVER_VERSION)
            self.assertEqual(data["boot_id"], ota_utils.get_process_boot_id())
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
