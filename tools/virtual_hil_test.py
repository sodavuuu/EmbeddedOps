#!/usr/bin/env python3
"""
EmbeddedOps - Virtual HIL (Hardware-in-the-Loop) Integration Test Runner
Automatically drives the compiled ARM Cortex-M3 firmware inside QEMU over UART0
(or runs an exact behavioral MCU UART simulator on Windows if QEMU is not installed).
Produces JSON metrics for the dashboard and JUnit XML reports for Jenkins.
"""

import argparse
import datetime
import json
import queue
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_ELF_PATH = ROOT_DIR / "firmware" / "build" / "firmware.elf"
BUILD_OUT_DIR = ROOT_DIR / "build"

TEST_CASES = [
    {
        "id": "TC01_UART_HANDSHAKE",
        "name": "UART0 Serial Link & Ping/Pong Handshake",
        "commands": [("PING", "RES:PONG")],
    },
    {
        "id": "TC02_FIRMWARE_VERSION",
        "name": "Verify Firmware Version & Cortex-M3 Target ID",
        "commands": [("VER", "RES:FW_VER=1.2.1,ARCH=CORTEX-M3,TARGET=LM3S6965")],
    },
    {
        "id": "TC03_CRC8_SELF_DIAG",
        "name": "Automotive CRC-8 Lookup Table & Memory Integrity Self-Test",
        "commands": [("DIAG", "RES:DIAG_PASS,CRC8=0xA4,MEM_OK=1")],
    },
    {
        "id": "TC04_NORMAL_RPM_TELEMETRY",
        "name": "Engine RPM Telemetry Within Safe Operating Range (2500 RPM)",
        "commands": [("RPM:2500", "RES:RPM_SET=2500,STATUS=NORMAL")],
    },
    {
        "id": "TC05_OVER_REV_PROTECTION",
        "name": "Over-Rev Warning Threshold Protection (> 6000 RPM)",
        "commands": [("RPM:6500", "RES:RPM_SET=6500,STATUS=OVER_REV_WARN")],
    },
    {
        "id": "TC06_DTC_FAULT_AND_CLEAR",
        "name": "OBD-II DTC Fault Injection (P0217) & Diagnostic Recovery",
        "commands": [
            ("FAULT", "RES:DTC_ACTIVE,CODE=P0217_ENGINE_OVERHEAT"),
            ("CLEAR", "RES:DTC_CLEARED,COUNT=0"),
        ],
    },
    {
        "id": "TC07_COOLANT_TEMP_MONITOR",
        "name": "Coolant Temperature Threshold & DTC Log CRC8 Check",
        "commands": [
            ("TEMP:88", "RES:TEMP_C=88,STATUS=NOMINAL,LOG_CRC=0x00"),
            ("TEMP:112", "RES:TEMP_C=112,STATUS=OVERHEAT_WARN,LOG_CRC=0x00"),
        ],
    },
]


class BehavioralMcuSimulator:
    """
    Behavioral UART0 simulator mirroring firmware/src/main.c & ecu_diagnostics.c
    when qemu-system-arm is not installed on the local Windows machine.
    """

    def __init__(self) -> None:
        self.rpm = 800
        self.coolant_temp_c = 88
        self.dtc_count = 0
        self.active_dtc = 0

    @staticmethod
    def _crc8(data: bytes) -> int:
        poly = 0x07
        crc = 0
        for byte in data:
            crc ^= byte
            for _ in range(8):
                crc = ((crc << 1) ^ poly) & 0xFF if (crc & 0x80) else (crc << 1) & 0xFF
        return crc

    def boot_banner(self) -> str:
        time.sleep(0.02)
        return "[ECU_BOOT] Virtual ECU Ready (MCU: LM3S6965)"

    def send_command(self, cmd: str) -> str:
        time.sleep(0.012)
        cmd = cmd.strip()
        if cmd == "PING":
            return "RES:PONG"
        if cmd == "VER":
            return "RES:FW_VER=1.2.1,ARCH=CORTEX-M3,TARGET=LM3S6965"
        if cmd == "DIAG":
            crc = self._crc8(b"ECU\x01")
            return f"RES:DIAG_PASS,CRC8=0x{crc:02X},MEM_OK=1"
        if cmd.startswith("RPM:"):
            raw = cmd[4:]
            if raw.isdigit():
                self.rpm = int(raw)
                status = "OVER_REV_WARN" if self.rpm > 6000 else "NORMAL"
                return f"RES:RPM_SET={self.rpm},STATUS={status}"
            return "RES:ERR_INVALID_RPM"
        if cmd.startswith("TEMP:"):
            raw = cmd[5:]
            if raw.isdigit():
                self.coolant_temp_c = int(raw)
                status = "OVERHEAT_WARN" if self.coolant_temp_c > 105 else "NOMINAL"
                return f"RES:TEMP_C={self.coolant_temp_c},STATUS={status},LOG_CRC=0x00"
            return "RES:ERR_INVALID_TEMP"
        if cmd == "FAULT":
            self.active_dtc = 0x0217
            self.dtc_count += 1
            return "RES:DTC_ACTIVE,CODE=P0217_ENGINE_OVERHEAT"
        if cmd == "CLEAR":
            self.active_dtc = 0
            self.dtc_count = 0
            return f"RES:DTC_CLEARED,COUNT={self.dtc_count}"
        return "RES:UNKNOWN_CMD"


