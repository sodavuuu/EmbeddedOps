#!/usr/bin/env python3
"""
EmbeddedOps - Software Integration Dashboard Backend
Zero-dependency Python HTTP server serving the live EmbeddedOps Telemetry UI,
JSON REST APIs for Flash/RAM footprint & Virtual HIL test results,
artifact download, and one-click integration pipeline execution.
"""

import argparse
import base64
import binascii
import hmac
import json
import os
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
MAX_INGEST_BYTES = 2 * 1024 * 1024  # 2 MB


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
        if parsed.path == "/api/trigger":
            self._handle_trigger()
        elif parsed.path == "/api/ingest":
            self._handle_ingest()
        else:
            self._send_json({"error": "Not found"}, HTTPStatus.NOT_FOUND)

    def _handle_trigger(self) -> None:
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

    def _handle_ingest(self) -> None:
        expected_key = os.environ.get("INGEST_API_KEY", "").strip()
        if not expected_key:
            self._send_json(
                {"error": "INGEST_API_KEY is not configured on dashboard server"},
                HTTPStatus.SERVICE_UNAVAILABLE,
            )
            return

        provided_key = self.headers.get("X-API-Key", "").strip()
        if not provided_key or not hmac.compare_digest(provided_key, expected_key):
            self._send_json({"error": "Unauthorized: invalid or missing X-API-Key"}, HTTPStatus.UNAUTHORIZED)
            return

        try:
            content_len = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json({"error": "Invalid Content-Length header"}, HTTPStatus.BAD_REQUEST)
            return

        if content_len <= 0:
            self._send_json({"error": "Empty request body"}, HTTPStatus.BAD_REQUEST)
            return
        if content_len > MAX_INGEST_BYTES:
            self._send_json({"error": "Payload exceeds 2 MB limit"}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return

        raw_body = self.rfile.read(content_len)
        try:
            payload = json.loads(raw_body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json({"error": "Malformed JSON payload"}, HTTPStatus.BAD_REQUEST)
            return

        if not isinstance(payload, dict):
            self._send_json({"error": "JSON root must be an object"}, HTTPStatus.BAD_REQUEST)
            return

        mem_metrics = payload.get("memory_metrics")
        test_report = payload.get("test_report")
        pipeline_summary = payload.get("pipeline_summary")
        if not (isinstance(mem_metrics, dict) and isinstance(test_report, dict) and isinstance(pipeline_summary, dict)):
            self._send_json(
                {"error": "Payload must include memory_metrics, test_report, and pipeline_summary objects"},
                HTTPStatus.BAD_REQUEST,
            )
            return

        fw_bin_bytes = None
        fw_b64 = payload.get("firmware_bin_b64")
        if isinstance(fw_b64, str) and fw_b64:
            try:
                fw_bin_bytes = base64.b64decode(fw_b64, validate=True)
            except (binascii.Error, ValueError):
                self._send_json({"error": "Invalid base64 firmware_bin_b64"}, HTTPStatus.BAD_REQUEST)
                return

        with PIPELINE_LOCK:
            BUILD_DIR.mkdir(parents=True, exist_ok=True)
            history_path = BUILD_DIR / "build_history.json"
            history = read_json_safe(history_path, [])
            if not isinstance(history, list):
                history = []

            flash_used = int(mem_metrics.get("flash", {}).get("used_bytes", 0))
            ram_used = int(mem_metrics.get("ram", {}).get("used_bytes", 0))
            if history:
                prev = history[-1]
                flash_delta = flash_used - int(prev.get("flash_used_bytes", flash_used))
                ram_delta = ram_used - int(prev.get("ram_used_bytes", ram_used))
            else:
                flash_delta = 0
                ram_delta = 0

            mem_metrics["delta"] = {
                "flash_delta_bytes": flash_delta,
                "ram_delta_bytes": ram_delta,
            }

            next_build_num = (int(history[-1].get("build_number", 0)) + 1) if history else 1
            latest_entry = pipeline_summary.get("latest_build")
            if not isinstance(latest_entry, dict):
                latest_entry = {}
            latest_entry["build_number"] = next_build_num
            pipeline_summary["latest_build"] = latest_entry

            history.append(latest_entry)
            history = history[-30:]

            (BUILD_DIR / "memory_metrics.json").write_text(json.dumps(mem_metrics, indent=2), encoding="utf-8")
            (BUILD_DIR / "test_report.json").write_text(json.dumps(test_report, indent=2), encoding="utf-8")
            (BUILD_DIR / "pipeline_summary.json").write_text(json.dumps(pipeline_summary, indent=2), encoding="utf-8")
            history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

            if fw_bin_bytes is not None:
                FIRMWARE_BIN.parent.mkdir(parents=True, exist_ok=True)
                FIRMWARE_BIN.write_bytes(fw_bin_bytes)

        self._send_json(
            {
                "status": "ingested",
                "build_number": next_build_num,
                "flash_bytes": flash_used,
                "ram_bytes": ram_used,
            },
            HTTPStatus.OK,
        )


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
