"""A local procurement intake demo with synthetic data and a generated guide."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import sqlite3
from tempfile import NamedTemporaryFile
from urllib.parse import urlsplit


HERE = Path(__file__).resolve().parent
PRODUCTS = {
    "adapter": {"name": "USB-C adapter", "required": ["interface"]},
    "keyboard": {"name": "USB keyboard", "required": ["interface"]},
    "gloves": {"name": "Workshop safety gloves", "required": ["size"]},
}
FIELDS = {
    "brand": "Which brand should purchasing use?",
    "interface": "What interface does this item need?",
    "size": "What size is required?",
}
PRODUCT_FIELDS = {
    "adapter": {"brand", "interface"},
    "keyboard": {"brand", "interface"},
    "gloves": {"brand", "size"},
}
REQUEST_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{7,79}\Z")
PLACEHOLDERS = {"unknown", "not sure", "tbd", "n/a", "na", "?", "-"}
ASSETS = {
    "/": ("index.html", "text/html; charset=utf-8"),
    "/index.html": ("index.html", "text/html; charset=utf-8"),
    "/styles.css": ("styles.css", "text/css; charset=utf-8"),
    "/app.js": ("app.js", "text/javascript; charset=utf-8"),
}


class RequestError(Exception):
    def __init__(self, status, message, **details):
        super().__init__(message)
        self.status = status
        self.body = {"error": message, **details}


def encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def clean_submission(body, *, file_request=False):
    if not isinstance(body, dict):
        raise RequestError(400, "A JSON object is required.")
    permitted = {"product", "fields"}
    if file_request:
        permitted.add("request_id")
    if set(body) != permitted:
        raise RequestError(400, "Send the product and fields, plus the request ID when filing.")
    product = body["product"]
    if not isinstance(product, str) or product not in PRODUCTS:
        raise RequestError(400, "Choose a product from the catalogue.")
    fields = body["fields"]
    if not isinstance(fields, dict) or set(fields) - FIELDS.keys():
        raise RequestError(400, "Only catalogue fields are supported.")
    cleaned = {}
    for key, raw in fields.items():
        if not isinstance(raw, str) or len(raw) > 80 or any(ord(char) < 32 for char in raw):
            raise RequestError(400, "Field values must be single-line text up to 80 characters.")
        value = raw.strip()
        if value and key not in PRODUCT_FIELDS[product]:
            raise RequestError(400, "This field does not apply to the selected product.")
        if value and value.casefold() not in PLACEHOLDERS:
            cleaned[key] = value
    request_id = body.get("request_id")
    if file_request and (not isinstance(request_id, str) or not REQUEST_ID.fullmatch(request_id)):
        raise RequestError(400, "Use a request ID of 8 to 80 letters, digits, dots, underscores or hyphens.")
    return product, cleaned, request_id


class Intake:
    """SQLite is authoritative. The JSON file is a regenerable snapshot."""

    def __init__(self, data_dir):
        self.data_dir = Path(data_dir).resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.database = self.data_dir / "intake.sqlite3"
        self.guide_path = self.data_dir / "guide.json"
        with self.session() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS filings (
                    sequence INTEGER PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    fingerprint TEXT NOT NULL,
                    before_snapshot TEXT NOT NULL,
                    after_snapshot TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS observations (
                    request_id TEXT NOT NULL REFERENCES filings (request_id),
                    product TEXT NOT NULL,
                    field TEXT NOT NULL,
                    PRIMARY KEY (request_id, product, field)
                );
            """)
        with self.session(write=True) as db:
            initial = {"keyboard": {"brand": 1, "interface": 1}}
            seed = ("_catalogue_example", "synthetic-seed", "{}", encoded(initial))
            cursor = db.execute(
                "INSERT OR IGNORE INTO filings"
                " (sequence, request_id, fingerprint, before_snapshot, after_snapshot)"
                " VALUES (0, ?, ?, ?, ?)",
                seed,
            )
            if cursor.rowcount:
                db.executemany(
                    "INSERT INTO observations (request_id, product, field) VALUES (?, ?, ?)",
                    [("_catalogue_example", "keyboard", key) for key in initial["keyboard"]],
                )
        self.export()

    @contextmanager
    def session(self, *, write=False):
        db = sqlite3.connect(self.database, timeout=5)
        db.execute("PRAGMA foreign_keys = ON")
        try:
            if write:
                db.execute("BEGIN IMMEDIATE")
            with db:
                yield db
        finally:
            db.close()

    @staticmethod
    def snapshot(db):
        rows = db.execute(
            "SELECT product, field, COUNT(*) FROM observations"
            " GROUP BY product, field ORDER BY product, field"
        )
        guide = {}
        for product, key, count in rows:
            guide.setdefault(product, {})[key] = count
        return guide

    @staticmethod
    def review_snapshot(product, fields, guide):
        required = set(PRODUCTS[product]["required"]) | guide.get(product, {}).keys()
        questions = [{"field": key, "text": text} for key, text in FIELDS.items()
                     if key in required and key not in fields]
        return {"ready": not questions, "questions": questions}

    def state(self):
        with self.session() as db:
            return {
                "products": [{"id": key, **product} for key, product in PRODUCTS.items()],
                "guide": self.snapshot(db),
            }

    def review(self, body):
        product, fields, _ = clean_submission(body)
        with self.session() as db:
            return self.review_snapshot(product, fields, self.snapshot(db))

    def file(self, body):
        product, fields, request_id = clean_submission(body, file_request=True)
        fingerprint = hashlib.sha256(encoded([product, fields]).encode("utf-8")).hexdigest()
        with self.session(write=True) as db:
            existing = db.execute(
                "SELECT sequence, fingerprint, before_snapshot, after_snapshot"
                " FROM filings WHERE request_id = ?", (request_id,)
            ).fetchone()
            if existing is not None:
                sequence, original_hash, before_text, after_text = existing
                if fingerprint != original_hash:
                    raise RequestError(409, "This request ID belongs to an earlier submission.")
                before, after = json.loads(before_text), json.loads(after_text)
            else:
                before = self.snapshot(db)
                review = self.review_snapshot(product, fields, before)
                if not review["ready"]:
                    raise RequestError(422, "Answer the remaining questions before filing.", **review)
                sequence = db.execute(
                    "INSERT INTO filings (request_id, fingerprint, before_snapshot, after_snapshot)"
                    " VALUES (?, ?, ?, '{}')", (request_id, fingerprint, encoded(before))
                ).lastrowid
                db.executemany(
                    "INSERT INTO observations (request_id, product, field) VALUES (?, ?, ?)",
                    [(request_id, product, key) for key in fields],
                )
                after = self.snapshot(db)
                db.execute(
                    "UPDATE filings SET after_snapshot = ? WHERE request_id = ?",
                    (encoded(after), request_id),
                )
        # The receipt is already durable. A retry or restart regenerates the JSON
        # if the process stops between committing a request and exporting its guide.
        try:
            self.export()
        except OSError as exc:
            raise RequestError(503, "Request saved. Retry with the same request ID to refresh the guide.") from exc
        return {"receipt": f"REQ-{sequence:04d}", "before": before, "after": after,
                "repeat": existing is not None}

    def export(self):
        # Serialize export with writers, even if another local process uses this database.
        with self.session(write=True) as db:
            text = json.dumps(self.snapshot(db), ensure_ascii=False, indent=2) + "\n"
            temporary = None
            try:
                with NamedTemporaryFile(
                    mode="w", encoding="utf-8", dir=self.data_dir, delete=False
                ) as stream:
                    temporary = Path(stream.name)
                    stream.write(text)
                temporary.replace(self.guide_path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)


