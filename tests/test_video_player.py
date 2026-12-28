"""Unit tests for Video Player backend router (Fase 3.1 & 3.2)."""

import os
import tempfile
import unittest

from app.routers import video_player as vp


class TestVideoPlayerProgressDb(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test_vp.db")
        vp.init_video_player_tables(self.db_path)

    def tearDown(self):
        self.tmp.cleanup()

    def test_upsert_get_delete_and_user_isolation(self):
        saved = vp.upsert_video_progress(1, "Movies/a.mp4", 42.5, 600.0, db_path=self.db_path)
        self.assertEqual(saved["position_sec"], 42.5)
        self.assertFalse(saved["completed"])

        got_u1 = vp.get_video_progress(1, "Movies/a.mp4", db_path=self.db_path)
        got_u2 = vp.get_video_progress(2, "Movies/a.mp4", db_path=self.db_path)
        self.assertIsNotNone(got_u1)
        self.assertEqual(got_u1["position_sec"], 42.5)
        self.assertIsNone(got_u2)

        self.assertTrue(vp.delete_video_progress(1, "Movies/a.mp4", db_path=self.db_path))
        self.assertFalse(vp.delete_video_progress(1, "Movies/a.mp4", db_path=self.db_path))
        self.assertIsNone(vp.get_video_progress(1, "Movies/a.mp4", db_path=self.db_path))

    def test_clamp_under_3s_and_autocomplete_at_95_pct(self):
        short_pos = vp.upsert_video_progress(1, "Movies/b.mp4", 1.8, 120.0, db_path=self.db_path)
        self.assertEqual(short_pos["position_sec"], 0.0)
        self.assertFalse(short_pos["completed"])

        done = vp.upsert_video_progress(1, "Movies/b.mp4", 115.0, 120.0, db_path=self.db_path)
        self.assertEqual(done["position_sec"], 0.0)
        self.assertTrue(done["completed"])


class TestFfprobeParser(unittest.TestCase):
    def test_direct_mp4_h264_aac(self):
        payload = {
            "format": {"duration": "123.45", "format_name": "mov,mp4,m4a,3gp,3g2,mj2"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1920, "height": 1080},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2, "disposition": {"default": 1}, "tags": {"language": "eng"}},
            ],
        }
        info = vp.parse_ffprobe_payload(payload, ext=".mp4")
        self.assertEqual(info["playback_mode"], "direct")
        self.assertEqual(info["width"], 1920)
        self.assertEqual(info["height"], 1080)
        self.assertEqual(len(info["audio_tracks"]), 1)

    def test_remux_mkv_h264_aac_and_subtitle_bitmap_flag(self):
        payload = {
            "format": {"duration": "3600", "format_name": "matroska,webm"},
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264", "width": 1280, "height": 720},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "channels": 2, "disposition": {"default": 1}},
                {"index": 2, "codec_type": "subtitle", "codec_name": "subrip", "tags": {"language": "ind", "title": "Indonesian"}},
                {"index": 3, "codec_type": "subtitle", "codec_name": "hdmv_pgs_subtitle", "tags": {"language": "eng"}},
            ],
        }
        info = vp.parse_ffprobe_payload(payload, ext=".mkv")
        self.assertEqual(info["playback_mode"], "remux")
        self.assertEqual(len(info["subtitle_tracks"]), 2)
        self.assertFalse(info["subtitle_tracks"][0]["is_bitmap"])
        self.assertTrue(info["subtitle_tracks"][1]["is_bitmap"])

    def test_transcode_audio_for_dts_and_transcode_for_hevc(self):
        dts_payload = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "h264"},
                {"index": 1, "codec_type": "audio", "codec_name": "dts", "disposition": {"default": 1}},
            ]
        }
        self.assertEqual(vp.parse_ffprobe_payload(dts_payload, ext=".mkv")["playback_mode"], "transcode_audio")

        hevc_payload = {
            "streams": [
                {"index": 0, "codec_type": "video", "codec_name": "hevc"},
                {"index": 1, "codec_type": "audio", "codec_name": "aac", "disposition": {"default": 1}},
            ]
        }
        self.assertEqual(vp.parse_ffprobe_payload(hevc_payload, ext=".mp4")["playback_mode"], "transcode")


