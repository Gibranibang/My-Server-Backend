"""Unit test murni untuk ekstraksi ikon APK & deteksi header dimensi di storage.py."""

import ast
import os
import struct
import tempfile
import unittest
import zipfile
from typing import Optional, Tuple


def _make_png(w: int, h: int, payload_len: int = 320) -> bytes:
    ihdr = struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0)
    ihdr_chunk = struct.pack(">I", len(ihdr)) + b"IHDR" + ihdr + b"\x00\x00\x00\x00"
    idat_body = b"\x78\x9c" + (b"\x00" * payload_len)
    idat_chunk = struct.pack(">I", len(idat_body)) + b"IDAT" + idat_body + b"\x00\x00\x00\x00"
    iend_chunk = struct.pack(">I", 0) + b"IEND" + b"\x00\x00\x00\x00"
    return b"\x89PNG\r\n\x1a\n" + ihdr_chunk + idat_chunk + iend_chunk


def _load_apk_helpers():
    storage_path = os.path.join(os.path.dirname(__file__), "..", "app", "routers", "storage.py")
    with open(storage_path, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src, filename=storage_path)
    want = {"_detect_image_mime_from_bytes", "_read_image_dims_header", "_extract_apk_icon_bytes"}
    ns = {
        "os": os,
        "struct": struct,
        "zipfile": zipfile,
        "Optional": Optional,
        "Tuple": Tuple,
    }
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name in want:
            mod = ast.Module(body=[node], type_ignores=[])
            exec(compile(mod, storage_path, "exec"), ns)
    return ns["_extract_apk_icon_bytes"], ns["_read_image_dims_header"]


class TestApkThumbnailExtraction(unittest.TestCase):
    def setUp(self):
        self.extract_apk_icon_bytes, self.read_image_dims_header = _load_apk_helpers()
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def _apk_path(self, name: str) -> str:
        return os.path.join(self.tmp.name, name)

    def test_prefers_highest_density_ic_launcher(self):
        path = self._apk_path("standard.apk")
        mdpi_png = _make_png(48, 48, 260)
        xxhdpi_png = _make_png(144, 144, 420)
        bg_png = _make_png(144, 144, 500)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("res/mipmap-mdpi-v4/ic_launcher.png", mdpi_png)
            zf.writestr("res/mipmap-xxhdpi-v4/ic_launcher.png", xxhdpi_png)
            zf.writestr("res/mipmap-xxxhdpi-v4/ic_launcher_background.png", bg_png)
        got = self.extract_apk_icon_bytes(path)
        self.assertEqual(got, xxhdpi_png)

    def test_obfuscated_aapt2_square_icon_fallback(self):
        path = self._apk_path("obfuscated.apk")
        banner_png = _make_png(640, 320, 1200)
        icon_png = _make_png(192, 192, 900)
        small_png = _make_png(24, 24, 600)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("res/zz.png", banner_png)
            zf.writestr("res/ab.png", icon_png)
            zf.writestr("res/sm.png", small_png)
        got = self.extract_apk_icon_bytes(path)
        self.assertEqual(got, icon_png)

    def test_ignores_nine_patch_and_returns_none(self):
        path = self._apk_path("noicon.apk")
        nine_patch = _make_png(128, 128, 700)
        with zipfile.ZipFile(path, "w") as zf:
            zf.writestr("res/mipmap-xxhdpi-v4/ic_launcher.9.png", nine_patch)
            zf.writestr("AndroidManifest.xml", b"<manifest/>")
        self.assertIsNone(self.extract_apk_icon_bytes(path))

    def test_corrupt_zip_returns_none(self):
        path = self._apk_path("corrupt.apk")
        with open(path, "wb") as f:
            f.write(b"not a valid zip archive")
        self.assertIsNone(self.extract_apk_icon_bytes(path))

    def test_read_dims_png(self):
        png = _make_png(192, 192, 300)
        self.assertEqual(self.read_image_dims_header(png), (192, 192))


if __name__ == "__main__":
    unittest.main()
