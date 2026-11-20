#!/usr/bin/env python3
"""
EmbeddedOps - Software Integration Pipeline Orchestrator
Simulates the full Embedded Software Integration workflow locally or inside CI:
  Stage 1: Embedded C Static Code Check (MISRA-inspired safety rules)
  Stage 2: ARM Cortex-M3 Cross-Compilation (Make + arm-none-eabi-gcc)
  Stage 3: Memory Footprint Analysis & Quality Gate (memory_analyzer.py)
  Stage 4: Virtual HIL UART Integration Test (virtual_hil_test.py)
  Stage 5: Artifact Integrity Checksum (SHA-256) & Unified History Sync
"""

import datetime
import hashlib
import json
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
FIRMWARE_DIR = ROOT_DIR / "firmware"
BUILD_OUT_DIR = ROOT_DIR / "build"
TOOLS_DIR = ROOT_DIR / "tools"

BANNED_C_FUNCTIONS = ("gets(", "strcpy(", "strcat(", "sprintf(", "vsprintf(", "malloc(", "free(")


def run_static_check() -> tuple[bool, list[dict]]:
    """Scan firmware C headers and sources for embedded safety rule violations."""
    print("[STAGE 1/4] Running Embedded C Static Code Analysis...")
    findings = []

    header_files = sorted((FIRMWARE_DIR / "include").glob("*.h"))
    source_files = sorted((FIRMWARE_DIR / "src").glob("*.c"))

    for h_file in header_files:
        text = h_file.read_text(encoding="utf-8", errors="replace")
        has_guard = ("#ifndef" in text) and ("#define" in text) and ("#endif" in text)
        if not has_guard:
            findings.append({
                "file": str(h_file.relative_to(ROOT_DIR)),
                "severity": "ERROR",
                "rule": "INCLUDE_GUARD_MISSING",
                "message": "Header missing #ifndef/#define/#endif include guard",
            })

    for c_file in list(header_files) + list(source_files):
        lines = c_file.read_text(encoding="utf-8", errors="replace").splitlines()
        for idx, line in enumerate(lines, start=1):
            stripped = line.strip()
            if stripped.startswith("//") or stripped.startswith("/*") or stripped.startswith("*"):
                continue
            for banned in BANNED_C_FUNCTIONS:
                if re.search(rf"\b{re.escape(banned)}", stripped):
                    findings.append({
                        "file": str(c_file.relative_to(ROOT_DIR)),
                        "line": idx,
                        "severity": "ERROR",
                        "rule": "MISRA_UNSAFE_C_API",
                        "message": f"Banned embedded C function detected: {banned[:-1]}",
                    })

    errors = [f for f in findings if f["severity"] == "ERROR"]
    status_ok = len(errors) == 0
    print(f"  -> Scanned {len(header_files)} headers, {len(source_files)} C files | Violations: {len(errors)}")
    return status_ok, findings


def run_cross_compile() -> dict:
    """Build firmware with arm-none-eabi-gcc + make if installed, else prepare simulated build."""
    print("[STAGE 2/4] Cross-Compiling ARM Cortex-M3 Firmware...")
    gcc_bin = shutil.which("arm-none-eabi-gcc")
    make_bin = shutil.which("make")

    fw_build_dir = FIRMWARE_DIR / "build"
    fw_build_dir.mkdir(parents=True, exist_ok=True)
    bin_path = fw_build_dir / "firmware.bin"
    elf_path = fw_build_dir / "firmware.elf"
    map_path = fw_build_dir / "firmware.map"

    if gcc_bin and make_bin:
        proc = subprocess.run(
            ["make", "clean"],
            cwd=str(FIRMWARE_DIR),
            capture_output=True,
            text=True,
        )
        proc = subprocess.run(
            ["make", "all"],
            cwd=str(FIRMWARE_DIR),
            capture_output=True,
            text=True,
        )
        print(proc.stdout)
        if proc.returncode != 0:
            print(proc.stderr)
            raise RuntimeError("Cross-compilation failed")
        build_mode = "REAL_ARM_GCC_TOOLCHAIN"
    else:
        build_mode = "SIMULATED_TOOLCHAIN_WINDOWS"
        print("  -> arm-none-eabi-gcc / make not found on host; using simulated build artifacts.")
        if map_path.exists():
            map_path.unlink()
        # Generate deterministic firmware binary fingerprint from C source files
        hasher = hashlib.sha256()
        for src in sorted((FIRMWARE_DIR / "src").glob("*.c")) + sorted((FIRMWARE_DIR / "include").glob("*.h")):
            hasher.update(src.read_bytes())
        bin_path.write_bytes(b"LM3S6965_FW_V1.2.0_" + hasher.digest())

    artifact_target = bin_path if bin_path.exists() else elf_path
    sha256_hex = hashlib.sha256(artifact_target.read_bytes()).hexdigest() if artifact_target.exists() else "N/A"
    print(f"  -> Build Mode : {build_mode}")
    print(f"  -> Artifact   : {artifact_target.relative_to(ROOT_DIR)} (SHA256: {sha256_hex[:16]}...)")

    return {
        "build_mode": build_mode,
        "artifact_path": str(artifact_target.relative_to(ROOT_DIR)),
        "sha256": sha256_hex,
    }


