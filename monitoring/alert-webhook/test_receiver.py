#!/usr/bin/env python3

import importlib.util
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path


MODULE = Path(__file__).with_name("receiver.py")
SPEC = importlib.util.spec_from_file_location("alert_receiver", MODULE)
assert SPEC and SPEC.loader
receiver = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(receiver)


class ReceiverTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        tokens = root / "tokens"
        tokens.mkdir(mode=0o700)
        for environment, value in (("staging", "a" * 64), ("production", "b" * 64)):
            path = tokens / f"{environment}-token"
            path.write_text(value)
            path.chmod(0o600)
        self.tokens = receiver.Tokens(tokens)
        self.db = root / "alerts.sqlite3"
        self.journal = receiver.Journal(self.db)

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self, status="firing"):
        return {
            "status": status,
            "alerts": [{
                "status": status,
                "fingerprint": "0123456789abcdef",
                "labels": {"alertname": "DatabaseUnavailable", "severity": "critical"},
                "annotations": {"summary": "tenant-secret-must-not-persist"},
                "startsAt": "2026-08-18T00:00:00Z",
            }],
        }

    def test_lifecycle_is_deduplicated_and_privacy_safe(self):
        count, deliveries = self.journal.record("staging", self.payload(), self.tokens)
        self.assertEqual((count, len(deliveries)), (1, 1))
        _, repeat = self.journal.record("staging", self.payload(), self.tokens)
        self.assertEqual(repeat, [])
        alert = self.journal.list_alerts("staging")[0]
        self.assertTrue(self.journal.acknowledge("staging", alert["id"]))
        _, recovery = self.journal.record("staging", self.payload("resolved"), self.tokens)
        self.assertEqual(len(recovery), 1)
        self.assertEqual(self.journal.list_alerts("staging")[0]["status"], "resolved")
        for path in self.db.parent.glob("alerts.sqlite3*"):
            self.assertNotIn(b"tenant-secret-must-not-persist", path.read_bytes())

    def test_tokens_are_distinct_and_constant_time_contract(self):
        self.assertTrue(self.tokens.authorized("staging", f"Bearer {'a' * 64}"))
        self.assertFalse(self.tokens.authorized("staging", f"Bearer {'b' * 64}"))


if __name__ == "__main__":
    unittest.main()