class Handler(BaseHTTPRequestHandler):
    def send_body(self, status, data, content_type):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(data)

    def json(self, status, value):
        self.send_body(status, encoded(value).encode("utf-8"), "application/json; charset=utf-8")

    def do_GET(self):
        path = urlsplit(self.path).path
        if path == "/api/state":
            self.run_action(self.server.intake.state)
        elif path in ASSETS:
            filename, content_type = ASSETS[path]
            asset = HERE / filename
            if asset.is_file():
                self.send_body(200, asset.read_bytes(), content_type)
            else:
                self.json(404, {"error": "Demo asset not found."})
        else:
            self.json(404, {"error": "Page not found."})

    def do_POST(self):
        path = urlsplit(self.path).path
        actions = {"/api/review": self.server.intake.review, "/api/file": self.server.intake.file}
        if path not in actions:
            self.json(404, {"error": "Endpoint not found."})
            return
        self.run_action(lambda: actions[path](self.read_json()))

    def read_json(self):
        if self.headers.get_content_type() != "application/json":
            raise RequestError(415, "Send application/json.")
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise RequestError(400, "Invalid request length.") from exc
        if not 0 < length <= 4096:
            raise RequestError(413, "Request bodies must be between 1 and 4096 bytes.")
        self.connection.settimeout(5)
        try:
            return json.loads(self.rfile.read(length))
        except (UnicodeError, ValueError, TimeoutError) as exc:
            raise RequestError(400, "Invalid JSON request body.") from exc

    def run_action(self, action):
        try:
            value = action()
        except RequestError as exc:
            self.json(exc.status, exc.body)
        except (sqlite3.Error, OSError):
            self.json(503, {"error": "Local storage unavailable. Try again with the same request ID."})
        else:
            self.json(200, value)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8085)
    parser.add_argument("--data-dir", type=Path, default=HERE / ".demo-data")
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), Handler) as server:
        server.intake = Intake(args.data_dir)
        print(f"Procurement intake demo: http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()

