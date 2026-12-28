# Đồng bộ Planner qua server dùng chung

Dashboard chuyển văn bản qua `transfer_record` với phiên quản trị hiện hành. Khi tính năng được bật, Apps Script thêm yêu cầu đã ký vào cột `_Planner Outbox` cùng thao tác ghi dòng VBQPPL mới. Các dòng cũ giữ ô trống. API chỉ đưa ra trạng thái nghiệp vụ đã rút gọn. Dashboard hiển thị **Đang chờ đồng bộ**, **Đã tạo task Planner** hoặc **Cần đối soát** sau mỗi lần tải. Trạng thái cần đối soát được ưu tiên nếu kết quả chưa xác minh, kể cả khi đã có Task ID.

Planner Sync Server kết nối ra HTTPS tới Apps Script, không cần nhận kết nối từ máy Dashboard. Các action hàng đợi yêu cầu public token và service token riêng theo P0. Apps Script cấp yêu cầu có HMAC với path riêng cho worker. Worker kiểm tra chữ ký, TTL và replay, tra đúng cặp ID văn bản và số hiệu, dùng lại điều kiện tạo task và pipeline ghi trả hiện hành. Khóa bàn giao trong cùng tiến trình cũng áp dụng cho worker. Phiên Graph nằm trên máy vận hành và được phục hồi theo quy trình 3.4, độc lập với đăng nhập Dashboard.

Khi bật hàng đợi, Apps Script ngừng ký envelope tạo trực tiếp; server từ chối cả envelope còn hiệu lực. Các CLI cũ cũng kiểm tra cờ local và chế độ backend qua action dịch vụ. Tạo trực tiếp chỉ chạy khi cả hai phía báo hàng đợi đã tắt và backend xác nhận hết job mở. Khi backend tắt hàng đợi, lease cũ không thể bắt đầu tạo task.

## Gián đoạn và đối soát

- `pending` và `leased` giữ công việc trước khi tạo. Lease hết hạn có thể được nhận lại. Khi Graph hoặc mạng chưa sẵn sàng, công việc chờ lần thử sau.
- `processing` được ghi trước POST tạo task, sau đối soát plan, để hai worker không cùng gửi lệnh tạo. HTTP 401 hoặc 429 trả rõ từ chính POST cho phép thử lại. Khi chưa rõ POST đã thành công hay chưa, lỗi ghi trả, hoặc tiến trình biến mất sau bước này, công việc chuyển `review`. Khi Graph đã có task trùng khớp, cũng chuyển `review`. Worker giữ lại task trong các ca cần đối soát.
- Khi xử lý `review`, đọc dòng VBQPPL và đọc toàn bộ phân trang của plan. Đối chiếu số hiệu, tiêu đề, link và Task ID nếu có. Chỉ khôi phục liên kết khi xác minh đúng duy nhất một task. Giữ lại job và task cho đến khi đối soát xong.

## Khôi phục văn bản

Apps Script xác thực quản trị và so sánh đầu mục, số hiệu, ID văn bản, phiên bản dòng và Task ID trước khi khôi phục. Cùng khóa với worker, backend hủy job `pending` hoặc `leased` trước khi xóa dòng VBQPPL. Nếu job đã `processing` hoặc `review`, thao tác bị chặn. Biên nhận riêng trên dòng VBQPPL_Nhap giữ trạng thái cần đối soát nếu không xác nhận được việc xóa dòng; trường hợp này cũng chặn chuyển lại.