def get_git_metadata() -> dict:
    git_bin = shutil.which("git")
    if not git_bin or not (ROOT_DIR / ".git").exists():
        return {"branch": "local-dev", "commit": "uncommitted"}
    try:
        branch = subprocess.check_output(["git", "rev-parse", "--abbrev-ref", "HEAD"], cwd=str(ROOT_DIR), text=True).strip()
        commit = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT_DIR), text=True).strip()
        return {"branch": branch, "commit": commit}
    except subprocess.CalledProcessError:
        return {"branch": "local-dev", "commit": "uncommitted"}


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    pipeline_start = time.perf_counter()
    BUILD_OUT_DIR.mkdir(parents=True, exist_ok=True)

    print("\n" + "#" * 68)
    print("  EMBEDDEDOPS - SOFTWARE INTEGRATION PIPELINE STARTING")
    print("#" * 68 + "\n")

    static_ok, static_findings = run_static_check()
    if not static_ok:
        for f in static_findings:
            print(f"  [ERROR] {f['file']}: {f['message']}")
        return 1

    build_info = run_cross_compile()

    print("[STAGE 3/4] Running Memory Footprint Quality Gate...")
    mem_proc = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "memory_analyzer.py"), "--no-history"],
        cwd=str(ROOT_DIR),
    )
    mem_ok = mem_proc.returncode == 0

    print("[STAGE 4/4] Running Virtual HIL Integration Test Suite...")
    hil_proc = subprocess.run(
        [sys.executable, str(TOOLS_DIR / "virtual_hil_test.py")],
        cwd=str(ROOT_DIR),
    )
    hil_ok = hil_proc.returncode == 0

    mem_metrics = json.loads((BUILD_OUT_DIR / "memory_metrics.json").read_text(encoding="utf-8"))
    test_report = json.loads((BUILD_OUT_DIR / "test_report.json").read_text(encoding="utf-8"))

    history_path = BUILD_OUT_DIR / "build_history.json"
    history = []
    if history_path.exists():
        try:
            history = json.loads(history_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            history = []

    next_build_num = (history[-1]["build_number"] + 1) if history else 1
    overall_ok = static_ok and mem_ok and hil_ok
    total_duration_sec = round(time.perf_counter() - pipeline_start, 2)
    git_meta = get_git_metadata()

    history_entry = {
        "build_number": next_build_num,
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "git_branch": git_meta["branch"],
        "git_commit": git_meta["commit"],
        "build_mode": build_info["build_mode"],
        "execution_mode": test_report["execution_mode"],
        "flash_used_bytes": mem_metrics["flash"]["used_bytes"],
        "ram_used_bytes": mem_metrics["ram"]["used_bytes"],
        "flash_percent": mem_metrics["flash"]["used_percent"],
        "ram_percent": mem_metrics["ram"]["used_percent"],
        "quality_gate": mem_metrics["quality_gate"]["status"],
        "test_status": test_report["overall_status"],
        "passed_tests": test_report["passed_tests"],
        "total_tests": test_report["total_tests"],
        "overall_status": "PASS" if overall_ok else "FAIL",
        "duration_sec": total_duration_sec,
        "sha256": build_info["sha256"],
    }
    history.append(history_entry)
    history = history[-30:]
    history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")

    summary = {
        "latest_build": history_entry,
        "static_analysis": {
            "status": "PASS" if static_ok else "FAIL",
            "findings": static_findings,
        },
        "artifact": build_info,
    }
    (BUILD_OUT_DIR / "pipeline_summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")

    print("#" * 68)
    print(
        f"  PIPELINE BUILD #{next_build_num} FINISHED: "
        f"[{'PASS' if overall_ok else 'FAIL'}] in {total_duration_sec}s"
    )
    print("#" * 68 + "\n")

    return 0 if overall_ok else 1


if __name__ == "__main__":
    sys.exit(main())
