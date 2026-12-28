"""Regression tests for Fase 1 ecosystem hygiene fixes."""

import ast
import inspect
import pathlib
import unittest
from unittest.mock import MagicMock, patch

try:
    import fastapi  # noqa: F401
    _HAS_FASTAPI = True
except ModuleNotFoundError:
    _HAS_FASTAPI = False

MAIN_PY = pathlib.Path(__file__).resolve().parent.parent / "app" / "main.py"


class TestPhase1EcosystemHygiene(unittest.TestCase):
    def test_main_py_ast_imports_get_db_from_app_database(self):
        tree = ast.parse(MAIN_PY.read_text(encoding="utf-8"), filename=str(MAIN_PY))
        imported = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "app.database":
                for alias in node.names:
                    imported.add(alias.asname or alias.name)
        self.assertIn("get_db", imported)

        call_lines = [
            node.lineno
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == "get_db"
        ]
        self.assertGreaterEqual(len(call_lines), 2)

    @unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
    def test_main_imports_get_db_runtime(self):
        import app.main as main_mod

        self.assertTrue(hasattr(main_mod, "get_db"))
        self.assertTrue(callable(main_mod.get_db))

    @unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
    def test_disconnect_realtime_event_session_uses_get_db_without_nameerror(self):
        import app.main as main_mod

        mock_conn = MagicMock()
        mock_ctx = MagicMock()
        mock_ctx.__enter__.return_value = mock_conn
        mock_ctx.__exit__.return_value = False

        req = MagicMock()
        req.headers = {"X-MyServer-Device-Id": "desktop-abc123def456"}

        current_user = {"sub": "tester", "username": "tester", "id": 1}

        with patch.object(main_mod, "verify_active_jwt_user", return_value={"id": 1, "username": "tester"}), \
             patch.object(main_mod, "disconnect_realtime_subscribers", return_value=1), \
             patch.object(main_mod.remote, "disconnect_remote_agent", return_value=0), \
             patch.object(main_mod, "get_db", return_value=mock_ctx) as mock_get_db:
            res = main_mod.disconnect_realtime_event_session(req, current_user)

        mock_get_db.assert_called_once_with(main_mod.DB_PATH)
        mock_conn.execute.assert_called_once()
        self.assertEqual(res["status"], "ok")

    @unittest.skipUnless(_HAS_FASTAPI, "fastapi not installed in this environment")
    def test_stream_realtime_events_references_imported_get_db(self):
        import app.main as main_mod

        src = inspect.getsource(main_mod.stream_realtime_events)
        self.assertIn("with get_db(DB_PATH) as conn:", src)
        self.assertIn("get_db", main_mod.__dict__)


if __name__ == "__main__":
    unittest.main()