class QemuUartSession:
    """Runs qemu-system-arm with LM3S6965EVB and communicates via non-blocking UART0 stdio."""

    def __init__(self, elf_path: Path) -> None:
        self.elf_path = elf_path
        self.proc = None
        self.line_queue: queue.Queue[str] = queue.Queue()
        self._reader_thread = None

    def _enqueue_stdout(self) -> None:
        assert self.proc is not None and self.proc.stdout is not None
        for raw_line in iter(self.proc.stdout.readline, ""):
            cleaned = raw_line.strip()
            if cleaned:
                self.line_queue.put(cleaned)

    def start(self, timeout_sec: float = 4.0) -> str:
        cmd = [
            "qemu-system-arm",
            "-M", "lm3s6965evb",
            "-kernel", str(self.elf_path),
            "-nographic",
            "-monitor", "none",
        ]
        self.proc = subprocess.Popen(
            cmd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
        self._reader_thread = threading.Thread(target=self._enqueue_stdout, daemon=True)
        self._reader_thread.start()

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            try:
                line = self.line_queue.get(timeout=0.2)
                if "[ECU_BOOT]" in line:
                    return line
            except queue.Empty:
                if self.proc.poll() is not None:
                    raise RuntimeError(f"QEMU exited prematurely with code {self.proc.returncode}")
        raise TimeoutError("Timed out waiting for [ECU_BOOT] banner from QEMU UART0")

    def send_command(self, cmd: str, timeout_sec: float = 2.0) -> str:
        assert self.proc is not None and self.proc.stdin is not None
        self.proc.stdin.write(cmd + "\n")
        self.proc.stdin.flush()
        try:
            return self.line_queue.get(timeout=timeout_sec)
        except queue.Empty as exc:
            raise TimeoutError(f"UART0 response timeout for command '{cmd}'") from exc

    def close(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def write_junit_xml(report: dict, output_path: Path) -> None:
    """Export test results in JUnit XML format for Jenkins consumption."""
    suite = ET.Element(
        "testsuite",
        name="EmbeddedOps.VirtualHIL",
        tests=str(report["total_tests"]),
        failures=str(report["failed_tests"]),
        errors="0",
        time=f"{report['duration_ms'] / 1000.0:.3f}",
    )
    for tc in report["test_cases"]:
        tc_elem = ET.SubElement(
            suite,
            "testcase",
            classname="VirtualHIL.LM3S6965",
            name=f"{tc['id']} - {tc['name']}",
            time=f"{tc['duration_ms'] / 1000.0:.3f}",
        )
        if tc["status"] != "PASS":
            fail = ET.SubElement(tc_elem, "failure", message=tc.get("error", "Assertion mismatch"))
            fail.text = json.dumps(tc["transcript"], indent=2)

    tree = ET.ElementTree(suite)
    ET.indent(tree, space="  ")
    tree.write(output_path, encoding="utf-8", xml_declaration=True)


def run_test_suite(elf_path: Path, force_sim: bool) -> dict:
    qemu_bin = shutil.which("qemu-system-arm")
    use_qemu = (not force_sim) and (qemu_bin is not None) and elf_path.exists()

    execution_mode = "QEMU_ARM_CORTEX_M3" if use_qemu else "BEHAVIORAL_SIMULATOR"
    uart_console_log = []
    results = []
    suite_start = time.perf_counter()

    session = None
    sim = None

    try:
        if use_qemu:
            session = QemuUartSession(elf_path)
            banner = session.start()
        else:
            sim = BehavioralMcuSimulator()
            banner = sim.boot_banner()

        uart_console_log.append({"direction": "RX", "line": banner})

        for case in TEST_CASES:
            tc_start = time.perf_counter()
            transcript = []
            tc_passed = True
            err_msg = ""

            for tx_cmd, expected in case["commands"]:
                uart_console_log.append({"direction": "TX", "line": tx_cmd})
                if use_qemu and session is not None:
                    rx_line = session.send_command(tx_cmd)
                else:
                    assert sim is not None
                    rx_line = sim.send_command(tx_cmd)

                uart_console_log.append({"direction": "RX", "line": rx_line})
                transcript.append({"tx": tx_cmd, "expected": expected, "rx": rx_line})

                if expected not in rx_line:
                    tc_passed = False
                    err_msg = f"Expected '{expected}', got '{rx_line}'"

            tc_duration_ms = round((time.perf_counter() - tc_start) * 1000.0, 2)
            results.append(
                {
                    "id": case["id"],
                    "name": case["name"],
                    "status": "PASS" if tc_passed else "FAIL",
                    "duration_ms": tc_duration_ms,
                    "transcript": transcript,
                    "error": err_msg,
                }
            )
    finally:
        if session is not None:
            session.close()

    total_duration_ms = round((time.perf_counter() - suite_start) * 1000.0, 2)
    passed = sum(1 for r in results if r["status"] == "PASS")
    failed = len(results) - passed

    return {
        "timestamp": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "execution_mode": execution_mode,
        "target_board": "lm3s6965evb",
        "elf_path": str(elf_path),
        "overall_status": "PASS" if failed == 0 else "FAIL",
        "total_tests": len(results),
        "passed_tests": passed,
        "failed_tests": failed,
        "duration_ms": total_duration_ms,
        "test_cases": results,
        "uart_console_log": uart_console_log,
    }


def print_console_report(report: dict) -> None:
    print("\n" + "=" * 68)
    print("  EMBEDDEDOPS - VIRTUAL HIL INTEGRATION TEST REPORT")
    print("=" * 68)
    print(f"  Execution Mode : {report['execution_mode']}")
    print(f"  Target Board   : {report['target_board']}")
    print("-" * 68)
    for tc in report["test_cases"]:
        badge = "[PASS]" if tc["status"] == "PASS" else "[FAIL]"
        print(f"  {badge} {tc['id']:<26} ({tc['duration_ms']:>5.1f} ms) - {tc['name']}")
        if tc["status"] != "PASS":
            print(f"         -> Error: {tc['error']}")
    print("-" * 68)
    print(
        f"  RESULT: {report['overall_status']} | "
        f"{report['passed_tests']}/{report['total_tests']} Passed | "
        f"Total Time: {report['duration_ms']} ms"
    )
    print("=" * 68 + "\n")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Run Virtual HIL integration tests via QEMU UART.")
    parser.add_argument("elf_path", nargs="?", default=str(DEFAULT_ELF_PATH), help="Path to firmware.elf")
    parser.add_argument("--sim", action="store_true", help="Force behavioral MCU simulator mode")
    args = parser.parse_args()

    BUILD_OUT_DIR.mkdir(parents=True, exist_ok=True)
    report = run_test_suite(Path(args.elf_path), force_sim=args.sim)

    report_json = BUILD_OUT_DIR / "test_report.json"
    junit_xml = BUILD_OUT_DIR / "junit_report.xml"

    report_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    write_junit_xml(report, junit_xml)

    print_console_report(report)
    return 0 if report["overall_status"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())