- **Giữ task Planner** là lựa chọn mặc định và là cách khôi phục theo lô. Biên nhận giữ Task ID để chặn chuyển lại khi liên kết đó còn cần đối soát.
- **Xóa task Planner** dùng khi khôi phục một văn bản có task đã xác minh. Apps Script lưu yêu cầu có chữ ký trong `_Planner Restore` trên dòng VBQPPL_Nhap. Worker dùng chung nhận yêu cầu qua action dịch vụ. Dashboard nhận trạng thái chờ xử lý, đang xác minh, đã khôi phục hoặc cần đối soát từ backend. Các endpoint xóa trực tiếp tiếp tục từ chối envelope cũ.
- Worker xác minh đúng tài liệu, Task ID, tiêu đề và plan. Backend ghi nhận bắt đầu xử lý trước khi worker gửi DELETE với `If-Match`. HTTP 204 xác nhận xóa. Nếu mất phản hồi, lần xử lý kế tiếp đọc lại chính task trước khi cân nhắc gửi DELETE. Nếu GET task trả 404 sau một lần DELETE đã được cho phép, worker đọc tới trang cuối của đúng plan để xác minh Task ID không còn. Một phản hồi 404 trước khi bắt đầu DELETE cần đối soát. [Microsoft Graph Delete plannerTask](https://learn.microsoft.com/en-us/graph/api/plannertask-delete), [Microsoft Graph List tasks](https://learn.microsoft.com/en-us/graph/api/plannerplan-list-tasks)
- Backend lưu xác nhận Graph trước khi xóa dòng VBQPPL. Nếu mất phản hồi từ Sheets, worker đọc lại biên nhận và chỉ hoàn tất phần Sheets. Dashboard xác nhận đã khôi phục sau bước này. Trạng thái cần đối soát giữ nguyên dòng và chặn khôi phục hoặc chuyển lại trong lúc kết quả chưa rõ.

## Chuẩn bị triển khai và rollback

1. Sau phê duyệt, sao lưu Apps Script deployment, Dashboard, checkout, cấu hình và sheet. Duy trì ACL cho file phiên và xác minh các ranh giới trong `SECURITY.md` và `P0_MANUAL_ACTIONS.md`.
2. Triển khai Apps Script và server dùng chung với `PLANNER_QUEUE_ENABLED=false` trong môi trường Python và chưa thêm Script Property cùng tên. Dùng cửa sổ bảo trì và ngừng các thao tác chuyển mới trong lúc chuyển đổi để mỗi lượt chỉ có một đường tạo task.
3. Bật Script Property `PLANNER_QUEUE_ENABLED=true` và đặt biến cùng tên trên server. Xác minh server từ chối tạo trực tiếp với envelope cũ và Dashboard mới chỉ dùng backend. Kiểm tra probe Graph và cổng localhost. Chỉ mở lại luồng chuyển sau khi xác nhận đủ ba tầng.
   Nếu đang chạy tác vụ `12_sync_planner_to_webapp.py`, chờ lượt cũ kết thúc và xác nhận tác vụ dùng checkout mới. Bản mới bỏ qua yêu cầu khôi phục đang mở và kiểm tra liên kết trước khi ghi trạng thái Planner.
4. Nghiệm thu với một văn bản mới đủ điều kiện trong cửa sổ đã duyệt. Đối chiếu biên nhận queued, một task đúng plan, bucket, phân công, checklist, thời hạn và ghi trả Task ID. Mô phỏng mất Graph ở môi trường kiểm thử và kiểm tra yêu cầu tồn tại sau restart.
5. Khi rollback, ngừng tiếp nhận yêu cầu chuyển và khôi phục. Chờ tác vụ đang chạy kết thúc rồi dừng worker. Tắt cờ worker, giữ nguyên cả `_Planner Outbox` và `_Planner Restore` và kiểm tra các yêu cầu đang xử lý hoặc cần đối soát. Giữ luồng cũ đóng nếu còn yêu cầu mở. Nếu phải lùi phiên bản trước khi xử lý hết, triển khai lại ứng viên để tiếp tục từ biên nhận và chỉ mở lại luồng sau khi đối chiếu Sheets và Planner. Không khôi phục bản sao Sheet chồng lên biên nhận đã xác nhận Graph.

## OAuth/MSAL

Luồng OAuth authorization code dùng trình duyệt bất kỳ cần đăng ký ứng dụng với redirect URI đã khai báo và quyền Planner được cấp cho chính ứng dụng. Quyền tối thiểu được Microsoft liệt kê cho tạo Planner task qua tài khoản tổ chức là `Tasks.ReadWrite` dạng delegated. Việc lấy và làm mới token ở backend cần ứng dụng và cấu hình máy chủ phù hợp. Quyền hiện có của tài khoản trong Graph Explorer không xác nhận ứng dụng VBQPPL đã có đăng ký, redirect hay consent riêng. Chưa có bằng chứng rằng quyền tenant hiện hành cho phép cấu hình này. Phương án ứng viên giữ xác thực trên máy vận hành. [Luồng authorization code](https://learn.microsoft.com/en-us/entra/identity-platform/v2-oauth2-auth-code-flow), [Quyền tạo Planner task](https://learn.microsoft.com/en-us/graph/api/planner-post-tasks)