class TestSubtitleEngine(unittest.TestCase):
    def test_convert_srt_to_vtt(self):
        raw = "\ufeff1\r\n00:01:02,345 --> 00:01:04,500\r\nHalo dunia!\r\n\r\n2\r\n02:03,100 --> 02:05,900\r\nBaris dua\r\n"
        vtt = vp.convert_srt_to_vtt(raw)
        self.assertTrue(vtt.startswith("WEBVTT\n\n"))
        self.assertIn("00:01:02.345 --> 00:01:04.500", vtt)
        self.assertIn("00:02:03.100 --> 00:02:05.900", vtt)
        self.assertNotIn("\r", vtt)

    def test_discover_sidecar_subtitles_ranking_and_lang(self):
        with tempfile.TemporaryDirectory() as root:
            folder = os.path.join(root, "Series")
            os.makedirs(folder)
            for name in [
                "ep01.mp4",
                "other.srt",
                "ep01.id.srt",
                "ep01.en.vtt",
                "ep01.srt",
                "notes.txt",
            ]:
                with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                    f.write("x")

            found = vp.discover_sidecar_subtitles(root, "Series/ep01.mp4")
            labels = [x["label"] for x in found]
            self.assertEqual(labels, ["ep01.srt", "ep01.en.vtt", "ep01.id.srt", "other.srt"])
            self.assertEqual(found[0]["match_rank"], 0)
            self.assertEqual(found[1]["match_rank"], 1)
            self.assertEqual(found[1]["language"], "en")
            self.assertEqual(found[2]["language"], "id")
            self.assertEqual(found[3]["match_rank"], 2)


class TestHybridFfmpegArgs(unittest.TestCase):
    def test_remux_and_transcode_audio_and_transcode_modes(self):
        remux = vp.build_ffmpeg_stream_args("/v/a.mkv", mode="remux", audio_index=1, start_sec=12.5)
        self.assertIn("-ss", remux)
        self.assertIn("12.50", remux)
        self.assertIn("0:a:1?", remux)
        self.assertIn("copy", remux)
        self.assertEqual(remux[-1], "pipe:1")

        ta = vp.build_ffmpeg_stream_args("/v/a.mkv", mode="transcode_audio", audio_index=0, start_sec=0)
        self.assertNotIn("-ss", ta)
        self.assertIn("copy", ta)
        self.assertIn("aac", ta)
        self.assertIn("0:a:0?", ta)

        tr = vp.build_ffmpeg_stream_args("/v/a.mkv", mode="transcode", audio_index=2, start_sec=90)
        self.assertIn("libx264", tr)
        self.assertIn("scale=trunc(iw/2)*2:trunc(ih/2)*2", tr)
        self.assertIn("aac", tr)
        self.assertIn("0:a:2?", tr)
        self.assertIn("frag_keyframe+empty_moov+default_base_moof", tr)


class TestStreamTokenScopeAuth(unittest.TestCase):
    def test_resolve_authorized_video_path_passes_target_path(self):
        from unittest.mock import patch

        captured = {}

        def fake_verify(user, allow_stream_scope=False, target_path=None):
            captured["allow_stream_scope"] = allow_stream_scope
            captured["target_path"] = target_path
            if user.get("scope") == "stream" and user.get("path") != target_path:
                raise vp.HTTPException(status_code=403, detail="mismatch")
            return {"username": "admin", "role": "admin", "allowed_disks": "[]"}

        with tempfile.TemporaryDirectory() as root:
            os.makedirs(os.path.join(root, "WhatsApp"))
            f_path = os.path.join(root, "WhatsApp", "VID-20231223-WA0001.mp4")
            with open(f_path, "wb") as f:
                f.write(b"x")

            with patch.object(vp._app_config, "STORAGE_DIR", root), patch.object(
                vp, "verify_active_jwt_user", side_effect=fake_verify
            ):
                _, rel, _ = vp._resolve_authorized_video_path(
                    {"sub": "admin", "scope": "stream", "path": "WhatsApp/VID-20231223-WA0001.mp4"},
                    "WhatsApp/VID-20231223-WA0001.mp4",
                    require_exists=True,
                )
                self.assertEqual(rel, "WhatsApp/VID-20231223-WA0001.mp4")
                self.assertTrue(captured["allow_stream_scope"])
                self.assertEqual(captured["target_path"], "WhatsApp/VID-20231223-WA0001.mp4")

                with self.assertRaises(vp.HTTPException) as ctx:
                    vp._resolve_authorized_video_path(
                        {"sub": "admin", "scope": "stream", "path": "WhatsApp/other.mp4"},
                        "WhatsApp/VID-20231223-WA0001.mp4",
                        require_exists=True,
                    )
                self.assertEqual(ctx.exception.status_code, 403)


if __name__ == "__main__":
    unittest.main()
