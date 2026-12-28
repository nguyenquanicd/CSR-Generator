# APB-CSR-Generator

## English

`CSR_Generation.py` v3.6 reads a register map from an Excel workbook and generates one synthesizable SystemVerilog CSR module. Each workbook sheet selects one bus interface.

| Bus | Supported profile | Key options |
|---|---|---|
| APB4 | 8-, 16-, or 32-bit data | `i_slverr_en=1` reports and rejects partial writes; `i_slverr_en=0` suppresses `PSLVERR`. `PSTRB` always selects the bytes written. Optional register-event sideband; synchronous or asynchronous CSR clocking |
| AXI4-Lite | 32-bit data, byte-addressed | `SINGLE`, `READ_WRITE`, or `QUEUED`; independent read/write depths from 1 to 8; `HONOR` or `REJECT` `WSTRB` |
| AHB-Lite | 32-bit data, byte-addressed | `HONOR` or `REJECT` subword writes; `LITTLE`, `BE8`, or `BE32` lane mapping |

AXI4-Lite read and write requests share one CSR engine. Arbitration is round-robin and starts with read after reset. `SINGLE` allows one global outstanding request, `READ_WRITE` allows one per direction, and `QUEUED` uses the configured read and write limits. AXI responses remain stable until accepted. AHB-Lite processes each accepted beat separately and returns the required two-cycle `ERROR` response for invalid or unmapped accesses.

For AXI4-Lite/AHB-Lite, `Asynchronous=0` uses single-clock request/response FIFOs and elaborates no CDC synchronizers. `Asynchronous=1` uses the workbook's register clock and dual-clock FIFOs. Both builds come from one RTL source using `PARA_ASYNCHRONOUS`. APB4 retains its existing clock architecture.

For APB4, the optional `Register Event Sideband` setting defaults to `0` when omitted. Set it to `1` to add one-cycle `o_reg_rd_en`/`o_reg_wr_en` pulses and `o_reg_rd_addr`/`o_reg_wr_addr` outputs. Read events cover aligned reads, including unmapped addresses. Write events cover accepted writes to mapped registers with software-writable fields. Address outputs are zero when their event is inactive. The APB4 example enables this option.

For example, with a 32-bit APB register reset to `0xFFFFFFFF`, writing `0x12345678` with `PSTRB=4'b0011` and `i_slverr_en=0` updates only the low two bytes; readback is `0xFFFF5678`. Disabling `i_slverr_en` disables the error response; it does not disable byte strobes.

### Write-only fields

Use `wo` for a software-writable field whose value must not be returned by a bus read. The generator stores the written value, exposes it on `o_<register>_<field>` for the IP logic, and returns zero for those bit positions on APB4, AXI4-Lite, and AHB-Lite reads. It also generates an active-high `i_hw_clr_<register>_<field>` input. At a register-clock rising edge, clear sets the whole field to zero and has priority over a simultaneous software write; in asynchronous mode, the clear input must be synchronous to `i_clk_reg`. Other readable fields in a mixed register are unaffected. For example, an AES key wider than the 32-bit CSR data path must be split across multiple `wo` fields/registers, and AES zeroize must clear each key field through its hardware-clear input.

### Generate

```bash
pip install openpyxl
python CSR_Generation.py CSR_GOLDEN_FORMAT.xlsx AXIL_QUEUED --out build --project MyProject --author "Your Name (user)" --vlsit-style
```

The generated output contains `RTL/<module>.sv`, `RTL/filelist.f`, and `Debug/debug.json`. AXI4-Lite/AHB-Lite output also includes single-clock and dual-clock FIFO models under `RTL/models/`.

`--vlsit-style` is optional. It formats the generated module and built-in FIFO models to follow `VLSIT_RTL_Design_Rule.md` v2, uses the VLSIT project-page header, shortens rule-controlled names, and adds the required parameter comments. It does not change the register map or bus behavior. Existing generator users may omit the option to retain their established naming and headers. Parameterized register reads use range decoders so their legal index checks do not expand into a long `if` chain.

### Verify

```bash
python sim/tests/generator_test/run_generator_test.py
python sim/tests/golden_test/run_golden_test.py
python sim/tests/protocol_test/run_protocol_test.py
python sim/tests/coverage_test/run_coverage_test.py
```

The APB4 golden-map regression simulates both clock modes and checks the event-sideband example. Add `--mutants` to check detection of selected injected RTL faults. The AXI4-Lite/AHB-Lite protocol regression generates test RTL from `AXIL_SIM` and `AHB_SIM` workbook sheets, runs Verilator lint, then simulates outstanding modes, byte strobes, response stability, arbitration, AHB endian/size/alignment, unmapped accesses, and asynchronous FIFO cases. The golden runner falls back to direct Verilator/g++ build if Icarus compilation or simulation fails; the protocol runner uses that build if Verilator's generated `make` command fails. The fallback requires a compatible `g++` toolchain.

