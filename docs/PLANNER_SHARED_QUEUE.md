# Đồng bộ Planner qua server dùng chung

Dashboard chuyển văn bản qua `transfer_record` với phiên quản trị hiện hành. Khi tính năng được bật, Apps Script thêm yêu cầu đã ký vào cột `_Planner Outbox` cùng thao tác ghi dòng VBQPPL mới. Các dòng cũ giữ ô trống. API công khai không trả cột này. Dashboard xác nhận đã tiếp nhận, còn trạng thái và Task ID sau xử lý vẫn nằm trong các cột Planner hiện có. Luồng tạo task sau chuyển hoạt động từ trình duyệt bất kỳ. Công cụ quản trị cũ dùng để xóa task khi khôi phục văn bản giữ nguyên quy trình loopback có chữ ký và nằm ngoài hàng đợi tạo task.

Planner Sync Server kết nối ra HTTPS tới Apps Script, không cần nhận kết nối từ máy Dashboard. Các action hàng đợi yêu cầu public token và service token riêng theo P0. Apps Script cấp yêu cầu có HMAC với path riêng cho worker. Worker kiểm tra chữ ký, TTL và replay, tra đúng cặp ID văn bản và số hiệu, dùng lại điều kiện tạo task và pipeline ghi trả hiện hành. Khóa bàn giao trong cùng tiến trình cũng áp dụng cho worker. Phiên Graph nằm trên máy vận hành và được phục hồi theo quy trình 3.4, độc lập với đăng nhập Dashboard.

## Gián đoạn và đối soát

- `pending` và `leased` giữ công việc trước khi tạo. Lease hết hạn có thể được nhận lại. Khi Graph hoặc mạng chưa sẵn sàng, công việc chờ lần thử sau.
- `processing` được ghi trước POST tạo task, sau đối soát plan, để hai worker không cùng gửi lệnh tạo. HTTP 401 hoặc 429 trả rõ từ chính POST cho phép thử lại. Khi chưa rõ POST đã thành công hay chưa, lỗi ghi trả, hoặc tiến trình biến mất sau bước này, công việc chuyển `review`. Khi Graph đã có task trùng khớp, cũng chuyển `review`. Worker giữ lại task trong các ca cần đối soát.
- Khi xử lý `review`, đọc dòng VBQPPL và đọc toàn bộ phân trang của plan. Đối chiếu số hiệu, tiêu đề, link và Task ID nếu có. Chỉ khôi phục liên kết khi xác minh đúng duy nhất một task. Giữ lại job và task cho đến khi đối soát xong.

## Chuẩn bị triển khai và rollback

1. Sau phê duyệt, sao lưu Apps Script deployment, Dashboard, checkout, cấu hình và sheet. Duy trì ACL cho file phiên và xác minh các ranh giới trong `SECURITY.md` và `P0_MANUAL_ACTIONS.md`.
2. Triển khai Apps Script và server dùng chung với `PLANNER_QUEUE_ENABLED=false` trong môi trường Python và chưa thêm Script Property cùng tên. Dùng cửa sổ bảo trì và ngừng các thao tác chuyển mới trong lúc chuyển đổi để mỗi lượt chỉ có một đường tạo task.
3. Bật Script Property `PLANNER_QUEUE_ENABLED=true` và đặt biến cùng tên trên server. Khi Apps Script đã bật hàng đợi, Dashboard cũ không xin được envelope tạo task trực tiếp. Envelope xóa task vẫn dùng quy trình cũ. Kiểm tra probe Graph và cổng localhost. Chỉ mở lại luồng chuyển sau khi xác nhận đủ ba tầng.
4. Nghiệm thu với một văn bản mới đủ điều kiện trong cửa sổ đã duyệt. Đối chiếu biên nhận queued, một task đúng plan, bucket, phân công, checklist, thời hạn và ghi trả Task ID. Mô phỏng mất Graph ở môi trường kiểm thử và kiểm tra yêu cầu tồn tại sau restart.
5. Khi rollback, ngừng luồng chuyển mới và dừng worker bằng cơ chế bàn giao khi hết tác vụ đang chạy. Tắt cờ worker trước, giữ nguyên cột hàng đợi và bảo toàn các job. Khôi phục đúng phiên bản của ba tầng và quy trình phiên Graph. Xử lý job đang `review` riêng. Chỉ mở lại đường tạo task cũ khi đã đối chiếu job đang chờ để tránh xử lý hai lần.

## OAuth/MSAL

Luồng OAuth authorization code dùng trình duyệt bất kỳ cần đăng ký ứng dụng với redirect URI đã khai báo và quyền Planner được cấp cho chính ứng dụng. Quyền tối thiểu được Microsoft liệt kê cho tạo Planner task qua tài khoản tổ chức là `Tasks.ReadWrite` dạng delegated. Việc lấy và làm mới token ở backend cần ứng dụng và cấu hình máy chủ phù hợp. Quyền hiện có của tài khoản trong Graph Explorer không xác nhận ứng dụng VBQPPL đã có đăng ký, redirect hay consent riêng. Chưa có bằng chứng rằng quyền tenant hiện hành cho phép cấu hình này. Phương án ứng viên giữ xác thực trên máy vận hành. [Luồng authorization code](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow), [Quyền tạo Planner task](https://learn.microsoft.com/en-us/graph/api/planner-post-tasks)
