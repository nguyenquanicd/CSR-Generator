# Kiểm toán tùy chọn CSR-Generator

PR nền ASIL-B/ASIL-D [#4](https://github.com/nguyenquanicd/CSR-Generator/pull/4) nhắm vào nhánh của #2. Thứ tự merge là #2 → #4 → #3, với PR con được retarget và kiểm lại diff sau khi PR cha đã merge. Các thay đổi tìm thấy trong kiểm toán nằm trên worktree riêng `audit/csr-options-matrix`, dựa trên cây nội dung của PR #3.

## Phạm vi và kết quả

| Kiểm tra | Kết quả |
| --- | ---: |
| Sinh RTL và elaborate workbook | 694/694 |
| Lưới độ rộng địa chỉ và địa chỉ cao nhất căn hàng | 157/157 |
| So sánh RTL và filelist của 694 fixture hợp lệ trước/sau, bỏ qua ngày trên header | 694/694 giống nhau |
| Generator CLI | 36/36 |
| APB golden runtime và mutant | 10/10 mô phỏng, 12/12 mutant bị phát hiện |
| AXI/AHB legacy runtime | 9/9 |
| AXI/AHB REJECT runtime | 12/12 |
| Safety runtime | 42/42 cấu hình, cộng 18/18 lượt FIFO chuyên biệt |
| Workbook safety sai bị từ chối | 4/4 |
| Override clock safety ngược giá trị mặc định của workbook | 20/20 |
| Chính sách PROT trên APB4 và AXI4-Lite | 16/16 |
| Flow coverage của ví dụ | 3/3 ví dụ đạt ngưỡng line, condition và toggle |

Ma trận 694 gồm 480 tổ hợp protocol, clock, data width, strobe, endian/AXI mode, event sideband, profile, injection và định dạng VLSIT theo tính áp dụng. Có thêm 128 tổ hợp depth AXI QUEUED để phủ mọi cặp read/write 1–8 ở cả hai clock mode, 80 fixture biên và loại field, cùng 6 fixture có 256 word bảo vệ. Lưới địa chỉ kiểm từng độ rộng hợp lệ theo protocol và data width. [Ma trận chính](CSR_Option_Matrix.csv) · [Lưới địa chỉ](CSR_Address_Width_Grid.csv)

Các ca mô phỏng kiểm tra hành vi theo workload đã ghi trong log. Ma trận elaboration kiểm tra khả năng sinh và biên dịch của fixture. Phạm vi mô phỏng được xác định bởi các workload trong từng regression. Các attribute dự thảo chưa được generator triển khai nằm ngoài ma trận tùy chọn hỗ trợ.

## Lỗi đã tái hiện và sửa

- Các trường cấu hình dạng số lẻ từng bị cắt phần lẻ. Sáu trường số dùng chung bộ kiểm tra số nguyên. Fixture như `Asynchronous=0.5` bị từ chối trước khi xuất RTL.
- Tên top trùng từ khóa SystemVerilog hoặc model hỗ trợ từng tạo RTL không compile được. Generator từ chối tên trùng với các module hỗ trợ thực sự được sinh cho cấu hình đó.
- Windows headless từng dừng với `ModuleNotFoundError: pwd`, kể cả khi đã truyền `--author` vì `Debug/debug.json` vẫn tra cứu tên người dùng. Generator dùng một giá trị fallback cho metadata khi hệ thống không cung cấp tên.
- Icarus trên Windows có thể trả mã lỗi sau khi tạo được VVP. APB golden runner chỉ dùng VVP mới của lượt hiện tại, kiểm lỗi compile và yêu cầu mô phỏng tự kiểm tra thành công.
- Verilator tìm được g++ nhưng thiếu thư mục DLL của compiler khi chạy tiến trình con. Thử nghiệm C++ tối thiểu chuyển từ exit 1 sang exit 0 khi thêm đường dẫn toolchain. Runner giờ thêm thư mục của compiler đã chọn vào môi trường của build và mô phỏng.
- Coverage runner từng ghi RTL và debug JSON vào thư mục ví dụ đang được Git theo dõi. Runner giờ sinh dữ liệu của từng ví dụ trong thư mục của lượt coverage tương ứng.

## Giới hạn sign-off

Kết quả là bằng chứng generator và RTL mô phỏng. Các mục thống kê lỗi vật lý, CDC/RDC, độc lập sau synthesis/layout, thời gian phản ứng tại consumer, FTTI và SPFM/LFM/PMHF tiếp tục theo hồ sơ ở [PR #4](https://github.com/nguyenquanicd/CSR-Generator/pull/4) và [PR #3](https://github.com/nguyenquanicd/CSR-Generator/pull/3).

### Coverage trên các ví dụ

| Example | Line | Condition gate | Branch | Expression | Toggle | Result |
| APB4_Synchronous | 91.30% (63/69) | 95.15% (216/227) | 95.48% (169/177) | 95.15% (216/227) | 79.33% (1574/1984) | PASS |
| AXI4_Lite | 88.55% (116/131) | 87.50% (273/312) | 92.62% (226/244) | 87.50% (273/312) | 73.36% (2745/3742) | PASS |
| AHB_Lite | 84.87% (101/119) | 85.31% (209/245) | 89.52% (205/229) | 85.31% (209/245) | 72.88% (2236/3068) | PASS |
