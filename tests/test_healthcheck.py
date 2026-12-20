import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import healthcheck


class HealthCheckTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        env = patch.dict(os.environ, {"KEEP_DB_PATH": str(self.root / "db")}, clear=True)
        env.start()
        self.addCleanup(env.stop)

    def test_worker_direct_and_under_init(self):
        first = self.root / "1"
        first.mkdir()
        worker = b"python\0-u\0/app/app.py\0--digest-worker\0"
        (first / "cmdline").write_bytes(worker)
        self.assertTrue(healthcheck.is_worker(self.root))
        (first / "cmdline").write_bytes(b"docker-init\0")
        child = self.root / "12"
        child.mkdir()
        (child / "cmdline").write_bytes(worker)
        self.assertTrue(healthcheck.is_worker(self.root))
        (child / "cmdline").write_bytes(b"python\0app.py\0--digest-worker-extra\0")
        self.assertFalse(healthcheck.is_worker(self.root))

    @patch("healthcheck.is_worker", return_value=True)
    @patch("healthcheck.time.time", return_value=1000)
    def test_worker_heartbeat(self, clock, role):
        heartbeat = self.root / "digest-worker.heartbeat"
        self.assertNotEqual(healthcheck.main(), 0)
        heartbeat.touch()
        os.utime(heartbeat, (701, 701))
        self.assertEqual(healthcheck.main(), 0)
        os.utime(heartbeat, (700, 700))
        self.assertNotEqual(healthcheck.main(), 0)
        custom = self.root / "custom"
        os.environ["DIGEST_WORKER_HEARTBEAT_PATH"] = str(custom)
        custom.touch()
        os.utime(custom, (999, 999))
        self.assertEqual(healthcheck.main(), 0)

    @patch("healthcheck.http.client.HTTPConnection")
    def test_web_ignores_shared_heartbeat(self, connect):
        (self.root / "digest-worker.heartbeat").touch()
        (self.root / "1").mkdir()
        (self.root / "1/cmdline").write_bytes(b"gunicorn\0app:app\0")
        connection = connect.return_value
        with patch("healthcheck.is_worker", return_value=healthcheck.is_worker(self.root)):
            connection.getresponse.return_value.status = 200
            self.assertEqual(healthcheck.main(), 0)
            connect.assert_called_once_with("127.0.0.1", 5000, timeout=4)
            connection.request.assert_called_once_with("GET", "/health")
            connection.getresponse.return_value.status = 503
            self.assertNotEqual(healthcheck.main(), 0)
            connection.request.side_effect = ConnectionRefusedError
            self.assertNotEqual(healthcheck.main(), 0)
            self.assertEqual(connection.close.call_count, 3)
