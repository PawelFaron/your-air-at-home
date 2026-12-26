"""Run after installing server/requirements.txt and httpx."""
import base64
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server"))
import remote


class TestRemote(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "key"
        self.password = remote.generate(self.path)
        self.client = TestClient(remote.create_app(self.path))
        self.addCleanup(self.client.close)
        self.login = ("air", self.password)

    def test_fail_closed_and_rotate(self):
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
        self.assertNotIn(self.password, self.path.read_text())
        self.assertNotIn(base64.b64encode(("air:" + self.password).encode()).decode(), self.path.read_text())
        remote.generate(self.path)
        with TestClient(remote.create_app(self.path)) as updated:
            self.assertEqual(updated.get("/api/latest", auth=self.login).status_code, 401)
        self.path.write_text("")
        with self.assertRaises(ValueError):
            remote.create_app(self.path)
        self.path.unlink()
        with self.assertRaises(FileNotFoundError):
            remote.create_app(self.path)

    def test_login_before_routing(self):
        for path in ["/", "/static/app.js", "/api/latest", "/api/history", "/api/rename", "/api/health"]:
            self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.post("/api/rename", content=b"{").status_code, 401)
        for path in ["/", "/openapi.json", "/static/app.js", "/api/health", "/api/compare"]:
            self.assertEqual(self.client.get(path, auth=self.login).status_code, 404)

    def test_authenticated_calls(self):
        with patch.object(remote.dashboard, "q", return_value=[]), patch.object(remote.dashboard, "name_overrides", return_value={}), \
                patch.object(remote.dashboard, "ro"), patch.object(remote.dashboard.eco_archive, "readings", return_value=[]):
            for path in ["/api/latest", "/api/history?uuid=a&hours=168", "/api/history?uuid=a&date=2026-03-12"]:
                r = self.client.get(path, auth=self.login)
                self.assertEqual(r.status_code, 200)
                self.assertEqual(r.json(), [])
                self.assertEqual(r.headers["cache-control"], "no-store")
        for suffix in ["hours=169", "date=invalid"]:
            self.assertIn(self.client.get("/api/history?uuid=a&"+suffix, auth=self.login).status_code, (400, 422))
        with patch.object(remote.dashboard, "rw") as db:
            data = {"name": "Kitchen", "uuid": "a"}
            self.assertEqual(self.client.post("/api/rename", json=data, auth=self.login, headers={"Origin": "https://example.org"}).status_code, 403)
            self.assertEqual(self.client.post("/api/rename", content=json.dumps(data), auth=self.login).status_code, 403)
            db.assert_not_called()
            self.assertTrue(self.client.post("/api/rename", json=data, auth=self.login).json()["ok"])
            db.assert_called_once()

    def test_reader_scope(self):
        import hashlib
        import os
        credential = ("ha", "test-only")
        fingerprint = hashlib.sha256(b"Basic "+base64.b64encode(b"ha:test-only")).hexdigest()
        with patch.dict(os.environ, ECO_READER_SHA256=fingerprint), TestClient(remote.create_app(self.path)) as api:
            with patch.object(remote.dashboard, "q", return_value=[]), patch.object(remote.dashboard, "name_overrides", return_value={}):
                self.assertEqual(api.get("/api/latest", auth=credential).status_code, 200)
            self.assertEqual(api.get("/api/led?uuid=abc").status_code, 401)
            self.assertEqual(api.post("/api/led", json={}, auth=credential).status_code, 401)
            self.assertEqual(api.post("/api/rename", json={}, auth=credential).status_code, 401)
            self.assertEqual(api.get("/api/history?uuid=abc", auth=credential).status_code, 401)
            self.assertEqual(api.post("/api/led", json={}, auth=self.login).status_code, 422)
