"""两个版本通过本机同一路径读取独立的合成资料，禁止外部转发。"""

import io
import json
import tempfile
import threading
import unittest
from contextlib import redirect_stdout
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import patch

from tests.__main__ import main
from tests.evals.evaluation import evaluate
from tests.integration.smoke import Sample


def contract(file_type):
    ref = {"schema": {"$ref": "#/components/schemas/Upload"}}
    body = {"content": {"multipart/form-data": ref}}
    schema = {"type": "object", "properties": {"files": {"type": "array", "items": file_type}}}
    return {
        "paths": {"/api/upload": {"post": {"requestBody": body}}},
        "components": {"schemas": {"Upload": schema}},
    }


class MigrationTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("tests.integration.migration.ROOT", self.root))
        self.output = self.enterContext(redirect_stdout(io.StringIO()))
        data = self.data = {
            "/api/health": {"status": "ok", "provider": "local", "auth_required": False},
            "/api/v1/catalog": [],
            "/jobs/private/status": {"status": "done", "job_id": "private"},
            "/jobs/private/file": b"private" * 10000,
            "/openapi.json": contract({"type": "string", "format": "binary"}),
        }
        visits = self.visits = []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                if self.path != "/api/probe":
                    self.send_error(405)
                    return
                self.rfile.read(int(self.headers["Content-Length"]))
                self.do_GET()

            def do_GET(self):
                visits.append(self.path)
                if self.path not in data:
                    self.send_error(404)
                    return
                value = data[self.path]
                binary = isinstance(value, bytes)
                self.send_response(200)
                self.send_header(
                    "Content-Type", "application/octet-stream" if binary else "application/json"
                )
                if binary:
                    self.send_header("Content-Length", str(len(value) + (self.path == "/partial")))
                self.end_headers()
                self.wfile.write(value if binary else json.dumps(value).encode())

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        thread = threading.Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.port = str(server.server_port)

    def cli(self, mode, *flags):
        argv = ["tests", "migration", "--port", self.port, mode, "before", *flags]
        with patch("sys.argv", argv):
            self.assertEqual(main(), 0)

    def test_artifacts_requested_in_both_versions_without_saving_payloads(self):
        targets = ("--get", "/jobs/private/status", "--get", "/jobs/private/file")
        self.cli("--record", *targets)
        snapshot = self.root / "dist/before.migration.json"
        saved = snapshot.read_text(encoding="utf-8")
        self.assertNotIn("private", saved)
        self.assertEqual(json.loads(saved)["资源 2"]["bytes"], 70000)
        self.cli("--compare", *targets)
        self.assertEqual(self.visits.count("/jobs/private/file"), 2)
        self.data["/jobs/private/file"] = b"changed" * 10000
        with self.assertRaisesRegex(SystemExit, "资源 2"):
            self.cli("--compare", *targets)
        with self.assertRaisesRegex(SystemExit, "已存在"):
            self.cli("--record", *targets)
        self.assertEqual(saved, snapshot.read_text(encoding="utf-8"))
        del self.data["/jobs/private/file"]
        with self.assertRaisesRegex(SystemExit, "第 2 项.*404"):
            self.cli("--compare", *targets)
        self.assertNotIn("private", self.output.getvalue())

    def test_incomplete_download_never_becomes_a_baseline(self):
        self.data["/partial"] = b"partial"
        with self.assertRaisesRegex(SystemExit, "不完整"):
            self.cli("--record", "--get", "/partial")
        self.assertFalse((self.root / "dist").exists())

    def test_identical_downloads_can_still_fail_at_the_consumer(self):
        samples = {"probe": Sample("读取", {"ready": True}, safety="read-only")}
        self.enterContext(patch("tests.integration.smoke.SAMPLES", samples))
        path = "/jobs/private/file"
        self.data["/api/v1/catalog"] = [
            {"id": "probe", "kind": "agent", "json_path": "/api/probe", "protocol": "agui"}
        ]
        self.data["/api/probe"] = {"ready": True}
        case = {"id": "read", "input": {"text": "private"}, "expected": {"ready": True}}
        (self.root / "probe.jsonl").write_text(json.dumps(case), encoding="utf-8")

        def verify(request, case_id, result):
            with request(path) as download:
                try:
                    return json.load(download) == {"value": "expected"}
                except json.JSONDecodeError:
                    return False

        self.cli("--record", "--get", path)
        self.cli("--compare", "--get", path)
        with self.assertRaisesRegex(RuntimeError, "评测失败.*read"):
            evaluate(int(self.port), "probe", self.root, verify_delivery=verify)
        self.assertIn("交付失败", self.output.getvalue())
        self.data[path] = b'{"value":"expected"}'
        evaluate(int(self.port), "probe", self.root, verify_delivery=verify)
        self.assertIn("交付通过", self.output.getvalue())
        self.assertNotIn("private", self.output.getvalue())

    def test_missing_or_changed_upload_contract_fails(self):
        self.cli("--record", "--uploads")
        self.cli("--compare", "--uploads")
        self.data["/openapi.json"] = contract(
            {"type": "string", "contentMediaType": "application/octet-stream"}
        )
        with self.assertRaisesRegex(SystemExit, "multipart"):
            self.cli("--compare", "--uploads")
        self.data["/openapi.json"] = {"paths": {}}
        with self.assertRaisesRegex(SystemExit, "未发现 multipart"):
            self.cli("--compare", "--uploads")

    def test_rejects_empty_or_unsafe_paths_and_nonlocal_provider(self):
        for path in ["https://example.invalid", "//other", "/file?key=private", "/file#hidden"]:
            with self.subTest(path=path), self.assertRaisesRegex(SystemExit, "固定路径"):
                self.cli("--record", "--get", path)
        with self.assertRaisesRegex(SystemExit, "指定稳定资源"):
            self.cli("--record")
        self.data["/api/health"]["provider"] = "openai"
        with self.assertRaisesRegex(SystemExit, "local"):
            self.cli("--record", "--get", "/jobs/private/file")
        self.assertFalse((self.root / "dist").exists())
        self.assertLessEqual(set(self.visits), {"/api/health", "/api/v1/catalog"})
