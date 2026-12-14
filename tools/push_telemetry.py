#!/usr/bin/env python3
"""
EmbeddedOps - CI Telemetry Push Client
Sends real ARM GCC memory metrics, QEMU Virtual HIL test results, and compiled
firmware.bin artifact from GitHub Actions Track A (or Jenkins) to the live
EmbeddedOps Dashboard via POST /api/ingest.
"""

import base64
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BUILD_DIR = ROOT_DIR / "build"
FIRMWARE_BIN = ROOT_DIR / "firmware" / "build" / "firmware.bin"

MAX_RETRIES = 3
RETRY_DELAY_SEC = 10
REQUEST_TIMEOUT_SEC = 60


def read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    dashboard_url = os.environ.get("DASHBOARD_URL", "").strip().rstrip("/")
    api_key = os.environ.get("INGEST_API_KEY", "").strip()

    if not dashboard_url or not api_key:
        print("[TELEMETRY] DASHBOARD_URL or INGEST_API_KEY not set; skipping telemetry push.")
        return 0

    memory_metrics = read_json(BUILD_DIR / "memory_metrics.json")
    test_report = read_json(BUILD_DIR / "test_report.json")
    pipeline_summary = read_json(BUILD_DIR / "pipeline_summary.json")

    if not memory_metrics or not test_report or not pipeline_summary:
        print("[TELEMETRY ERROR] Missing build/*.json outputs. Run tools/run_integration.py first.")
        return 1

    payload: dict = {
        "memory_metrics": memory_metrics,
        "test_report": test_report,
        "pipeline_summary": pipeline_summary,
    }

    if FIRMWARE_BIN.exists():
        payload["firmware_bin_b64"] = base64.b64encode(FIRMWARE_BIN.read_bytes()).decode("ascii")

    body = json.dumps(payload).encode("utf-8")
    endpoint = f"{dashboard_url}/api/ingest"
    print(f"[TELEMETRY] Pushing real CI metrics ({len(body)} bytes) to {endpoint}...")

    for attempt in range(1, MAX_RETRIES + 1):
        req = urllib.request.Request(
            endpoint,
            data=body,
            method="POST",
            headers={
                "Content-Type": "application/json",
                "X-API-Key": api_key,
                "User-Agent": "EmbeddedOps-Telemetry-Client/1.0",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=REQUEST_TIMEOUT_SEC) as resp:
                resp_body = resp.read().decode("utf-8", errors="replace")
                print(f"[TELEMETRY OK] HTTP {resp.status}: {resp_body}")
                return 0
        except urllib.error.HTTPError as exc:
            err_detail = exc.read().decode("utf-8", errors="replace")
            print(f"[TELEMETRY WARN] Attempt {attempt}/{MAX_RETRIES} -> HTTP {exc.code}: {err_detail}")
            if 400 <= exc.code < 500:
                # Client/auth errors (400/401) won't succeed on retry
                return 1
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            print(f"[TELEMETRY WARN] Attempt {attempt}/{MAX_RETRIES} -> Network/Wake-up error: {exc}")

        if attempt < MAX_RETRIES:
            print(f"[TELEMETRY] Waiting {RETRY_DELAY_SEC}s before retry (allowing Render cold-start)...")
            time.sleep(RETRY_DELAY_SEC)

    print("[TELEMETRY ERROR] Failed to push telemetry after all retries.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
