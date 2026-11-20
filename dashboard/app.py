#!/usr/bin/env python3
"""
EmbeddedOps - Software Integration Dashboard Backend
Zero-dependency Python HTTP server serving the live EmbeddedOps Telemetry UI,
JSON REST APIs for Flash/RAM footprint & Virtual HIL test results,
artifact download, and one-click integration pipeline execution.
"""

import argparse
import json
import subprocess
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
FIRMWARE_BIN = ROOT_DIR / "firmware" / "build" / "firmware.bin"
STATIC_DIR = Path(__file__).resolve().parent / "static"
RUNNER_SCRIPT = ROOT_DIR / "tools" / "run_integration.py"

PIPELINE_LOCK = threading.Lock()


def read_json_safe(path: Path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return default


def build_overview_payload() -> dict:
    return {
        "memory_metrics": read_json_safe(BUILD_DIR / "memory_metrics.json", None),
        "test_report": read_json_safe(BUILD_DIR / "test_report.json", None),
        "build_history": read_json_safe(BUILD_DIR / "build_history.json", []),
        "pipeline_summary": read_json_safe(BUILD_DIR / "pipeline_summary.json", None),
        "artifact_available": FIRMWARE_BIN.exists(),
    }


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "EmbeddedOpsDashboard/1.0"

    def log_message(self, format: str, *args) -> None:
        # Keep console output clean and readable
        sys.stdout.write(f"[HTTP] {self.address_string()} - {format % args}\n")

    def _send_json(self, payload: dict, status: int = HTTPStatus.OK) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, file_path: Path, content_type: str, download_name: str | None = None) -> None:
        if not file_path.exists():
            self._send_json({"error": "File not found"}, HTTPStatus.NOT_FOUND)
            return
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        if download_name:
            self.send_header("Content-Disposition", f'attachment; filename="{download_name}"')
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path in ("/", "/index.html"):
            self._send_file(STATIC_DIR / "index.html", "text/html; charset=utf-8")
        elif parsed.path == "/api/overview":
            self._send_json(build_overview_payload())
        elif parsed.path == "/api/artifact":
            self._send_file(FIRMWARE_BIN, "application/octet-stream", download_name="firmware.bin")
        else:
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/trigger":
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)
            return

        if not PIPELINE_LOCK.acquire(blocking=False):
            self._send_json(
                {"error": "Integration pipeline is already running"},
                HTTPStatus.CONFLICT,
            )
            return

        try:
            proc = subprocess.run(
                [sys.executable, str(RUNNER_SCRIPT)],
                cwd=str(ROOT_DIR),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=60,
            )
            payload = build_overview_payload()
            payload["trigger_exit_code"] = proc.returncode
            payload["trigger_output"] = proc.stdout + ("\n" + proc.stderr if proc.stderr else "")
            self._send_json(payload, HTTPStatus.OK)
        except subprocess.TimeoutExpired:
            self._send_json({"error": "Pipeline execution timed out"}, HTTPStatus.GATEWAY_TIMEOUT)
        finally:
            PIPELINE_LOCK.release()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Run EmbeddedOps Integration Dashboard")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8000, help="Bind port (default: 8000)")
    args = parser.parse_args()

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"[EmbeddedOps] Dashboard listening at http://{args.host}:{args.port}")
    print("[EmbeddedOps] Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[EmbeddedOps] Dashboard stopped.")
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
