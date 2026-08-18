#!/usr/bin/env python3
"""Authenticated Alertmanager webhook receiver with privacy-safe journaling."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import queue
import re
import sqlite3
import threading
import time
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


MAX_BODY = 256 * 1024
ENVIRONMENTS = ("staging", "production")
SAFE_NAME = re.compile(r"^[A-Za-z0-9_.:-]{1,100}$")
FINGERPRINT = re.compile(r"^[A-Za-z0-9_.:-]{1,256}$")
ACK_PATH = re.compile(r"^/v1/alerts/(staging|production)/([0-9a-f]{64})/acknowledge$")
LIST_PATH = re.compile(r"^/v1/alerts/(staging|production)$")


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


class Tokens:
    def __init__(self, root: Path):
        self.values: dict[str, str] = {}
        for environment in ENVIRONMENTS:
            path = root / f"{environment}-token"
            mode = path.stat().st_mode & 0o777
            if mode & 0o077:
                raise RuntimeError(f"unsafe token permissions: {path}")
            value = path.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[0-9a-f]{64}", value):
                raise RuntimeError(f"invalid token format: {path}")
            self.values[environment] = value
        if self.values["staging"] == self.values["production"]:
            raise RuntimeError("staging and production tokens must differ")

    def authorized(self, environment: str, header: str | None) -> bool:
        expected = f"Bearer {self.values[environment]}"
        return bool(header) and hmac.compare_digest(header, expected)

    def fingerprint(self, environment: str, raw: str) -> str:
        return hmac.new(
            self.values[environment].encode(), raw.encode(), hashlib.sha256
        ).hexdigest()


class Journal:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as db:
            db.executescript(
                """
                PRAGMA journal_mode=WAL;
                PRAGMA synchronous=FULL;
                CREATE TABLE IF NOT EXISTS alerts (
                    environment TEXT NOT NULL,
                    id TEXT NOT NULL,
                    alertname TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('firing','resolved')),
                    first_seen TEXT NOT NULL,
                    last_seen TEXT NOT NULL,
                    acknowledged_at TEXT,
                    resolved_at TEXT,
                    repeats INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY(environment, id)
                );
                CREATE TABLE IF NOT EXISTS deliveries (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    environment TEXT NOT NULL,
                    alert_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    alertname TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT,
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_attempt_at INTEGER NOT NULL DEFAULT 0,
                    error_class TEXT
                );
                """
            )

    def connect(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=10)
        db.row_factory = sqlite3.Row
        return db

    def record(self, environment: str, payload: dict[str, Any], tokens: Tokens) -> tuple[int, list[int]]:
        alerts = payload.get("alerts")
        if not isinstance(alerts, list) or not 1 <= len(alerts) <= 100:
            raise ValueError("alerts must contain between 1 and 100 entries")
        received = now()
        deliveries: list[int] = []
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            for alert in alerts:
                if not isinstance(alert, dict):
                    raise ValueError("alert entry must be an object")
                status = alert.get("status")
                labels = alert.get("labels")
                if status not in ("firing", "resolved") or not isinstance(labels, dict):
                    raise ValueError("alert status or labels are invalid")
                alertname = labels.get("alertname", "unknown")
                severity = labels.get("severity", "unknown")
                if not isinstance(alertname, str) or not SAFE_NAME.fullmatch(alertname):
                    alertname = "redacted"
                if not isinstance(severity, str) or not SAFE_NAME.fullmatch(severity):
                    severity = "unknown"
                raw_fingerprint = alert.get("fingerprint")
                if not isinstance(raw_fingerprint, str) or not FINGERPRINT.fullmatch(raw_fingerprint):
                    raw_fingerprint = json.dumps(
                        [alertname, severity, alert.get("startsAt", "")],
                        separators=(",", ":"),
                    )
                alert_id = tokens.fingerprint(environment, raw_fingerprint)
                existing = db.execute(
                    "SELECT status FROM alerts WHERE environment=? AND id=?",
                    (environment, alert_id),
                ).fetchone()
                changed = existing is None or existing["status"] != status
                if existing is None:
                    db.execute(
                        "INSERT INTO alerts(environment,id,alertname,severity,status,first_seen,last_seen,resolved_at) VALUES(?,?,?,?,?,?,?,?)",
                        (
                            environment,
                            alert_id,
                            alertname,
                            severity,
                            status,
                            received,
                            received,
                            received if status == "resolved" else None,
                        ),
                    )
                else:
                    db.execute(
                        "UPDATE alerts SET alertname=?,severity=?,status=?,last_seen=?,resolved_at=CASE WHEN ?='resolved' THEN ? ELSE NULL END,repeats=repeats+1 WHERE environment=? AND id=?",
                        (alertname, severity, status, received, status, received, environment, alert_id),
                    )
                if changed:
                    cursor = db.execute(
                        "INSERT INTO deliveries(environment,alert_id,status,alertname,severity,created_at) VALUES(?,?,?,?,?,?)",
                        (environment, alert_id, status, alertname, severity, received),
                    )
                    deliveries.append(int(cursor.lastrowid))
        return len(alerts), deliveries

    def acknowledge(self, environment: str, alert_id: str) -> bool:
        with self.connect() as db:
            changed = db.execute(
                "UPDATE alerts SET acknowledged_at=COALESCE(acknowledged_at,?) WHERE environment=? AND id=?",
                (now(), environment, alert_id),
            ).rowcount
        return changed == 1

    def list_alerts(self, environment: str) -> list[dict[str, Any]]:
        with self.connect() as db:
            rows = db.execute(
                "SELECT id,alertname,severity,status,first_seen,last_seen,acknowledged_at,resolved_at,repeats FROM alerts WHERE environment=? ORDER BY last_seen DESC LIMIT 100",
                (environment,),
            ).fetchall()
        return [dict(row) for row in rows]

    def pending(self) -> sqlite3.Row | None:
        with self.connect() as db:
            return db.execute(
                "SELECT * FROM deliveries WHERE delivered_at IS NULL AND attempts < 10 AND next_attempt_at <= ? ORDER BY id LIMIT 1",
                (int(time.time()),),
            ).fetchone()

    def delivery_result(self, delivery_id: int, delivered: bool) -> None:
        with self.connect() as db:
            if delivered:
                db.execute(
                    "UPDATE deliveries SET delivered_at=?,attempts=attempts+1,error_class=NULL WHERE id=?",
                    (now(), delivery_id),
                )
            else:
                row = db.execute("SELECT attempts FROM deliveries WHERE id=?", (delivery_id,)).fetchone()
                attempts = int(row["attempts"]) + 1 if row else 1
                delay = min(300, 2 ** min(attempts, 8))
                db.execute(
                    "UPDATE deliveries SET attempts=?,next_attempt_at=?,error_class='notification_failed' WHERE id=?",
                    (attempts, int(time.time()) + delay, delivery_id),
                )


class Notifier(threading.Thread):
    def __init__(self, journal: Journal, apprise_url: str):
        super().__init__(daemon=True, name="alert-notifier")
        self.journal = journal
        self.apprise_url = apprise_url
        self.wake = threading.Event()

    def run(self) -> None:
        import apprise  # provided by the pinned mqtt-notif runtime image

        client = apprise.Apprise()
        if not client.add(self.apprise_url):
            raise RuntimeError("Apprise destination is invalid")
        while True:
            delivery = self.journal.pending()
            if delivery is None:
                self.wake.wait(10)
                self.wake.clear()
                continue
            title = f"MakersBrain {delivery['environment']} alert {delivery['status']}"
            body = f"{delivery['alertname']} severity={delivery['severity']} id={delivery['alert_id'][:12]}"
            try:
                delivered = bool(client.notify(title=title, body=body))
            except Exception:
                delivered = False
            self.journal.delivery_result(int(delivery["id"]), delivered)


class Handler(BaseHTTPRequestHandler):
    server_version = "MakersBrainAlertReceiver/1"

    @property
    def app(self) -> "Application":
        return self.server.app  # type: ignore[attr-defined]

    def log_message(self, _format: str, *_args: object) -> None:
        return

    def respond(self, status: int, body: dict[str, Any]) -> None:
        encoded = json.dumps(body, separators=(",", ":")).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(encoded)

    def authorized(self, environment: str) -> bool:
        return self.app.tokens.authorized(environment, self.headers.get("Authorization"))

    def do_GET(self) -> None:
        if self.path == "/healthz":
            self.respond(200, {"status": "ok"})
            return
        match = LIST_PATH.fullmatch(self.path)
        if match and self.authorized(match.group(1)):
            self.respond(200, {"alerts": self.app.journal.list_alerts(match.group(1))})
            return
        self.respond(404, {"error": "not_found"})

    def do_POST(self) -> None:
        ack = ACK_PATH.fullmatch(self.path)
        if ack:
            environment, alert_id = ack.groups()
            if not self.authorized(environment):
                self.respond(401, {"error": "unauthorized"})
            elif self.app.journal.acknowledge(environment, alert_id):
                self.respond(200, {"status": "acknowledged"})
            else:
                self.respond(404, {"error": "not_found"})
            return
        match = LIST_PATH.fullmatch(self.path)
        if not match:
            self.respond(404, {"error": "not_found"})
            return
        environment = match.group(1)
        if not self.authorized(environment):
            self.respond(401, {"error": "unauthorized"})
            return
        if self.headers.get_content_type() != "application/json":
            self.respond(415, {"error": "content_type"})
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            length = 0
        if not 1 <= length <= MAX_BODY:
            self.respond(413, {"error": "body_size"})
            return
        try:
            payload = json.loads(self.rfile.read(length))
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            count, deliveries = self.app.journal.record(environment, payload, self.app.tokens)
        except (json.JSONDecodeError, ValueError):
            self.respond(400, {"error": "invalid_payload"})
            return
        if deliveries:
            self.app.notifier.wake.set()
        self.respond(202, {"accepted": count, "transitions": len(deliveries)})


class Application:
    def __init__(self) -> None:
        token_dir = Path(os.environ.get("ALERT_WEBHOOK_TOKEN_DIR", "/run/secrets/alert-webhook"))
        database = Path(os.environ.get("ALERT_WEBHOOK_DB", "/data/alerts.sqlite3"))
        apprise_url = os.environ.get("APPRISE_URL", "")
        if not apprise_url:
            raise RuntimeError("APPRISE_URL is required")
        parsed = urlparse(apprise_url)
        if not parsed.scheme:
            raise RuntimeError("APPRISE_URL is invalid")
        self.tokens = Tokens(token_dir)
        self.journal = Journal(database)
        self.notifier = Notifier(self.journal, apprise_url)

    def run(self) -> None:
        self.notifier.start()
        server = ThreadingHTTPServer(("0.0.0.0", 8080), Handler)
        server.app = self  # type: ignore[attr-defined]
        server.serve_forever()


if __name__ == "__main__":
    Application().run()
