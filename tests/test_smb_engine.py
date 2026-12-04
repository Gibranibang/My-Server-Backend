"""
Unit & Integration Tests for MyServer Standalone SMB Engine, Auth Bootstrap,
and JWT-Protected Storage ACL.
"""

import json
import os
import subprocess
import sys
import shutil
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Optional
from unittest import mock
from unittest.mock import patch, MagicMock

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
import app.models as app_models
from app.auth import create_access_token, HTTPException


class TestTask1SmbEngineTracer(unittest.TestCase):
    """Task 1: SQLite SMB persistence, model shims, smb_manager, and /api/v1/smb/* router."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_smb_test_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)

        self._orig_data_dir = app_config.DATA_DIR
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_db_path = app_config.DB_PATH
        self._orig_db_module_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path

        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DATA_DIR = self._orig_data_dir
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DB_PATH = self._orig_db_path
        app_db.DB_PATH = self._orig_db_module_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_database_system_settings_and_encrypted_smb_password(self):
        """SMB-01 / D-01: system_settings table, smb_password_enc column, and round-trip encryption."""
        with app_db.get_db(self.db_path) as conn:
            tables = {
                r["name"]
                for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            self.assertIn("system_settings", tables)
            user_cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
            self.assertIn("smb_password_enc", user_cols)

        self.assertFalse(app_db.has_password_configured_users(self.db_path))

        created = app_db.create_or_update_user(
            "member_1",
            password="SecretSmbPassword!123",
            role="user",
            allowed_disks=["Media"],
            db_path=self.db_path,
        )
        self.assertEqual(created["username"], "member_1")
        self.assertTrue(app_db.has_password_configured_users(self.db_path))

        # list_all_users must never leak smb_password_enc or password_hash
        public_users = app_db.list_all_users(self.db_path)
        self.assertEqual(len(public_users), 1)
        self.assertNotIn("smb_password_enc", public_users[0])
        self.assertNotIn("password_hash", public_users[0])

        secrets_users = app_db.list_users_with_smb_secrets(self.db_path)
        self.assertEqual(len(secrets_users), 1)
        enc = secrets_users[0]["smb_password_enc"]
        self.assertTrue(enc.startswith("enc1:"))
        self.assertNotIn("SecretSmbPassword", enc)
        self.assertEqual(app_db.decrypt_smb_password(enc), "SecretSmbPassword!123")

        app_db.set_system_setting("smb_mode", "backend", self.db_path)
        self.assertEqual(app_db.get_system_setting("smb_mode", "zimaos", self.db_path), "backend")

    def test_02_models_stdlib_shim_mutable_defaults_isolated(self):
        """Pitfall 3: app.models runs on host Python without pydantic and clones mutable defaults."""
        req_a = app_models.UserCreateRequest(username="u1", password="p1")
        req_b = app_models.UserCreateRequest(username="u2", password="p2")
        req_a.allowed_disks.append("Media")
        self.assertEqual(req_b.allowed_disks, [])

        smb_req = app_models.SmbModeRequest(mode="backend")
        self.assertEqual(smb_req.mode, "backend")
        bs = app_models.BootstrapStatusResponse(needs_bootstrap=True, total_users=0)
        self.assertTrue(bs.needs_bootstrap)

    def test_03_generate_smb_conf_acl_and_custom_admin_access(self):
        """SMB-01 / D-01: generate_smb_conf writes valid users per share including custom SQLite admins."""
        from app.services import smb_manager

        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Private"), exist_ok=True)

        app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        app_db.create_or_update_user("ops_lead", password="pw2", role="admin", allowed_disks=[], db_path=self.db_path)
        app_db.create_or_update_user("member_1", password="pw3", role="user", allowed_disks=["Media"], db_path=self.db_path)

        conf_path = smb_manager.generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
        self.assertTrue(os.path.isfile(conf_path))
        with open(conf_path, "r", encoding="utf-8") as f:
            conf_text = f.read()

        expected_tdb = os.path.join(self.data_dir, "samba", "private", "passdb.tdb")
        expected_ncalrpc = os.path.join(self.data_dir, "samba", "ncalrpc")
        self.assertIn(f"passdb backend = tdbsam:{expected_tdb}", conf_text)
        self.assertIn("netbios name = MYSERVER", conf_text)
        self.assertIn(f"ncalrpc dir = {expected_ncalrpc}", conf_text)
        self.assertTrue(os.path.isdir(expected_ncalrpc))
        self.assertIn("map to guest = Never", conf_text)
        self.assertIn("force user = root", conf_text)

        # Parse share sections
        sections = {}
        cur = None
        for line in conf_text.splitlines():
            stripped = line.strip()
            if stripped.startswith("[") and stripped.endswith("]"):
                cur = stripped[1:-1]
                sections[cur] = []
            elif cur:
                sections[cur].append(stripped)

        media_valid = next((l for l in sections["Media"] if l.startswith("valid users =")), "")
        private_valid = next((l for l in sections["Private"] if l.startswith("valid users =")), "")

        for expected_u in ("admin", "ops_lead", "member_1"):
            self.assertIn(expected_u, media_valid)
        self.assertIn("admin", private_valid)
        self.assertIn("ops_lead", private_valid)
        self.assertNotIn("member_1", private_valid)

    def test_04_username_regex_rejection_and_safe_subprocess_sync(self):
        """T-05-01: Invalid username rejected before subprocess; valid user synced without shell=True."""
        from app.services import smb_manager

        with self.assertRaises(ValueError):
            smb_manager.sync_unix_and_samba_user("; rm -rf /", password="pw")
        with self.assertRaises(ValueError):
            smb_manager.sync_unix_and_samba_user("bad user!", password="pw")

        calls = []

        def fake_which(name):
            if name in ("smbpasswd", "useradd", "smbd", "nsenter", "pkill", "smbcontrol"):
                return f"/usr/sbin/{name}"
            return None

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            res = MagicMock()
            if cmd[0] == "id":
                res.returncode = 1
            else:
                res.returncode = 0
            res.stdout = ""
            res.stderr = ""
            return res

        app_db.create_or_update_user("member_1", password="pw3", role="user", allowed_disks=["Media"], db_path=self.db_path)
        uid_member = app_db.get_user_by_username("member_1", self.db_path)["id"]

        with patch("app.services.smb_manager.shutil.which", side_effect=fake_which), \
             patch("app.services.smb_manager.subprocess.run", side_effect=fake_run):
            ok = smb_manager.sync_unix_and_samba_user("member_1", password="pw3", uid_hint=uid_member, db_path=self.db_path)

        self.assertTrue(ok)
        for cmd, kw in calls:
            self.assertIsInstance(cmd, list)
            self.assertFalse(kw.get("shell", False))
        useradd_call = [c for c, _ in calls if c[0] == "useradd"][0]
        self.assertIn(str(10000 + uid_member), useradd_call)
        smbpasswd_add = [(c, kw) for c, kw in calls if c[0] == "smbpasswd" and "-a" in c][0]
        self.assertEqual(smbpasswd_add[1]["input"], "pw3\npw3\n")

    def test_05_smb_mode_port445_mutual_exclusion_and_simulation(self):
        """SMB-01 / D-02: set_smb_mode switches between backend and zimaos safely."""
        from app.services import smb_manager

        # Simulation mode (no binaries) works deterministically
        res_sim = smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
        self.assertEqual(res_sim["mode"], "backend")
        self.assertTrue(res_sim["simulation_mode"])
        self.assertEqual(app_db.get_system_setting("smb_mode", "", self.db_path), "backend")

        res_sim2 = smb_manager.set_smb_mode("zimaos", db_path=self.db_path, storage_dir=self.storage_dir)
        self.assertEqual(res_sim2["mode"], "zimaos")
        self.assertEqual(app_db.get_system_setting("smb_mode", "", self.db_path), "zimaos")

        # Mocked real binaries verify nsenter stop/start & smbd launch
        calls = []

        def fake_which(name):
            if name in ("smbd", "nsenter", "smbpasswd", "pkill"):
                return f"/usr/sbin/{name}"
            return None

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            m = MagicMock()
            m.returncode = 0
            return m

        popen_calls = []

        def fake_popen(cmd, **kwargs):
            popen_calls.append((cmd, kwargs))
            p = MagicMock()
            p.poll.return_value = None
            p.returncode = 0
            return p

        with patch("app.services.smb_manager.shutil.which", side_effect=fake_which), \
             patch("app.services.smb_manager.subprocess.run", side_effect=fake_run), \
             patch("app.services.smb_manager.subprocess.Popen", side_effect=fake_popen), \
             patch("app.services.smb_manager._wait_port_445_free", return_value=True), \
             patch("app.services.smb_manager._wait_backend_smbd_ready", return_value=True):
            smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
            smb_manager.set_smb_mode("zimaos", db_path=self.db_path, storage_dir=self.storage_dir)

        flat_cmds = [" ".join(c) for c, _ in calls]
        flat_popens = [" ".join(c) for c, _ in popen_calls]
        self.assertTrue(any("nsenter" in s and "smb.service" in s and "systemctl stop" in s for s in flat_cmds))
        self.assertTrue(any(s.startswith("smbd -F --no-process-group -s") for s in flat_popens))
        self.assertTrue(any("nsenter" in s and "smb.service" in s and "systemctl restart" in s for s in flat_cmds))

    def test_06_concurrent_sync_and_smb_router_rbac_roundtrip(self):
        """SMB-02 / D-03: /api/v1/smb/* JWT enforcement, custom admin shares, standard user round-trip, and concurrency."""
        from app.services import smb_manager
        from app.routers import smb as smb_router

        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Private"), exist_ok=True)

        admin_u = app_db.create_or_update_user("ops_lead", password="admin_pw", role="admin", allowed_disks=[], db_path=self.db_path)
        member_u = app_db.create_or_update_user("member_1", password="member_pw", role="user", allowed_disks=["Media"], db_path=self.db_path)

        # Concurrent sync_samba_configuration stress test
        errors = []

        def worker():
            try:
                smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
            except Exception as exc:
                errors.append(exc)

        threads = [threading.Thread(target=worker) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])

        admin_jwt = {"sub": "ops_lead", "uid": admin_u["id"], "role": "admin"}
        member_jwt = {"sub": "member_1", "uid": member_u["id"], "role": "user"}

        # Custom SQLite admin with allowed_disks=[] sees all shares
        admin_shares = smb_router.get_smb_user_shares(current_user=admin_jwt)
        self.assertTrue(admin_shares.is_admin)
        self.assertEqual({s.name for s in admin_shares.shares}, {"Media", "Private"})

        # Standard user sees only Media
        member_shares = smb_router.get_smb_user_shares(current_user=member_jwt)
        self.assertFalse(member_shares.is_admin)
        self.assertEqual([s.name for s in member_shares.shares], ["Media"])

        # /sync is admin-only
        with self.assertRaises(HTTPException) as ctx:
            smb_router.trigger_smb_sync(current_user=member_jwt)
        self.assertEqual(ctx.exception.status_code, 403)
        sync_res = smb_router.trigger_smb_sync(current_user=admin_jwt)
        self.assertTrue(sync_res["success"])

        # SECH-03: Standard user cannot switch SMB mode even with valid own credentials (403)
        for bad_req in (
            app_models.SmbModeRequest(mode="backend"),
            app_models.SmbModeRequest(mode="backend", username="ops_lead", password="member_pw"),
            app_models.SmbModeRequest(mode="backend", username="member_1", password="wrong_password"),
            app_models.SmbModeRequest(mode="backend", username="member_1", password="member_pw"),
            app_models.SmbModeRequest(mode="zimaos"),
            app_models.SmbModeRequest(mode="zimaos", username="member_1", password="member_pw"),
        ):
            with self.assertRaises(HTTPException) as ctx:
                smb_router.switch_smb_mode(bad_req, current_user=member_jwt)
            self.assertEqual(ctx.exception.status_code, 403)

        # Admin rejects spoofed username or wrong password (403), and succeeds with own admin credentials/JWT (200)
        with self.assertRaises(HTTPException) as ctx:
            smb_router.switch_smb_mode(
                app_models.SmbModeRequest(mode="backend", username="member_1", password="admin_pw"),
                current_user=admin_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            smb_router.switch_smb_mode(
                app_models.SmbModeRequest(mode="backend", username="ops_lead", password="wrong_password"),
                current_user=admin_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        st1 = smb_router.switch_smb_mode(
            app_models.SmbModeRequest(mode="backend", username="ops_lead", password="admin_pw"),
            current_user=admin_jwt,
        )
        self.assertEqual(st1.mode, "backend")

        st3 = smb_router.switch_smb_mode(
            app_models.SmbModeRequest(mode="zimaos"),
            current_user=admin_jwt,
        )
        self.assertEqual(st3.mode, "zimaos")


class TestTask2BootstrapAuthSyncAndMainWiring(unittest.TestCase):
    """Task 2: First-run admin bootstrap 403 lockout, auth CRUD/verify Samba sync, and main.py wiring."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_auth_smb_test_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Private"), exist_ok=True)

        self._orig_data_dir = app_config.DATA_DIR
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_db_path = app_config.DB_PATH
        self._orig_db_module_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

    def tearDown(self):
        app_config.DATA_DIR = self._orig_data_dir
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DB_PATH = self._orig_db_path
        app_db.DB_PATH = self._orig_db_module_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_bootstrap_status_and_atomic_403_lockout(self):
        """SMB-04 / D-05 / T-05-03: Placeholder user still needs bootstrap; concurrent bootstrap locks at 403."""
        from app.routers import auth as auth_router

        # Placeholder user without password_hash must NOT lock out bootstrap
        app_db.get_or_create_user("placeholder_user", db_path=self.db_path)
        st = auth_router.get_bootstrap_status()
        self.assertTrue(st.needs_bootstrap)

        results = []
        errors = []
        barrier = threading.Barrier(4)

        def race_bootstrap(idx):
            try:
                barrier.wait(timeout=3.0)
                res = auth_router.bootstrap_admin(
                    app_models.BootstrapAdminRequest(username=f"first_admin_{idx}", password="StrongPassword!1")
                )
                results.append(res)
            except HTTPException as exc:
                errors.append(exc.status_code)

        threads = [threading.Thread(target=race_bootstrap, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].role, "admin")
        self.assertTrue(bool(results[0].access_token))
        self.assertEqual(errors, [403, 403, 403])

        st_after = auth_router.get_bootstrap_status()
        self.assertFalse(st_after.needs_bootstrap)

        with self.assertRaises(HTTPException) as ctx:
            auth_router.bootstrap_admin(
                app_models.BootstrapAdminRequest(username="attacker", password="Password123!")
            )
        self.assertEqual(ctx.exception.status_code, 403)

    def test_02_verify_and_user_crud_auto_sync_smb_conf(self):
        """SMB-02 / D-03: verify_auth and user CRUD immediately sync smb_password_enc and smb.conf."""
        from app.routers import auth as auth_router
        from app.services import smb_manager

        admin_u = app_db.create_or_update_user("admin", password="admin_pw", role="admin", allowed_disks=[], db_path=self.db_path)
        # Simulate legacy row missing smb_password_enc
        with app_db.get_db(self.db_path) as conn:
            conn.execute("UPDATE users SET smb_password_enc = '' WHERE username = 'admin'")

        verify_res = auth_router.verify_auth(app_models.AuthVerifyRequest(username="admin", password="admin_pw"))
        self.assertTrue(verify_res.success)
        secrets_after = {u["username"]: u for u in app_db.list_users_with_smb_secrets(self.db_path)}
        self.assertEqual(app_db.decrypt_smb_password(secrets_after["admin"]["smb_password_enc"]), "admin_pw")

        admin_jwt = {"sub": "admin", "uid": admin_u["id"], "role": "admin"}

        # Create standard user with Media only
        created = auth_router.create_new_user(
            app_models.UserCreateRequest(username="siti", password="siti_pw", role="user", allowed_disks=["Media"]),
            current_user=admin_jwt,
        )
        self.assertEqual(created.username, "siti")

        conf_path = smb_manager.get_samba_paths()["conf"]
        self.assertTrue(os.path.isfile(conf_path))
        with open(conf_path, "r", encoding="utf-8") as f:
            conf_1 = f.read()
        self.assertIn("siti", conf_1.split("[Media]")[1].split("[Private]")[0])
        self.assertNotIn("siti", conf_1.split("[Private]")[1])

        # Update user allowed_disks to include Private
        auth_router.update_user_details(
            created.id,
            app_models.UserUpdateRequest(allowed_disks=["Media", "Private"]),
            current_user=admin_jwt,
        )
        with open(conf_path, "r", encoding="utf-8") as f:
            conf_2 = f.read()
        self.assertIn("siti", conf_2.split("[Private]")[1])

        # Delete user removes siti from smb.conf
        auth_router.delete_user_account(created.id, current_user=admin_jwt)
        with open(conf_path, "r", encoding="utf-8") as f:
            conf_3 = f.read()
        self.assertNotIn("siti", conf_3)

    def test_03_main_py_wires_smb_router_and_lifespan_hooks(self):
        """SMB-01 / SMB-02: Verify app/main.py registers smb.router and calls startup/shutdown SMB hooks via AST."""
        import ast

        main_path = os.path.join(BACKEND_DIR, "app", "main.py")
        with open(main_path, "r", encoding="utf-8") as f:
            src = f.read()

        tree = ast.parse(src, filename=main_path)
        call_names = set()
        include_router_args = []
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                if isinstance(node.func, ast.Name):
                    call_names.add(node.func.id)
                elif isinstance(node.func, ast.Attribute):
                    call_names.add(node.func.attr)
                    if node.func.attr == "include_router" and node.args:
                        include_router_args.append(ast.unparse(node.args[0]))

        self.assertIn("initialize_smb_on_startup", call_names)
        self.assertIn("stop_backend_smbd", call_names)
        self.assertIn("smb.router", include_router_args)


class _DummyUploadFile:
    def __init__(self, filename: str, data: bytes):
        self.filename = filename
        self._data = data
        self._read = False

    async def read(self, size: int = -1) -> bytes:
        if self._read:
            return b""
        self._read = True
        return self._data


class TestTask3StorageJwtAclHardening(unittest.TestCase):
    """Task 3: Stdlib shims, JWT get_current_user enforcement, SQLite ACL anti-spoofing, and /player token propagation."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_storage_acl_test_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "PrivatePool"), exist_ok=True)

        with open(os.path.join(self.storage_dir, "Media", "clip.mp4"), "wb") as f:
            f.write(b"fake-video-bytes")
        with open(os.path.join(self.storage_dir, "PrivatePool", "secret.txt"), "wb") as f:
            f.write(b"top-secret")

        self._orig_data_dir = app_config.DATA_DIR
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_db_path = app_config.DB_PATH
        self._orig_db_module_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        self.ops_lead = app_db.create_or_update_user(
            "ops_lead", password="ops_password", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.member_1 = app_db.create_or_update_user(
            "member_1", password="member_password", role="user", allowed_disks=["Media"], db_path=self.db_path
        )

    def tearDown(self):
        app_config.DATA_DIR = self._orig_data_dir
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DB_PATH = self._orig_db_path
        app_db.DB_PATH = self._orig_db_module_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_smb_manager_delegates_to_storage_is_forbidden_without_fallback(self):
        """SMB-02: smb_manager delegates non-admin ACL checks directly to app.routers.storage.is_forbidden_for_user."""
        import app.routers.storage as storage_router
        from app.services import smb_manager

        with patch.object(
            storage_router, "is_forbidden_for_user", wraps=storage_router.is_forbidden_for_user
        ) as spy_acl:
            smb_manager.generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
            shares = smb_manager.get_smb_shares_for_user(
                "member_1", role="user", allowed_disks=["Media"], storage_dir=self.storage_dir
            )

        self.assertGreaterEqual(spy_acl.call_count, 2)
        self.assertEqual([s["name"] for s in shares], ["Media"])

    def test_02_user_anti_spoofing_and_empty_root_403_across_reads_and_mutations(self):
        """SMB-02 / D-03 / T-05-02: Non-admin spoofing ?username=admin&allowed_disks=PrivatePool is rejected with 403."""
        import asyncio
        import app.routers.storage as storage_router

        member_jwt = {"sub": "member_1", "uid": self.member_1["id"], "role": "user"}
        spoof_user = "admin"
        spoof_disks = "PrivatePool"

        # 1. /disks enforces SQLite member_1 ACL regardless of spoofed query params
        disks_res = storage_router.get_storage_disks(
            username=spoof_user, allowed_disks=spoof_disks, current_user=member_jwt
        )
        self.assertFalse(disks_res.is_admin)
        self.assertEqual(disks_res.username, "member_1")
        self.assertEqual([d.name for d in disks_res.disks], ["Media"])

        # 2. Read endpoints reject PrivatePool with 403
        for fn, kw in (
            (storage_router.browse_storage, {"path": "PrivatePool"}),
            (storage_router.browse_files_and_folders, {"path": "PrivatePool"}),
            (storage_router.download_file, {"path": "PrivatePool/secret.txt"}),
            (storage_router.get_file_thumbnail, {"path": "PrivatePool/secret.txt"}),
        ):
            with self.assertRaises(HTTPException) as ctx:
                fn(username=spoof_user, allowed_disks=spoof_disks, current_user=member_jwt, **kw)
            self.assertEqual(ctx.exception.status_code, 403)

        # 3. /mkdir, /touch, /delete reject PrivatePool with 403
        with self.assertRaises(HTTPException) as ctx:
            storage_router.make_directory(
                storage_router.MkdirRequest(path="PrivatePool/hack", username="admin"),
                username=spoof_user,
                allowed_disks=spoof_disks,
                current_user=member_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            storage_router.create_empty_file(
                storage_router.TouchRequest(path="PrivatePool/hack.txt", username="admin"),
                username=spoof_user,
                allowed_disks=spoof_disks,
                current_user=member_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)

        with self.assertRaises(HTTPException) as ctx:
            storage_router.delete_file_or_folder(
                storage_router.DeleteRequest(path="PrivatePool/secret.txt", username="admin"),
                username=spoof_user,
                allowed_disks=spoof_disks,
                current_user=member_jwt,
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertTrue(os.path.exists(os.path.join(self.storage_dir, "PrivatePool", "secret.txt")))

        # 4. Empty root target '' and unauthorized src_paths rejected with 403 on /upload, /copy, /move
        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                storage_router.upload_direct_file(
                    file=_DummyUploadFile("evil.txt", b"bad"),
                    path="",
                    path_param="",
                    filename="evil.txt",
                    filename_form=None,
                    username=spoof_user,
                    allowed_disks=spoof_disks,
                    current_user=member_jwt,
                )
            )
        self.assertEqual(ctx.exception.status_code, 403)
        self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "evil.txt")))

        with self.assertRaises(HTTPException) as ctx:
            asyncio.run(
                storage_router.upload_direct_file(
                    file=_DummyUploadFile("evil2.txt", b"bad"),
                    path="PrivatePool",
                    path_param=None,
                    filename="evil2.txt",
                    filename_form=None,
                    username=spoof_user,
                    allowed_disks=spoof_disks,
                    current_user=member_jwt,
                )
            )
        self.assertEqual(ctx.exception.status_code, 403)

        for dest_dir, srcs in (
            ("", ["Media/clip.mp4"]),
            ("PrivatePool", ["Media/clip.mp4"]),
            ("Media", ["PrivatePool/secret.txt"]),
        ):
            with self.assertRaises(HTTPException) as ctx:
                storage_router.copy_files_or_folders(
                    storage_router.CopyMoveRequest(src_paths=srcs, dest_dir=dest_dir, username="admin"),
                    username=spoof_user,
                    allowed_disks=spoof_disks,
                    current_user=member_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 403)

            with self.assertRaises(HTTPException) as ctx:
                storage_router.move_files_or_folders(
                    storage_router.CopyMoveRequest(src_paths=srcs, dest_dir=dest_dir, username="admin"),
                    username=spoof_user,
                    allowed_disks=spoof_disks,
                    current_user=member_jwt,
                )
            self.assertEqual(ctx.exception.status_code, 403)

        # 5. Authorized Media mutation succeeds
        up_ok = asyncio.run(
            storage_router.upload_direct_file(
                file=_DummyUploadFile("ok.txt", b"hello"),
                path="Media",
                path_param=None,
                filename="ok.txt",
                filename_form=None,
                username=spoof_user,
                allowed_disks=spoof_disks,
                current_user=member_jwt,
            )
        )
        self.assertTrue(up_ok["success"])
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "Media", "ok.txt")))

    def test_03_custom_admin_ops_lead_full_storage_and_smb_access(self):
        """SMB-02: Custom-named SQLite admin (role='admin', allowed_disks=[]) gets full storage and SMB access."""
        import asyncio
        import app.routers.storage as storage_router
        from app.routers import smb as smb_router

        ops_jwt = {"sub": "ops_lead", "uid": self.ops_lead["id"], "role": "admin"}

        disks_res = storage_router.get_storage_disks(current_user=ops_jwt)
        self.assertTrue(disks_res.is_admin)
        self.assertEqual({d.name for d in disks_res.disks}, {"Media", "PrivatePool"})
        self.assertTrue(all(d.is_accessible for d in disks_res.disks))

        up_private = asyncio.run(
            storage_router.upload_direct_file(
                file=_DummyUploadFile("admin_note.txt", b"ok"),
                path="PrivatePool",
                path_param=None,
                filename="admin_note.txt",
                filename_form=None,
                current_user=ops_jwt,
            )
        )
        self.assertTrue(up_private["success"])

        up_root = asyncio.run(
            storage_router.upload_direct_file(
                file=_DummyUploadFile("root_note.txt", b"ok"),
                path="",
                path_param=None,
                filename="root_note.txt",
                filename_form=None,
                current_user=ops_jwt,
            )
        )
        self.assertTrue(up_root["success"])

        smb_shares = smb_router.get_smb_user_shares(current_user=ops_jwt)
        self.assertTrue(smb_shares.is_admin)
        self.assertEqual({s.name for s in smb_shares.shares}, {"Media", "PrivatePool"})

    def test_04_storage_routes_enforce_jwt_and_player_forwards_token(self):
        """SMB-02 / Pitfall 4: All storage routes except /explorer use Depends(get_current_user) and /player forwards token."""
        import ast
        import app.routers.storage as storage_router

        storage_path = os.path.join(BACKEND_DIR, "app", "routers", "storage.py")
        with open(storage_path, "r", encoding="utf-8") as f:
            src = f.read()
        tree = ast.parse(src, filename=storage_path)

        protected_funcs = []
        unprotected_funcs = []
        for node in tree.body:
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.decorator_list:
                has_router_dec = any("router." in ast.unparse(d) for d in node.decorator_list)
                if not has_router_dec:
                    continue
                defaults_src = [ast.unparse(d) for d in node.args.defaults]
                if any("Depends(get_current_user)" in ds for ds in defaults_src):
                    protected_funcs.append(node.name)
                else:
                    unprotected_funcs.append(node.name)

        self.assertEqual(unprotected_funcs, ["get_storage_explorer_page"])
        self.assertGreaterEqual(len(protected_funcs), 17)

        member_jwt = {"sub": "member_1", "uid": self.member_1["id"], "role": "user"}

        # Scoped short-lived stream_token generation in /player (does not leak raw session JWT)
        from app.auth import verify_access_token
        req_qp = MagicMock()
        req_qp.query_params = {"token": "jwt_qp_tok_999"}
        req_qp.headers = {}
        resp_qp = storage_router.get_media_player(
            request=req_qp, path="Media/clip.mp4", current_user=member_jwt
        )
        html_qp = getattr(resp_qp, "content", None) or getattr(resp_qp, "body", b"").decode("utf-8", errors="ignore")
        self.assertIn("/api/v1/storage/stream?path=Media/clip.mp4&token=", html_qp)
        self.assertNotIn("jwt_qp_tok_999", html_qp)
        self.assertIn("/api/v1/storage/download?path=Media/clip.mp4&token=", html_qp)
        import re as _re
        tok_match = _re.search(r"path=Media/clip\.mp4&token=([^\"&]+)", html_qp)
        self.assertIsNotNone(tok_match)
        parsed_stream = verify_access_token(urllib.parse.unquote(tok_match.group(1)))
        self.assertIsNotNone(parsed_stream)
        self.assertEqual(parsed_stream.get("scope"), "stream")
        self.assertEqual(parsed_stream.get("path"), "Media/clip.mp4")

        # Bearer header request also receives minted 300s stream token rather than exposing session JWT
        req_hdr = MagicMock()
        req_hdr.query_params = {}
        req_hdr.headers = {"authorization": "Bearer jwt_hdr_tok_777"}
        resp_hdr = storage_router.get_media_player(
            request=req_hdr, path="Media/clip.mp4", current_user=member_jwt
        )
        html_hdr = getattr(resp_hdr, "content", None) or getattr(resp_hdr, "body", b"").decode("utf-8", errors="ignore")
        self.assertNotIn("jwt_hdr_tok_777", html_hdr)
        self.assertIn("/api/v1/storage/stream?path=Media/clip.mp4&token=", html_hdr)


class TestPlan03DevServerParityHTTP(unittest.TestCase):
    """Plan 05-03 Task 1: Live HTTP integration tests against dev_server.ThreadedHTTPServer."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_dev_http_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "PrivatePool"), exist_ok=True)

        with open(os.path.join(self.storage_dir, "Media", "clip.mp4"), "wb") as f:
            f.write(b"fake-video-bytes-123456")
        with open(os.path.join(self.storage_dir, "PrivatePool", "secret.txt"), "wb") as f:
            f.write(b"top-secret-data")

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        self.server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)

        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _http(self, method: str, path: str, body: dict = None, token: str = None, headers: dict = None):
        import json
        import urllib.request
        import urllib.error

        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if token:
            hdrs["Authorization"] = f"Bearer {token}"

        req = urllib.request.Request(f"{self.base_url}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                if "application/json" in ctype:
                    return resp.status, json.loads(raw.decode("utf-8")), ctype
                return resp.status, raw.decode("utf-8", errors="ignore"), ctype
        except urllib.error.HTTPError as e:
            raw = e.read()
            ctype = e.headers.get("Content-Type", "")
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                parsed = raw.decode("utf-8", errors="ignore")
            return e.code, parsed, ctype

    def _multipart_upload(self, query_path: str, file_name: str, file_bytes: bytes, form_path: str = None, token: str = None, headers: dict = None):
        import json
        import urllib.request
        import urllib.error

        boundary = "----MyServerBoundaryTest12345"
        chunks = []
        if form_path is not None:
            chunks.append(
                f"--{boundary}\r\n"
                f'Content-Disposition: form-data; name="path"\r\n\r\n'
                f"{form_path}\r\n"
            )
        chunks.append(
            f"--{boundary}\r\n"
            f'Content-Disposition: form-data; name="file"; filename="{file_name}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n"
        )
        body_bytes = "".join(chunks).encode("utf-8") + file_bytes + f"\r\n--{boundary}--\r\n".encode("utf-8")

        hdrs = dict(headers or {})
        hdrs["Content-Type"] = f"multipart/form-data; boundary={boundary}"
        if token:
            hdrs["Authorization"] = f"Bearer {token}"

        url = f"{self.base_url}/api/v1/storage/upload"
        if query_path is not None:
            import urllib.parse
            url += f"?path={urllib.parse.quote(query_path)}"

        req = urllib.request.Request(url, data=body_bytes, headers=hdrs, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            raw = e.read().decode("utf-8", errors="ignore")
            try:
                return e.code, json.loads(raw)
            except Exception:
                return e.code, {"raw": raw}

    def test_01_root_serves_explorer_html_and_health_stays_json(self):
        """SMB-04 / D-05: GET / returns 200 text/html explorer.html while /health & /api/v1/health return JSON."""
        import ast

        st_root, body_root, ct_root = self._http("GET", "/")
        self.assertEqual(st_root, 200)
        self.assertIn("text/html", ct_root)
        self.assertIn("MyServer", body_root)

        for ep in ("/health", "/api/v1/health"):
            st_h, body_h, ct_h = self._http("GET", ep)
            self.assertEqual(st_h, 200)
            self.assertIn("application/json", ct_h)
            self.assertEqual(body_h["status"], "ok")

        # Verify app/main.py also wires GET / -> get_storage_explorer_page()
        main_path = os.path.join(BACKEND_DIR, "app", "main.py")
        with open(main_path, "r", encoding="utf-8") as f:
            main_src = f.read()
        tree = ast.parse(main_src, filename=main_path)
        has_root_route = False
        for node in tree.body:
            if isinstance(node, ast.FunctionDef):
                for dec in node.decorator_list:
                    dec_src = ast.unparse(dec)
                    if "app.get" in dec_src and ('"/"' in dec_src or "'/'" in dec_src):
                        has_root_route = True
        self.assertTrue(has_root_route, "app/main.py must define @app.get('/') route")
        self.assertIn("get_storage_explorer_page", main_src)

    def test_02_bootstrap_lockout_login_and_admin_users_crud(self):
        """SMB-04 / D-05: First-run bootstrap, concurrent 403 lockout, PBKDF2 /verify, and /users CRUD."""
        st_bs, bs_data, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs, 200)
        self.assertTrue(bs_data["needs_bootstrap"])

        # Concurrent POST /api/v1/auth/bootstrap: exactly 1 succeeds, rest get 403
        statuses = []
        tokens = []
        lock = threading.Lock()
        barrier = threading.Barrier(4)

        def _race(i):
            barrier.wait(timeout=3.0)
            code, res, _ = self._http(
                "POST",
                "/api/v1/auth/bootstrap",
                body={"username": f"admin_{i}", "password": "AdminPass!123"},
            )
            with lock:
                statuses.append(code)
                if code == 200 and res.get("access_token"):
                    tokens.append(res["access_token"])

        threads = [threading.Thread(target=_race, args=(i,)) for i in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        self.assertEqual(sorted(statuses), [200, 403, 403, 403])
        self.assertEqual(len(tokens), 1)

        # Subsequent bootstrap also returns 403
        st_again, _, _ = self._http(
            "POST",
            "/api/v1/auth/bootstrap",
            body={"username": "attacker", "password": "Password123!"},
        )
        self.assertEqual(st_again, 403)

        st_bs2, bs_data2, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs2, 200)
        self.assertFalse(bs_data2["needs_bootstrap"])

        admin_tok = tokens[0]

        # /api/v1/auth/me returns admin profile
        st_me, me_data, _ = self._http("GET", "/api/v1/auth/me", token=admin_tok)
        self.assertEqual(st_me, 200)
        self.assertTrue(me_data["is_admin"])
        self.assertEqual(me_data["role"], "admin")

        # Create standard user member_1 via POST /api/v1/auth/users
        st_cr, cr_data, _ = self._http(
            "POST",
            "/api/v1/auth/users",
            body={"username": "member_1", "password": "MemberPass!123", "role": "user", "allowed_disks": ["Media"]},
            token=admin_tok,
        )
        self.assertEqual(st_cr, 200)
        self.assertEqual(cr_data["username"], "member_1")
        self.assertEqual(cr_data["role"], "user")
        self.assertEqual(cr_data["allowed_disks"], ["Media"])
        member_id = cr_data["id"]

        # Verify wrong password returns 401; valid password returns 200 + JWT
        st_bad_pw, _, _ = self._http(
            "POST",
            "/api/v1/auth/verify",
            body={"username": "member_1", "password": "wrong_password"},
        )
        self.assertEqual(st_bad_pw, 401)

        st_ok_pw, ok_login, _ = self._http(
            "POST",
            "/api/v1/auth/verify",
            body={"username": "member_1", "password": "MemberPass!123"},
        )
        self.assertEqual(st_ok_pw, 200)
        self.assertEqual(ok_login["role"], "user")
        self.assertEqual(ok_login["allowed_disks"], ["Media"])
        member_tok = ok_login["access_token"]

        # Standard user cannot access /api/v1/auth/users CRUD
        for m, p, b in (
            ("GET", "/api/v1/auth/users", None),
            ("POST", "/api/v1/auth/users", {"username": "x", "password": "p"}),
            ("PUT", f"/api/v1/auth/users/{member_id}", {"role": "admin"}),
            ("DELETE", f"/api/v1/auth/users/{member_id}", None),
        ):
            st_forb, _, _ = self._http(m, p, body=b, token=member_tok)
            self.assertEqual(st_forb, 403)

        # Admin lists, updates, and deletes member_1
        st_list, list_data, _ = self._http("GET", "/api/v1/auth/users", token=admin_tok)
        self.assertEqual(st_list, 200)
        self.assertTrue(any(u["username"] == "member_1" for u in list_data["users"]))

        st_upd, upd_data, _ = self._http(
            "PUT",
            f"/api/v1/auth/users/{member_id}",
            body={"role": "user", "allowed_disks": ["Media", "PrivatePool"]},
            token=admin_tok,
        )
        self.assertEqual(st_upd, 200)
        self.assertEqual(upd_data["role"], "user")
        self.assertEqual(upd_data["allowed_disks"], ["Media", "PrivatePool"])

        st_del, _, _ = self._http("DELETE", f"/api/v1/auth/users/{member_id}", token=admin_tok)
        self.assertEqual(st_del, 200)

    def test_03_live_jwt_storage_acl_mutations_smb_and_custom_admin(self):
        """SMB-02 / D-03: 401 unauth, non-admin anti-spoofing + empty-root 403 across ALL 6 mutations, SMB round-trip, and custom SQLite admin 200."""
        ops_u = app_db.create_or_update_user(
            "ops_lead", password="OpsPassword!1", role="admin", allowed_disks=[], db_path=self.db_path
        )
        member_u = app_db.create_or_update_user(
            "member_1", password="MemberPassword!1", role="user", allowed_disks=["Media"], db_path=self.db_path
        )
        ops_tok = create_access_token("ops_lead", ops_u["id"], role="admin")
        member_tok = create_access_token("member_1", member_u["id"], role="user")

        # 1. Unauthenticated requests rejected with 401
        for m, p, b in (
            ("GET", "/api/v1/storage/disks", None),
            ("GET", "/api/v1/storage/browse?path=Media", None),
            ("GET", "/api/v1/storage/browse-files?path=Media", None),
            ("GET", "/api/v1/smb/status", None),
            ("GET", "/api/v1/smb/shares", None),
            ("GET", "/api/v1/auth/users", None),
            ("POST", "/api/v1/storage/mkdir", {"path": "Media/noauth"}),
            ("POST", "/api/v1/storage/touch", {"path": "Media/noauth.txt"}),
            ("POST", "/api/v1/storage/copy", {"src_paths": ["Media/clip.mp4"], "dest_dir": "Media"}),
            ("POST", "/api/v1/storage/move", {"src_paths": ["Media/clip.mp4"], "dest_dir": "Media"}),
            ("POST", "/api/v1/storage/delete", {"path": "Media/clip.mp4"}),
        ):
            st, _, _ = self._http(m, p, body=b)
            self.assertEqual(st, 401, f"Expected 401 for unauth {m} {p}, got {st}")
        st_up_unauth, _ = self._multipart_upload("Media", "noauth.txt", b"x")
        self.assertEqual(st_up_unauth, 401)

        # 2. SECH-03 SMB parity: non-admin /smb/sync -> 403 & /smb/mode -> 403; admin /smb/mode round-trip -> 200
        st_sync_user, _, _ = self._http("POST", "/api/v1/smb/sync", body={}, token=member_tok)
        self.assertEqual(st_sync_user, 403)
        st_mode_user, _, _ = self._http(
            "POST",
            "/api/v1/smb/mode",
            body={"mode": "backend", "username": "member_1", "password": "MemberPassword!1"},
            token=member_tok,
        )
        self.assertEqual(st_mode_user, 403)

        st_mode_on, mode_on_data, _ = self._http(
            "POST",
            "/api/v1/smb/mode",
            body={"mode": "backend", "username": "ops_lead", "password": "OpsPassword!1"},
            token=ops_tok,
        )
        self.assertEqual(st_mode_on, 200)
        self.assertEqual(mode_on_data["mode"], "backend")

        st_mode_off, mode_off_data, _ = self._http(
            "POST",
            "/api/v1/smb/mode",
            body={"mode": "zimaos"},
            token=ops_tok,
        )
        self.assertEqual(st_mode_off, 200)
        self.assertEqual(mode_off_data["mode"], "zimaos")

        # 3. Standard user spoofing attempts on GET storage endpoints must stay bound to SQLite member_1 ACL
        spoof_hdrs = {"X-Username": "admin", "X-Allowed-Disks": "PrivatePool"}
        spoof_qs = "username=admin&allowed_disks=PrivatePool"

        st_disks, disks_data, _ = self._http(
            "GET", f"/api/v1/storage/disks?{spoof_qs}", token=member_tok, headers=spoof_hdrs
        )
        self.assertEqual(st_disks, 200)
        self.assertFalse(disks_data["is_admin"])
        self.assertEqual(disks_data["username"], "member_1")
        self.assertEqual([d["name"] for d in disks_data["disks"]], ["Media"])

        for read_ep in (
            f"/api/v1/storage/browse?path=PrivatePool&{spoof_qs}",
            f"/api/v1/storage/browse-files?path=PrivatePool&{spoof_qs}",
            f"/api/v1/storage/stream?path=PrivatePool/secret.txt&{spoof_qs}",
            f"/api/v1/storage/player?path=PrivatePool/secret.txt&{spoof_qs}",
            f"/api/v1/storage/download?path=PrivatePool/secret.txt&{spoof_qs}",
            f"/api/v1/storage/thumbnail?path=PrivatePool/secret.txt&{spoof_qs}",
        ):
            st_r, _, _ = self._http("GET", read_ep, token=member_tok, headers=spoof_hdrs)
            self.assertEqual(st_r, 403, f"Expected 403 for {read_ep}, got {st_r}")

        # Authorized /player forwards &token=
        st_pl, pl_html, _ = self._http(
            "GET", f"/api/v1/storage/player?path=Media/clip.mp4&token={member_tok}"
        )
        self.assertEqual(st_pl, 200)
        self.assertIn(f"&token={member_tok}", pl_html)

        # 4. Standard user anti-spoofing & empty-root 403 across ALL 6 mutation endpoints
        st_mk_403, _, _ = self._http(
            "POST",
            f"/api/v1/storage/mkdir?{spoof_qs}",
            body={"path": "PrivatePool/hack", "username": "admin"},
            token=member_tok,
            headers=spoof_hdrs,
        )
        self.assertEqual(st_mk_403, 403)

        st_to_403, _, _ = self._http(
            "POST",
            f"/api/v1/storage/touch?{spoof_qs}",
            body={"path": "PrivatePool/hack.txt", "username": "admin"},
            token=member_tok,
            headers=spoof_hdrs,
        )
        self.assertEqual(st_to_403, 403)

        for dest_bad, srcs_bad in (
            ("", ["Media/clip.mp4"]),
            ("PrivatePool", ["Media/clip.mp4"]),
            ("Media", ["PrivatePool/secret.txt"]),
        ):
            st_cp_403, _, _ = self._http(
                "POST",
                f"/api/v1/storage/copy?{spoof_qs}",
                body={"src_paths": srcs_bad, "dest_dir": dest_bad, "username": "admin"},
                token=member_tok,
                headers=spoof_hdrs,
            )
            self.assertEqual(st_cp_403, 403)

            st_mv_403, _, _ = self._http(
                "POST",
                f"/api/v1/storage/move?{spoof_qs}",
                body={"src_paths": srcs_bad, "dest_dir": dest_bad, "username": "admin"},
                token=member_tok,
                headers=spoof_hdrs,
            )
            self.assertEqual(st_mv_403, 403)

        st_del_403, _, _ = self._http(
            "POST",
            f"/api/v1/storage/delete?{spoof_qs}",
            body={"path": "PrivatePool/secret.txt", "username": "admin"},
            token=member_tok,
            headers=spoof_hdrs,
        )
        self.assertEqual(st_del_403, 403)
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "PrivatePool", "secret.txt")))

        # /upload empty root "" and PrivatePool via query AND multipart form field -> 403
        for q_path, f_path, fname in (
            ("", None, "evil_q_root.txt"),
            (None, "", "evil_f_root.txt"),
            ("PrivatePool", None, "evil_q_priv.txt"),
            (None, "PrivatePool", "evil_f_priv.txt"),
        ):
            st_up_403, _ = self._multipart_upload(
                q_path, fname, b"evil", form_path=f_path, token=member_tok, headers=spoof_hdrs
            )
            self.assertEqual(st_up_403, 403)
            self.assertFalse(os.path.exists(os.path.join(self.storage_dir, fname)))
            self.assertFalse(os.path.exists(os.path.join(self.storage_dir, "PrivatePool", fname)))

        # 5. Authorized standard user mutations on Media succeed 200
        self.assertEqual(
            self._http("POST", "/api/v1/storage/mkdir", body={"path": "Media/work"}, token=member_tok)[0],
            200,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/storage/touch", body={"path": "Media/note.txt"}, token=member_tok)[0],
            200,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/storage/copy", body={"src_paths": ["Media/note.txt"], "dest_dir": "Media/work"}, token=member_tok)[0],
            200,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/storage/move", body={"src_paths": ["Media/note.txt"], "dest_dir": "Media/work"}, token=member_tok)[0],
            200,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/storage/delete", body={"path": "Media/work/note.txt"}, token=member_tok)[0],
            200,
        )
        st_up_200, up_res = self._multipart_upload("Media", "hello.txt", b"hello-media", token=member_tok)
        self.assertEqual(st_up_200, 200)
        self.assertTrue(up_res["success"])
        self.assertTrue(os.path.isfile(os.path.join(self.storage_dir, "Media", "hello.txt")))

        # 6. Custom-named SQLite admin ops_lead (role='admin', allowed_disks=[]) gets full 200 access
        st_ops_disks, ops_disks, _ = self._http("GET", "/api/v1/storage/disks", token=ops_tok)
        self.assertEqual(st_ops_disks, 200)
        self.assertTrue(ops_disks["is_admin"])
        self.assertEqual({d["name"] for d in ops_disks["disks"]}, {"Media", "PrivatePool"})

        st_ops_up, _ = self._multipart_upload("PrivatePool", "ops_ok.txt", b"ops-data", token=ops_tok)
        self.assertEqual(st_ops_up, 200)
        st_ops_root_up, _ = self._multipart_upload("", "ops_root.txt", b"root-data", token=ops_tok)
        self.assertEqual(st_ops_root_up, 200)

        st_ops_shares, ops_shares, _ = self._http("GET", "/api/v1/smb/shares", token=ops_tok)
        self.assertEqual(st_ops_shares, 200)
        self.assertTrue(ops_shares["is_admin"])
        self.assertEqual({s["name"] for s in ops_shares["shares"]}, {"Media", "PrivatePool"})


class TestPlan03Task2ExplorerWebUISecurityAndCopywriting(unittest.TestCase):
    """Plan 05-03 Task 2: Authenticated explorer.html SPA, security, UI-SPEC copywriting, DOM/JS validity & GET / parity."""

    EXPLORER_PATH = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
    MAIN_PY_PATH = os.path.join(BACKEND_DIR, "app", "main.py")

    def _read_explorer(self) -> str:
        with open(self.EXPLORER_PATH, "r", encoding="utf-8") as f:
            return f.read()

    def test_01_explorer_html_auth_admin_smb_and_root_route_wiring(self):
        """explorer.html exposes auth overlay, admin SMB mode & user CRUD, disk checkboxes, and Settings Docker guidance; main.py binds GET /."""
        html = self._read_explorer()
        required_markers = [
            'id="authOverlay"',
            'id="adminNavSlot"',
            'id="adminView"',
            "/api/v1/auth/bootstrap-status",
            "/api/v1/auth/bootstrap",
            "/api/v1/auth/verify",
            "/api/v1/auth/me",
            "/api/v1/auth/users",
            "/api/v1/smb/status",
            "/api/v1/smb/mode",
            "/api/v1/smb/sync",
            "/api/v1/storage/disks",
            "allowed_disks",
            "Settings Docker",
            "#0B0E09",
            "#7BC504",
            'data-theme="light"',
            "localStorage",
            'value="user">User<',
            ".role-pill.user",
        ]
        for marker in required_markers:
            self.assertIn(marker, html, f"Missing expected marker in explorer.html: {marker}")

        # Role rename & no hardcoded default username regressions
        self.assertNotIn("Staff (", html)
        self.assertNotIn('value="staff"', html)
        self.assertNotIn("admin/staff", html)
        self.assertNotIn(".role-pill.staff", html)
        self.assertRegex(
            html,
            r'<input[^>]*id="bootstrapUsername"[^>]*>',
        )
        boot_input = __import__("re").search(r'<input[^>]*id="bootstrapUsername"[^>]*>', html).group(0)
        self.assertNotIn('value="admin"', boot_input)

        with open(self.MAIN_PY_PATH, "r", encoding="utf-8") as f:
            main_src = f.read()
        self.assertIn('@app.get("/"', main_src)
        self.assertIn("HTMLResponse", main_src)
        self.assertIn("get_storage_explorer_page()", main_src)

    def test_02_explorer_html_security_jwt_token_xhr_xss_and_no_external_cdn(self):
        """JWT authFetch, &token= media URLs, XHR Bearer upload header, escapeHtml XSS protection, and zero external script CDN tags."""
        import re

        html = self._read_explorer()
        self.assertIn("async function authFetch(", html)
        self.assertGreaterEqual(html.count("authFetch("), 5)
        self.assertIn("&token=", html)
        self.assertIn("withAuthToken(", html)
        self.assertIn("Authorization", html)
        self.assertIsNotNone(re.search(r"Bearer\s*['`\" ]?\s*\+?\s*\$\{?authToken\}?", html))
        self.assertIn("function escapeHtml(", html)
        self.assertGreaterEqual(html.count("escapeHtml("), 8)

        # No unsafe inline onclick handler injecting JSON.stringify payloads into HTML attributes
        self.assertIsNone(re.search(r"\bon\w+\s*=[^\n>]*JSON\.stringify", html))
        # Strictly self-contained — zero external <script src=...> CDN dependencies
        self.assertIsNone(re.search(r"<script\b[^>]*\bsrc=", html, re.IGNORECASE))

    def test_03_explorer_html_ui_spec_copywriting_dom_ids_and_js_syntax(self):
        """UI-SPEC Copywriting Contract exact button labels, unique DOM IDs, valid handler bindings, and JS syntax check."""
        import re
        import subprocess
        from html.parser import HTMLParser

        html = self._read_explorer()

        exact_contract_labels = [
            "Upload Files",
            "Unggah Berkas",
            "Create &amp; Copy Link",
            "Buat & Salin Tautan",
            "Keep File",
            "Keep Link",
            "Keep Access",
            "Keep User",
            "Apply Mode",
            "Sign In",
            "Create Admin",
            "Sign Out",
        ]
        # Allow literal "&" in HTML button text
        html_normalized = html.replace("Create & Copy Link", "Create &amp; Copy Link")
        for label in exact_contract_labels:
            self.assertIn(label, html_normalized, f"Missing UI-SPEC copywriting label: {label}")

        class DomCheckParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.ids = []
                self.onclick_fns = set()

            def handle_starttag(self, tag, attrs):
                attr_map = dict(attrs)
                if "id" in attr_map:
                    self.ids.append(attr_map["id"])
                for attr_name in ("onclick", "onchange", "onsubmit", "oninput", "onkeydown", "ondblclick"):
                    val = attr_map.get(attr_name, "")
                    if val:
                        for fn_name in re.findall(r"\b([A-Za-z_][A-Za-z0-9_]*)\s*\(", val):
                            self.onclick_fns.add(fn_name)

        parser = DomCheckParser()
        parser.feed(html)
        self.assertEqual(len(parser.ids), len(set(parser.ids)), "Duplicate DOM id detected in explorer.html")

        defined_fns = set(re.findall(r"(?:async\s+)?function\s+([A-Za-z_][A-Za-z0-9_]*)\s*\(", html))
        js_keywords_and_builtins = {"event", "if", "for", "while", "switch", "return", "typeof"}
        missing_handlers = {fn for fn in parser.onclick_fns if fn not in defined_fns and fn not in js_keywords_and_builtins}
        self.assertEqual(missing_handlers, set(), f"Missing JS handler functions: {missing_handlers}")

        id_set = set(parser.ids)
        referenced_ids = set(re.findall(r"document\.getElementById\(['\"]([^'\"]+)['\"]\)", html))
        missing_dom_ids = referenced_ids - id_set
        self.assertEqual(missing_dom_ids, set(), f"Missing DOM IDs referenced by JS: {missing_dom_ids}")

        script_match = re.search(r"<script>([\s\S]*?)</script>\s*</body>", html)
        self.assertIsNotNone(script_match, "Expected inline <script> block before </body>")
        node_bin = shutil.which("node")
        if node_bin:
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as tmp_js:
                tmp_js.write(script_match.group(1))
                tmp_js_path = tmp_js.name
            try:
                proc = subprocess.run([node_bin, "--check", tmp_js_path], capture_output=True, text=True)
                self.assertEqual(proc.returncode, 0, f"node --check failed:\n{proc.stderr}")
            finally:
                os.unlink(tmp_js_path)

    def test_04_dev_server_live_root_serves_explorer_spa(self):
        """dev_server GET / and GET /api/v1/storage/explorer deliver the updated explorer.html SPA."""
        import urllib.request
        import dev_server

        temp_dir = tempfile.mkdtemp(prefix="myserver_explorer_http_")
        data_dir = os.path.join(temp_dir, "data")
        storage_dir = os.path.join(temp_dir, "storage")
        db_path = os.path.join(data_dir, "backup_meta.db")
        os.makedirs(data_dir, exist_ok=True)
        os.makedirs(storage_dir, exist_ok=True)

        orig_data, orig_storage, orig_cfg_db, orig_mod_db = (
            app_config.DATA_DIR,
            app_config.STORAGE_DIR,
            app_config.DB_PATH,
            app_db.DB_PATH,
        )
        app_config.DATA_DIR = data_dir
        app_config.STORAGE_DIR = storage_dir
        app_config.DB_PATH = db_path
        app_db.DB_PATH = db_path
        app_db.init_db(db_path)

        server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            expected_html = self._read_explorer()
            for route in ("/", "/api/v1/storage/explorer"):
                with urllib.request.urlopen(f"http://127.0.0.1:{port}{route}", timeout=5.0) as resp:
                    self.assertEqual(resp.status, 200)
                    self.assertIn("text/html", resp.headers.get("Content-Type", ""))
                    body = resp.read().decode("utf-8")
                    self.assertEqual(body, expected_html)
                    self.assertIn('id="authOverlay"', body)
                    self.assertIn("Unggah Berkas", body)
                    self.assertIn("Upload Files", body)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=2.0)
            app_config.DATA_DIR = orig_data
            app_config.STORAGE_DIR = orig_storage
            app_config.DB_PATH = orig_cfg_db
            app_db.DB_PATH = orig_mod_db
            shutil.rmtree(temp_dir, ignore_errors=True)


class TestSecurityHardeningAndSmbLifecycle(unittest.TestCase):
    """Regression suite covering CR-01, CR-02, CR-04, CR-05, CR-08, WR-04, WR-06, IN-02/03/04."""

    def setUp(self):
        import app.config as app_config
        import app.database as app_db
        import dev_server

        self.app_config = app_config
        self.app_db = app_db
        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_sec_hardening_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)

        self.orig_cfg_data = app_config.DATA_DIR
        self.orig_cfg_storage = app_config.STORAGE_DIR
        self.orig_cfg_db = app_config.DB_PATH
        self.orig_mod_db = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "PrivatePool"), exist_ok=True)
        with open(os.path.join(self.storage_dir, "Media", "clip.mp4"), "wb") as fh:
            fh.write(b"0123456789abcdef" * 4)
        with open(os.path.join(self.storage_dir, "Media", "other.txt"), "w", encoding="utf-8") as fh:
            fh.write("other-content")
        with open(os.path.join(self.storage_dir, "Media", "diagram.svg"), "w", encoding="utf-8") as fh:
            fh.write('<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>')
        with open(os.path.join(self.storage_dir, "Media", "page.html"), "w", encoding="utf-8") as fh:
            fh.write("<html><body><script>alert(1)</script></body></html>")
        with open(os.path.join(self.storage_dir, "PrivatePool", "secret.txt"), "w", encoding="utf-8") as fh:
            fh.write("top-secret")

        self.server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(timeout=2.0)
        self.app_config.DATA_DIR = self.orig_cfg_data
        self.app_config.STORAGE_DIR = self.orig_cfg_storage
        self.app_config.DB_PATH = self.orig_cfg_db
        self.app_db.DB_PATH = self.orig_mod_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _http(self, method: str, path: str, body=None, token: Optional[str] = None, headers: Optional[dict] = None):
        hdrs = dict(headers or {})
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")
        if token:
            hdrs["Authorization"] = f"Bearer {token}"
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=5.0) as resp:
                raw = resp.read()
                ctype = resp.headers.get("Content-Type", "")
                res_hdrs = {k.lower(): v for k, v in resp.headers.items()}
                if "application/json" in ctype:
                    return resp.status, json.loads(raw.decode("utf-8")), res_hdrs
                return resp.status, raw.decode("utf-8", errors="replace"), res_hdrs
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            res_hdrs = {k.lower(): v for k, v in exc.headers.items()}
            try:
                return exc.code, json.loads(raw.decode("utf-8")), res_hdrs
            except Exception:
                return exc.code, raw.decode("utf-8", errors="replace"), res_hdrs

    def test_01_cr01_traversal_and_symlink_escape_rejected_before_acl(self):
        adm = self.app_db.create_or_update_user("ops_admin", "AdminSecret!9", role="admin", allowed_disks=[], db_path=self.db_path)
        std_u = self.app_db.create_or_update_user("member_1", "UserSecret!9", role="user", allowed_disks=["Media"], db_path=self.db_path)
        adm_tok = create_access_token("ops_admin", adm["id"], role="admin")
        std_tok = create_access_token("member_1", std_u["id"], role="user")

        outside_dir = tempfile.mkdtemp(prefix="myserver_outside_")
        try:
            outside_file = os.path.join(outside_dir, "host_secret.txt")
            with open(outside_file, "w", encoding="utf-8") as fh:
                fh.write("host-secret")
            os.symlink(outside_file, os.path.join(self.storage_dir, "Media", "escape.txt"))

            # Non-admin attempting normalized traversal across Media -> PrivatePool must receive 400 (never 200 or root reset)
            for ep in (
                "/api/v1/storage/browse?path=Media/../PrivatePool",
                "/api/v1/storage/browse-files?path=Media/../PrivatePool",
                "/api/v1/storage/browse?path=Media/..",
                "/api/v1/storage/stream?path=Media/../PrivatePool/secret.txt",
                "/api/v1/storage/download?path=Media/../PrivatePool/secret.txt",
                "/api/v1/storage/stream?path=Media/escape.txt",
                "/api/v1/storage/download?path=Media/escape.txt",
                "/api/v1/storage/thumbnail?path=Media/escape.txt",
            ):
                code, _, _ = self._http("GET", ep, token=std_tok)
                self.assertEqual(code, 400, f"Expected 400 for traversal/escape {ep}, got {code}")

            # Directory listing omits escaping symlinks
            code_ls, ls_body, _ = self._http("GET", "/api/v1/storage/browse-files?path=Media", token=adm_tok)
            self.assertEqual(code_ls, 200)
            names = [x["name"] for x in ls_body["items"]]
            self.assertIn("clip.mp4", names)
            self.assertNotIn("escape.txt", names)

            # Mutating traversal attempts also fail with 400
            for ep, payload in (
                ("/api/v1/storage/mkdir", {"path": "Media/../PrivatePool/newdir"}),
                ("/api/v1/storage/touch", {"path": "Media/../PrivatePool/newfile.txt"}),
                ("/api/v1/storage/delete", {"path": "Media/../PrivatePool/secret.txt"}),
                ("/api/v1/storage/copy", {"src_paths": ["Media/../PrivatePool/secret.txt"], "dest_dir": "Media"}),
                ("/api/v1/storage/move", {"src_paths": ["Media/../PrivatePool/secret.txt"], "dest_dir": "Media"}),
            ):
                m_code, _, _ = self._http("POST", ep, body=payload, token=std_tok)
                self.assertEqual(m_code, 400, f"Expected 400 for mutation {ep}, got {m_code}")
        finally:
            shutil.rmtree(outside_dir, ignore_errors=True)

    def test_02_cr02_zimaos_token_never_trusted_without_daemon_verification(self):
        import app.routers.auth as auth_router

        old_dev = os.environ.get("MYSERVER_DEV_MODE")
        os.environ["MYSERVER_DEV_MODE"] = "1"
        try:
            # Unverified zimaos_token must fail closed (401) even when MYSERVER_DEV_MODE=1
            st_fail, _, _ = self._http(
                "POST",
                "/api/v1/auth/verify",
                body={"username": "root", "zimaos_token": "forged_arbitrary_token"},
            )
            self.assertEqual(st_fail, 401)

            # Mismatched username from /v1/users/current must also return 401
            with mock.patch.object(auth_router, "verify_zimaos_token", return_value=(True, "other_user")):
                st_mismatch, _, _ = self._http(
                    "POST",
                    "/api/v1/auth/verify",
                    body={"username": "root", "zimaos_token": "tok_other"},
                )
            self.assertEqual(st_mismatch, 401)

            # Verified matching ZimaOS user succeeds
            class _FakeResp:
                status = 200

                def __enter__(self):
                    return self

                def __exit__(self, *a):
                    return False

                def read(self):
                    return json.dumps({"success": 200, "data": {"username": "root"}}).encode("utf-8")

            orig_urlopen = urllib.request.urlopen

            def _selective_urlopen(req, *args, **kwargs):
                url = req.full_url if hasattr(req, "full_url") else str(req)
                if "/v1/users/current" in url:
                    return _FakeResp()
                return orig_urlopen(req, *args, **kwargs)

            with mock.patch("app.routers.auth.urllib.request.urlopen", side_effect=_selective_urlopen):
                st_ok, ok_body, _ = self._http(
                    "POST",
                    "/api/v1/auth/verify",
                    body={"username": "root", "zimaos_token": "real_zima_tok"},
                )
            self.assertEqual(st_ok, 200)
            self.assertEqual(ok_body["username"], "root")
            self.assertEqual(ok_body["role"], "admin")
        finally:
            if old_dev is None:
                os.environ.pop("MYSERVER_DEV_MODE", None)
            else:
                os.environ["MYSERVER_DEV_MODE"] = old_dev

    def test_03_cr04_deleted_user_jwt_revoked_and_backup_router_verified(self):
        import importlib
        import types

        temp_adm = self.app_db.create_or_update_user("gone_admin", "TempPass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        stale_tok = create_access_token("gone_admin", temp_adm["id"], role="admin")
        self.app_db.delete_user_by_id(temp_adm["id"], db_path=self.db_path)

        # Still-unexpired JWT for deleted admin must be rejected (401) everywhere
        for method, ep, body in (
            ("GET", "/api/v1/auth/me", None),
            ("GET", "/api/v1/smb/shares", None),
            ("GET", "/api/v1/storage/disks", None),
            ("GET", "/api/v1/storage/browse?path=Media", None),
            ("POST", "/api/v1/storage/mkdir", {"path": "Media/nope"}),
        ):
            code, _, _ = self._http(method, ep, body=body, token=stale_tok)
            self.assertEqual(code, 401, f"Expected 401 for deleted user JWT on {ep}, got {code}")

        # FastAPI backup router endpoints reject deleted user JWT with 401 too
        saved_mods = {k: sys.modules.get(k) for k in ("fastapi", "pydantic", "app.models", "app.routers.backup")}
        try:
            if "pydantic" not in sys.modules:
                p_mod = types.ModuleType("pydantic")

                class _BaseModel:
                    def __init__(self, **kw):
                        for k, v in kw.items():
                            setattr(self, k, v)

                p_mod.BaseModel = _BaseModel
                p_mod.Field = lambda default=..., **kw: None if default is ... else default
                p_mod.ConfigDict = lambda **kw: dict(kw)
                p_mod.model_validator = lambda **kw: (lambda f: f)
                sys.modules["pydantic"] = p_mod
            if "fastapi" not in sys.modules:
                f_mod = types.ModuleType("fastapi")

                class _APIRouter:
                    def __init__(self, **kw): pass
                    def get(self, *a, **kw): return lambda f: f
                    def post(self, *a, **kw): return lambda f: f

                class _Responses:
                    class FileResponse:
                        def __init__(self, *a, **kw): pass

                    class StreamingResponse:
                        def __init__(self, *a, **kw): pass

                f_mod.APIRouter = _APIRouter
                f_mod.HTTPException = HTTPException
                f_mod.status = types.SimpleNamespace(HTTP_400_BAD_REQUEST=400, HTTP_401_UNAUTHORIZED=401, HTTP_403_FORBIDDEN=403)
                f_mod.UploadFile = object
                f_mod.File = lambda d=..., **kw: d
                f_mod.Form = lambda d=..., **kw: d
                f_mod.Query = lambda d=None, **kw: d
                f_mod.Depends = lambda fn=None: fn
                f_mod.responses = _Responses
                sys.modules["fastapi"] = f_mod
                sys.modules["fastapi.responses"] = _Responses
            sys.modules.pop("app.models", None)
            sys.modules.pop("app.routers.backup", None)
            backup_router = importlib.import_module("app.routers.backup")

            with self.assertRaises(HTTPException) as ctx:
                backup_router.list_files(task_id="t1", current_user={"sub": "gone_admin", "uid": temp_adm["id"], "role": "admin"})
            self.assertEqual(ctx.exception.status_code, 401)
        finally:
            sys.modules.pop("fastapi.responses", None)
            for k, orig in saved_mods.items():
                if orig is None:
                    sys.modules.pop(k, None)
                else:
                    sys.modules[k] = orig

    def test_04_cr05_stream_headers_player_xss_and_scoped_stream_token(self):
        std_u = self.app_db.create_or_update_user("member_1", "UserSecret!9", role="user", allowed_disks=["Media"], db_path=self.db_path)
        std_tok = create_access_token("member_1", std_u["id"], role="user")

        # 1. Dangerous active files forced attachment + sandbox CSP + nosniff on both 200 and 206
        for fn in ("diagram.svg", "page.html"):
            c200, _, h200 = self._http("GET", f"/api/v1/storage/stream?path=Media/{fn}", token=std_tok)
            self.assertEqual(c200, 200)
            self.assertEqual(h200.get("x-content-type-options"), "nosniff")
            self.assertIn("default-src 'none'", h200.get("content-security-policy", ""))
            self.assertIn("sandbox", h200.get("content-security-policy", ""))
            self.assertIn("attachment", h200.get("content-disposition", ""))

            c206, _, h206 = self._http(
                "GET",
                f"/api/v1/storage/stream?path=Media/{fn}",
                token=std_tok,
                headers={"Range": "bytes=0-10"},
            )
            self.assertEqual(c206, 206)
            self.assertEqual(h206.get("x-content-type-options"), "nosniff")
            self.assertIn("attachment", h206.get("content-disposition", ""))

        # 2. /player escapes XSS payload in extension & omits leaked username/allowed_disks query params
        xss_name = "evil.<img src=x onerror=alert(1)>"
        with open(os.path.join(self.storage_dir, "Media", xss_name), "w", encoding="utf-8") as fh:
            fh.write("data")
        enc_path = urllib.parse.quote(f"Media/{xss_name}", safe="/")
        pl_code, pl_html, _ = self._http("GET", f"/api/v1/storage/player?path={enc_path}", token=std_tok)
        self.assertEqual(pl_code, 200)
        self.assertNotIn("<img src=x onerror=alert(1)>", pl_html)
        self.assertIn("&lt;img src=x onerror=alert(1)&gt;", pl_html)
        self.assertNotIn("&username=", pl_html)
        self.assertNotIn("&allowed_disks=", pl_html)

        # 3. POST /api/v1/auth/stream-token creates 300s path-scoped token restricted to /stream and /download
        st_code, st_body, _ = self._http(
            "POST",
            "/api/v1/auth/stream-token",
            body={"path": "Media/clip.mp4"},
            token=std_tok,
        )
        self.assertEqual(st_code, 200)
        self.assertEqual(st_body["scope"], "stream")
        self.assertEqual(st_body["expires_in_seconds"], 300)
        stream_tok = st_body["stream_token"]

        c_ok_stream, _, _ = self._http("GET", f"/api/v1/storage/stream?path=Media/clip.mp4&token={stream_tok}")
        self.assertEqual(c_ok_stream, 200)
        c_ok_dl, _, _ = self._http("GET", f"/api/v1/storage/download?path=Media/clip.mp4&token={stream_tok}")
        self.assertEqual(c_ok_dl, 200)

        # Rejected for different path, directory listing, mutations, and minting another stream token
        self.assertEqual(self._http("GET", f"/api/v1/storage/stream?path=Media/other.txt&token={stream_tok}")[0], 403)
        self.assertEqual(self._http("GET", "/api/v1/storage/browse-files?path=Media", token=stream_tok)[0], 403)
        self.assertEqual(self._http("POST", "/api/v1/storage/delete", body={"path": "Media/clip.mp4"}, token=stream_tok)[0], 403)
        self.assertEqual(self._http("POST", "/api/v1/auth/stream-token", body={"path": "Media/other.txt"}, token=stream_tok)[0], 403)

        # 4. explorer.html removes legacy copyForWhatsApp (FIXG-04) while keeping stream-token security
        explorer_html = (Path(BACKEND_DIR) / "app" / "templates" / "explorer.html").read_text(encoding="utf-8")
        for legacy_sym in ("copyForWhatsApp", "copyWhatsapp", "copy_whatsapp"):
            self.assertNotIn(legacy_sym, explorer_html)

    def test_05_wr04_user_validation_and_last_admin_protection(self):
        adm = self.app_db.create_or_update_user("ops_admin", "AdminSecret!9", role="admin", allowed_disks=[], db_path=self.db_path)
        adm_tok = create_access_token("ops_admin", adm["id"], role="admin")

        # Short password and invalid role rejected 400 on create
        self.assertEqual(
            self._http("POST", "/api/v1/auth/users", body={"username": "u1", "password": "abc", "role": "user"}, token=adm_tok)[0],
            400,
        )
        self.assertEqual(
            self._http("POST", "/api/v1/auth/users", body={"username": "u1", "password": "ValidPassword1", "role": "superuser"}, token=adm_tok)[0],
            400,
        )

        # Create normal admin; deleting or demoting last non-primary admin blocked when sole remaining admin
        self.app_db.delete_user_by_id(adm["id"], db_path=self.db_path)
        sole = self.app_db.create_or_update_user("sole_boss", "SolePass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        sole_tok = create_access_token("sole_boss", sole["id"], role="admin")
        self.assertEqual(self._http("DELETE", f"/api/v1/auth/users/{sole['id']}", token=sole_tok)[0], 400)
        self.assertEqual(
            self._http("PUT", f"/api/v1/auth/users/{sole['id']}", body={"role": "user"}, token=sole_tok)[0],
            400,
        )
        self.assertEqual(
            self._http("PUT", f"/api/v1/auth/users/{sole['id']}", body={"role": "root"}, token=sole_tok)[0],
            400,
        )
        self.assertEqual(
            self._http("PUT", f"/api/v1/auth/users/{sole['id']}", body={"password": "12"}, token=sole_tok)[0],
            400,
        )

    def test_06_cr08_and_wr06_smb_share_filtering_and_atomic_mode_errors(self):
        from app.services import smb_manager

        os.makedirs(os.path.join(self.storage_dir, ".trash"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "PC_Backups"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "global"), exist_ok=True)
        outside = tempfile.mkdtemp(prefix="myserver_smb_out_")
        try:
            os.symlink(outside, os.path.join(self.storage_dir, "OutsideLink"))
            inv = smb_manager._compute_shares_inventory(storage_dir=self.storage_dir, db_path=self.db_path)
            names = [s["name"] for s in inv]
            self.assertIn("Media", names)
            self.assertNotIn(".trash", names)
            self.assertNotIn("PC_Backups", names)
            self.assertNotIn("global", names)
            self.assertNotIn("OutsideLink", names)
        finally:
            shutil.rmtree(outside, ignore_errors=True)

        # set_smb_mode("backend") must NOT persist smb_mode="backend" if port 445 stays occupied or smbd exits non-zero
        smb_manager.set_system_setting("smb_mode", "zimaos", db_path=self.db_path)
        with (
            mock.patch("app.services.smb_manager.shutil.which", side_effect=lambda name: f"/usr/sbin/{name}" if name in ("smbd", "smbpasswd", "pkill", "nsenter") else None),
            mock.patch("app.services.smb_manager._is_backend_smbd_running", return_value=False),
            mock.patch("app.services.smb_manager._wait_port_445_free", return_value=False),
            mock.patch("app.services.smb_manager.sync_samba_configuration", return_value={"success": True}),
            mock.patch("app.services.smb_manager.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            with self.assertRaises(RuntimeError):
                smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertEqual(smb_manager.get_system_setting("smb_mode", db_path=self.db_path), "zimaos")

        # set_smb_mode("backend") must NOT persist smb_mode="backend" if supervised smbd exits or fails readiness
        with (
            mock.patch("app.services.smb_manager.shutil.which", side_effect=lambda name: f"/usr/sbin/{name}" if name in ("smbd", "smbpasswd", "pkill", "nsenter") else None),
            mock.patch("app.services.smb_manager._is_backend_smbd_running", return_value=False),
            mock.patch("app.services.smb_manager._wait_port_445_free", return_value=True),
            mock.patch("app.services.smb_manager._wait_backend_smbd_ready", return_value=False),
            mock.patch("app.services.smb_manager._read_smbd_error_tail", return_value="Failed to create pipe directory /run/samba/ncalrpc"),
            mock.patch("app.services.smb_manager.sync_samba_configuration", return_value={"success": True}),
            mock.patch("app.services.smb_manager.subprocess.Popen") as mock_popen,
            mock.patch("app.services.smb_manager.subprocess.run") as mock_run,
        ):
            mock_proc = mock.MagicMock()
            mock_proc.poll.return_value = None
            mock_popen.return_value = mock_proc
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            with self.assertRaises(RuntimeError) as ctx_crash:
                smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertIn("ncalrpc", str(ctx_crash.exception))
            self.assertEqual(smb_manager.get_system_setting("smb_mode", db_path=self.db_path), "zimaos")

        # stop_backend_smbd uses anchored conf regex; set_smb_mode("zimaos") restarts ZimaOS smb.service & legacy units safely
        with (
            mock.patch("app.services.smb_manager.shutil.which", side_effect=lambda name: f"/usr/bin/{name}" if name in ("pkill", "nsenter") else None),
            mock.patch("app.services.smb_manager.subprocess.run") as mock_run,
        ):
            mock_run.return_value = subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")
            smb_manager.stop_backend_smbd()
            pkill_calls = [c.args[0] for c in mock_run.call_args_list if c.args and c.args[0][0] == "pkill"]
            self.assertTrue(pkill_calls)
            self.assertIn("^([^ ]*/)?smbd( .*)? -s ", pkill_calls[0][2])

            mock_run.reset_mock()
            smb_manager.set_smb_mode("zimaos", db_path=self.db_path, storage_dir=self.storage_dir)
            ns_cmds = [" ".join(c.args[0]) for c in mock_run.call_args_list if c.args and c.args[0][0] == "nsenter"]
            self.assertTrue(any("smb.service" in cmd and "systemctl restart" in cmd for cmd in ns_cmds))

        # Multi-pidfile detection handles Samba 4.x smbd-smb.conf.pid alongside smbd.pid
        paths = smb_manager.ensure_samba_dirs()
        alt_pid_path = os.path.join(paths["run"], "smbd-smb.conf.pid")
        Path(alt_pid_path).write_text("987654\n", encoding="utf-8")
        try:
            with (
                mock.patch("app.services.smb_manager._is_pid_alive", side_effect=lambda p: p == 987654),
                mock.patch("app.services.smb_manager.os.kill") as mock_kill,
            ):
                self.assertTrue(smb_manager._is_backend_smbd_running())
                smb_manager.stop_backend_smbd()
                mock_kill.assert_called_with(987654, smb_manager.signal.SIGTERM)
            self.assertFalse(os.path.exists(alt_pid_path))
        finally:
            if os.path.exists(alt_pid_path):
                os.remove(alt_pid_path)

    def test_07_unprovisioned_device_stub_absent_from_auth_users_bootstrap_and_smb_conf(self):
        """Passwordless device FK stub must NEVER appear in GET /api/v1/auth/users, bootstrap-status, or smb.conf."""
        from app.services import smb_manager

        stub_uid = self.app_db.get_or_create_user("device_stub", db_path=self.db_path)
        self.assertGreater(stub_uid, 0)

        # Before any provisioned user exists, bootstrap-status shows needs_bootstrap=True and total_users=0
        st_bs0, bs0, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs0, 200)
        self.assertTrue(bs0["needs_bootstrap"])
        self.assertEqual(bs0["total_users"], 0)

        # Provision an admin and a standard user
        adm = self.app_db.create_or_update_user("ops_admin", "AdminSecret!9", role="admin", allowed_disks=[], db_path=self.db_path)
        adm_tok = create_access_token("ops_admin", adm["id"], role="admin")

        st_cr, cr_body, _ = self._http(
            "POST",
            "/api/v1/auth/users",
            body={"username": "member_2", "password": "MemberPass!9", "role": "user", "allowed_disks": ["Media"]},
            token=adm_tok,
        )
        self.assertEqual(st_cr, 200)
        self.assertEqual(cr_body["role"], "user")

        # GET /api/v1/auth/users and bootstrap-status exclude device_stub
        st_ls, ls_body, _ = self._http("GET", "/api/v1/auth/users", token=adm_tok)
        self.assertEqual(st_ls, 200)
        listed_names = [u["username"] for u in ls_body["users"]]
        self.assertEqual(listed_names, ["ops_admin", "member_2"])
        self.assertNotIn("device_stub", listed_names)

        st_bs1, bs1, _ = self._http("GET", "/api/v1/auth/bootstrap-status")
        self.assertEqual(st_bs1, 200)
        self.assertFalse(bs1["needs_bootstrap"])
        self.assertEqual(bs1["total_users"], 2)

        # smb.conf must NOT include device_stub in any share valid_users
        conf_path = smb_manager.generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
        conf_text = Path(conf_path).read_text(encoding="utf-8")
        self.assertNotIn("device_stub", conf_text)
        self.assertIn("ops_admin", conf_text)
        self.assertIn("member_2", conf_text)

    def test_08_passthrough_user_without_password_hash_cannot_switch_smb_mode(self):
        """SECH-03: ZimaOS-passthrough non-admin user gets 403 on /api/v1/smb/mode; passthrough admin gets 200."""
        from app.routers import smb as smb_router
        from app.models import SmbModeRequest

        uid = self.app_db.get_or_create_user("zima_member", db_path=self.db_path)
        self.app_db.update_user_smb_password("zima_member", "ZimaSecret!9", db_path=self.db_path)
        req = SmbModeRequest(mode="backend", username="zima_member", password="ZimaSecret!9")
        with self.assertRaises(HTTPException) as ctx_403:
            smb_router.switch_smb_mode(req, current_user={"sub": "zima_member", "uid": uid, "role": "user"})
        self.assertEqual(ctx_403.exception.status_code, 403)

        admin_uid = self.app_db.get_or_create_user("admin", db_path=self.db_path, default_role="admin")
        self.app_db.update_user_smb_password("admin", "AdminZima!9", db_path=self.db_path)
        res = smb_router.switch_smb_mode(
            SmbModeRequest(mode="backend"),
            current_user={"sub": "admin", "uid": admin_uid, "role": "admin"},
        )
        self.assertEqual(res.mode, "backend")
        res_back = smb_router.switch_smb_mode(
            SmbModeRequest(mode="zimaos"),
            current_user={"sub": "admin", "uid": admin_uid, "role": "admin"},
        )
        self.assertEqual(res_back.mode, "zimaos")


