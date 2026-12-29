"""Unit tests for Document Scanner router & rendering pipeline."""

from __future__ import annotations

import io
import os
import tempfile
import unittest

try:
    from PIL import Image, ImageDraw
except ImportError:  # pragma: no cover
    Image = None  # type: ignore
    ImageDraw = None  # type: ignore

from app import config as app_config
from app.database import init_db
from app.routers import doc_scanner


def _make_sample_page(color=(245, 242, 230), w=600, h=800) -> bytes:
    img = Image.new("RGB", (w, h), color)
    draw = ImageDraw.Draw(img)
    draw.rectangle([60, 80, w - 60, h - 80], outline=(30, 30, 30), width=4)
    draw.rectangle([120, 180, w - 120, 220], fill=(20, 80, 180))
    draw.rectangle([120, 260, w - 160, 285], fill=(25, 25, 25))
    draw.rectangle([120, 320, w - 200, 345], fill=(25, 25, 25))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


class DocScannerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.orig_db = app_config.DB_PATH
        self.orig_storage = app_config.STORAGE_DIR
        app_config.DB_PATH = os.path.join(self.tmp.name, "test.db")
        app_config.STORAGE_DIR = os.path.join(self.tmp.name, "storage")
        os.makedirs(app_config.STORAGE_DIR, exist_ok=True)
        init_db(app_config.DB_PATH)
        doc_scanner.init_doc_scanner_tables(app_config.DB_PATH)

    def tearDown(self) -> None:
        app_config.DB_PATH = self.orig_db
        app_config.STORAGE_DIR = self.orig_storage
        self.tmp.cleanup()

    def test_prefs_and_history_pruning(self) -> None:
        defaults = doc_scanner._load_prefs(1, app_config.DB_PATH)
        self.assertEqual(defaults["default_format"], "pdf")
        self.assertFalse(defaults["ocr_enabled"])
        for i in range(14):
            doc_scanner._record_history_item(
                uid=1,
                title=f"Doc_{i}",
                fmt="pdf",
                page_count=1,
                save_mode="server",
                server_paths=[f"Scans/Doc_{i}.pdf"],
                local_paths=[],
                ocr_used=False,
                ocr_text="",
                total_bytes=1024 + i,
                db_path=app_config.DB_PATH,
            )
        hist = doc_scanner._load_history(1, app_config.DB_PATH)
        self.assertEqual(len(hist), doc_scanner.MAX_HISTORY_PER_USER)
        self.assertEqual(hist[0]["title"], "Doc_13")

    def test_acl_rejects_traversal_and_forbidden_disk(self) -> None:
        with self.assertRaises(doc_scanner.HTTPException) as ctx_trav:
            doc_scanner._validate_server_folder("../escape", "user1", ["disk1"], False)
        self.assertEqual(ctx_trav.exception.status_code, 400)
        with self.assertRaises(doc_scanner.HTTPException) as ctx:
            doc_scanner._validate_server_folder("disk2/private", "user1", ["disk1"], False)
        self.assertEqual(ctx.exception.status_code, 403)
        rel, _ = doc_scanner._validate_server_folder("disk1/Scans", "user1", ["disk1"], False)
        self.assertEqual(rel, "disk1/Scans")

    @unittest.skipIf(Image is None, "Pillow not installed in this Python environment")
    def test_perspective_warp_and_all_five_filters(self) -> None:
        raw = _make_sample_page()
        quad = [
            {"x": 0.08, "y": 0.06},
            {"x": 0.92, "y": 0.10},
            {"x": 0.95, "y": 0.94},
            {"x": 0.05, "y": 0.90},
        ]
        for flt in ("original", "magic", "document", "grayscale", "bw"):
            outs, _, _, _ = doc_scanner.process_scan_pages(
                [raw],
                [{"quad": quad, "rotation": 90, "filter": flt, "brightness": 0.1, "contrast": 0.2, "sharpness": 0.1}],
                fmt="png",
                page_size="auto",
                quality="compact",
                ocr_enabled=False,
                ocr_lang="ind+eng",
            )
            self.assertEqual(len(outs), 1)
            ext, data, mime = outs[0]
            self.assertEqual(ext, "png")
            self.assertEqual(mime, "image/png")
            self.assertTrue(data.startswith(b"\x89PNG"))

    @unittest.skipIf(Image is None, "Pillow not installed in this Python environment")
    def test_multipage_pdf_and_jpg_and_graceful_ocr(self) -> None:
        p1 = _make_sample_page((240, 240, 240))
        p2 = _make_sample_page((235, 245, 250))
        outs_pdf, _, _, _ = doc_scanner.process_scan_pages(
            [p1, p2],
            [{"filter": "magic"}, {"filter": "bw"}],
            fmt="pdf",
            page_size="a4",
            quality="balanced",
            ocr_enabled=True,
            ocr_lang="ind+eng",
        )
        self.assertEqual(len(outs_pdf), 1)
        self.assertTrue(outs_pdf[0][1].startswith(b"%PDF"))

        outs_jpg, _, _, _ = doc_scanner.process_scan_pages(
            [p1, p2],
            [{"filter": "original"}, {"filter": "grayscale"}],
            fmt="jpg",
            page_size="auto",
            quality="compact",
            ocr_enabled=False,
            ocr_lang="eng",
        )
        self.assertEqual(len(outs_jpg), 2)
        self.assertTrue(outs_jpg[0][1].startswith(b"\xff\xd8"))

    def test_ocr_capabilities_and_auto_install_mock(self) -> None:
        from unittest import mock

        orig_cache = doc_scanner._OCR_CAP_CACHE
        orig_att = doc_scanner._OCR_INSTALL_ATTEMPTED
        orig_status = doc_scanner._OCR_INSTALL_STATUS
        orig_err = doc_scanner._OCR_INSTALL_ERROR
        try:
            doc_scanner._OCR_CAP_CACHE = None
            doc_scanner._OCR_INSTALL_ATTEMPTED = False
            doc_scanner._OCR_INSTALL_STATUS = "idle"
            doc_scanner._OCR_INSTALL_ERROR = ""

            with mock.patch.object(doc_scanner.shutil, "which", side_effect=lambda name: "/usr/bin/apt-get" if name == "apt-get" else None):
                cap = doc_scanner._detect_ocr_capabilities(force=True)
                self.assertFalse(cap["available"])
                self.assertTrue(cap["can_auto_install"])

            installed = {"done": False}

            def fake_which(name: str):
                if name == "apt-get":
                    return "/usr/bin/apt-get"
                if name == "tesseract" and installed["done"]:
                    return "/usr/bin/tesseract"
                return None

            def fake_run(cmd, *args, **kwargs):
                if isinstance(cmd, list) and "install" in cmd and "tesseract-ocr" in cmd:
                    installed["done"] = True
                    return mock.Mock(returncode=0, stdout="", stderr="")
                if isinstance(cmd, list) and "--list-langs" in cmd:
                    return mock.Mock(returncode=0, stdout="List of available languages (2):\neng\nind\n", stderr="")
                return mock.Mock(returncode=0, stdout="", stderr="")

            with mock.patch.object(doc_scanner.shutil, "which", side_effect=fake_which), \
                 mock.patch.object(doc_scanner.subprocess, "run", side_effect=fake_run), \
                 mock.patch.object(doc_scanner, "_is_test_runtime", return_value=False):
                after = doc_scanner._ensure_ocr_runtime_installed(force_retry=True)
                self.assertTrue(after["available"])
                self.assertEqual(after["default_lang"], "ind+eng")
                self.assertEqual(doc_scanner._OCR_INSTALL_STATUS, "ready")

            with mock.patch.object(doc_scanner, "_caller_acl", return_value=(1, "admin", None, True)), \
                 mock.patch.object(doc_scanner, "_ensure_ocr_runtime_installed", return_value={"available": True, "langs": ["eng", "ind"], "default_lang": "ind+eng", "can_auto_install": True}):
                resp = doc_scanner.install_doc_scanner_ocr(current_user={"id": 1, "username": "admin"})
                self.assertEqual(resp["status"], "ok")
                self.assertTrue(resp["ocr"]["available"])
        finally:
            doc_scanner._OCR_CAP_CACHE = orig_cache
            doc_scanner._OCR_INSTALL_ATTEMPTED = orig_att
            doc_scanner._OCR_INSTALL_STATUS = orig_status
            doc_scanner._OCR_INSTALL_ERROR = orig_err


if __name__ == "__main__":
    unittest.main()
