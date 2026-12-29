import importlib
import os
import sys
import tempfile
import unittest

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)


class TestBackendConfigSecurity(unittest.TestCase):
    def test_jwt_secret_generated_and_persisted_without_hardcoded_default(self):
        import app.config as cfg

        old_data_dir = os.environ.get("MYSERVER_DATA_DIR")
        old_secret = os.environ.get("MYSERVER_JWT_SECRET")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                os.environ["MYSERVER_DATA_DIR"] = tmp
                os.environ.pop("MYSERVER_JWT_SECRET", None)
                importlib.reload(cfg)
                first_secret = cfg.JWT_SECRET
                self.assertGreaterEqual(len(first_secret), 32)
                self.assertNotIn("algitha", first_secret.lower())
                self.assertTrue(os.path.isfile(os.path.join(tmp, ".jwt_secret")))

                importlib.reload(cfg)
                self.assertEqual(cfg.JWT_SECRET, first_secret)

                os.environ["MYSERVER_JWT_SECRET"] = "custom-env-jwt-secret-value"
                importlib.reload(cfg)
                self.assertEqual(cfg.JWT_SECRET, "custom-env-jwt-secret-value")
        finally:
            if old_data_dir is None:
                os.environ.pop("MYSERVER_DATA_DIR", None)
            else:
                os.environ["MYSERVER_DATA_DIR"] = old_data_dir
            if old_secret is None:
                os.environ.pop("MYSERVER_JWT_SECRET", None)
            else:
                os.environ["MYSERVER_JWT_SECRET"] = old_secret
            importlib.reload(cfg)

    def test_admin_username_helper_removes_hardcoded_personal_user(self):
        import app.config as cfg

        old_admins = os.environ.get("MYSERVER_ADMIN_USERS")
        try:
            os.environ.pop("MYSERVER_ADMIN_USERS", None)
            self.assertTrue(cfg.is_admin_username("admin"))
            self.assertTrue(cfg.is_admin_username("ROOT"))
            self.assertFalse(cfg.is_admin_username("algitha"))
            self.assertFalse(cfg.is_admin_username(None))

            os.environ["MYSERVER_ADMIN_USERS"] = "ops_lead, backup_admin"
            self.assertTrue(cfg.is_admin_username("ops_lead"))
            self.assertTrue(cfg.is_admin_username("BACKUP_ADMIN"))
        finally:
            if old_admins is None:
                os.environ.pop("MYSERVER_ADMIN_USERS", None)
            else:
                os.environ["MYSERVER_ADMIN_USERS"] = old_admins

    def test_backend_source_has_no_personal_or_ip_hardcodings(self):
        forbidden = (
            "myserver_algitha_secret",
            "algitha.my.id",
            "stimi.",
            "Disk_Gibran",
            "Disk_Aldhy",
            "192.168.1.11",
            "192.168.110.175",
            '"algitha"',
        )
        targets = [
            "dev_server.py",
            "docker-compose.yml",
            "Dockerfile",
            "install_zimaos.sh",
            "README.md",
            "openapi_spec.json",
        ]
        for root, dirs, files in os.walk(os.path.join(BACKEND_DIR, "app")):
            dirs[:] = [d for d in dirs if d != "__pycache__"]
            for fn in files:
                if fn.endswith((".py", ".html")):
                    targets.append(os.path.relpath(os.path.join(root, fn), BACKEND_DIR))

        hits = []
        for rel in targets:
            with open(os.path.join(BACKEND_DIR, rel), "r", encoding="utf-8", errors="ignore") as f:
                text = f.read()
            for token in forbidden:
                if token in text:
                    hits.append(f"{rel}: contains {token!r}")

        self.assertEqual(hits, [], "Hardcoded values remain in Backend:\n" + "\n".join(hits))

    def test_jwt_secret_empty_raises_runtime_error_without_rotation(self):
        import app.config as cfg

        old_data_dir = os.environ.get("MYSERVER_DATA_DIR")
        old_secret = os.environ.get("MYSERVER_JWT_SECRET")
        try:
            with tempfile.TemporaryDirectory() as tmp:
                secret_file = os.path.join(tmp, ".jwt_secret")
                with open(secret_file, "w", encoding="utf-8") as fh:
                    fh.write("   \n")
                os.environ["MYSERVER_DATA_DIR"] = tmp
                os.environ.pop("MYSERVER_JWT_SECRET", None)
                with self.assertRaises(RuntimeError):
                    importlib.reload(cfg)

                if os.geteuid() != 0:
                    with open(secret_file, "w", encoding="utf-8") as fh:
                        fh.write("valid-secret-value-at-least-32-chars")
                    os.chmod(secret_file, 0o000)
                    try:
                        with self.assertRaises(RuntimeError):
                            importlib.reload(cfg)
                    finally:
                        os.chmod(secret_file, 0o600)
        finally:
            if old_data_dir is None:
                os.environ.pop("MYSERVER_DATA_DIR", None)
            else:
                os.environ["MYSERVER_DATA_DIR"] = old_data_dir
            if old_secret is None:
                os.environ.pop("MYSERVER_JWT_SECRET", None)
            else:
                os.environ["MYSERVER_JWT_SECRET"] = old_secret
            importlib.reload(cfg)

    def test_smb_password_separated_subkeys_and_legacy_compat(self):
        import base64
        import hashlib
        import hmac
        import secrets
        import app.config as cfg
        import app.database as db

        enc_key, mac_key = db._derive_smb_subkeys()
        self.assertNotEqual(enc_key, mac_key)
        self.assertEqual(len(enc_key), 32)
        self.assertEqual(len(mac_key), 32)

        token = db.encrypt_smb_password("SmbPass#123")
        self.assertTrue(token.startswith("enc1:"))
        self.assertEqual(db.decrypt_smb_password(token), "SmbPass#123")

        # Tampering with MAC fails closed
        self.assertEqual(db.decrypt_smb_password(token[:-2] + ("AA" if token[-2:] != "AA" else "BB")), "")

        # Legacy single-key payload must still decrypt cleanly for smooth upgrades
        raw = b"LegacyPass!9"
        nonce = secrets.token_bytes(16)
        legacy_key = db._derive_smb_master_key()
        stream = bytearray()
        counter = 0
        while len(stream) < len(raw):
            stream.extend(hashlib.sha256(legacy_key + nonce + counter.to_bytes(4, "big")).digest())
            counter += 1
        ct = bytes(a ^ b for a, b in zip(raw, stream[:len(raw)]))
        mac = hmac.new(legacy_key, nonce + ct, hashlib.sha256).digest()[:16]
        legacy_token = "enc1:" + base64.urlsafe_b64encode(nonce + mac + ct).decode("ascii")
        self.assertEqual(db.decrypt_smb_password(legacy_token), "LegacyPass!9")

    def test_no_gibran_user_fixtures_and_clean_zimaos_zip(self):
        import re
        import stat
        import zipfile

        # 1. Zero "gibran" user fixtures in app/ and tests/ runtime/test code
        # (excluding this file's security denylist and official GitHub repo slug "Gibranibang")
        scan_dirs = [os.path.join(BACKEND_DIR, "app"), os.path.join(BACKEND_DIR, "tests")]
        self_rel = os.path.normpath("tests/test_config_security.py")
        gibran_hits = []
        for base in scan_dirs:
            for root, dirs, files in os.walk(base):
                dirs[:] = [d for d in dirs if d != "__pycache__"]
                for fn in files:
                    if not fn.endswith((".py", ".html", ".json", ".sh")):
                        continue
                    full_p = os.path.join(root, fn)
                    rel = os.path.normpath(os.path.relpath(full_p, BACKEND_DIR))
                    if rel == self_rel:
                        continue
                    with open(full_p, "r", encoding="utf-8", errors="ignore") as f:
                        txt = re.sub(r"gibranibang", "", f.read(), flags=re.IGNORECASE)
                    if "gibran" in txt.lower():
                        gibran_hits.append(rel)
        self.assertEqual(gibran_hits, [], f"Unexpected 'gibran' user fixtures found: {gibran_hits}")

        # 2. Verify MyServer-Backend-ZimaOS.zip cleanliness when archive exists
        zip_path = os.path.join(BACKEND_DIR, "MyServer-Backend-ZimaOS.zip")
        if os.path.isfile(zip_path):
            with zipfile.ZipFile(zip_path, "r") as zf:
                infos = zf.infolist()
                names = [i.filename for i in infos]
                self.assertEqual(len(names), 61, f"Expected exactly 61 files in ZimaOS zip, got {len(names)}: {names}")
                self.assertIn("app/routers/screen_stream.py", names)
                self.assertIn("app/static/vendor/screen-stream.css", names)
                self.assertIn("app/static/vendor/screen-stream.js", names)
                self.assertIn("app/routers/remote.py", names)
                self.assertIn("app/routers/doc_scanner.py", names)
                self.assertIn("app/routers/music_autotag.py", names)
                self.assertIn("app/routers/music_automove.py", names)
                self.assertIn("app/routers/music_library.py", names)
                self.assertIn("app/routers/music_sync.py", names)
                self.assertIn("app/routers/lyrics.py", names)
                self.assertIn("app/routers/share.py", names)
                self.assertIn("app/routers/notifications.py", names)
                self.assertIn("app/static/vendor/music-player.css", names)
                self.assertIn("app/static/vendor/music-player.js", names)
                self.assertIn("app/services/dashboard_service.py", names)
                self.assertIn("app/static/icons/icon-192.png", names)
                self.assertIn("app/static/icons/icon-512.png", names)
                self.assertIn("app/static/icons/icon-maskable-512.png", names)
                self.assertIn("app/static/icons/logo-dark-mark.svg", names)
                for name in names:
                    self.assertNotIn("__pycache__", name)
                    self.assertNotIn(".sync-conflict-", name)
                    self.assertFalse(name.startswith("tests/"))
                    self.assertFalse(name.startswith("data/"))
                    self.assertNotEqual(name, "dev_server.py")

                installer_info = next(i for i in infos if i.filename == "install_zimaos.sh")
                self.assertEqual((installer_info.external_attr >> 16) & 0o777, 0o755)
                self.assertNotIn(b"\r\n", zf.read("install_zimaos.sh"))

                forbidden_role_patterns = (
                    r'"staff"',
                    r"'staff'",
                    r"Staff \(",
                    r"admin/staff",
                    r"\.role-pill\.staff",
                    r"DEFAULT\s+'staff'",
                )
                role_label_strict_files = {
                    "app/templates/explorer.html",
                    "app/models.py",
                    "app/auth.py",
                    "app/services/smb_manager.py",
                    "app/routers/smb.py",
                    "app/routers/storage.py",
                    "app/routers/system.py",
                }
                for name in names:
                    raw = zf.read(name).decode("utf-8", errors="ignore")
                    sanitized = re.sub(r"gibranibang", "", raw, flags=re.IGNORECASE)
                    self.assertNotIn("gibran", sanitized.lower(), f"Zip member {name} contains 'gibran' user string")
                    if name in role_label_strict_files:
                        self.assertNotIn("staff", raw.lower(), f"Zip member {name} still contains 'staff'")
                    elif name == "app/database.py":
                        self.assertNotIn("DEFAULT 'staff'", raw)
                    elif name == "app/routers/auth.py":
                        for pat in (r"admin/staff", r"'admin'\s+atau\s+'staff'", r"_VALID_USER_ROLES\s*=\s*\{[^}]*staff"):
                            self.assertIsNone(re.search(pat, raw), f"Zip member {name} matches forbidden role pattern {pat}")
                    else:
                        for pat in forbidden_role_patterns:
                            self.assertIsNone(re.search(pat, raw), f"Zip member {name} matches forbidden role pattern {pat}")

    def test_token_version_missing_tv_and_control_plane_admin_guards(self):
        from unittest import mock
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db

        orig_cfg_db = app_config.DB_PATH
        orig_db_path = app_db.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_db = os.path.join(tmp, "sec_auth.db")
                app_config.DB_PATH = tmp_db
                app_db.DB_PATH = tmp_db
                app_db.init_db(tmp_db)

                user_rec = app_db.create_or_update_user(
                    "alice",
                    password="AlicePass!1",
                    role="user",
                    allowed_disks=["Media"],
                    db_path=tmp_db,
                )
                admin_rec = app_db.create_or_update_user(
                    "ops_admin",
                    password="AdminPass!1",
                    role="admin",
                    allowed_disks=[],
                    db_path=tmp_db,
                )

                # Legacy token without 'tv' claim passes while DB token_version == 1
                legacy_tok = app_auth.create_access_token("alice", user_rec["id"], role="user", token_version=None)
                legacy_payload = app_auth.verify_access_token(legacy_tok)
                self.assertNotIn("tv", legacy_payload)
                verified = app_auth.verify_active_jwt_user(legacy_payload, db_path=tmp_db)
                self.assertEqual(verified["username"], "alice")

                # Once token_version is bumped (>= 2), missing-tv token is rejected with 401
                new_tv = app_db.bump_user_token_version(user_rec["id"], db_path=tmp_db)
                self.assertEqual(new_tv, 2)
                with self.assertRaises(app_auth.HTTPException) as ctx_revoked:
                    app_auth.verify_active_jwt_user(legacy_payload, db_path=tmp_db)
                self.assertEqual(ctx_revoked.exception.status_code, 401)

                # get_control_plane_user fails closed (401) even if MYSERVER_REQUIRE_CONTROL_AUTH=0
                with mock.patch.dict(os.environ, {"MYSERVER_REQUIRE_CONTROL_AUTH": "0"}):
                    with self.assertRaises(app_auth.HTTPException) as ctx_unauth:
                        app_auth.get_control_plane_user(authorization=None, token=None)
                    self.assertEqual(ctx_unauth.exception.status_code, 401)

                # get_control_plane_user returns DB-backed identity and require_control_plane_admin enforces admin
                alice_tok = app_auth.create_access_token("alice", user_rec["id"], role="admin", token_version=new_tv)
                alice_identity = app_auth.get_control_plane_user(authorization=f"Bearer {alice_tok}", token=None)
                self.assertEqual(alice_identity["username"], "alice")
                self.assertEqual(alice_identity["role"], "user")
                self.assertFalse(alice_identity["is_admin"])
                self.assertEqual(alice_identity["allowed_disks"], ["Media"])

                with self.assertRaises(app_auth.HTTPException) as ctx_non_admin:
                    app_auth.require_control_plane_admin(alice_identity)
                self.assertEqual(ctx_non_admin.exception.status_code, 403)

                admin_tok = app_auth.create_access_token("ops_admin", admin_rec["id"], role="admin", token_version=1)
                admin_identity = app_auth.get_control_plane_user(authorization=f"Bearer {admin_tok}", token=None)
                self.assertTrue(admin_identity["is_admin"])
                self.assertEqual(admin_identity["role"], "admin")
                self.assertEqual(app_auth.require_control_plane_admin(admin_identity), admin_identity)
        finally:
            app_config.DB_PATH = orig_cfg_db
            app_db.DB_PATH = orig_db_path

    def test_zimaos_bootstrap_lock_admin_persistence_and_bootstrap_tv(self):
        from unittest import mock
        import app.auth as app_auth
        import app.config as app_config
        import app.database as app_db
        import app.models as app_models
        from app.routers import auth as auth_router

        orig_cfg_db = app_config.DB_PATH
        orig_db_path = app_db.DB_PATH
        try:
            with tempfile.TemporaryDirectory() as tmp:
                tmp_db = os.path.join(tmp, "zimaos_lock.db")
                app_config.DB_PATH = tmp_db
                app_db.DB_PATH = tmp_db
                app_db.init_db(tmp_db)

                # 1. ZimaOS token login for 'admin' locks bootstrap and persists role='admin'
                with mock.patch.object(auth_router, "verify_zimaos_token", return_value=(True, "admin")):
                    res1 = auth_router.verify_auth(
                        app_models.AuthVerifyRequest(username="admin", zimaos_token="ztok-1")
                    )
                self.assertTrue(res1.success)
                self.assertEqual(res1.role, "admin")
                self.assertEqual(app_db.get_user_by_username("admin", db_path=tmp_db)["role"], "admin")
                self.assertFalse(auth_router.get_bootstrap_status().needs_bootstrap)

                with self.assertRaises(auth_router.HTTPException) as ctx_bs:
                    auth_router.bootstrap_admin(
                        app_models.BootstrapAdminRequest(username="attacker", password="Password123!")
                    )
                self.assertEqual(ctx_bs.exception.status_code, 403)

                # 2. Second login, refresh, and /me all preserve role='admin' (even if DB drifted to 'user')
                with app_db.get_db(tmp_db) as conn:
                    conn.execute("UPDATE users SET role = 'user' WHERE username = 'admin'")
                with mock.patch.object(auth_router, "verify_zimaos_token", return_value=(True, "admin")):
                    res2 = auth_router.verify_auth(
                        app_models.AuthVerifyRequest(username="admin", zimaos_token="ztok-2")
                    )
                self.assertEqual(res2.role, "admin")
                self.assertEqual(app_db.get_user_by_username("admin", db_path=tmp_db)["role"], "admin")

                ref_res = auth_router.refresh_auth_session(
                    app_models.RefreshTokenRequest(refresh_token=res2.refresh_token)
                )
                self.assertEqual(ref_res.role, "admin")

                me_res = auth_router.get_my_profile(current_user=app_auth.verify_access_token(ref_res.access_token))
                self.assertEqual(me_res["role"], "admin")
                self.assertTrue(me_res["is_admin"])

                # 3. bootstrap_admin reads actual DB token_version (e.g. when upgrading an unprovisioned stub row)
                tmp_db2 = os.path.join(tmp, "bootstrap_tv.db")
                app_config.DB_PATH = tmp_db2
                app_db.DB_PATH = tmp_db2
                app_db.init_db(tmp_db2)
                app_db.get_or_create_user("first_admin", db_path=tmp_db2)
                with (
                    mock.patch.object(auth_router, "sync_unix_and_samba_user"),
                    mock.patch.object(auth_router, "sync_samba_configuration"),
                ):
                    bs_res = auth_router.bootstrap_admin(
                        app_models.BootstrapAdminRequest(username="first_admin", password="StrongPassword!1")
                    )
                bs_payload = app_auth.verify_access_token(bs_res.access_token)
                self.assertEqual(bs_payload["tv"], 2)
                verified_bs = app_auth.verify_active_jwt_user(bs_payload, db_path=tmp_db2)
                self.assertEqual(verified_bs["token_version"], 2)
        finally:
            app_config.DB_PATH = orig_cfg_db
            app_db.DB_PATH = orig_db_path


if __name__ == "__main__":
    unittest.main()