class TestPhase07SmbStabilityAndCaching(unittest.TestCase):
    """Phase 07 Plan 01 (SMBS-04): Samba 4 tuning, 12s nsenter/disk_usage caches, hash-gated reload, and login no-reload."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_p07_smb_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Private"), exist_ok=True)

        self._orig_data_dir = app_config.DATA_DIR
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_db_path = app_config.DB_PATH
        self._orig_db_module_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        from app.services import smb_manager
        from app.routers import storage as storage_router
        if hasattr(smb_manager, "invalidate_smb_status_cache"):
            smb_manager.invalidate_smb_status_cache()
        if hasattr(storage_router, "invalidate_disk_usage_cache"):
            storage_router.invalidate_disk_usage_cache()

    def tearDown(self):
        from app.services import smb_manager
        from app.routers import storage as storage_router
        if hasattr(smb_manager, "invalidate_smb_status_cache"):
            smb_manager.invalidate_smb_status_cache()
        if hasattr(storage_router, "invalidate_disk_usage_cache"):
            storage_router.invalidate_disk_usage_cache()
        app_config.DATA_DIR = self._orig_data_dir
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DB_PATH = self._orig_db_path
        app_db.DB_PATH = self._orig_db_module_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_generate_smb_conf_emits_8_samba4_tuning_directives_without_buf_override(self):
        """SMBS-04 / D-08.3 / T-07-01: generate_smb_conf emits Explorer-safe Samba 4 [global] directives without SO_RCVBUF/SO_SNDBUF."""
        from app.services import smb_manager

        app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        conf_path = smb_manager.generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
        conf_text = Path(conf_path).read_text(encoding="utf-8")

        global_section = conf_text.split("[Media]")[0]
        expected_directives = [
            "socket options = TCP_NODELAY IPTOS_LOWDELAY",
            "keepalive = 30",
            "deadtime = 0",
            "kernel oplocks = no",
            "stat cache = yes",
            "use sendfile = yes",
            "min receivefile size = 16384",
            "smb2 leases = no",
            "aio read size = 1",
            "aio write size = 1",
        ]
        for directive in expected_directives:
            self.assertIn(directive, global_section)

        self.assertNotIn("SO_RCVBUF", conf_text)
        self.assertNotIn("SO_SNDBUF", conf_text)

    def test_02_zimaos_nsenter_status_12s_ttl_cache_and_invalidation(self):
        """SMBS-04 / D-08.2 / T-07-01: get_smb_status caches nsenter check for 12s, invalidates on mutations, and isolates conf paths."""
        from app.services import smb_manager

        app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        app_db.set_system_setting("smb_mode", "zimaos", db_path=self.db_path)

        fake_now = [1000.0]

        def fake_monotonic():
            return fake_now[0]

        def fake_which(name):
            if name in ("smbd", "nsenter", "smbpasswd", "pkill", "smbcontrol"):
                return f"/usr/sbin/{name}"
            return None

        ns_calls = []

        def fake_nsenter(shell_cmd, timeout=8.0):
            ns_calls.append(shell_cmd)
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        with patch("app.services.smb_manager.shutil.which", side_effect=fake_which), \
             patch("app.services.smb_manager._is_backend_smbd_running", return_value=False), \
             patch("app.services.smb_manager._run_host_nsenter", side_effect=fake_nsenter), \
             patch("app.services.smb_manager.time.monotonic", side_effect=fake_monotonic):
            st1 = smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            st2 = smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertTrue(st1["zimaos_smbd_running"])
            self.assertTrue(st2["zimaos_smbd_running"])
            self.assertEqual(len(ns_calls), 1, "Second poll within 12s must reuse cached nsenter status")

            # Advance past 12s TTL -> fresh check
            fake_now[0] += 12.5
            smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertEqual(len(ns_calls), 2, "Poll after 12s TTL expiry must invoke nsenter again")

            # Explicit invalidate_smb_status_cache() forces fresh check
            smb_manager.invalidate_smb_status_cache()
            smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertEqual(len(ns_calls), 3)

            # stop_backend_smbd() invalidates cache
            smb_manager.stop_backend_smbd()
            smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertEqual(len(ns_calls), 4)

            # sync_samba_configuration() invalidates cache
            smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
            smb_manager.get_smb_status(db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertEqual(len(ns_calls), 5)

            # set_smb_mode() invalidates cache & forces fresh post-switch status
            _fake_proc = MagicMock()
            _fake_proc.poll.return_value = None
            with patch("app.services.smb_manager._wait_port_445_free", return_value=True), \
                 patch("app.services.smb_manager._wait_backend_smbd_ready", return_value=True), \
                 patch("app.services.smb_manager.subprocess.Popen", return_value=_fake_proc), \
                 patch("app.services.smb_manager.subprocess.run", return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")):
                smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
            self.assertGreaterEqual(len(ns_calls), 6)

            # Separate conf path in distinct temp dir never collides in cache
            other_dir = tempfile.mkdtemp(prefix="myserver_p07_other_")
            try:
                other_data = os.path.join(other_dir, "data")
                os.makedirs(other_data, exist_ok=True)
                other_db = os.path.join(other_data, "backup_meta.db")
                app_db.init_db(other_db)
                app_db.set_system_setting("smb_mode", "zimaos", db_path=other_db)
                app_config.DATA_DIR = other_data
                before_other = len(ns_calls)
                smb_manager.get_smb_status(db_path=other_db, storage_dir=self.storage_dir)
                self.assertEqual(len(ns_calls), before_other + 1, "Distinct conf paths must not collide in cache")
            finally:
                app_config.DATA_DIR = self.data_dir
                shutil.rmtree(other_dir, ignore_errors=True)

    def test_03_sha256_hash_gated_smb_conf_reload_and_sync_force_reload(self):
        """SMBS-04 / D-08.2 / T-07-02: sync_samba_configuration reloads only when smb.conf SHA-256 changes or force_reload=True."""
        from app.services import smb_manager
        from app.routers import smb as smb_router

        adm = app_db.create_or_update_user("ops_admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        member = app_db.create_or_update_user("member_1", password="pw2", role="user", allowed_disks=["Media"], db_path=self.db_path)

        with patch("app.services.smb_manager.shutil.which", return_value=None), \
             patch("app.services.smb_manager._reload_running_smbd") as mock_reload:
            # 1. Initial sync when smb.conf does not exist -> conf_changed=True, reloaded=True
            res1 = smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
            self.assertTrue(res1["conf_changed"])
            self.assertTrue(res1["reloaded"])
            self.assertEqual(mock_reload.call_count, 1)

            # 2. Second sync with identical state -> conf_changed=False, reloaded=False (no reload!)
            res2 = smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
            self.assertFalse(res2["conf_changed"])
            self.assertFalse(res2["reloaded"])
            self.assertEqual(mock_reload.call_count, 1)

            # 3. Explicit force_reload=True via POST /api/v1/smb/sync always triggers reload
            adm_jwt = {"sub": "ops_admin", "uid": adm["id"], "role": "admin"}
            res3 = smb_router.trigger_smb_sync(current_user=adm_jwt)
            self.assertFalse(res3["conf_changed"])
            self.assertTrue(res3["reloaded"])
            self.assertEqual(mock_reload.call_count, 2)

            # 4. Mutating allowed_disks changes smb.conf SHA-256 hash and triggers reload even with force_reload=False
            app_db.create_or_update_user(
                "member_1", password=None, role="user", allowed_disks=["Media", "Private"], db_path=self.db_path
            )
            res4 = smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
            self.assertTrue(res4["conf_changed"])
            self.assertTrue(res4["reloaded"])
            self.assertEqual(mock_reload.call_count, 3)

    def test_04_routine_unchanged_login_skips_redundant_samba_reload(self):
        """SMBS-04 / D-08.2 / T-07-02: Routine unchanged login in auth.py skips smbpasswd & smbd reload while preserving legacy backfill."""
        from app.routers import auth as auth_router
        from app.services import smb_manager
        from app.models import AuthVerifyRequest

        app_db.create_or_update_user("admin", password="secret123", role="admin", allowed_disks=[], db_path=self.db_path)
        smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)
        self.assertTrue(os.path.isfile(smb_manager.get_samba_paths()["conf"]))

        # Routine unchanged repeat login -> neither sync_unix_and_samba_user nor sync_samba_configuration called
        with patch("app.routers.auth.sync_unix_and_samba_user") as mock_unix, \
             patch("app.routers.auth.sync_samba_configuration") as mock_sync:
            res = auth_router.verify_auth(AuthVerifyRequest(username="admin", password="secret123"))
            self.assertTrue(res.access_token)
            self.assertEqual(mock_unix.call_count, 0)
            self.assertEqual(mock_sync.call_count, 0)

        # Missing smb.conf -> sync_samba_configuration(force_reload=False) runs even with matching password
        os.remove(smb_manager.get_samba_paths()["conf"])
        with patch("app.routers.auth.sync_unix_and_samba_user") as mock_unix, \
             patch("app.routers.auth.sync_samba_configuration", wraps=smb_manager.sync_samba_configuration) as mock_sync:
            auth_router.verify_auth(AuthVerifyRequest(username="admin", password="secret123"))
            self.assertEqual(mock_unix.call_count, 0)
            self.assertEqual(mock_sync.call_count, 1)

        # Legacy backfill when smb_password_enc is empty -> updates smb_password_enc + syncs user + syncs conf
        with app_db.get_db(self.db_path) as conn:
            conn.execute("UPDATE users SET smb_password_enc = '' WHERE username = 'admin'")
            conn.commit()
        with patch("app.routers.auth.sync_unix_and_samba_user") as mock_unix, \
             patch("app.routers.auth.sync_samba_configuration") as mock_sync:
            auth_router.verify_auth(AuthVerifyRequest(username="admin", password="secret123"))
            self.assertEqual(mock_unix.call_count, 1)
            self.assertEqual(mock_sync.call_count, 1)

    def test_05_storage_disks_12s_canonical_cache_acl_isolation_and_mutation_invalidation(self):
        """SMBS-04 / D-08.2 / T-07-02: get_storage_disks caches disk_usage 12s by realpath, never caches ACLs, and invalidates on mutations."""
        from app.routers import storage as storage_router
        from app.routers.storage import MkdirRequest, TouchRequest

        adm = app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        alice = app_db.create_or_update_user("alice", password="pw2", role="user", allowed_disks=["Media"], db_path=self.db_path)
        adm_jwt = {"sub": "admin", "uid": adm["id"], "role": "admin"}
        alice_jwt = {"sub": "alice", "uid": alice["id"], "role": "user"}

        fake_now = [2000.0]
        du_calls = []
        orig_du = shutil.disk_usage

        def counting_du(p):
            du_calls.append(os.path.realpath(p))
            return orig_du(p)

        with patch("app.routers.storage.shutil.disk_usage", side_effect=counting_du), \
             patch("app.routers.storage.time.monotonic", side_effect=lambda: fake_now[0]), \
             patch("app.routers.storage.is_fuse_or_remote_mount", return_value=False):
            r1 = storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=adm_jwt)
            self.assertEqual({d.name for d in r1.disks}, {"Media", "Private"})
            first_count = len(du_calls)
            self.assertEqual(first_count, 2)

            # Second admin call within 12s -> 0 new disk_usage calls
            r2 = storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=adm_jwt)
            self.assertEqual(len(du_calls), first_count)

            # Restricted user immediately after admin -> reuses Media bytes (0 new calls), NEVER leaks Private
            r_alice = storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=alice_jwt)
            self.assertEqual([d.name for d in r_alice.disks], ["Media"])
            self.assertEqual(len(du_calls), first_count)

            # Mutating storage (/mkdir and /touch) invalidates disk_usage cache
            storage_router.make_directory(MkdirRequest(path="Media/NewDir"), username=None, allowed_disks=None, current_user=alice_jwt)
            storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=alice_jwt)
            self.assertEqual(len(du_calls), first_count + 1)

            storage_router.create_empty_file(TouchRequest(path="Media/note.txt"), username=None, allowed_disks=None, current_user=alice_jwt)
            storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=alice_jwt)
            self.assertEqual(len(du_calls), first_count + 2)

            # Advance past 12s TTL -> fresh call
            fake_now[0] += 13.0
            storage_router.get_storage_disks(username=None, allowed_disks=None, current_user=alice_jwt)
            self.assertEqual(len(du_calls), first_count + 3)

    def test_06_dev_server_parity_disk_cache_sync_force_reload_and_login_guard(self):
        """SMBS-04 / D-08.2: dev_server.py mirrors disk_usage cache + mutation invalidation, force_reload=True on /smb/sync, and login guard."""
        import dev_server
        from app.services import smb_manager

        dev_server_src = Path(os.path.join(BACKEND_DIR, "dev_server.py")).read_text(encoding="utf-8")
        self.assertGreaterEqual(dev_server_src.count("_get_cached_disk_usage"), 3)
        self.assertGreaterEqual(dev_server_src.count("invalidate_disk_usage_cache()"), 8)
        self.assertIn("force_reload=True", dev_server_src)
        self.assertIn("conf_missing", dev_server_src)

        adm = app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        smb_manager.sync_samba_configuration(storage_dir=self.storage_dir, db_path=self.db_path)

        orig_data = dev_server.DATA_DIR
        orig_storage = dev_server.STORAGE_DIR
        orig_db = dev_server.DB_PATH
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir
        dev_server.DB_PATH = self.db_path
        try:
            server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
            port = server.server_address[1]
            t = threading.Thread(target=server.serve_forever, daemon=True)
            t.start()
            try:
                def call(method, p, body=None, token=None):
                    headers = {}
                    data = None
                    if body is not None:
                        data = json.dumps(body).encode("utf-8")
                        headers["Content-Type"] = "application/json"
                    if token:
                        headers["Authorization"] = f"Bearer {token}"
                    req = urllib.request.Request(f"http://127.0.0.1:{port}{p}", data=data, headers=headers, method=method)
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.loads(r.read().decode("utf-8"))

                with patch.object(dev_server, "sync_unix_and_samba_user") as m_unix, \
                     patch.object(dev_server, "sync_samba_configuration") as m_sync:
                    code, login_res = call("POST", "/api/v1/auth/verify", {"username": "admin", "password": "pw1"})
                    self.assertEqual(code, 200)
                    self.assertEqual(m_unix.call_count, 0)
                    self.assertEqual(m_sync.call_count, 0)
                    tok = login_res["access_token"]

                with patch.object(dev_server, "sync_samba_configuration", return_value={"success": True, "reloaded": True, "users_count": 1, "shares_count": 2}) as m_sync:
                    code, sync_res = call("POST", "/api/v1/smb/sync", {}, token=tok)
                    self.assertEqual(code, 200)
                    m_sync.assert_called_once_with(storage_dir=self.storage_dir, db_path=self.db_path, force_reload=True)
            finally:
                server.shutdown()
                server.server_close()
        finally:
            dev_server.DATA_DIR = orig_data
            dev_server.STORAGE_DIR = orig_storage
            dev_server.DB_PATH = orig_db

    def test_07_fuse_cloud_share_directives_no_storage_walk_and_bounded_disk_usage(self):
        """v1.4.7: FUSE/rclone mounts get anti-freeze SMB share flags, cleanup_temp never walks storage_root, and disk_usage times out safely."""
        import time
        from app.services import smb_manager
        from app.routers import storage as storage_router

        app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        gdrive_dir = os.path.join(self.storage_dir, "GoogleDrive")
        os.makedirs(gdrive_dir, exist_ok=True)
        # Write a .part file in user storage and verify cleanup_temp_storage NEVER walks or removes files under STORAGE_DIR
        kept_part = os.path.join(gdrive_dir, "user_download.part")
        with open(kept_part, "wb") as fh:
            fh.write(b"abc")
        old_ts = time.time() - 7200
        os.utime(kept_part, (old_ts, old_ts))

        mounts_file = os.path.join(self.temp_dir, "proc_mounts")
        with open(mounts_file, "w", encoding="utf-8") as fh:
            fh.write(f"/dev/sda1 / ext4 rw 0 0\nrclone:gdrive {os.path.realpath(gdrive_dir)} fuse.rclone rw 0 0\n")

        self.assertTrue(smb_manager.is_fuse_or_remote_mount(gdrive_dir, proc_mounts_path=mounts_file))
        self.assertFalse(smb_manager.is_fuse_or_remote_mount(os.path.join(self.storage_dir, "Media"), proc_mounts_path=mounts_file))

        with patch(
            "app.services.smb_manager.is_fuse_or_remote_mount",
            side_effect=lambda p: smb_manager.is_fuse_or_remote_mount.__wrapped__(p) if False else (os.path.realpath(p) == os.path.realpath(gdrive_dir)),
        ):
            conf_path = smb_manager.generate_smb_conf(storage_dir=self.storage_dir, db_path=self.db_path)
        conf_text = Path(conf_path).read_text(encoding="utf-8")
        gdrive_section = conf_text.split("[GoogleDrive]")[1].split("[Media]")[0]
        for directive in (
            "oplocks = no",
            "level2 oplocks = no",
            "posix locking = no",
            "strict locking = no",
            "use sendfile = no",
            "aio read size = 0",
            "aio write size = 0",
            "strict sync = no",
            "delete readonly = yes",
        ):
            self.assertIn(directive, gdrive_section)

        media_section = conf_text.split("[Media]")[1].split("[Private]")[0]
        self.assertNotIn("posix locking = no", media_section)

        # cleanup_temp_storage must NOT crawl STORAGE_DIR / FUSE shares
        res = storage_router.cleanup_temp_storage(max_age_hours=0.5, current_user={"sub": "admin", "role": "admin"})
        self.assertTrue(res["success"])
        self.assertTrue(os.path.isfile(kept_part), "cleanup_temp_storage must not traverse user storage shares")

        # Slow/hung statvfs must time out safely instead of blocking caller indefinitely
        storage_router.invalidate_disk_usage_cache()
        block_ev = threading.Event()

        def slow_du(_p):
            block_ev.wait(timeout=1.5)
            return shutil._ntuple_diskusage(100, 50, 50)

        with patch("app.routers.storage.DISK_USAGE_PROBE_TIMEOUT_SEC", 0.05), \
             patch("app.routers.storage.shutil.disk_usage", side_effect=slow_du):
            t0 = time.monotonic()
            vals = storage_router._get_cached_disk_usage(gdrive_dir)
            elapsed = time.monotonic() - t0
            block_ev.set()
        self.assertEqual(vals, (0, 0, 0))
        self.assertLess(elapsed, 0.5)

    def test_08_disk_usage_cache_warms_after_timeout_and_marks_remote_disks(self):
        """v1.4.8: Timed-out disk_usage probe still warms cache asynchronously and /api/v1/storage/disks flags FUSE/remote mounts."""
        import time
        from app.routers import storage as storage_router

        app_db.create_or_update_user("admin", password="pw1", role="admin", allowed_disks=[], db_path=self.db_path)
        local_dir = os.path.join(self.storage_dir, "LocalPool")
        cloud_dir = os.path.join(self.storage_dir, "CloudDrive_A")
        os.makedirs(local_dir, exist_ok=True)
        os.makedirs(cloud_dir, exist_ok=True)

        storage_router.invalidate_disk_usage_cache()
        release_ev = threading.Event()
        probe_calls = []

        def slow_du(path_arg):
            probe_calls.append(path_arg)
            release_ev.wait(timeout=1.0)
            return shutil._ntuple_diskusage(10_000, 2_000, 8_000)

        with patch("app.routers.storage.DISK_USAGE_PROBE_TIMEOUT_SEC", 0.05), \
             patch("app.routers.storage.shutil.disk_usage", side_effect=slow_du):
            first = storage_router._get_cached_disk_usage(cloud_dir)
            self.assertEqual(first, (0, 0, 0))
            release_ev.set()
            # Give daemon probe a brief moment to finish writing cache
            deadline = time.monotonic() + 1.0
            warmed = (0, 0, 0)
            while time.monotonic() < deadline:
                warmed = storage_router._get_cached_disk_usage(cloud_dir)
                if warmed != (0, 0, 0):
                    break
                time.sleep(0.02)
        self.assertEqual(warmed, (10_000, 2_000, 8_000))
        self.assertEqual(len(probe_calls), 1)

        with patch(
            "app.routers.storage.is_fuse_or_remote_mount",
            side_effect=lambda p: os.path.realpath(p) == os.path.realpath(cloud_dir),
        ), patch("app.routers.storage._get_cached_disk_usage", return_value=(1000, 200, 800)):
            resp = storage_router.get_storage_disks(current_user={"sub": "admin", "role": "admin"})
        by_name = {d.name: d for d in resp.disks}
        self.assertTrue(by_name["CloudDrive_A"].is_remote)
        self.assertFalse(by_name["LocalPool"].is_remote)


class TestPhase08SmbEngineStabilityFixes(unittest.TestCase):
    """Phase 08 Plan 01 (FIXD-04): File-backed smbd stderr, smbd-*.pid reload, locked watchdog + rollback, and JWT preservation."""

    def setUp(self):
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_p08_smb_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(self.storage_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "Media"), exist_ok=True)

        self._orig_data_dir = app_config.DATA_DIR
        self._orig_storage_dir = app_config.STORAGE_DIR
        self._orig_db_path = app_config.DB_PATH
        self._orig_db_module_path = app_db.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        app_db.init_db(self.db_path)

        from app.services import smb_manager
        smb_manager._SMBD_CHILD_PROC = None
        smb_manager._LAST_STORAGE_DIR_SNAPSHOT = None
        smb_manager.invalidate_smb_status_cache()

    def tearDown(self):
        from app.services import smb_manager
        smb_manager._SMBD_CHILD_PROC = None
        smb_manager._LAST_STORAGE_DIR_SNAPSHOT = None
        smb_manager.invalidate_smb_status_cache()
        app_config.DATA_DIR = self._orig_data_dir
        app_config.STORAGE_DIR = self._orig_storage_dir
        app_config.DB_PATH = self._orig_db_path
        app_db.DB_PATH = self._orig_db_module_path
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def test_01_launch_supervised_smbd_uses_closed_stderr_log_file_not_pipe(self):
        """D-01: _launch_supervised_smbd never uses stderr=PIPE, closes parent handle, and reads error tail from log."""
        from app.services import smb_manager

        paths = smb_manager.ensure_samba_dirs()
        stderr_log = smb_manager._get_smbd_stderr_log_path()
        # Seed oversized stderr log to verify truncation before launch
        with open(stderr_log, "wb") as fh:
            fh.write(b"x" * (smb_manager._SMBD_STDERR_LOG_MAX_BYTES + 128))

        captured_kwargs = {}

        def fake_popen(cmd, **kwargs):
            captured_kwargs.update(kwargs)
            stderr_arg = kwargs.get("stderr")
            self.assertNotEqual(stderr_arg, subprocess.PIPE)
            self.assertTrue(hasattr(stderr_arg, "write") and not stderr_arg.closed)
            stderr_arg.write(b"smbd fatal bind error on port 445\n")
            stderr_arg.flush()
            p = MagicMock()
            p.poll.return_value = 1
            p.stderr = None
            return p

        with patch("app.services.smb_manager.subprocess.Popen", side_effect=fake_popen):
            proc = smb_manager._launch_supervised_smbd(paths["conf"])

        self.assertIsNotNone(proc)
        self.assertTrue(captured_kwargs["stderr"].closed, "Parent stderr file handle must be closed after Popen")
        tail = smb_manager._read_smbd_error_tail()
        self.assertIn("smbd fatal bind error on port 445", tail)

        # set_smb_mode("backend") surfaces smbd_stderr.log tail when proc exits non-zero
        with patch("app.services.smb_manager.shutil.which", side_effect=lambda n: f"/usr/sbin/{n}" if n in ("smbd", "smbpasswd", "pkill") else None), \
             patch("app.services.smb_manager._is_backend_smbd_running", return_value=False), \
             patch("app.services.smb_manager._wait_port_445_free", return_value=True), \
             patch("app.services.smb_manager.sync_samba_configuration", return_value={"success": True}), \
             patch("app.services.smb_manager.subprocess.Popen", side_effect=fake_popen):
            with self.assertRaises(RuntimeError) as ctx:
                smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)
        self.assertIn("smbd fatal bind error on port 445", str(ctx.exception))

    def test_02_reload_running_smbd_discovers_smbd_dash_pid_and_child_proc(self):
        """D-02: _reload_running_smbd handles smbd-*.pid and _SMBD_CHILD_PROC via smbcontrol or SIGHUP fallback."""
        from app.services import smb_manager

        paths = smb_manager.ensure_samba_dirs()
        alt_pid_path = os.path.join(paths["run"], "smbd-smb.conf.pid")
        Path(alt_pid_path).write_text("43210\n", encoding="utf-8")

        # 1. smbcontrol succeeds -> returns early without os.kill
        with patch("app.services.smb_manager._is_pid_alive", side_effect=lambda p: p == 43210), \
             patch("app.services.smb_manager.shutil.which", side_effect=lambda n: "/usr/bin/smbcontrol" if n == "smbcontrol" else None), \
             patch("app.services.smb_manager.subprocess.run", return_value=subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")) as mock_run, \
             patch("app.services.smb_manager.os.kill") as mock_kill:
            smb_manager._reload_running_smbd(paths["conf"])
            mock_run.assert_called_once()
            mock_kill.assert_not_called()

        # 2. smbcontrol fails non-zero -> falls back to SIGHUP on smbd-*.pid and _SMBD_CHILD_PROC
        child_proc = MagicMock()
        child_proc.poll.return_value = None
        child_proc.pid = 43211
        smb_manager._SMBD_CHILD_PROC = child_proc
        with patch("app.services.smb_manager._is_pid_alive", side_effect=lambda p: p == 43210), \
             patch("app.services.smb_manager.shutil.which", side_effect=lambda n: "/usr/bin/smbcontrol" if n == "smbcontrol" else None), \
             patch("app.services.smb_manager.subprocess.run", return_value=subprocess.CompletedProcess(args=[], returncode=1, stdout="", stderr="err")), \
             patch("app.services.smb_manager.os.kill") as mock_kill:
            smb_manager._reload_running_smbd(paths["conf"])
            self.assertEqual(
                [c.args for c in mock_kill.call_args_list],
                [(43211, smb_manager.signal.SIGHUP), (43210, smb_manager.signal.SIGHUP)],
            )

    def test_03_locked_watchdog_no_zimaos_revert_and_host_rollback_on_failure(self):
        """D-03: Unified _SMB_SYNC_LOCK prevents watchdog reverting zimaos switch, and failed backend start rolls back host smbd."""
        from app.services import smb_manager

        self.assertIs(smb_manager._SMB_STATUS_LOCK, smb_manager._SMB_SYNC_LOCK)
        app_db.set_system_setting("smb_mode", "backend", db_path=self.db_path)

        # 1. Watchdog waits on _SMB_SYNC_LOCK while set_smb_mode("zimaos") runs, so it never reverts to backend
        nsenter_entered = threading.Event()
        release_zimaos = threading.Event()
        watchdog_result = {}

        def slow_nsenter(shell_cmd, timeout=8.0):
            if "systemctl restart" in shell_cmd:
                nsenter_entered.set()
                release_zimaos.wait(timeout=3.0)
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        with patch("app.services.smb_manager.shutil.which", side_effect=lambda n: f"/usr/sbin/{n}" if n in ("smbd", "nsenter", "pkill") else None), \
             patch("app.services.smb_manager._wait_port_445_free", return_value=True), \
             patch("app.services.smb_manager._is_backend_smbd_running", return_value=False), \
             patch("app.services.smb_manager._run_host_nsenter", side_effect=slow_nsenter):
            t_switch = threading.Thread(
                target=lambda: smb_manager.set_smb_mode("zimaos", db_path=self.db_path, storage_dir=self.storage_dir)
            )
            t_switch.start()
            self.assertTrue(nsenter_entered.wait(timeout=2.0))

            def run_watchdog():
                watchdog_result["res"] = smb_manager.ensure_smb_watchdog_and_mount_sync(
                    db_path=self.db_path, storage_dir=self.storage_dir
                )

            t_wd = threading.Thread(target=run_watchdog)
            t_wd.start()
            # Give watchdog a brief window to prove it blocks on _SMB_SYNC_LOCK
            t_wd.join(timeout=0.1)
            self.assertTrue(t_wd.is_alive(), "Watchdog must wait on _SMB_SYNC_LOCK while mode switch is in progress")

            release_zimaos.set()
            t_switch.join(timeout=3.0)
            t_wd.join(timeout=3.0)

        self.assertFalse(watchdog_result["res"]["restarted_smbd"])
        self.assertEqual(app_db.get_system_setting("smb_mode", "", db_path=self.db_path), "zimaos")

        # 2. Failed set_smb_mode("backend") after stopping host smbd rolls back by restarting host smbd
        ns_calls = []

        def tracking_nsenter(shell_cmd, timeout=8.0):
            ns_calls.append(shell_cmd)
            return subprocess.CompletedProcess(args=[], returncode=0, stdout="", stderr="")

        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        with patch("app.services.smb_manager.shutil.which", side_effect=lambda n: f"/usr/sbin/{n}" if n in ("smbd", "nsenter", "pkill", "smbpasswd") else None), \
             patch("app.services.smb_manager._is_backend_smbd_running", return_value=False), \
             patch("app.services.smb_manager._wait_port_445_free", return_value=True), \
             patch("app.services.smb_manager._wait_backend_smbd_ready", return_value=False), \
             patch("app.services.smb_manager.sync_samba_configuration", return_value={"success": True}), \
             patch("app.services.smb_manager.subprocess.Popen", return_value=fake_proc), \
             patch("app.services.smb_manager._run_host_nsenter", side_effect=tracking_nsenter):
            with self.assertRaises(RuntimeError):
                smb_manager.set_smb_mode("backend", db_path=self.db_path, storage_dir=self.storage_dir)

        self.assertTrue(any("systemctl stop" in c for c in ns_calls))
        self.assertTrue(any("systemctl restart" in c for c in ns_calls), "Host smbd must be restarted on backend startup failure")
        self.assertEqual(app_db.get_system_setting("smb_mode", "", db_path=self.db_path), "zimaos")

    def test_04_smb_mode_switch_preserves_caller_token_version_and_jwt(self):
        """D-04 + SECH-03: POST /api/v1/smb/mode rejects non-admin (403) and preserves bumped admin token_version so caller JWT stays valid."""
        import dev_server
        from app.auth import verify_active_jwt_user
        from app.routers import smb as smb_router

        adm = app_db.create_or_update_user("ops_admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path)
        usr = app_db.create_or_update_user("member_1", password="MemberPass!1", role="user", allowed_disks=["Media"], db_path=self.db_path)

        bumped_adm_tv = app_db.bump_user_token_version(adm["id"], db_path=self.db_path)
        self.assertGreaterEqual(bumped_adm_tv, 2)
        adm_rec_0 = app_db.get_user_by_username("ops_admin", db_path=self.db_path)
        usr_rec_0 = app_db.get_user_by_username("member_1", db_path=self.db_path)
        adm_tok = create_access_token("ops_admin", adm["id"], role="admin", token_version=adm_rec_0["token_version"])
        usr_tok = create_access_token("member_1", usr["id"], role="user", token_version=usr_rec_0["token_version"])

        # 1. Direct FastAPI router: non-admin receives 403; admin succeeds (200) and preserves token_version
        adm_payload = {"sub": "ops_admin", "uid": adm["id"], "role": "admin", "tv": adm_rec_0["token_version"]}
        usr_payload = {"sub": "member_1", "uid": usr["id"], "role": "user", "tv": usr_rec_0["token_version"]}

        with self.assertRaises(HTTPException) as ctx_u:
            smb_router.switch_smb_mode(
                app_models.SmbModeRequest(mode="backend", username="member_1", password="MemberPass!1"),
                current_user=usr_payload,
            )
        self.assertEqual(ctx_u.exception.status_code, 403)

        res_a = smb_router.switch_smb_mode(
            app_models.SmbModeRequest(mode="backend", username="ops_admin", password="AdminPass!1"),
            current_user=adm_payload,
        )
        self.assertEqual(res_a.mode, "backend")
        self.assertEqual(app_db.get_user_by_username("ops_admin", db_path=self.db_path)["token_version"], adm_rec_0["token_version"])
        verify_active_jwt_user(adm_payload, db_path=self.db_path)

        # 2. Live dev_server HTTP POST /api/v1/smb/mode: non-admin -> 403; admin -> 200 & keeps token_version
        app_db.set_system_setting("smb_mode", "zimaos", db_path=self.db_path)
        server = dev_server.ThreadedHTTPServer(("127.0.0.1", 0), dev_server.NativeBackupHandler)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            def call(method, path, body=None, token=None):
                hdrs = {"Authorization": f"Bearer {token}"} if token else {}
                data = None
                if body is not None:
                    data = json.dumps(body).encode("utf-8")
                    hdrs["Content-Type"] = "application/json"
                req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, headers=hdrs, method=method)
                try:
                    with urllib.request.urlopen(req, timeout=5.0) as resp:
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                except urllib.error.HTTPError as err:
                    return err.code, json.loads(err.read().decode("utf-8"))

            code_m, _ = call(
                "POST",
                "/api/v1/smb/mode",
                body={"mode": "backend", "username": "member_1", "password": "MemberPass!1"},
                token=usr_tok,
            )
            self.assertEqual(code_m, 403)
            code_st, _ = call("GET", "/api/v1/smb/status", token=usr_tok)
            self.assertEqual(code_st, 200)

            code_a, body_a = call(
                "POST",
                "/api/v1/smb/mode",
                body={"mode": "backend", "username": "ops_admin", "password": "AdminPass!1"},
                token=adm_tok,
            )
            self.assertEqual(code_a, 200)
            self.assertEqual(body_a["mode"], "backend")
            code_st_a, _ = call("GET", "/api/v1/smb/status", token=adm_tok)
            self.assertEqual(code_st_a, 200)
            self.assertEqual(app_db.get_user_by_username("ops_admin", db_path=self.db_path)["token_version"], bumped_adm_tv)
        finally:
            server.shutdown()
            server.server_close()
            t.join(timeout=2.0)


if __name__ == "__main__":
    unittest.main()



