#!/usr/bin/env python3
"""
EmbeddedOps - Firmware CD (Staging Flash, Integrity Verification & Auto-Rollback)
"""
import argparse
import datetime
import hashlib
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FW_BUILD = ROOT / "firmware" / "build"
BUILD_META = ROOT / "build" / "memory_metrics.json"
RELEASES = ROOT / "releases"
CANDIDATE = RELEASES / "candidate"
STABLE = RELEASES / "stable"
PREVIOUS = RELEASES / "previous"


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def qemu_smoke_test(elf_path: Path) -> tuple[bool, str]:
    """Boot firmware on QEMU Staging and verify post-flash UART responsiveness."""
    if not shutil.which("qemu-system-arm"):
        return False, "qemu-system-arm not found (run inside embeddedops-agent container)"

    proc = subprocess.Popen(
        ["qemu-system-arm", "-M", "lm3s6965evb", "-kernel", str(elf_path), "-nographic", "-monitor", "none"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        bufsize=1,
    )
    q: queue.Queue[str] = queue.Queue()

    def reader():
        assert proc.stdout is not None
        for line in iter(proc.stdout.readline, ""):
            if line.strip():
                q.put(line.strip())

    threading.Thread(target=reader, daemon=True).start()
    try:
        # 1. Wait for boot banner
        deadline = time.monotonic() + 4.0
        booted = False
        while time.monotonic() < deadline:
            try:
                if "[ECU_BOOT]" in q.get(timeout=0.2):
                    booted = True
                    break
            except queue.Empty:
                if proc.poll() is not None:
                    return False, f"QEMU crashed on boot (code {proc.returncode})"
        if not booted:
            return False, "Boot banner timeout on Staging ECU"

        # 2. Post-flash Smoke Checks (PING + VER)
        assert proc.stdin is not None
        for cmd, expected in [("PING", "RES:PONG"), ("VER", "RES:FW_VER=")]:
            proc.stdin.write(cmd + "\n")
            proc.stdin.flush()
            resp = q.get(timeout=2.0)
            if expected not in resp:
                return False, f"Smoke check failed for {cmd}: got '{resp}'"
        return True, "Post-flash smoke test PASSED (PING & VER verified on Staging QEMU)"
    except queue.Empty:
        return False, "UART response timeout during Staging smoke test"
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()


def main() -> int:
    parser = argparse.ArgumentParser(description="Firmware CD: Verify, Stage-Flash & Rollback")
    parser.add_argument("--version", default="1.2.0", help="Semantic version tag (e.g. 1.2.0)")
    parser.add_argument("--simulate-bad-flash", action="store_true", help="Demo automatic rollback")
    args = parser.parse_args()

    elf_src, bin_src, hex_src = FW_BUILD / "firmware.elf", FW_BUILD / "firmware.bin", FW_BUILD / "firmware.hex"
    if not (elf_src.exists() and bin_src.exists()):
        print("[ERROR] Missing firmware.elf/bin. Run tools/run_integration.py first.")
        return 1

    # Stage 1: Package candidate release bundle + manifest
    if CANDIDATE.exists():
        shutil.rmtree(CANDIDATE)
    CANDIDATE.mkdir(parents=True, exist_ok=True)
    for src in (elf_src, bin_src, hex_src):
        if src.exists():
            shutil.copy2(src, CANDIDATE / src.name)

    mem = json.loads(BUILD_META.read_text(encoding="utf-8")) if BUILD_META.exists() else {}
    manifest = {
        "version": args.version,
        "target_mcu": "LM3S6965 (ARM Cortex-M3)",
        "deployed_at": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "artifacts": {
            "firmware.bin": {
                "sha256": sha256_file(CANDIDATE / "firmware.bin"),
                "size_bytes": (CANDIDATE / "firmware.bin").stat().st_size,
            },
            "firmware.elf": {
                "sha256": sha256_file(CANDIDATE / "firmware.elf"),
                "size_bytes": (CANDIDATE / "firmware.elf").stat().st_size,
            },
        },
        "memory_summary": {
            "flash_bytes": mem.get("flash", {}).get("used_bytes"),
            "ram_bytes": mem.get("ram", {}).get("used_bytes"),
        },
    }
    (CANDIDATE / "release_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print(f"[CD 1/3] Packaged candidate v{args.version} (bin SHA256: {manifest['artifacts']['firmware.bin']['sha256'][:16]}...)")

    # Stage 2: Integrity check before flashing
    recheck = sha256_file(CANDIDATE / "firmware.bin")
    if recheck != manifest["artifacts"]["firmware.bin"]["sha256"]:
        print("[CD FAIL] Checksum mismatch! Aborting flash.")
        return 1
    print("[CD 2/3] Integrity check PASSED (SHA-256 verified).")

    # Stage 3: Flash to Staging QEMU & Smoke Test
    print("[CD 3/3] Flashing candidate to Staging Virtual ECU (QEMU)...")
    if args.simulate_bad_flash:
        ok, msg = False, "Simulated corrupted firmware flash (fault injection demo)"
    else:
        ok, msg = qemu_smoke_test(CANDIDATE / "firmware.elf")

    if ok:
        print(f"  -> [OK] {msg}")
        if STABLE.exists():
            if PREVIOUS.exists():
                shutil.rmtree(PREVIOUS)
            shutil.copytree(STABLE, PREVIOUS)
            shutil.rmtree(STABLE)
        shutil.copytree(CANDIDATE, STABLE)
        print(f"[PROMOTED] Firmware v{args.version} is now ACTIVE in releases/stable/")
        return 0

    # Automatic Rollback path
    print(f"  -> [FAIL] {msg}")
    if STABLE.exists() and (STABLE / "firmware.elf").exists():
        print("[ROLLBACK] Reverting Staging ECU to last known good releases/stable/...")
        rb_ok, rb_msg = qemu_smoke_test(STABLE / "firmware.elf")
        print(f"  -> Rollback verification: {'PASS' if rb_ok else 'FAIL'} ({rb_msg})")
    else:
        print("[ROLLBACK] No previous stable release found to revert to.")
    return 1


if __name__ == "__main__":
    sys.exit(main())
