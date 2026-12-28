"""Unit test untuk engine romanisasi multi-aksara di app/routers/lyrics.py."""

import ast
import os
import re
import sys
import threading
import unittest
from typing import Any, Dict, List, Optional, Tuple


def _load_roman_helpers():
    path = os.path.join(os.path.dirname(__file__), "..", "app", "routers", "lyrics.py")
    with open(path, "r", encoding="utf-8") as f:
        src = f.read()
    tree = ast.parse(src, filename=path)
    want_names = {
        "_ROMAN_INSTALL_LOCK", "_ROMAN_INSTALL_ATTEMPTED",
        "_KAKASI_INSTANCE", "_KAKASI_LOAD_ATTEMPTED",
        "_PYPINYIN_MOD", "_PYPINYIN_LOAD_ATTEMPTED",
        "_ANYASCII_FN", "_ANYASCII_LOAD_ATTEMPTED",
        "_HAS_KANA_RE", "_HAS_CJK_RE", "_HAS_HANGUL_RE", "_HAS_CYRILLIC_RE",
        "_HAS_NON_LATIN_LETTER_RE", "_LRC_LEADING_TS_RE", "_LRC_META_RE",
        "_CJK_RUN_RE", "_HG_L", "_HG_V", "_HG_T", "_CYR_MAP",
    }
    want_funcs = {
        "_romanize_hangul", "_romanize_cyrillic", "_romanize_japanese",
        "_romanize_mandarin", "_romanize_line_body", "_romanize_lyrics_text",
        "_ensure_roman_text",
    }
    ns = {
        "re": re,
        "sys": sys,
        "threading": threading,
        "Any": Any, "Dict": Dict, "List": List, "Optional": Optional, "Tuple": Tuple,
        "_get_kakasi": lambda: None,
        "_get_pypinyin": lambda: None,
        "_get_anyascii": lambda: None,
    }
    for node in tree.body:
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
            if any(t in want_names for t in targets):
                exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), ns)
        elif isinstance(node, ast.FunctionDef) and node.name in want_funcs:
            exec(compile(ast.Module(body=[node], type_ignores=[]), path, "exec"), ns)
    return ns


class TestLyricsRomanization(unittest.TestCase):
    def setUp(self):
        self.ns = _load_roman_helpers()

    def test_hangul_and_cyrillic(self):
        self.assertEqual(self.ns["_romanize_line_body"]("안녕", False), "annyeong")
        self.assertEqual(self.ns["_romanize_line_body"]("Привет мир", False), "Privet mir")
        self.assertEqual(self.ns["_romanize_line_body"]("Љубав", False), "Ljubav")
        self.assertEqual(self.ns["_romanize_line_body"]("Київ", False), "Kiyiv")

    def test_kanji_guard_when_kakasi_missing(self):
        # Jangan pernah hasilkan campuran kanji + romaji seperti 僕hakou思unda
        got = self.ns["_romanize_line_body"]("僕はこう思うんだ", True)
        self.assertEqual(got, "")

    def test_japanese_with_mock_kakasi(self):
        class FakeKakasi:
            def convert(self, text):
                return [
                    {"orig": "僕", "hepburn": "boku"},
                    {"orig": "は", "hepburn": "wa"},
                    {"orig": "こう", "hepburn": "kou"},
                    {"orig": "思", "hepburn": "omo"},
                    {"orig": "うんだ", "hepburn": "unda"},
                ]
        self.ns["_get_kakasi"] = lambda: FakeKakasi()
        lrc = "[ar:DIALOGUE+]\n[00:12.34]僕はこう思うんだ\n[00:15.00]Hello world"
        rom = self.ns["_romanize_lyrics_text"](lrc)
        self.assertIn("[00:12.34]boku wa kou omo unda", rom)
        self.assertNotIn("僕", rom)
        # Baris Latin murni tidak diduplikasi
        self.assertIn("[00:15.00]\n", rom + "\n")

    def test_mandarin_with_mock_pypinyin(self):
        class FakeStyle:
            NORMAL = 0
        class FakePyPinyin:
            Style = FakeStyle
            def lazy_pinyin(self, seg, style=0):
                return ["ni", "hao"] if seg == "你好" else ["shi", "jie"]
        self.ns["_get_pypinyin"] = lambda: FakePyPinyin()
        got = self.ns["_romanize_line_body"]("你好, world!", False)
        self.assertEqual(got, "ni hao, world!")

    def test_ensure_roman_rejects_partial_kanji(self):
        class FakeKakasi:
            def convert(self, text):
                return [{"orig": "桜", "hepburn": "sakura"}, {"orig": "が", "hepburn": "ga"}]
        self.ns["_get_kakasi"] = lambda: FakeKakasi()
        got = self.ns["_ensure_roman_text"]("桜が", existing_roman="桜ga")
        self.assertEqual(got, "sakura ga")


if __name__ == "__main__":
    unittest.main()
