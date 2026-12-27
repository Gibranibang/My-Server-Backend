import json
import os
import tempfile
import unittest
from unittest.mock import patch

from app.database import init_db, get_db
try:
    from app.routers import music_autotag, storage
    _HAS_FASTAPI = True
except ImportError:
    music_autotag = None
    storage = None
    _HAS_FASTAPI = False


@unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
class MusicAutoTagTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmp.name, "test.db")
        self.storage_dir = os.path.join(self.tmp.name, "storage")
        os.makedirs(self.storage_dir, exist_ok=True)
        init_db(self.db_path)
        storage._AUDIO_TAGS_DB_READY.discard(self.db_path)
        music_autotag._DB_READY.discard(self.db_path)
        storage._ensure_audio_tags_table(self.db_path)
        music_autotag._ensure_autotag_tables(self.db_path)
        self.admin = {"id": 1, "username": "admin", "role": "admin", "allowed_disks": ["*"]}

    def tearDown(self):
        self.tmp.cleanup()

    def _touch_audio(self, rel_path: str, content: bytes = b"ID3fakeaudio") -> str:
        full = os.path.join(self.storage_dir, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as f:
            f.write(content)
        return full

    def test_clean_search_term_and_unreadable_names(self):
        self.assertEqual(
            storage._clean_search_term("01 - My_Song (Official Video) [FLAC].mp3"),
            "My Song",
        )
        self.assertEqual(
            storage._clean_search_term("1-04_Cool_Track (320kbps).m4a"),
            "Cool Track",
        )
        hints = storage._extract_path_hints("Music/HOYO-MiX/Where Mercy Endures/01_Skazka.mp3")
        self.assertEqual(hints["folder_artist"], "HOYO-MiX")
        self.assertEqual(hints["folder_album"], "Where Mercy Endures")
        self.assertEqual(hints["filename"], "Skazka")
        self.assertTrue(music_autotag.is_unreadable_track_name("audio 001"))
        self.assertTrue(music_autotag.is_unreadable_track_name("Track 12"))
        self.assertTrue(music_autotag.is_unreadable_track_name("12345"))
        self.assertFalse(music_autotag.is_unreadable_track_name("Skazka Skazok"))

    def test_scoring_and_risk_classification(self):
        cand_exact = {
            "title": "Skazka Skazok",
            "artist": "HOYO-MiX",
            "album": "Where Mercy Endures",
            "duration": 180.0,
        }
        sc, flags, diff = music_autotag.score_candidate(
            {"title": "Skazka Skazok", "artist": "HOYO-MiX", "album": ""},
            cand_exact,
            duration_sec=181.2,
        )
        self.assertGreaterEqual(sc, 88)
        self.assertEqual(flags, [])
        self.assertEqual(diff, 1.2)
        st, chk, _, _ = music_autotag.classify_item([dict(cand_exact, confidence=sc, risk_flags=flags, duration_diff_sec=diff)])
        self.assertEqual(st, "high")
        self.assertEqual(chk, 1)

        # Duration mismatch -> review + unchecked
        sc_bad, flags_bad, _ = music_autotag.score_candidate(
            {"title": "Skazka Skazok", "artist": "HOYO-MiX"},
            dict(cand_exact, duration=215.0),
            duration_sec=180.0,
        )
        self.assertIn("duration_mismatch", flags_bad)
        st_b, chk_b, _, _ = music_autotag.classify_item([dict(cand_exact, confidence=sc_bad, risk_flags=flags_bad, duration_diff_sec=35.0)])
        self.assertEqual(st_b, "review")
        self.assertEqual(chk_b, 0)

        # Drastic artist change -> large_change
        _, flags_lc, _ = music_autotag.score_candidate(
            {"title": "Skazka Skazok", "artist": "Completely Different Band"},
            cand_exact,
            duration_sec=180.0,
        )
        self.assertIn("large_change", flags_lc)

        # Close candidates -> close_candidates
        st_cc, chk_cc, flags_cc, _ = music_autotag.classify_item([
            {"title": "Song Live", "artist": "Artist A", "confidence": 82, "risk_flags": []},
            {"title": "Song Studio", "artist": "Artist B", "confidence": 80, "risk_flags": []},
        ])
        self.assertEqual(st_cc, "review")
        self.assertEqual(chk_cc, 0)
        self.assertIn("close_candidates", flags_cc)

    def test_duplicate_job_match_flagging(self):
        with get_db(self.db_path) as conn:
            best = json.dumps({"title": "Same Song", "artist": "Artist X"})
            conn.execute(
                "INSERT INTO music_autotag_job_items (job_id, rel_path, status, confidence, risk_flags_json, best_candidate_json, checked, updated_at) VALUES (?, ?, 'high', 92, '[]', ?, 1, 1)",
                ("j1", "a.mp3", best),
            )
            conn.execute(
                "INSERT INTO music_autotag_job_items (job_id, rel_path, status, confidence, risk_flags_json, best_candidate_json, checked, updated_at) VALUES (?, ?, 'high', 90, '[]', ?, 1, 1)",
                ("j1", "b.mp3", best),
            )
            music_autotag.flag_duplicate_job_matches(conn, "j1")
            rows = conn.execute("SELECT status, checked, risk_flags_json FROM music_autotag_job_items WHERE job_id = 'j1'").fetchall()
            for st, chk, rfj in rows:
                self.assertEqual(st, "review")
                self.assertEqual(chk, 0)
                self.assertIn("duplicate_match", json.loads(rfj))

    def test_title_only_and_musicbrainz_fields(self):
        mb_rel = {
            "media": [{"position": 2, "track": [{"number": "7"}]}],
        }
        tn, dn = storage._extract_mb_track_disc(mb_rel)
        self.assertEqual((tn, dn), (7, 2))
        genre = storage._extract_mb_genre({"tags": [{"name": "orchestral", "count": 5}, {"name": "ambient", "count": 1}]}, {})
        self.assertEqual(genre, "Orchestral")

        seen_urls = []

        def fake_get(url, **kwargs):
            seen_urls.append(url)
            if "itunes.apple.com" in url:
                return 200, json.dumps({"results": []}).encode()
            return 200, json.dumps({"recordings": []}).encode()

        with patch.object(storage, "_http_get_bytes_safe", side_effect=fake_get):
            term, _ = storage._lookup_audio_candidates_core(
                title="My Title",
                artist="Wrong Artist Name",
                title_only=True,
            )
        self.assertEqual(term, "My Title")
        self.assertNotIn("Wrong", seen_urls[0])
        self.assertNotIn("Wrong", seen_urls[1])

    def test_batch_edit_undo_and_single_revert(self):
        p1 = self._touch_audio("album1/t1.mp3")
        p2 = self._touch_audio("album1/t2.mp3")
        with get_db(self.db_path) as conn:
            music_autotag._upsert_tag_row(conn, "album1/t1.mp3", p1, {"title": "Song One", "artist": "Old A", "album": "", "track_no": 1}, 0, 0, 10)
            music_autotag._upsert_tag_row(conn, "album1/t2.mp3", p2, {"title": "Song Two", "artist": "Old A", "album": "Keep Me", "track_no": 2}, 1, 0, 10)
            conn.commit()

        with patch.object(storage, "_db_path", return_value=self.db_path), \
             patch.object(storage, "_storage_dir", return_value=self.storage_dir), \
             patch.object(music_autotag, "_check_write_perm", return_value=True):
            # Shared edit with fill_empty_only=True and skip_manual_overrides=True
            res = music_autotag.batch_edit_metadata(
                music_autotag.BatchEditRequest(
                    paths=["album1/t1.mp3", "album1/t2.mp3"],
                    label="Album 1 Fix",
                    fields={"album": "New Album", "genre": "Soundtrack"},
                    fill_empty_only=True,
                    skip_manual_overrides=True,
                ),
                current_user=self.admin,
            )
            self.assertEqual(res["applied_count"], 1)
            self.assertEqual(res["skipped_count"], 1)
            self.assertEqual(res["updated_items"]["album1/t1.mp3"]["title"], "Song One")
            self.assertEqual(res["updated_items"]["album1/t1.mp3"]["track_no"], 1)
            self.assertEqual(res["updated_items"]["album1/t1.mp3"]["album"], "New Album")
            bid = res["batch_id"]

            # Undo batch restores exact prior state
            undo = music_autotag.undo_meta_batch(bid, current_user=self.admin)
            self.assertEqual(undo["restored_count"], 1)
            self.assertEqual(undo["restored_items"]["album1/t1.mp3"]["album"], "")

            # Apply again without skip_manual_overrides and test single item revert
            res2 = music_autotag.batch_edit_metadata(
                music_autotag.BatchEditRequest(
                    paths=["album1/t1.mp3", "album1/t2.mp3"],
                    label="Album 1 Force",
                    fields={"genre": "Classical"},
                    fill_empty_only=False,
                    skip_manual_overrides=False,
                ),
                current_user=self.admin,
            )
            self.assertEqual(res2["applied_count"], 2)
            b2_items = music_autotag.get_meta_batch_items(res2["batch_id"], current_user=self.admin)["items"]
            self.assertEqual(len(b2_items), 2)
            rev = music_autotag.revert_meta_batch_item(res2["batch_id"], b2_items[0]["id"], current_user=self.admin)
            self.assertEqual(rev["restored_meta"]["genre"], "")


if __name__ == "__main__":
    unittest.main()