The coverage regression regenerates all three example designs from their workbooks and runs self-checking tests against the generated RTL. It requires **more than 70% line, condition, and toggle coverage for each example**. Verilator expression coverage is used as the condition metric; the report also lists branch coverage. The measured profiles are APB4 synchronous (`ASYNC=0`, `MC=2`), AXI4-Lite queued (`TEST_MODE=2`, `TEST_ASYNC=0`), and AHB-Lite little-endian (`TEST_ENDIAN=0`, `TEST_ASYNC=0`). AXI4-Lite and AHB-Lite use deterministic randomized traffic (seed `1`). Each run writes its testbench wrappers, simulator logs, raw coverage data, and `coverage_summary.md` to `sim/results/coverage/run_<timestamp>/`. Latest verified run: APB4_Synchronous 97.22% line / 98.14% condition / 79.33% toggle; AXI4_Lite 92.73% / 88.42% / 73.36%; AHB_Lite 86.89% / 85.20% / 72.88%.

### GitHub Actions

- **CSR PR regression** checks generator CLI and workbook validation, APB4 golden simulations, AXI4-Lite and AHB-Lite protocol simulations, and the ASIL-B/ASIL-D safety suite on each pull request.
- **CSR extended regression** runs daily at 03:17 UTC and on manual dispatch. It elaborates the workbook option and address-width matrices, runs the directed RTL fault campaign, and checks that line, condition, and toggle coverage each exceed 70% for the three example DUTs.
- Download the CSV, JSON, coverage, and simulator logs from the workflow run artifacts. The fault campaign gates activated RTL single-bit cases on alarm and containment. Dependent faults and other residual observations remain in the trial logs for review.

### Examples

The root [`CSR_GOLDEN_FORMAT.xlsx`](CSR_GOLDEN_FORMAT.xlsx) contains the complete set of configuration and simulation sheets. Each protocol example has its own single-sheet configuration workbook, generated RTL, file list, and debug report under [`examples/`](examples/README.md). This includes the APB4 example previously kept at the project root.

## Tiếng Việt

`CSR_Generation.py` phiên bản 3.6 đọc bản đồ thanh ghi từ workbook Excel và sinh một module CSR SystemVerilog có thể tổng hợp. Mỗi sheet chọn một giao diện bus.

| Bus | Profile hỗ trợ | Tùy chọn chính |
|---|---|---|
| APB4 | Data 8, 16 hoặc 32 bit | `i_slverr_en=1` báo lỗi và từ chối ghi thiếu strobe; `i_slverr_en=0` tắt `PSLVERR`. `PSTRB` luôn chọn byte được ghi. Có thể bật register-event sideband; CSR đồng bộ hoặc bất đồng bộ |
| AXI4-Lite | Data 32 bit, địa chỉ theo byte | `SINGLE`, `READ_WRITE` hoặc `QUEUED`; độ sâu read/write độc lập từ 1 đến 8; `WSTRB` ở chế độ `HONOR` hoặc `REJECT` |
| AHB-Lite | Data 32 bit, địa chỉ theo byte | Ghi nhỏ hơn word ở chế độ `HONOR` hoặc `REJECT`; ánh xạ lane `LITTLE`, `BE8` hoặc `BE32` |

Read và write AXI4-Lite dùng chung một CSR engine. Bộ phân xử round-robin, sau reset ưu tiên read. `SINGLE` cho phép một yêu cầu outstanding tổng thể; `READ_WRITE` cho phép một yêu cầu mỗi chiều; `QUEUED` dùng giới hạn read và write đã cấu hình. Response AXI giữ ổn định đến khi được nhận. AHB-Lite xử lý từng beat riêng và trả response `ERROR` hai chu kỳ cho truy cập sai hoặc địa chỉ không ánh xạ.

Với AXI4-Lite/AHB-Lite, `Asynchronous=0` dùng FIFO request/response một clock và không khai triển bộ đồng bộ CDC. `Asynchronous=1` dùng clock register trong workbook và FIFO hai clock. Cả hai cấu hình dùng chung một RTL với parameter `PARA_ASYNCHRONOUS`. APB4 giữ nguyên kiến trúc clock hiện có.

