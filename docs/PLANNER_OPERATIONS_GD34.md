# Vận hành Planner Sync Server Giai đoạn 3.4

## Khởi động và theo dõi

`HAS_Planner_Sync_Server` chạy launcher ẩn với `--graph-startup silent --scheduled` khi tài khoản Windows vận hành đăng nhập sau khởi động lại, và kiểm tra lại mỗi 30 phút. Scheduler giữ giới hạn 5 lần thử lại cách nhau 1 phút sau một lần thất bại. Nếu server đã trả HTTP health, lượt nền kết thúc mà không tạo listener hoặc mở Graph Explorer. Server chỉ nhận cổng sau khi lấy phiên hiện hành và GET đúng plan. Khi thất bại, đọc `GRAPH_STARTUP_PROBE` và biên nhận theo cổng trong `logs`. Tác vụ dùng phiên Windows tương tác của tài khoản hiện hành, vì vậy cần đăng nhập Windows sau khi khởi động máy.

Tác vụ `HAS_Planner_Graph_Monitor` chạy độc lập mỗi 30 phút dưới tài khoản có phiên desktop Windows. Probe HMAC thực hiện GET plan trong chính tiến trình. Với Graph 401, server loại token bị từ chối và thử lại một lần ở chế độ silent. BurntToast chỉ gửi khi trạng thái thay đổi, gồm khi kết nối phục hồi. Nếu không thể tự khôi phục và cần đăng nhập, tiêu đề là **Cần khôi phục kết nối Microsoft Graph**. Với lỗi mạng, timeout, giới hạn tần suất hoặc lỗi dịch vụ, theo dõi lần kiểm tra kế tiếp và xử lý kết nối, không đăng nhập lại. Với thiếu quyền hoặc plan không hợp lệ, kiểm tra cấu hình và quyền hiện hành.

File lưu phiên độc lập với WebApp và cửa sổ Chromium. Giữ file trong thư mục chỉ tài khoản vận hành có quyền đọc. Khi Playwright hỗ trợ, bản lưu gồm IndexedDB cùng trạng thái trình duyệt hiện có. Sau lần khởi động mới, server thử tái sử dụng trạng thái bằng phiên Windows và cơ chế Graph hiện hành. Microsoft quyết định thời hạn, yêu cầu xác thực và khả năng chấp nhận phiên cũ.

## Phục hồi có kiểm soát

Mở shortcut **Khoi phuc Microsoft Graph** trên desktop của tài khoản Windows vận hành. Trình cài đặt monitor tạo shortcut; với monitor đã cài, tạo riêng bằng `install_planner_graph_monitor_task.ps1 -PythonExe <duong-dan-python.exe> -RecoveryShortcutOnly`. Có thể chạy trực tiếp trong PowerShell cục bộ. Ví dụ trên cổng thử, với tác vụ thử và file phiên thử nghiệm riêng:

```powershell
.\recover_planner_sync_server.ps1 -Port 18791 -TaskName HAS_Planner_GD34_RecoveryLab
```

Script kiểm tra console, cấu hình HMAC, PID, tài khoản sở hữu tiến trình và đường dẫn server. Tạm dừng tác vụ khởi động, gửi yêu cầu HMAC chỉ dùng trên loopback và lấy quyền dừng trong cửa sổ ngắn. Nếu có đồng bộ đang chạy hoặc PID/cổng thay đổi, script dừng quy trình. Trong cửa sổ bàn giao, server từ chối đồng bộ và xóa task đang chờ. Script chỉ dừng tiến trình đã xác minh. Phiên bản trước chưa hỗ trợ yêu cầu bàn giao sẽ bị từ chối; việc chuyển đổi phiên bản ban đầu cần cửa sổ triển khai riêng.

Hoàn tất đăng nhập `legal@has.edu.vn` và MFA nếu Microsoft yêu cầu. Người vận hành có tối đa 600 giây tính từ lúc Graph Explorer chuẩn bị tải trang. Server tự GET `/v1.0/me` và đúng plan mà không cần bấm **Run query**. Trình duyệt giữ mở trong lúc xác minh. Server chỉ lưu phiên sau khi xác minh cả hai GET HTTP 200 và đúng định danh, rồi mới mở listener. Script chỉ báo `RECOVERED` khi listener thuộc tiến trình mới và probe HMAC trả `HEALTHY`. Biên nhận nằm tại `logs/recovery/<thời điểm>/result.json`. Thời gian gián đoạn đo từ lúc dừng listener cũ đến khi xác minh Graph. Nếu bắt đầu với cổng trống, số đo tính từ lúc bắt đầu bàn giao.

Sau khi xác minh Graph, script bật lại tác vụ khởi động để tiếp tục khởi động silent ở lần đăng nhập Windows kế tiếp. Tác vụ không tranh cổng với listener đang phục vụ. Nếu phục hồi lỗi sau khi bắt đầu bàn giao, kiểm tra biên nhận và làm theo rollback bên dưới. Tác vụ monitor vẫn chạy độc lập.

## Triển khai và rollback

1. Sau phê duyệt, ghi lại commit và phiên bản, đường dẫn launcher, XML của hai tác vụ, trạng thái Enabled/Disabled, PID và cổng. Bảo toàn log và bảo vệ file phiên bằng ACL của người vận hành.
2. Chạy kiểm thử trên lab riêng, kiểm tra chế độ giám sát chỉ đọc, sau đó phối hợp cửa sổ bàn giao cho lần nâng từ server cũ. Với bản cũ chưa hỗ trợ bàn giao HMAC, phải dừng tiếp nhận thao tác nghiệp vụ và xác nhận hết các lượt đang xử lý trước khi dừng. Cập nhật trigger đăng nhập và trigger thử lại 30 phút của tác vụ server bằng cấu hình đã duyệt. Nếu dùng `install_planner_sync_task.ps1`, chạy sau bước bàn giao vì script yêu cầu Scheduler chạy tác vụ ngay. Chỉ mở lại luồng nghiệp vụ khi PID mới, HTTP health và probe HMAC Graph đều đạt. Đăng ký monitor ở trạng thái Disabled cho đến khi xác minh một lượt bằng tài khoản desktop đúng.
3. Nếu phục hồi lỗi sau khi dừng server cũ, giữ tác vụ khởi động Disabled. Đọc `result.json`, log startup và kiểm tra PID/cổng. Nếu ứng viên đã mở listener, xác minh PID và lấy kết quả `DRAINING` từ `python planner_recovery_client.py drain <port>` trong đúng checkout. Nếu báo `SYNC_BUSY`, chờ công việc hoàn tất. Dừng đúng PID trong thời hạn bàn giao. Nếu không có listener, tiếp tục khôi phục.
4. Khôi phục commit và cấu hình tác vụ đã sao lưu. Khởi động bản trước theo quy trình của phiên bản đó. Xác nhận listener, PID, HTTP health và khả năng đọc Microsoft Graph trong tiến trình nếu bản được phục hồi hỗ trợ probe. Giữ log, file phiên và dữ liệu nghiệp vụ trong suốt rollback.

Phép thử soak chạy trong phiên lab riêng. Chỉ ghi nhận cấp token mới khi thời điểm cấp và hết hạn tăng và GET đúng plan thành công sau khi token ban đầu hết hạn tự nhiên.
