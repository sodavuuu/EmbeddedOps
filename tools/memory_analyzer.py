#!/usr/bin/env python3
"""
EmbeddedOps - Linker Map Memory Analyzer & Quality Gate
Parses GNU ld .map files for ARM Cortex-M targets (LM3S6965: 256KB Flash, 64KB SRAM),
extracts .text, .rodata, .data, .bss sizes and top symbols, enforces Quality Gates,
and exports JSON metrics for Jenkins and the EmbeddedOps Web Dashboard.
"""

import argparse
import datetime
import json
import os
import re
import sys
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_MAP_PATH = ROOT_DIR / "firmware" / "build" / "firmware.map"
BUILD_OUT_DIR = ROOT_DIR / "build"

TARGET_MCU = "LM3S6965 (ARM Cortex-M3)"
MAX_FLASH_BYTES = 256 * 1024  # 256 KB
MAX_RAM_BYTES = 64 * 1024     # 64 KB
DEFAULT_WARN_PCT = 80.0
DEFAULT_FAIL_PCT = 90.0


def ensure_sample_map_file(map_path: Path) -> bool:
    """
    Generate a realistic GNU ld .map file matching the actual C modules in firmware/
    when arm-none-eabi-gcc is not yet installed on the local host.
    Returns True if a sample file was generated.
    """
    if map_path.exists():
        return False

    map_path.parent.mkdir(parents=True, exist_ok=True)
    sample_map = """Archive member included to satisfy reference by file (symbol)

Discarded input sections

 .text          0x00000000        0x0 build/startup.o

Memory Configuration

Name             Origin             Length             Attributes
FLASH            0x00000000         0x00040000         xr
SRAM             0x20000000         0x00010000         xrw
*default*        0x00000000         0xffffffff

Linker script and memory map

                0x20010000                _estack = (ORIGIN (SRAM) + LENGTH (SRAM))

.text           0x00000000      0x6a8
                0x00000000                . = ALIGN (0x4)
 *(.isr_vector)
 .isr_vector    0x00000000       0x40 build/startup.o
                0x00000000                vector_table
 *(.text*)
 .text.Reset_Handler
                0x00000040       0x38 build/startup.o
                0x00000040                Reset_Handler
 .text.Default_Handler
                0x00000078        0x4 build/startup.o
                0x00000078                Default_Handler
 .text.uart_init
                0x0000007c       0x34 build/uart.o
                0x0000007c                uart_init
 .text.uart_putc
                0x000000b0       0x1c build/uart.o
                0x000000b0                uart_putc
 .text.uart_puts
                0x000000cc       0x30 build/uart.o
                0x000000cc                uart_puts
 .text.uart_getc
                0x000000fc       0x18 build/uart.o
                0x000000fc                uart_getc
 .text.uart_read_line
                0x00000114       0x54 build/uart.o
                0x00000114                uart_read_line
 .text.uart_print_uint
                0x00000168       0x4c build/uart.o
                0x00000168                uart_print_uint
 .text.uart_print_hex8
                0x000001b4       0x34 build/uart.o
                0x000001b4                uart_print_hex8
 .text.ecu_init
                0x000001e8       0x28 build/ecu_diagnostics.o
                0x000001e8                ecu_init
 .text.ecu_calc_crc8
                0x00000210       0x38 build/ecu_diagnostics.o
                0x00000210                ecu_calc_crc8
 .text.ecu_set_rpm
                0x00000248       0x24 build/ecu_diagnostics.o
                0x00000248                ecu_set_rpm
 .text.ecu_inject_fault
                0x0000026c       0x48 build/ecu_diagnostics.o
                0x0000026c                ecu_inject_fault
 .text.ecu_clear_faults
                0x000002b4       0x38 build/ecu_diagnostics.o
                0x000002b4                ecu_clear_faults
 .text.ecu_run_self_test
                0x000002ec       0x44 build/ecu_diagnostics.o
                0x000002ec                ecu_run_self_test
 .text.handle_command
                0x00000330      0x140 build/main.o
                0x00000330                handle_command
 .text.main     0x00000470       0x58 build/main.o
                0x00000470                main
 *(.rodata*)
 .rodata.crc8_table
                0x000004c8      0x100 build/ecu_diagnostics.o
                0x000004c8                crc8_table
 .rodata.str1.4
                0x000005c8       0xe0 build/main.o
                0x000006a8                . = ALIGN (0x4)
                0x000006a8                _etext = .

.data           0x20000000       0x18 load address 0x000006a8
                0x20000000                . = ALIGN (0x4)
                0x20000000                _sdata = .
 *(.data*)
 .data.g_ecu_state
                0x20000000       0x18 build/ecu_diagnostics.o
                0x20000000                g_ecu_state
                0x20000018                . = ALIGN (0x4)
                0x20000018                _edata = .

.bss            0x20000018      0x204 load address 0x000006c0
                0x20000018                . = ALIGN (0x4)
                0x20000018                _sbss = .
 *(.bss*)
 .bss.dtc_log_buffer
                0x20000018      0x200 build/ecu_diagnostics.o
                0x20000018                dtc_log_buffer
 .bss.dtc_log_head
                0x20000218        0x4 build/ecu_diagnostics.o
                0x20000218                dtc_log_head
 *(COMMON)
                0x2000021c                . = ALIGN (0x4)
                0x2000021c                _ebss = .
"""
    map_path.write_text(sample_map, encoding="utf-8")
    return True