Với APB4, cấu hình tùy chọn `Register Event Sideband` mặc định bằng `0` nếu sheet không khai báo. Đặt thành `1` để sinh các xung `o_reg_rd_en`/`o_reg_wr_en` một chu kỳ và các output địa chỉ `o_reg_rd_addr`/`o_reg_wr_addr`. Read event báo các lần đọc đúng căn chỉnh, kể cả địa chỉ chưa ánh xạ. Write event báo lần ghi được chấp nhận vào thanh ghi đã ánh xạ có field cho phép software ghi. Địa chỉ output bằng 0 khi event không hoạt động. Ví dụ APB4 bật tùy chọn này.

Ví dụ, thanh ghi APB 32-bit reset bằng `0xFFFFFFFF`, được ghi `0x12345678` với `PSTRB=4'b0011` và `i_slverr_en=0`, chỉ cập nhật hai byte thấp; đọc lại được `0xFFFF5678`. Tắt `i_slverr_en` chỉ tắt phản hồi lỗi, không tắt byte strobe.

### Field write-only

Dùng `wo` cho field software ghi được nhưng không được trả lại khi bus đọc. Generator lưu giá trị đã ghi, đưa giá trị đó ra `o_<register>_<field>` cho logic IP, và trả 0 tại các bit này khi đọc qua APB4, AXI4-Lite hoặc AHB-Lite. Generator cũng tạo input active-high `i_hw_clr_<register>_<field>`. Ở cạnh lên của clock register, clear xóa toàn field về 0 và ưu tiên hơn software write đồng thời; ở chế độ bất đồng bộ, clear phải đồng bộ với `i_clk_reg`. Các field đọc được khác trong cùng register không bị ảnh hưởng. Ví dụ, key AES rộng hơn data path CSR 32 bit phải chia thành nhiều field/register `wo`; zeroize AES phải clear từng field key qua hardware-clear input tương ứng.

### Sinh RTL

```bash
pip install openpyxl
python CSR_Generation.py CSR_GOLDEN_FORMAT.xlsx AXIL_QUEUED --out build --project MyProject --author "Your Name (user)" --vlsit-style
```

Kết quả sinh gồm `RTL/<module>.sv`, `RTL/filelist.f` và `Debug/debug.json`. RTL AXI4-Lite/AHB-Lite có thêm model FIFO một clock và hai clock trong `RTL/models/`.

`--vlsit-style` là tùy chọn. Tùy chọn này định dạng module và FIFO model tích hợp sẵn theo `VLSIT_RTL_Design_Rule.md` v2, dùng header có link VLSIT, rút gọn các tên theo rule và thêm comment bắt buộc cho parameter. Tùy chọn không đổi register map hoặc hành vi bus. Có thể bỏ tùy chọn để giữ cách đặt tên và header hiện tại. Đọc các nhóm register lặp theo dải địa chỉ bằng function giải mã, tránh sinh chuỗi `if` dài.

### Kiểm tra

```bash
python sim/tests/generator_test/run_generator_test.py
python sim/tests/golden_test/run_golden_test.py
python sim/tests/protocol_test/run_protocol_test.py
python sim/tests/coverage_test/run_coverage_test.py
```

APB4 golden-map regression mô phỏng hai chế độ clock và kiểm tra ví dụ event-sideband. Thêm `--mutants` để kiểm tra khả năng phát hiện một số RTL fault được chèn có chủ đích. AXI4-Lite/AHB-Lite protocol regression sinh RTL test từ các sheet `AXIL_SIM` và `AHB_SIM`, chạy Verilator lint rồi mô phỏng mode outstanding, byte strobe, độ ổn định response, arbitration, endian/size/alignment AHB, địa chỉ không ánh xạ và FIFO bất đồng bộ. Golden runner chuyển sang build trực tiếp bằng Verilator/g++ nếu biên dịch hoặc mô phỏng bằng Icarus lỗi; protocol runner dùng cách build này nếu lệnh `make` do Verilator sinh bị lỗi. Chế độ dự phòng cần toolchain `g++` tương thích.

Coverage regression sinh lại RTL của cả ba ví dụ từ workbook rồi chạy testbench tự kiểm tra trên RTL đã sinh. Mỗi ví dụ phải đạt **trên 70% line, condition và toggle coverage**. Verilator expression coverage được dùng làm chỉ số condition; báo cáo cũng liệt kê branch coverage. Cấu hình đo là APB4 đồng bộ (`ASYNC=0`, `MC=2`), AXI4-Lite queued (`TEST_MODE=2`, `TEST_ASYNC=0`) và AHB-Lite little-endian (`TEST_ENDIAN=0`, `TEST_ASYNC=0`). AXI4-Lite và AHB-Lite dùng traffic ngẫu nhiên có seed cố định `1`. Mỗi lần chạy lưu testbench wrapper, log mô phỏng, dữ liệu coverage thô và `coverage_summary.md` trong `sim/results/coverage/run_<timestamp>/`. Lần kiểm chứng mới nhất: APB4_Synchronous 97.22% line / 98.14% condition / 79.33% toggle; AXI4_Lite 92.73% / 88.42% / 73.36%; AHB_Lite 86.89% / 85.20% / 72.88%.

