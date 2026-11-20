# EmbeddedOps — Virtual ECU Software Integration & Quality Gate Platform

Dự án mô phỏng quy trình **Software Integration & CI/CD cho hệ thống nhúng (Embedded / Automotive ECU)** trên vi điều khiển **ARM Cortex-M3 (TI Stellaris LM3S6965)**.

---

## Kiến trúc tổng thể

```text
embedded-ops/
├── firmware/                   # Mã nguồn C nhúng cho ARM Cortex-M3 (Bare-metal)
│   ├── include/
│   │   ├── uart.h              # Địa chỉ thanh ghi UART0 (Memory-Mapped I/O)
│   │   └── ecu_diagnostics.h   # Định nghĩa nghiệp vụ ECU, ngưỡng RPM, mã lỗi DTC
│   ├── src/
│   │   ├── startup.c           # Vector Table (.isr_vector) & Reset_Handler khởi tạo RAM
│   │   ├── uart.c              # Driver giao tiếp nối tiếp UART0
│   │   ├── ecu_diagnostics.c   # Thuật toán CRC-8, giám sát RPM, quản lý lỗi DTC
│   │   └── main.c              # Vòng lặp nhận lệnh UART & phản hồi chẩn đoán
│   ├── linker.ld               # Linker script phân vùng bộ nhớ FLASH (256KB) & SRAM (64KB)
│   └── Makefile                # Script biên dịch chéo bằng arm-none-eabi-gcc
│
├── tools/                      # Bộ công cụ Python tự động hóa Integration
│   ├── memory_analyzer.py      # Đọc file .map, kiểm tra ngưỡng Flash/RAM (Quality Gate)
│   ├── virtual_hil_test.py     # Chạy kiểm thử tích hợp qua QEMU UART (hoặc Behavioral Sim)
│   └── run_integration.py      # Điều phối toàn bộ pipeline từ Static Check -> Build -> Test
│
└── dashboard/                  # Web Dashboard trực quan hóa dữ liệu tích hợp
    ├── app.py                  # Backend HTTP server + API kích hoạt pipeline
    └── static/index.html       # Giao diện Telemetry hiển thị bộ nhớ, HIL test & UART logs
```

---

## Giải thích từng thành phần Embedded cốt lõi

### 1. Tầng phân bổ bộ nhớ & Khởi động (`linker.ld` + `startup.c`)
- **`linker.ld`**: Chỉ định cho trình liên kết (`ld`) biết con chip có `256 KB FLASH` (từ `0x00000000`) và `64 KB SRAM` (từ `0x20000000`).
  - `.isr_vector`, `.text` (mã máy), `.rodata` (hằng số `crc8_table`) nằm trong **FLASH**.
  - `.data` (biến toàn cục có giá trị khởi tạo như `g_ecu_state`) được lưu giá trị gốc ở FLASH nhưng khi chạy phải nằm trên **SRAM** (`AT (_etext)`).
  - `.bss` (biến toàn cục chưa khởi tạo như `dtc_log_buffer[512]`) chỉ chiếm chỗ trong **SRAM** (`NOLOAD`).
- **`startup.c`**: Là đoạn code đầu tiên chạy khi chip vừa có điện (trước cả `main()`):
  1. Đặt địa chỉ đỉnh Stack (`_estack`) và địa chỉ `Reset_Handler` vào đầu bảng Vector ngắt.
  2. `Reset_Handler` chép dữ liệu `.data` từ Flash sang SRAM, xóa trắng vùng `.bss` về `0`, sau đó mới gọi `main()`.

### 2. Driver giao tiếp phần cứng (`uart.h` + `uart.c`)
- Trên vi điều khiển bare-metal không có hệ điều hành hay `printf` mặc định. Để gửi/nhận chữ qua cổng nối tiếp UART0, firmware thao tác trực tiếp vào địa chỉ vật lý thanh ghi (`0x4000C000` - `UART0_DR` và `0x4000C018` - `UART0_FR`).

### 3. Nghiệp vụ ECU Ô tô (`ecu_diagnostics.c` + `main.c`)
- **`.rodata`**: Mảng tra cứu 256 byte `crc8_table` (đa thức chuẩn Automotive `0x07`).
- **`.data`**: Struct trạng thái `g_ecu_state` khởi tạo sẵn vòng tua `800 RPM`.
- **`.bss`**: Bộ đệm vòng `dtc_log_buffer[512]` lưu lịch sử mã lỗi OBD-II (ví dụ `P0217_ENGINE_OVERHEAT`).
- **`main.c`**: Chạy vòng lặp lắng nghe các lệnh chuẩn hóa qua UART (`PING`, `VER`, `DIAG`, `RPM:<val>`, `FAULT`, `CLEAR`) để script Python bên ngoài có thể gửi lệnh kiểm thử tự động.

---

## Hướng dẫn chạy kiểm thử nhanh (Local)

### 1. Chạy toàn bộ quy trình Integration bằng 1 lệnh
```powershell
python tools/run_integration.py
```
Lệnh này sẽ tự động:
1. Kiểm tra quy tắc an toàn code C nhúng (`Static Check`).
2. Biên dịch chéo (`arm-none-eabi-gcc`) nếu có sẵn trên máy, hoặc sinh bản build mô phỏng tương ứng trên Windows.
3. Phân tích file `.map` (`tools/memory_analyzer.py`) và kiểm tra ngưỡng bộ nhớ.
4. Chạy 6 kịch bản Virtual HIL Test (`tools/virtual_hil_test.py`) qua QEMU (hoặc Behavioral Simulator nếu máy chưa cài QEMU).
5. Tạo các báo cáo trong thư mục `build/`: `memory_metrics.json`, `test_report.json`, `junit_report.xml`, `build_history.json`.

### 2. Mở Web Dashboard trực quan
```powershell
python dashboard/app.py
```
Sau đó mở trình duyệt tại địa chỉ: `http://127.0.0.1:8000` để xem biểu đồ Flash/RAM, bảng Symbol `.map`, UART Serial Console log và bấm nút **Run Integration Pipeline** trực tiếp trên web.