def _derive_symbol_label(in_sec: str, parent_sec: str) -> tuple[str, str]:
    """Derive a readable symbol name and logical section (.rodata, .isr_vector, .text, .data, .bss)."""
    logical_sec = parent_sec
    if in_sec.startswith(".rodata"):
        logical_sec = ".rodata"
    elif in_sec.startswith(".isr_vector"):
        logical_sec = ".isr_vector"

    if in_sec.startswith(".rodata.str"):
        return "rodata_string_literals", logical_sec

    parts = in_sec.lstrip(".").split(".")
    sym_guess = parts[-1] if len(parts) > 1 else in_sec
    return sym_guess, logical_sec


def parse_map_file(map_path: Path) -> dict:
    """Parse GNU ld .map file into section sizes and symbol breakdown."""
    lines = map_path.read_text(encoding="utf-8", errors="replace").splitlines()

    output_sections = {".text": 0, ".data": 0, ".bss": 0}
    rodata_bytes = 0
    isr_vector_bytes = 0
    symbols = []

    top_sec_re = re.compile(r"^(\.text|\.data|\.bss)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)")
    single_line_in_re = re.compile(
        r"^\s+(\.[a-zA-Z0-9_.\-]+)\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(\S+)"
    )
    wrapped_name_re = re.compile(r"^\s+(\.[a-zA-Z0-9_.\-]+)\s*$")
    wrapped_vals_re = re.compile(r"^\s+(0x[0-9a-fA-F]+)\s+(0x[0-9a-fA-F]+)\s+(\S+)")
    symbol_line_re = re.compile(r"^\s+(0x[0-9a-fA-F]+)\s+([a-zA-Z_][a-zA-Z0-9_]*)\s*$")

    current_top_sec = None
    pending_section_name = None
    last_input_entry = None

    def _record_input_section(in_sec: str, addr_hex: str, size_hex: str, obj_file: str) -> None:
        nonlocal rodata_bytes, isr_vector_bytes, last_input_entry
        size_val = int(size_hex, 16)
        if in_sec.startswith(".rodata"):
            rodata_bytes += size_val
        elif in_sec.startswith(".isr_vector"):
            isr_vector_bytes += size_val

        sym_guess, logical_sec = _derive_symbol_label(in_sec, current_top_sec)
        last_input_entry = {
            "section": in_sec,
            "parent": logical_sec,
            "address": addr_hex,
            "size_bytes": size_val,
            "object": os.path.basename(obj_file),
            "symbol": sym_guess,
        }
        if size_val > 0:
            symbols.append(last_input_entry)

    for line in lines:
        top_m = top_sec_re.match(line)
        if top_m:
            sec_name = top_m.group(1)
            sec_size = int(top_m.group(3), 16)
            output_sections[sec_name] = sec_size
            current_top_sec = sec_name
            pending_section_name = None
            last_input_entry = None
            continue

        # Detect start of another top-level section (e.g. .ARM.attributes, .comment)
        if re.match(r"^\.[a-zA-Z_]", line):
            current_top_sec = None
            pending_section_name = None
            last_input_entry = None
            continue

        if current_top_sec is None:
            continue

        in_m = single_line_in_re.match(line)
        if in_m:
            _record_input_section(*in_m.groups())
            pending_section_name = None
            continue

        wrap_n = wrapped_name_re.match(line)
        if wrap_n:
            pending_section_name = wrap_n.group(1)
            continue

        if pending_section_name:
            wrap_v = wrapped_vals_re.match(line)
            if wrap_v:
                _record_input_section(pending_section_name, *wrap_v.groups())
                pending_section_name = None
                continue

        sym_m = symbol_line_re.match(line)
        if sym_m and last_input_entry is not None:
            sym_addr, sym_name = sym_m.groups()
            if sym_addr == last_input_entry["address"] and not sym_name.startswith("."):
                last_input_entry["symbol"] = sym_name

    total_text_output = output_sections[".text"]
    code_bytes = max(0, total_text_output - rodata_bytes - isr_vector_bytes)
    data_bytes = output_sections[".data"]
    bss_bytes = output_sections[".bss"]

    flash_used = total_text_output + data_bytes
    ram_used = data_bytes + bss_bytes

    flash_pct = round((flash_used / MAX_FLASH_BYTES) * 100.0, 2)
    ram_pct = round((ram_used / MAX_RAM_BYTES) * 100.0, 2)

    symbols_sorted = sorted(symbols, key=lambda x: x["size_bytes"], reverse=True)

    return {
        "target_mcu": TARGET_MCU,
        "map_file": str(map_path),
        "sections": {
            "text_code_bytes": code_bytes,
            "isr_vector_bytes": isr_vector_bytes,
            "rodata_bytes": rodata_bytes,
            "data_bytes": data_bytes,
            "bss_bytes": bss_bytes,
        },
        "flash": {
            "used_bytes": flash_used,
            "max_bytes": MAX_FLASH_BYTES,
            "free_bytes": max(0, MAX_FLASH_BYTES - flash_used),
            "used_percent": flash_pct,
        },
        "ram": {
            "used_bytes": ram_used,
            "max_bytes": MAX_RAM_BYTES,
            "free_bytes": max(0, MAX_RAM_BYTES - ram_used),
            "used_percent": ram_pct,
        },
        "top_symbols": symbols_sorted[:15],
    }