### Ví dụ

[`CSR_GOLDEN_FORMAT.xlsx`](CSR_GOLDEN_FORMAT.xlsx) ở thư mục gốc chứa đầy đủ sheet cấu hình và mô phỏng. Mỗi ví dụ giao thức có workbook cấu hình một sheet, RTL, filelist và báo cáo debug riêng trong [`examples/`](examples/README.md), gồm cả ví dụ APB4 trước đây đặt ở thư mục gốc.

## Version history

| Version | Date | Change | Verification |
|---|---|---|---|
| 3.7 | 2026-11-24 | **Hardware priority for `rwi`; per-field events.** An `rwi` field now follows a hardware load (`i_hw_we_*`) over a software write in the same cycle (3.6: software first); `w1c`, `w0c`, `w2c`, `r2c` and `wo` already had hardware first. A `w2c` field is cleared only by a write whose strobes cover its own byte lanes (3.6: any strobed write to the register). Each field has its own software and hardware event and no event changes another field. The three examples were regenerated. **Behavior change:** designs that rely on software winning an `rwi` collision must be regenerated and rechecked. | `sim/tests/golden_test` (collision and independence checks added, mutants updated) |
| 3.6 | 2026-11-21 | Validate field syntax/bounds/overlap and module identifiers; align APB address checks to 8/16/32-bit data widths; correct the partial-strobe regression expectation; guard repeated-bank count overrides; fix and safely serialize debug JSON. | Regression scripts not run for this change. |
| 3.5 | 2026-11-08 | Add opt-in `--vlsit-style` output for VLSIT RTL compliance; use range-based functions to decode parameterized register groups without generated guarded-case chains; add functional comments, named AXI byte width, and retain original RTL statements in style formatting. Update project metadata in `Debug/debug.json`. | Generator regression 27/27 PASS; Golden quick regression PASS; generated cluster CSR rule check 0 errors and 1 justified HIE-02 warning; Verilator lint 0 errors and 2 unused AXI4-Lite PROT warnings. |
| 3.4 | 2026-11-07 | **Fix: readable repeated registers returned 0.** The read-data decode put each repeated register group (`PARAMETERIZED`) in its own `case` with `default: w_rdata_nxt = '0`, and these cases ran one after another, so the default of a later group cleared the read data of an earlier group. Only the last group could be read back (found when the `ro` register `mkv_e_chn` of the MKV block cipher IP read 0 while `mkv_d_chn` read the loaded value). Now every element of every repeated group is an item of the one read `case`, with one `default`; the read value of a register no longer depends on any other register. The ports, parameters and the write path do not change; the read data of fixed registers and of the last group are unchanged. | `sim/tests/generator_test` checks that the read decode has one `default` and one `case` and that every element is an item (27 of 27 checks); `sim/tests/golden_test --quick` passes; the three examples were regenerated; the MKV IP reads both channel chain registers back correctly. |
| 3.3 | 2026-11 | `w_` prefix for the combinational mask and shorter `i_hw_clr_` ports; behavior unchanged | golden and protocol regressions |
| 3.2 | 2026-11 | hardware clear for `wo` fields | golden, protocol and coverage regressions |
| 3.1 | 2026-11 | `wo` field type | golden regression |
| 3.0 | 2026-10 | AXI4-Lite and AHB-Lite register interfaces, outstanding policy, byte-lane writes, endian modes | protocol regression |

Older versions are listed in the header of `CSR_Generation.py`.

## Repository layout

| Path | Content |
|---|---|
| `CSR_Generation.py`, `CSR_Protocol_Generation.py` | Workbook parser, register model, protocol RTL emitters |
| `CSR_GOLDEN_FORMAT.xlsx` | Complete golden workbook and protocol configurations |
| `examples/APB4_Synchronous/` | APB4 configuration workbook and generated reference output |
| `examples/AXI4_Lite/`, `examples/AHB_Lite/` | Protocol-specific configuration workbooks and generated RTL |
| `spec/` | Generator specification and figures |
| `sim/tests/` | Generator, golden-map, and protocol regressions |
| `lint/` | Lint scripts |

### Functional-safety profiles

The workbook option `Safety Profile` enables the ASIL-B or ASIL-D implementation for APB4, AXI4-Lite, and AHB-Lite, in synchronous and asynchronous builds. See the [workbook, companion interface, and regression instructions](spec/CSR_Safety_Profiles.md).
