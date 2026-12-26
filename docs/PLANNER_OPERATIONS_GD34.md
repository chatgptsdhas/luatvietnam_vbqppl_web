# Vận hành Planner Sync Server Giai đoạn 3.4

## Khởi động và theo dõi

`HAS_Planner_Sync_Server` chạy launcher ẩn với `--graph-startup silent`. Launcher trả mã thoát cho Scheduler. Cấu hình cài đặt hiện có thử lại tối đa 5 lần, cách nhau 1 phút. Server thử lấy phiên hiện hành và GET đúng plan trước khi mở listener loopback độc quyền. Khi thất bại, đọc sự kiện `GRAPH_STARTUP_PROBE` trong log. Tác vụ nền dùng xác thực silent. Việc mở Graph Explorer để người vận hành xác thực yêu cầu console Windows cục bộ.

Tác vụ `HAS_Planner_Graph_Monitor` chạy độc lập mỗi 30 phút dưới tài khoản có phiên desktop Windows. Health kiểm tra tiến trình HTTP. Probe HMAC nội bộ thực hiện GET plan trong chính tiến trình. BurntToast gửi khi trạng thái thay đổi, gồm khi kết nối phục hồi. Khi `SESSION_EXPIRED`, dùng công cụ phục hồi bên dưới. Với `NETWORK_ERROR`, `GRAPH_NO_RESPONSE`, `RATE_LIMITED` và `GRAPH_SERVER_ERROR`, theo dõi lần kiểm tra kế tiếp và xử lý kết nối hoặc dịch vụ. Với `PERMISSION_DENIED` hoặc `PLAN_UNAVAILABLE`, kiểm tra tài khoản và plan cấu hình theo quy trình vận hành hiện hành.

## Phục hồi có kiểm soát

Chạy dưới tài khoản Windows vận hành trong PowerShell cục bộ. Ví dụ trên cổng thử, với tác vụ thử và file phiên thử nghiệm riêng:

```powershell
.\recover_planner_sync_server.ps1 -Port 18791 -TaskName HAS_Planner_GD34_RecoveryLab
```

Script kiểm tra console, cấu hình HMAC, PID, tài khoản sở hữu tiến trình và đường dẫn server. Tạm dừng tác vụ khởi động, gửi yêu cầu HMAC chỉ dùng trên loopback và lấy quyền dừng trong cửa sổ ngắn. Nếu có đồng bộ đang chạy hoặc PID/cổng thay đổi, script dừng quy trình. Trong cửa sổ bàn giao, server từ chối đồng bộ và xóa task đang chờ. Script chỉ dừng tiến trình đã xác minh. Phiên bản trước chưa hỗ trợ yêu cầu bàn giao sẽ bị từ chối; việc chuyển đổi phiên bản ban đầu cần cửa sổ triển khai riêng.

Hoàn tất đăng nhập `legal@has.edu.vn` và MFA nếu Microsoft yêu cầu. Người vận hành có tối đa 600 giây tính từ lúc Graph Explorer chuẩn bị tải trang. Server tự GET `/v1.0/me` và đúng plan mà không cần bấm **Run query**. Trình duyệt giữ mở trong lúc xác minh. Server chỉ lưu phiên sau khi xác minh cả hai GET HTTP 200 và đúng định danh, rồi mới mở listener. Script chỉ báo `RECOVERED` khi listener thuộc tiến trình mới và probe HMAC trả `HEALTHY`. Biên nhận nằm tại `logs/recovery/<thời điểm>/result.json`. Thời gian gián đoạn đo từ lúc dừng listener cũ đến khi xác minh Graph. Nếu bắt đầu với cổng trống, số đo tính từ lúc bắt đầu bàn giao.

Tác vụ khởi động giữ Disabled khi server phục hồi đang hoạt động. Tác vụ monitor vẫn chạy độc lập. Nếu phiên cần phục hồi lần nữa, chạy lại script. Khi bàn giao về tác vụ nền, trước hết xác nhận không có công việc đang chạy theo quy trình dừng bên dưới và xác nhận listener đã đóng trước khi khôi phục trạng thái ban đầu của tác vụ.

## Triển khai và rollback

1. Sau phê duyệt, ghi lại commit và phiên bản, đường dẫn launcher, XML của hai tác vụ, trạng thái Enabled/Disabled, PID và cổng. Bảo toàn log và bảo vệ file phiên bằng ACL của người vận hành.
2. Chạy kiểm thử trên lab riêng, kiểm tra chế độ giám sát chỉ đọc, sau đó phối hợp cửa sổ bàn giao cho lần nâng từ server cũ. Với bản cũ chưa hỗ trợ bàn giao HMAC, phải dừng tiếp nhận thao tác nghiệp vụ và xác nhận hết các lượt đang xử lý trước khi dừng. Chỉ mở lại luồng nghiệp vụ khi PID mới, HTTP health và probe HMAC Graph đều đạt. Khởi động monitor ở trạng thái Disabled cho đến khi xác minh một lượt bằng tài khoản desktop đúng.
3. Nếu phục hồi lỗi sau khi dừng server cũ, giữ tác vụ khởi động Disabled. Đọc `result.json`, log startup và kiểm tra PID/cổng. Nếu ứng viên đã mở listener, xác minh PID và lấy kết quả `DRAINING` từ `python planner_recovery_client.py drain <port>` trong đúng checkout. Nếu báo `SYNC_BUSY`, chờ công việc hoàn tất. Dừng đúng PID trong thời hạn bàn giao. Nếu không có listener, tiếp tục khôi phục.
4. Khôi phục commit và cấu hình tác vụ đã sao lưu. Khởi động bản trước theo quy trình của phiên bản đó. Xác nhận listener, PID, HTTP health và khả năng đọc Microsoft Graph trong tiến trình nếu bản được phục hồi hỗ trợ probe. Giữ log, file phiên và dữ liệu nghiệp vụ trong suốt rollback.

Phép thử soak chạy trong phiên lab riêng. Chỉ ghi nhận cấp token mới khi thời điểm cấp và hết hạn tăng và GET đúng plan thành công sau khi token ban đầu hết hạn tự nhiên.
