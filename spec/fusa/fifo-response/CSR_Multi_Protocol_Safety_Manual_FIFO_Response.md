# Safety manual · CSR APB4, AXI4-Lite và AHB-Lite

**Revision RTL-FI F-01 · 2026-12-28 · trạng thái sign-off OPEN.** Phạm vi gồm APB4, AXI4-Lite và AHB-Lite sync/async cho ASIL-B và ASIL-D. RTL sinh từ worktree dựa trên commit **a5ec92e17e33**. Dấu vân tay nguồn sau sửa **SHA-256 476fa4a35c8890db2cb8d9a2a66b1ca1431fe09f7bbe35ccdf0f247e5a031962**. Bản trước sửa và hash từng nguồn/RTL nằm trong evidence. [FMEDA cập nhật](CSR_Multi_Protocol_FMEDA_FIFO_Response.xlsx) · [Mô hình evidence](CSR_FMEDA_RTL_FI_evidence.json)

## Kết luận cho tích hợp

Cùng tập thử lỗi đơn RTL, số ca phát hiện và đáp ứng oracle cách ly tăng từ **5.877/5.886 · 99,85%** lên **5.886/5.886 · 100,00%**. Cả **9/9** ca từng lọt đã báo alarm và inhibit. Bằng chứng RTL chỉ áp dụng cho các stimulus đã thử. Các bài thử riêng vẫn quan sát dữ liệu sai được phép ở biên IP khi có lỗi phụ thuộc hoặc lỗi tiềm ẩn ở detector đi kèm lỗi data.

