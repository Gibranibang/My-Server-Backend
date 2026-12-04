import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import app.config as app_config
import app.database as app_db
from app.auth import create_access_token
from app.services.smb_manager import build_content_disposition, build_stream_security_headers


def _build_multipart_body(
    fields: dict = None,
    file_field: tuple = None,
    boundary: str = "----MyServerPhase13Boundary99",
) -> tuple:
    buf = io.BytesIO()
    for k, v in (fields or {}).items():
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        buf.write(str(v).encode("utf-8"))
        buf.write(b"\r\n")
    if file_field is not None:
        field_name, filename, content_bytes = file_field
        buf.write(f"--{boundary}\r\n".encode("utf-8"))
        buf.write(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'
            f"Content-Type: application/octet-stream\r\n\r\n".encode("utf-8")
        )
        buf.write(content_bytes)
        buf.write(b"\r\n")
    buf.write(f"--{boundary}--\r\n".encode("utf-8"))
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


class TestPhase13TransferBackend(unittest.TestCase):
    """Phase 13 Backend tests: RFC 5987 Content-Disposition, chunked upload parity, & download."""

    def setUp(self):
        import dev_server

        self.dev_server = dev_server
        self.temp_dir = tempfile.mkdtemp(prefix="myserver_phase13_")
        self.data_dir = os.path.join(self.temp_dir, "data")
        self.storage_dir = os.path.join(self.temp_dir, "storage")
        self.tmp_work_dir = os.path.join(self.temp_dir, "tmp")
        self.db_path = os.path.join(self.data_dir, "backup_meta.db")
        os.makedirs(self.data_dir, exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskA", "Collab"), exist_ok=True)
        os.makedirs(os.path.join(self.storage_dir, "DiskB"), exist_ok=True)
        os.makedirs(self.tmp_work_dir, exist_ok=True)

        self._orig_cfg_data = app_config.DATA_DIR
        self._orig_cfg_storage = app_config.STORAGE_DIR
        self._orig_cfg_temp = app_config.TEMP_DIR
        self._orig_cfg_db = app_config.DB_PATH
        self._orig_db_path = app_db.DB_PATH
        self._orig_dev_data = dev_server.DATA_DIR
        self._orig_dev_storage = dev_server.STORAGE_DIR
        self._orig_dev_temp = dev_server.TEMP_DIR
        self._orig_dev_db = dev_server.DB_PATH

        app_config.DATA_DIR = self.data_dir
        app_config.STORAGE_DIR = self.storage_dir
        app_config.TEMP_DIR = self.tmp_work_dir
        app_config.DB_PATH = self.db_path
        app_db.DB_PATH = self.db_path
        dev_server.DATA_DIR = self.data_dir
        dev_server.STORAGE_DIR = self.storage_dir
        dev_server.TEMP_DIR = self.tmp_work_dir
        dev_server.DB_PATH = self.db_path

        app_db.init_db(self.db_path)

        self.admin_u = app_db.create_or_update_user(
            "admin", password="AdminPass!1", role="admin", allowed_disks=[], db_path=self.db_path
        )
        self.alice_u = app_db.create_or_update_user(
            "alice", password="AlicePass!1", role="user", allowed_disks=["DiskA"], db_path=self.db_path
        )
        self.bob_u = app_db.create_or_update_user(
            "bob", password="BobPass!1", role="user", allowed_disks=["DiskB"], db_path=self.db_path
        )

        self.admin_token = create_access_token("admin", self.admin_u["id"], role="admin")
        self.alice_token = create_access_token("alice", self.alice_u["id"], role="user")
        self.bob_token = create_access_token("bob", self.bob_u["id"], role="user")

    def tearDown(self):
        app_config.DATA_DIR = self._orig_cfg_data
        app_config.STORAGE_DIR = self._orig_cfg_storage
        app_config.TEMP_DIR = self._orig_cfg_temp
        app_config.DB_PATH = self._orig_cfg_db
        app_db.DB_PATH = self._orig_db_path
        self.dev_server.DATA_DIR = self._orig_dev_data
        self.dev_server.STORAGE_DIR = self._orig_dev_storage
        self.dev_server.TEMP_DIR = self._orig_dev_temp
        self.dev_server.DB_PATH = self._orig_dev_db
        shutil.rmtree(self.temp_dir, ignore_errors=True)

    def _start_live_server(self):
        server = self.dev_server.ThreadedHTTPServer(("127.0.0.1", 0), self.dev_server.NativeBackupHandler)
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        return server, base_url

    def _http_raw(self, base_url: str, method: str, path: str, body_bytes: bytes = None, headers: dict = None):
        req = urllib.request.Request(
            f"{base_url}{path}",
            data=body_bytes,
            headers=dict(headers or {}),
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=8) as resp:
                return resp.status, resp.headers, resp.read()
        except urllib.error.HTTPError as err:
            return err.code, err.headers, err.read()

    def _http_json(self, base_url: str, method: str, path: str, payload: dict = None, headers: dict = None):
        hdrs = dict(headers or {})
        data = None
        if payload is not None:
            data = json.dumps(payload).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        return self._http_raw(base_url, method, path, body_bytes=data, headers=hdrs)

    def test_01_build_content_disposition_rfc5987_and_crlf_safety(self):
        """build_content_disposition keeps ASCII PDF inline exact and RFC 5987 encodes Unicode/CRLF safely."""
        self.assertEqual(build_content_disposition("inline", "report.pdf"), 'inline; filename="report.pdf"')
        self.assertEqual(
            build_stream_security_headers("/tmp/report.pdf", inline=True).get("Content-Disposition"),
            'inline; filename="report.pdf"',
        )

        # Unicode em-dash, emoji, CJK
        unicode_name = "catatan 03 — coba 🚀 テスト.txt"
        disp = build_content_disposition("attachment", unicode_name)
        disp.encode("latin-1")  # Must not raise UnicodeEncodeError
        self.assertIn("filename*=UTF-8''", disp)
        self.assertIn(urllib.parse.quote(unicode_name, safe=""), disp)

        # CRLF injection & stripped-to-empty fallback
        crlf_disp = build_content_disposition(None, "a\r\nb.txt")
        self.assertNotIn("\r", crlf_disp)
        self.assertNotIn("\n", crlf_disp)
        crlf_disp.encode("latin-1")

        empty_after_strip = build_content_disposition(None, '"\r\n;\\')
        self.assertIn("filename*=UTF-8''file", empty_after_strip)
        empty_after_strip.encode("latin-1")

        empty_raw = build_content_disposition(None, "   ")
        self.assertEqual(empty_raw, 'attachment; filename="file"')

    def test_02_tracer_chunked_upload_and_unicode_download_dev_server(self):
        """Tracer: /upload-chunk -> /upload-commit (Unicode + editor rename + traversal block) -> /download RFC 5987."""
        server, base_url = self._start_live_server()
        try:
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            bob_hdr = {"Authorization": f"Bearer {self.bob_token}"}

            # 1) Invalid upload_id rejected with 400
            bad_mp, bad_ct = _build_multipart_body(
                fields={"upload_id": "../evil", "chunk_index": "0", "total_chunks": "1"},
                file_field=("file", "part.bin", b"abc"),
            )
            bad_code, _, _ = self._http_raw(
                base_url, "POST", "/api/v1/storage/upload-chunk", body_bytes=bad_mp,
                headers={**alice_hdr, "Content-Type": bad_ct},
            )
            self.assertEqual(bad_code, 400)

            # 2) Valid 2-chunk upload of Unicode filename "catatan 03 — coba.txt"
            payload = (b"CHUNK-ONE-DATA-" * 50) + (b"CHUNK-TWO-DATA-" * 40)
            expected_sha = hashlib.sha256(payload).hexdigest()
            mid = len(payload) // 2
            uid = "uid_phase13_tracer_01"

            for idx, chunk_bytes in enumerate((payload[:mid], payload[mid:])):
                mp, ct = _build_multipart_body(
                    fields={"upload_id": uid, "chunk_index": str(idx), "total_chunks": "2"},
                    file_field=("file", "blob.bin", chunk_bytes),
                )
                c_code, _, c_body = self._http_raw(
                    base_url, "POST", "/api/v1/storage/upload-chunk", body_bytes=mp,
                    headers={**alice_hdr, "Content-Type": ct},
                )
                self.assertEqual(c_code, 200, c_body.decode("utf-8", errors="replace"))

            unicode_filename = "catatan 03 — coba.txt"
            qs_commit = urllib.parse.urlencode({
                "upload_id": uid,
                "path": "DiskA/Collab",
                "filename": unicode_filename,
                "total_chunks": 2,
            })
            cm_code, _, cm_body = self._http_raw(
                base_url, "POST", f"/api/v1/storage/upload-commit?{qs_commit}", headers=alice_hdr,
            )
            self.assertEqual(cm_code, 200, cm_body.decode("utf-8", errors="replace"))
            cm_data = json.loads(cm_body)
            self.assertEqual(cm_data["saved_name"], unicode_filename)
            self.assertEqual(cm_data["bytes_written"], len(payload))
            self.assertEqual(cm_data["relative_path"], f"DiskA/Collab/{unicode_filename}")

            # 3) Download Unicode file back and verify RFC 5987 Content-Disposition & SHA-256
            qs_dl = urllib.parse.urlencode({"path": f"DiskA/Collab/{unicode_filename}"})
            dl_code, dl_hdrs, dl_body = self._http_raw(
                base_url, "GET", f"/api/v1/storage/download?{qs_dl}", headers=alice_hdr,
            )
            self.assertEqual(dl_code, 200)
            self.assertEqual(hashlib.sha256(dl_body).hexdigest(), expected_sha)
            cd = dl_hdrs.get("Content-Disposition") or ""
            cd.encode("latin-1")
            self.assertIn(f"filename*=UTF-8''{urllib.parse.quote(unicode_filename, safe='')}", cd)

            # 4) Editor role auto-rename on collision
            app_db.upsert_internal_share(
                owner_user_id=self.alice_u["id"],
                owner_username="alice",
                target_path="DiskA/Collab",
                is_dir=True,
                grantee_user_id=self.bob_u["id"],
                grantee_username="bob",
                role="editor",
                db_path=self.db_path,
            )
            uid_bob = "uid_phase13_editor_02"
            mp_b, ct_b = _build_multipart_body(
                fields={"upload_id": uid_bob, "chunk_index": "0", "total_chunks": "1"},
                file_field=("file", "blob.bin", b"BOB-EDITOR-VERSION"),
            )
            b_up_code, _, _ = self._http_raw(
                base_url, "POST", "/api/v1/storage/upload-chunk", body_bytes=mp_b,
                headers={**bob_hdr, "Content-Type": ct_b},
            )
            self.assertEqual(b_up_code, 200)
            qs_bob_commit = urllib.parse.urlencode({
                "upload_id": uid_bob,
                "path": "DiskA/Collab",
                "filename": unicode_filename,
                "total_chunks": 1,
            })
            bc_code, _, bc_body = self._http_raw(
                base_url, "POST", f"/api/v1/storage/upload-commit?{qs_bob_commit}", headers=bob_hdr,
            )
            self.assertEqual(bc_code, 200, bc_body.decode("utf-8", errors="replace"))
            bc_data = json.loads(bc_body)
            self.assertTrue(bc_data["renamed"])
            self.assertEqual(bc_data["saved_name"], "catatan 03 — coba (1).txt")
            self.assertEqual(bc_data["relative_path"], "DiskA/Collab/catatan 03 — coba (1).txt")
        finally:
            server.shutdown()
            server.server_close()

    def test_03_desktop_clipboard_sse_stream_and_acl_dev_server(self):
        """POST /api/v1/storage/desktop-clipboard broadcasts desktop_clipboard_copy via GET /api/v1/events/stream and enforces ACL."""
        sample_path = os.path.join(self.storage_dir, "DiskA", "Collab", "hello.txt")
        with open(sample_path, "wb") as f:
            f.write(b"HELLO-CLIPBOARD")

        server, base_url = self._start_live_server()
        try:
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            bob_hdr = {"Authorization": f"Bearer {self.bob_token}"}

            # Empty paths -> 400
            c_empty, _, _ = self._http_json(
                base_url, "POST", "/api/v1/storage/desktop-clipboard", payload={"paths": []}, headers=alice_hdr
            )
            self.assertEqual(c_empty, 400)

            # Traversal -> 400
            c_trav, _, _ = self._http_json(
                base_url, "POST", "/api/v1/storage/desktop-clipboard", payload={"paths": ["../etc/passwd"]}, headers=alice_hdr
            )
            self.assertEqual(c_trav, 400)

            # Unauthorized disk -> 403
            c_unauth, _, _ = self._http_json(
                base_url, "POST", "/api/v1/storage/desktop-clipboard", payload={"paths": ["DiskA/Collab/hello.txt"]}, headers=bob_hdr
            )
            self.assertEqual(c_unauth, 403)

            # Open SSE stream in background thread and capture events
            sse_lines = []
            sse_ready = threading.Event()
            sse_got_evt = threading.Event()

            def _read_sse():
                req = urllib.request.Request(f"{base_url}/api/v1/events/stream", headers=alice_hdr, method="GET")
                try:
                    with urllib.request.urlopen(req, timeout=6) as resp:
                        for raw_line in resp:
                            line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                            sse_lines.append(line)
                            if line.startswith("event: connected"):
                                sse_ready.set()
                            if "desktop_clipboard_copy" in line and line.startswith("data:"):
                                sse_got_evt.set()
                                break
                except Exception:
                    pass

            t = threading.Thread(target=_read_sse, daemon=True)
            t.start()
            self.assertTrue(sse_ready.wait(timeout=3.0), "SSE stream did not emit connected event")

            c_ok, _, b_ok = self._http_json(
                base_url,
                "POST",
                "/api/v1/storage/desktop-clipboard",
                payload={"paths": ["DiskA/Collab/hello.txt", "DiskA/Collab"]},
                headers=alice_hdr,
            )
            self.assertEqual(c_ok, 200, b_ok.decode("utf-8", errors="replace"))
            d_ok = json.loads(b_ok)
            self.assertTrue(d_ok["success"])
            self.assertEqual(d_ok["count"], 2)
            self.assertGreaterEqual(d_ok["delivered"], 1)

            self.assertTrue(sse_got_evt.wait(timeout=3.0), f"Did not receive desktop_clipboard_copy SSE event: {sse_lines}")
            joined = "\n".join(sse_lines)
            self.assertIn("event: desktop_clipboard_copy", joined)
            self.assertIn("DiskA/Collab/hello.txt", joined)
        finally:
            server.shutdown()
            server.server_close()

    def test_04_copy_conflict_mode_and_editor_rename_enforcement(self):
        """POST /api/v1/storage/copy supports rename/overwrite/skip for owner/admin and forces rename for editor."""
        src_dir = os.path.join(self.storage_dir, "DiskA", "Src")
        dst_dir = os.path.join(self.storage_dir, "DiskA", "Dst")
        os.makedirs(src_dir, exist_ok=True)
        os.makedirs(dst_dir, exist_ok=True)
        with open(os.path.join(src_dir, "doc.txt"), "wb") as f:
            f.write(b"NEW-CONTENT")
        with open(os.path.join(dst_dir, "doc.txt"), "wb") as f:
            f.write(b"OLD-CONTENT")

        app_db.upsert_internal_share(
            owner_user_id=self.alice_u["id"],
            owner_username="alice",
            target_path="DiskA/Dst",
            is_dir=True,
            grantee_user_id=self.bob_u["id"],
            grantee_username="bob",
            role="editor",
            db_path=self.db_path,
        )
        # Bob also needs read access to DiskA/Src
        app_db.upsert_internal_share(
            owner_user_id=self.alice_u["id"],
            owner_username="alice",
            target_path="DiskA/Src",
            is_dir=True,
            grantee_user_id=self.bob_u["id"],
            grantee_username="bob",
            role="viewer",
            db_path=self.db_path,
        )

        server, base_url = self._start_live_server()
        try:
            alice_hdr = {"Authorization": f"Bearer {self.alice_token}"}
            bob_hdr = {"Authorization": f"Bearer {self.bob_token}"}

            # Invalid conflict_mode -> 400
            c_bad, _, _ = self._http_json(
                base_url, "POST", "/api/v1/storage/copy",
                payload={"src_paths": ["DiskA/Src/doc.txt"], "dest_dir": "DiskA/Dst", "conflict_mode": "nuke"},
                headers=alice_hdr,
            )
            self.assertEqual(c_bad, 400)

            # Bob (editor) requesting overwrite MUST be forced to rename -> OLD-CONTENT stays intact
            c_bob, _, b_bob = self._http_json(
                base_url, "POST", "/api/v1/storage/copy",
                payload={"src_paths": ["DiskA/Src/doc.txt"], "dest_dir": "DiskA/Dst", "conflict_mode": "overwrite"},
                headers=bob_hdr,
            )
            self.assertEqual(c_bob, 200, b_bob.decode("utf-8", errors="replace"))
            d_bob = json.loads(b_bob)
            self.assertEqual(d_bob["conflict_mode"], "rename")
            self.assertEqual(d_bob["items"], ["doc - Copy (1).txt"])
            with open(os.path.join(dst_dir, "doc.txt"), "rb") as f:
                self.assertEqual(f.read(), b"OLD-CONTENT")

            # Alice (owner) skip -> skipped_items=['doc.txt'], OLD-CONTENT stays intact
            c_skip, _, b_skip = self._http_json(
                base_url, "POST", "/api/v1/storage/copy",
                payload={"src_paths": ["DiskA/Src/doc.txt"], "dest_dir": "DiskA/Dst", "conflict_mode": "skip"},
                headers=alice_hdr,
            )
            self.assertEqual(c_skip, 200)
            d_skip = json.loads(b_skip)
            self.assertEqual(d_skip["copied_count"], 0)
            self.assertEqual(d_skip["skipped_items"], ["doc.txt"])
            with open(os.path.join(dst_dir, "doc.txt"), "rb") as f:
                self.assertEqual(f.read(), b"OLD-CONTENT")

            # Alice (owner) overwrite -> replaces OLD-CONTENT with NEW-CONTENT
            c_ow, _, b_ow = self._http_json(
                base_url, "POST", "/api/v1/storage/copy",
                payload={"src_paths": ["DiskA/Src/doc.txt"], "dest_dir": "DiskA/Dst", "conflict_mode": "overwrite"},
                headers=alice_hdr,
            )
            self.assertEqual(c_ow, 200)
            d_ow = json.loads(b_ow)
            self.assertEqual(d_ow["copied_count"], 1)
            self.assertEqual(d_ow["conflict_mode"], "overwrite")
            with open(os.path.join(dst_dir, "doc.txt"), "rb") as f:
                self.assertEqual(f.read(), b"NEW-CONTENT")
        finally:
            server.shutdown()
            server.server_close()

    def test_05_explorer_html_desktop_clipboard_sech01_and_node_syntax(self):
        """explorer.html removes 127.0.0.1:48123 fetch, adds copyToDesktopClipboard & copy_desktop, removes copyForWhatsApp (FIXG-04) & passes node --check."""
        explorer_path = os.path.join(BACKEND_DIR, "app", "templates", "explorer.html")
        with open(explorer_path, "r", encoding="utf-8") as f:
            html_src = f.read()

        self.assertNotIn("127.0.0.1:48123", html_src)
        self.assertIn("async function copyToDesktopClipboard(item)", html_src)
        self.assertIn("/api/v1/storage/desktop-clipboard", html_src)
        self.assertIn("id: 'copy_desktop'", html_src)
        self.assertIn("activeView === 'explorer' || activeView === 'shared-with-me'", html_src)

        for legacy_sym in ("copyForWhatsApp", "copyWhatsapp", "copy_whatsapp"):
            self.assertNotIn(legacy_sym, html_src)

        scripts = re.findall(r"<script[^>]*>(.*?)</script>", html_src, flags=re.DOTALL | re.IGNORECASE)
        inline_scripts = [s for s in scripts if s.strip()]
        self.assertGreater(len(inline_scripts), 0)
        js_tmp = os.path.join(self.temp_dir, "explorer_inline.js")
        with open(js_tmp, "w", encoding="utf-8") as f:
            f.write("\n".join(inline_scripts))
        proc = subprocess.run(["node", "--check", js_tmp], capture_output=True, text=True, check=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_06_fuse_scandir_bounded_timeout_and_cache_invalidation(self):
        from unittest.mock import patch
        from app.routers import storage as st_mod

        self.assertGreaterEqual(st_mod.SCANDIR_FUSE_TIMEOUT_SEC, 15.0)
        fuse_dir = os.path.join(self.temp_dir, "fuse_mount")
        os.makedirs(fuse_dir, exist_ok=True)
        with open(os.path.join(fuse_dir, "alpha.txt"), "wb") as f:
            f.write(b"abc")

        st_mod.invalidate_scandir_cache()
        scan_calls = 0
        real_scandir = os.scandir

        def _counting_scandir(p):
            nonlocal scan_calls
            scan_calls += 1
            return real_scandir(p)

        with patch.object(st_mod, "is_fuse_or_remote_mount", return_value=True), \
             patch.object(st_mod.os, "scandir", side_effect=_counting_scandir):
            rows1 = st_mod._scandir_bounded(fuse_dir, include_stat=True)
            rows2 = st_mod._scandir_bounded(fuse_dir, include_stat=True)
            self.assertEqual(scan_calls, 1)
            self.assertEqual([r["name"] for r in rows1], ["alpha.txt"])
            self.assertEqual([r["name"] for r in rows2], ["alpha.txt"])

            st_mod.invalidate_disk_usage_cache(fuse_dir)
            rows3 = st_mod._scandir_bounded(fuse_dir, include_stat=True)
            self.assertEqual(scan_calls, 2)
            self.assertEqual([r["name"] for r in rows3], ["alpha.txt"])


if __name__ == "__main__":
    unittest.main()
