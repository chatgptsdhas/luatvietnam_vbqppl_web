# Giai đoạn 3.2 — Vận hành Planner Sync Server

Hồ sơ dưới đây ghi lại phương án Giai đoạn 3.2. Quy trình khởi động và rollback của bản ứng viên mới nhất nằm trong [hướng dẫn Giai đoạn 3.4](PLANNER_OPERATIONS_GD34.md).

## Hiện trạng và bằng chứng

- Production vẫn ở commit `578b27f`. Listener `127.0.0.1:8765` thuộc PID `23728`, trả HTTP 200 và phiên bản `1.1.0-p0`. `HAS_Planner_Sync_Server` đang `Ready`. Không restart production trong đợt kiểm tra.
- Hồ sơ `output/backfill/planner-production-recovery-20261225/` có kết quả xác thực và đọc Graph của chính PID trên tại thời điểm chuyển listener, dry-run và lượt thường HMAC cùng kết quả chống trùng, ca mô phỏng toàn luồng và biên nhận thời điểm chuyển cổng. Bằng chứng đọc Graph ban đầu không xác nhận rằng token hiện tại vừa được cấp mới.
- Các log và hồ sơ tìm được chưa có kết quả phép thử giữ browser context tại 30, 60, 90 và 120 phút. Kiểm kê tiến trình Python trên máy chỉ thấy Planner Sync Server production, không thấy tiến trình phép thử. Các lần mở lại snapshot sau đăng nhập đã đọc được bằng cùng token đã phát hành. Không có bằng chứng đổi token sau khi hết hạn tự nhiên. Hồ sơ Chromium chuyên dụng mất trạng thái xác thực sau khi đóng và mở lại trong phép thử trước.