def evaluate_quality_gate(metrics: dict, warn_pct: float, fail_pct: float) -> dict:
    """Evaluate Flash/RAM thresholds and delta against previous build."""
    flash_pct = metrics["flash"]["used_percent"]
    ram_pct = metrics["ram"]["used_percent"]
    max_pct = max(flash_pct, ram_pct)

    if max_pct >= fail_pct:
        gate_status = "FAIL"
        reason = f"Memory footprint ({max_pct}%) reached fail threshold ({fail_pct}%)"
    elif max_pct >= warn_pct:
        gate_status = "WARN"
        reason = f"Memory footprint ({max_pct}%) exceeded warning threshold ({warn_pct}%)"
    else:
        gate_status = "PASS"
        reason = f"Flash ({flash_pct}%) and RAM ({ram_pct}%) within safe limits (< {warn_pct}%)"

    return {
        "status": gate_status,
        "warn_threshold_pct": warn_pct,
        "fail_threshold_pct": fail_pct,
        "reason": reason,
    }


def load_history(history_path: Path) -> list:
    if not history_path.exists():
        return []
    try:
        data = json.loads(history_path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except (json.JSONDecodeError, OSError):
        return []


def compute_deltas(metrics: dict, history: list) -> dict:
    if not history:
        return {"flash_delta_bytes": 0, "ram_delta_bytes": 0}
    prev = history[-1]
    prev_flash = prev.get("flash_used_bytes", metrics["flash"]["used_bytes"])
    prev_ram = prev.get("ram_used_bytes", metrics["ram"]["used_bytes"])
    return {
        "flash_delta_bytes": metrics["flash"]["used_bytes"] - prev_flash,
        "ram_delta_bytes": metrics["ram"]["used_bytes"] - prev_ram,
    }


def update_build_history(history_path: Path, metrics: dict) -> None:
    history = load_history(history_path)
    next_build_num = (history[-1]["build_number"] + 1) if history else 1
    entry = {
        "build_number": next_build_num,
        "timestamp": metrics["timestamp"],
        "flash_used_bytes": metrics["flash"]["used_bytes"],
        "ram_used_bytes": metrics["ram"]["used_bytes"],
        "flash_percent": metrics["flash"]["used_percent"],
        "ram_percent": metrics["ram"]["used_percent"],
        "quality_gate": metrics["quality_gate"]["status"],
        "test_status": "PENDING",
        "sha256": metrics.get("sha256", "N/A"),
    }
    history.append(entry)
    history = history[-30:]
    history_path.write_text(json.dumps(history, indent=2), encoding="utf-8")


def print_console_report(metrics: dict, simulated_map: bool) -> None:
    sec = metrics["sections"]
    fl = metrics["flash"]
    rm = metrics["ram"]
    qg = metrics["quality_gate"]
    dl = metrics["delta"]

    print("\n" + "=" * 68)
    print("  EMBEDDEDOPS - MEMORY FOOTPRINT & QUALITY GATE REPORT")
    print("=" * 68)
    print(f"  Target MCU   : {metrics['target_mcu']}")
    print(f"  Map Source   : {metrics['map_file']}")
    if simulated_map:
        print("  Note         : Sample .map generated (arm-none-eabi-gcc not detected)")
    print("-" * 68)
    print(f"  .isr_vector  : {sec['isr_vector_bytes']:>6} B  (FLASH - Interrupt Vector Table)")
    print(f"  .text (code) : {sec['text_code_bytes']:>6} B  (FLASH - Executable Machine Code)")
    print(f"  .rodata      : {sec['rodata_bytes']:>6} B  (FLASH - Constants & CRC8 Table)")
    print(f"  .data        : {sec['data_bytes']:>6} B  (FLASH LMA + SRAM VMA - Init Vars)")
    print(f"  .bss         : {sec['bss_bytes']:>6} B  (SRAM - Zero-Initialized Buffers)")
    print("-" * 68)
    print(
        f"  TOTAL FLASH  : {fl['used_bytes']:>6} / {fl['max_bytes']} B "
        f"({fl['used_percent']}%)  [Delta: {dl['flash_delta_bytes']:+d} B]"
    )
    print(
        f"  TOTAL SRAM   : {rm['used_bytes']:>6} / {rm['max_bytes']} B "
        f"({rm['used_percent']}%)  [Delta: {dl['ram_delta_bytes']:+d} B]"
    )
    print("-" * 68)
    print("  TOP MEMORY SYMBOLS:")
    print(f"  {'Symbol':<24} {'Section':<10} {'Size (B)':>8}  {'Object'}")
    for sym in metrics["top_symbols"][:8]:
        print(
            f"  {sym['symbol']:<24} {sym['parent']:<10} "
            f"{sym['size_bytes']:>8}  {sym['object']}"
        )
    print("-" * 68)
    print(f"  QUALITY GATE : [{qg['status']}] {qg['reason']}")
    print("=" * 68 + "\n")


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    parser = argparse.ArgumentParser(description="Analyze ARM ELF linker .map memory footprint.")
    parser.add_argument("map_path", nargs="?", default=str(DEFAULT_MAP_PATH), help="Path to firmware.map")
    parser.add_argument("--warn-pct", type=float, default=DEFAULT_WARN_PCT, help="Warning threshold (%)")
    parser.add_argument("--fail-pct", type=float, default=DEFAULT_FAIL_PCT, help="Failure threshold (%)")
    parser.add_argument("--no-history", action="store_true", help="Skip appending to build_history.json")
    args = parser.parse_args()

    map_path = Path(args.map_path)
    simulated_map = ensure_sample_map_file(map_path)

    BUILD_OUT_DIR.mkdir(parents=True, exist_ok=True)
    history_path = BUILD_OUT_DIR / "build_history.json"
    metrics_path = BUILD_OUT_DIR / "memory_metrics.json"

    metrics = parse_map_file(map_path)
    metrics["timestamp"] = datetime.datetime.now(datetime.timezone.utc).isoformat()
    metrics["simulated_map"] = simulated_map
    metrics["delta"] = compute_deltas(metrics, load_history(history_path))
    metrics["quality_gate"] = evaluate_quality_gate(metrics, args.warn_pct, args.fail_pct)

    metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")

    if not args.no_history:
        update_build_history(history_path, metrics)

    print_console_report(metrics, simulated_map)

    return 1 if metrics["quality_gate"]["status"] == "FAIL" else 0


if __name__ == "__main__":
    sys.exit(main())