SPFM, LFM, PMHF và diagnostic coverage được credit cho sign-off production để **OPEN**. Tỷ lệ đo là số ca phát hiện chia số ca kích hoạt trong tập thử RTL có chủ đích, mỗi ca cùng trọng số. Không sử dụng tỷ lệ này như tỷ lệ FIT đã kiểm soát. [ISO 26262-5](https://www.iso.org/standard/68387.html) · [ISO 26262-9](https://www.iso.org/standard/68391.html)

## Phạm vi và cách đo

- Sau sửa hoàn tất 36 cấu hình, 7.154 lượt, 7.118 kích hoạt và 36 lượt detector dormant chưa được sensitise. Tái lập trước sửa 1.002 lượt trên sáu cấu hình AXI/AHB sync ASIL-B, kết quả khớp bản lưu. So sánh cùng định danh từng thử nghiệm với bản lưu đủ 36 cấu hình. No-fault control lập trình ảnh hợp lệ, kiểm readback và ARM trước khi đo đường active-use.
- APB4 8/16/32 bit, event sideband bật. AXI4-Lite SINGLE, READ_WRITE, QUEUED, logical depths cấu hình 3/5 và FIFO vật lý 4/8. AHB-Lite LITTLE, BE8, BE32. AXI/AHB dùng HONOR. Workload chính là truy cập word; REJECT, các depth khác, subword, burst và concurrent traffic cần campaign production riêng. Mỗi build dùng một word protected rw, một word thường và map synthetic. Bus cycle 10 ns, reg cycle async 14 ns, access/stage timeout ở workbook thử là 64 chu kỳ tương ứng. Sample ở pin 1 ns.
- Lỗi state/checker/FIFO tiêm bằng force/release vào điểm RTL. Fault request đổi đúng trường sau khi tính tag ở nguồn. Với response, testbench kiểm receipt nguyên vẹn trước khi mô phỏng lỗi đường về; trusted receiver mô phỏng kiểm CRC độc lập rồi phát i_saf_kill. Alarm do kill tách khỏi cột phát hiện RTL.
- Với SEQ/EPOCH ở AXI/AHB, một bit logic của định danh có thể đổi đồng nhất trên các companion mang bản sao của trường đó. PAIR_IDENTITY chỉ làm lệch một phía. Mẫu số lỗi đơn tổng hợp số ca stimulus một bit, gồm site RTL và trường logic ở ranh giới; không phải số site vật lý.
- Kích hoạt nghĩa là site hoặc giá trị thay đổi theo stimulus với điều kiện quan sát. Lỗi request kiểm reject và state giữ nguyên. Lỗi state đang dùng kiểm mất permit tại biên testbench và không quan sát thấy dữ liệu sai trong khi permit. Lỗi stage kiểm huỷ stage và giữ committed image. Reset/clock quan sát pin o_saf_inhibit/CFG_VALID. Safe state của actuator thật cần đo riêng.
- Phantom nghĩa là có attempt issue nội bộ hoặc native VALID khi fixture idle. Một ca có thể có phantom dù sau đó báo lỗi. Không suy diễn receiver đã chấp nhận một giao dịch từ flag này. FIFO quan sát 780 ns, clock loss 850 ns, state/stage 60 ns. Giá trị -1 trong CSV nghĩa là chưa thấy tín hiệu trong cửa sổ đo. [Dữ liệu truy vết chiến dịch](CSR_FMEDA_RTL_FI_evidence.json)

## Coverage đo

Bảng gồm **phát hiện / kích hoạt** trong tập lỗi đơn ở RTL hoặc request vào RTL. Cột cách ly của tập này bằng số ca phát hiện. Kịch bản mất clock, reset, lỗi phụ thuộc, lỗi hai điểm và mô phỏng endpoint có mẫu số riêng.

| Giao thức | Clock | ASIL-B trước | ASIL-B sau | ASIL-D trước | ASIL-D sau |
| --- | --- | ---: | ---: | ---: | ---: |
| APB4 | Sync | 238/238 · 100,00% | 238/238 · 100,00% | 457/457 · 100,00% | 457/457 · 100,00% |
| APB4 | Async | 242/242 · 100,00% | 242/242 · 100,00% | 461/461 · 100,00% | 461/461 · 100,00% |
| AXI4-Lite | Sync | 435/441 · 98,64% | 441/441 · 100,00% | 780/780 · 100,00% | 780/780 · 100,00% |
| AXI4-Lite | Async | 423/423 · 100,00% | 423/423 · 100,00% | 762/762 · 100,00% | 762/762 · 100,00% |
| AHB-Lite | Sync | 348/351 · 99,15% | 351/351 · 100,00% | 690/690 · 100,00% | 690/690 · 100,00% |
| AHB-Lite | Async | 351/351 · 100,00% | 351/351 · 100,00% | 690/690 · 100,00% | 690/690 · 100,00% |
| Tổng mỗi profile | | 2.037/2.046 · 99,56% | 2.046/2.046 · 100,00% | 3.840/3.840 · 100,00% | 3.840/3.840 · 100,00% |

| Nhóm | Kích hoạt | Phát hiện | Cách ly |
| --- | ---: | ---: | ---: |
| State primary | 992 | 992 | 992 |
| Parity B và committed mirror D | 514 | 514 | 514 |
| Staging/identity D | 1.316 | 1.316 | 1.316 |
| Request tag, data, address, sequence, epoch, strobe và peer ID | 2.596 | 2.596 | 2.596 |
| FIFO pointer/count | 468 | 468 (trước 459) | 468 (trước 459) |
| Response tag/data tại receiver mô phỏng | 920 | 920 | 920 |

| Kịch bản riêng | Quan sát |
| --- | --- |
| Watchdog khi hai clock chạy | 36/36 alarm, 36/36 inhibit. Alarm 646–684 ns; inhibit 646–646 ns. |
| Clock register async dừng khi có pending | 18/18 inhibit trong 641–645 ns. Không thấy alarm register-domain khi clock dừng. |
| Clock register async dừng khi idle | 0/18 inhibit trong 850 ns. |
| Reset native hoặc reset register một phía khi idle và armed | 54/54 inhibit. Chưa tiêm reset ở mọi phase transaction. |
| APB async mất ACK ghi | 6/6 word đã đổi dù mất receipt, 6/6 alarm. Consumer đã inhibit trong cửa sổ lập trình. |
| Lỗi phụ thuộc trên state | 144/144 ca dữ liệu sai vẫn được phép tại biên thử. |
| Checker stuck-low rồi lỗi primary bit | 36/36 ca dữ liệu sai vẫn được phép tại biên thử. Dormant checker một mình tách khỏi mẫu số lỗi đơn. |

Độ trễ alarm lỗi đơn từ 1 đến 96 ns. Tập lỗi đơn có phép đo chuyển inhibit khi armed cho kết quả 1–6 ns. Nhiều kịch bản request hoặc stage khởi đầu đã inhibit. Max mô phỏng không phải giới hạn FTTI. [Coverage từng profile](RTL_FI_profile_groups.csv)

## Phát hiện cần đóng trước release

**F-01 · FIFO response sync ASIL-B · đã đóng trên RTL.** Trước sửa, hiệu con trỏ cắt theo độ rộng pointer không phân biệt count bằng 0 và bằng depth khi hai con trỏ trùng nhau. Lật MSB lọt trong cửa sổ 780 ns ở AXI read/response bit 2 và write/response bit 3 trên SINGLE, READ_WRITE, QUEUED, cũng như AHB response bit 1 trên LITTLE, BE8, BE32. Sau sửa, một cặp bit bổ sung theo dõi chênh lệch pha vòng của hai con trỏ từ các handshake đã chấp nhận. Tại điểm hai con trỏ trùng, phase phân biệt rỗng/đầy và giữ đúng valid/ready nếu count bị alias. Code phase lỗi hoặc bất đồng count bật sticky FIFO fault. Cả chín ca đạt alarm và inhibit ở mẫu đầu tiên 1 ns, với cause quan sát 0x28. Cả sáu ca phantom AXI hết phát VALID giả. Cờ phantom toàn tập lỗi đơn giảm từ 192 xuống 186. AHB không có cờ phantom theo oracle idle của chiến dịch. Việc receiver production chặn chấp nhận hoặc sử dụng response sai cần được kiểm ở SoC. [Đối chiếu từng trial](RTL_FI_before_after.csv) · [Các quan sát còn lại](RTL_FI_residuals.csv)

Regression FIFO riêng trên RTL sinh ở depth 2/4/8 đạt 6/6 alias hai chiều và 12/12 lỗi lật từng rail phase tại rỗng/đầy. Các bài thử giữ VALID và head data khi FIFO đầy bị backpressure, kiểm sticky fault và thứ tự qua vòng con trỏ. Các ca này nằm ngoài mẫu số 5.886. Regression tích hợp đạt 42/42 cấu hình và 4/4 workbook lỗi bị từ chối. Sáu cấu hình liên quan cũng đạt khi bật `--vlsit-style`. Việc bảo toàn hai rail và kiểm tra lỗi logic chung cần bằng chứng netlist/layout. [Đặc tả cơ chế](../../../spec/CSR_Safety_Profiles.md)

**F-02 · Stored state lỗi phụ thuộc.** B lọt 72/72 mẫu lật hai bit adjacent. D lọt 72/72 mẫu lật cùng bit logic ở primary và mirror, giữ nguyên quan hệ complement. Đánh giá lỗi đa bit và common cause qua dữ liệu/control, reset, clock, nguồn, synthesis và placement. Nếu mitigation dựa vào readback, đối chiếu với intended image độc lập và chứng minh interval phù hợp goal/FTTI. [RTL parity và mirror](../../../CSR_Safety_Generation.py#L213)

**F-03 · Detector tiềm ẩn.** Force aggregate w_saf_state_bad stuck-low rồi tiêm lỗi primary làm lọt 18/18 ca B và 18/18 ca D tại biên IP. Chứng minh đường proof-test trước comparator tới inhibit cuối và phân bổ Multiple-Point Fault Detection Interval (MPFDI). Với D, verify receiver compare độc lập tại consumer, test hai lỗi và giữ độc lập sau synthesis/DFT/layout. [Guard nhận lỗi state](../../../models/m_csr_safety_guard.sv#L179)

**F-04 · Mất clock và outcome chưa biết.** SoC cần supervisor clock/reset/power đủ độc lập ngay cả khi traffic idle. Consumer cần cả validity lẫn inhibit. Khi receipt mất, coi commit outcome chưa xác định. Ca APB async cho thấy commit có thể đi trước PREADY; mất ACK không cho phép giả định rollback. Fence rồi kiểm lại image/epoch trước khi phát lại.

## Assumptions of Use

| ID | Điều kiện sử dụng | Bằng chứng đóng |
| --- | --- | --- |
| AO-01/02 | Chỉ áp dụng static protected rw có owner, consumer, safe value và safety goal. SoC cần giữ safe state độc lập với CSR access và giá trị lỗi. | Workbook production, manifest, nguồn hazard allocation và validation consumer mux. |
| AO-03 | Trusted requester tạo tag trước fault-prone split/route. Kiểm instance, seq, epoch, phase/status và CRC trước khi dùng. APB32 sync giữ packet HDS và đòi coordinated reset/flush. | Independent test vectors, native endpoint checks, wrap bounds, timeout disposition và stale response testing. |
| AO-04/05 | Supervisor đủ độc lập để phát hiện mất clock/reset/power ngay cả khi idle. Quan sát inhibit pin và alarm/rail; D kiểm healthy code và mirror ở điểm dùng. | Đo tới safe state thật theo FTTI, tại min/max clock và PVT, cả idle/busy và mất nhiều nguồn clock. |
| AO-06 | Fence cả hai đầu trước reset/retry. Epoch đổi theo giao ước SoC. FIFO async và APB mailbox phải có constraint Gray skew/bundled timing. | CDC/RDC/STA, MTBF, reset assertion/release, alignment và phase-by-phase replay tests. |
| AO-07 | AXI manager bảo toàn AW/W ownership và order theo từng hướng, fence lập trình liên hướng và chặn B/R không có outstanding. | Scoreboard active và thử phantom, half scheduling, B/R backpressure, wrap/full tại depth production. |
| AO-08 | AHB xác nhận endian, lane và association qua address/data phase. Protected writes dùng full word aligned SINGLE/NONSEQ. | Oracle lane độc lập, test HSIZE/HBURST/HTRANS, burst và ERROR/cancel. |
| AO-09 | APB event gắn đúng clock domain trong manifest. Nếu dùng trong safety path, kiểm qualified event, mất/lặp event và delay. | Event injection, PPROT/PSTRB, abort/malformed và wait bounds. |
| AO-10 | B parity và D redundancies cần phân tích lỗi phụ thuộc. Bảo toàn detector/rail, routing và điều kiện independence qua DFT/synthesis/layout. | Post-synthesis/post-layout DfA, multiple-point, common cause và netlist FI. |
| AO-11 | Guarded injection chỉ trong service state được SoC cấp grant, consumer đã inhibit. Phải kiểm selector, key expiry, reset, accidental activation và mất grant. | Proof test chạy từ detector thật qua alarm tới safe state trên target. |
| AO-12 | Chốt mission profile, công nghệ, FIT, loại và phân bố lỗi, consumer allocations và timing. | Số liệu technology, population/weights, MPFDI, SPFM/LFM/PMHF và báo cáo có trace. |

## Bring-up, phản ứng và phục hồi

1. Assert global inhibit trước reset/bring-up. Khởi động supervisor, xác nhận cả requester và CSR ở epoch được phép, đã loại accepted obligation và state cũ theo native reset contract.
2. Program full protected words. B kiểm commit receipt. D kiểm BEGIN chỉ stage, CONFIRM khớp mới commit. Fence theo từng stream AXI trong lúc đổi ảnh. Đọc lại từ committed state, đối chiếu intended image riêng trước ARM.
3. Chỉ cấp permit khi consumer dùng được dữ liệu đang valid. Khi fault hoặc hết hạn, assert inhibit độc lập, ghi incident và giữ thông tin lỗi tại supervisor trước native recovery. D kiểm hai rail alarm và primary/mirror tại receiver thực.
4. Nếu mất receipt, đánh dấu commit outcome chưa xác định. Fence cả đường, revalidate committed image, stage/epoch và quyền lập trình trước khi phát lại. Raw sticky của IP có thể clear theo reset; log và inhibit của supervisor cần giữ đến khi recovery được phép.
5. Chạy proof-test theo MPFDI đã cấp, kiểm cả đường logic vật lý và actuator. Với build 32 bit dùng gated key/selector; APB hẹp dùng guarded maintenance. [Đặc tả workbook, companion và selector](../../../spec/CSR_Safety_Profiles.md)

## Các mục còn thiếu cho sign-off

| Chủ trì | Bằng chứng phải duyệt |
| --- | --- |
| Item safety / SoC | Xác nhận SG-01–04 từ hazard analysis, register/consumer/owner, safe state, FTTI và phân bổ FIT/metric. Chứng minh fault-to-safe-state tại actuator. |
| RTL / DV | Hoàn thiện F-02–F-04 và điều kiện tích hợp còn mở của F-01. Chạy campaign với map/traffic production, actual WE/read mux, latent paths, dual faults, response replay/freshness, full FIFO và profile policies. |
| CDC/RDC/STA / integration | Supervisor độc lập, CDC/RDC constraints, timing/bundled-data/Gray skew, clock ratio, MTBF, reset fence và đo SoC end-to-end. |
| Physical/DFT | Công nghệ, netlist site mapping, synthesis independence, routing/power/common cause và proof-test insertion. |
| Reliability / safety assessment | Failure rate data với mission và điều kiện technology, diễn giải combinational transients, phân bố theo site và lỗi observability. Phân loại safe/SPF/RF/MPF, chứng cứ đầu dây cuối dây, tính SPFM/LFM/PMHF có trọng số và margin được phê duyệt. |

## Tái lập và truy vết

FMEDA chứa kết quả đo theo nhóm/profile, trace theo failure mode, inventory RTL của 12 cấu hình đại diện và dữ liệu ESTIMATE trước triển khai. Ước lượng NAND2 được tính từ phân tích tĩnh RTL. Bản GitHub kèm hash nguồn trước/sau, định danh và kết quả của 9 ca đã sửa, tổng đo theo profile và các quan sát còn mở. [Dữ liệu truy vết chiến dịch](CSR_FMEDA_RTL_FI_evidence.json)