Để xác nhận gia hạn thực tế trong phép thử cô lập, ghi thời điểm UTC, mốc thử, PID Python, số lần browser khởi động, HTTP của GET plan, thời điểm phát hành và hết hạn token, cùng kết quả trao đổi token nếu quan sát được. Ghi loại grant và HTTP status, không ghi body, cookie, mã xác thực hoặc giá trị token. Nếu chỉ thấy GET 200 với cùng thời điểm phát hành, kết quả là tái sử dụng token. Giữ phiên theo cơ chế thông thường của Microsoft và dừng ở yêu cầu đăng nhập hoặc MFA. [Microsoft Learn – vòng đời token MSAL](https://learn.microsoft.com/en-us/entra/msal/javascript/browser/token-lifetimes)

## Phương án được chọn

| Phương án | Quyết định |
| --- | --- |
| Khởi động có kiểm tra Graph và cache trong chính tiến trình phục vụ | Đưa vào bản ứng viên. Chế độ silent chỉ lắng nghe sau khi GET đúng plan thành công. Chế độ interactive cần console thật và người vận hành. |
| Đăng nhập lại qua console cục bộ khi server đang chạy | Đưa vào bản ứng viên. Gõ `login` để mở Graph Explorer trong tiến trình hiện tại. Kiểm tra đúng tài khoản và plan trước khi ghi file phiên. Phiên mới cập nhật cache trong cùng tiến trình; phép kiểm tra Graph không ghi Planner hoặc Sheets. |
| Giữ browser context mở liên tục | Tiếp tục đánh giá trong môi trường thử. Cần bằng chứng đọc plan và gia hạn token tự nhiên trước khi chọn làm cơ chế production. |
| Dùng browser headless để tự phục hồi sau restart | Chỉ bật sau khi có bằng chứng khởi động lạnh và gia hạn thành công dưới tài khoản vận hành. Snapshot hiện tại chưa đạt. |

Kiểm tra cổng trước khi mở Graph Explorer. Sau xác thực, bind lại với quyền độc quyền trên Windows để chặn cuộc đua giữa hai tiến trình. Nếu cổng bận, tiến trình mới thoát và giữ listener hiện tại. Health HTTP giữ giao diện hiện có. Endpoint giám sát kế thừa Giai đoạn 3, chỉ nhận yêu cầu loopback có HMAC đúng và thực hiện GET plan. [Microsoft Learn – SO_EXCLUSIVEADDRUSE](https://learn.microsoft.com/en-us/windows/win32/winsock/using-so-reuseaddr-and-so-exclusiveaddruse)

## Kiểm thử, triển khai và vận hành

1. Chạy bộ kiểm thử trên worktree riêng với port thử. Dùng test doubles cho token hết hạn, thiếu quyền, 429, 5xx, không phản hồi và mất mạng. Đọc một plan thật trong môi trường thử sau khi được xác thực. Thử mở tiến trình thứ hai ở đúng cổng thử và xác minh tiến trình đầu vẫn hoạt động.
2. Để vận hành có quản trị viên, chạy trong Windows PowerShell dưới tài khoản đúng phiên desktop. Ví dụ thử với `-Port 18765`. Dùng đúng cấu hình thử nghiệm và không đưa token hoặc CORS/secret production vào ca thử mô phỏng.

   ```powershell
   .\run_planner_sync_server.ps1 -Port 18765 -GraphStartup interactive -GraphConsole
   ```

3. Giữ console mở. Khi Graph cần đăng nhập, gõ `login`. Hoàn tất đăng nhập và MFA nếu Microsoft yêu cầu. Nếu không xác minh đúng tài khoản và plan, bản ứng viên giữ file phiên trước đó. Kiểm tra lại bằng runner `-CheckOnly` trên đúng cổng. Không chạy lại luồng chuyển hoặc đồng bộ văn bản để thử kết nối.
4. Sau khi nghiệm thu và được phép triển khai, bảo toàn log, mã nguồn và XML Scheduled Task. Xác minh một listener production duy nhất. Bật cờ endpoint `PLANNER_GRAPH_MONITOR_ENABLED` và đăng ký riêng `HAS_Planner_Graph_Monitor` ở trạng thái Disabled. Thử runner với tài khoản desktop thực tế rồi mới bật lịch 30 phút. BurntToast dùng trạng thái riêng để chỉ phát cảnh báo khi trạng thái đổi và thông báo khi trở lại khỏe. Kết quả phân biệt server down, timeout của probe cục bộ, hết phiên, thiếu quyền, mất mạng, Graph không trả lời, 429 và 5xx. Mục tiêu là phát hiện ở lượt kiểm tra kế tiếp, cộng thời gian chờ request. Toast cần phiên Windows tương tác.
5. Sau khi server chết hoặc Windows khởi động lại, dùng đường khởi động có kiểm tra Graph. Chỉ bật `PLANNER_GRAPH_WARMUP_AT_STARTUP=true` cho tác vụ nền khi đã chứng minh phiên silent hoạt động. BAT và VBS trả mã thoát của Python cho Task Scheduler để dùng chính sách retry hiện có. Nếu silent thất bại, để giám sát báo lỗi và phục hồi qua console có người vận hành. Tác vụ nền không mở đăng nhập tương tác.

## Rollback và cổng còn thiếu

Chưa áp dụng bản ứng viên lên production. Khi rollback sau một lần phát hành đã duyệt, tắt riêng tác vụ cảnh báo và hai cờ monitor/warmup, xác minh đúng PID trước khi dừng, khôi phục checkout cùng XML launcher đã sao lưu, rồi kiểm tra listener, HTTP health và khả năng đọc Graph. Giữ file phiên, log và dữ liệu Planner/Sheets. Không chạy bù task tự động.

Các điều kiện còn thiếu gồm biên bản giữ browser context ở các mốc 30–120 phút, cấp token mới sau hết hạn tự nhiên, khởi động lạnh unattended sau khi Windows restart và chạy lịch Toast 30 phút bằng đúng tài khoản trên máy đích. Ca tạo task production thật vẫn chờ một văn bản đủ điều kiện qua nghiệp vụ bình thường. Không hợp nhất PR #25 hoặc khởi động lại listener production trong đợt xây dựng ứng viên.
