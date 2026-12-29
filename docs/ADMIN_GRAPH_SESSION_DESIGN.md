# GD0 / GD01 — Phiên quản trị WebApp theo vòng đời Microsoft Graph

Trạng thái: ứng viên phát triển, GD01.2a (receiver + transport fixtures). **Không merge/deploy production.**
Mốc nguồn: `9067090f383d96d5f769f65016212ece39f59d2a` (PR #26). Apps Script v88 và Vercel/Windows cần xác nhận trên máy vận hành; không coi số phiên bản/HTTP health là bằng chứng Graph đang hoạt động.

## Phạm vi

- GD01: đã đăng nhập quản trị hợp lệ thì không nhập lại mật khẩu chỉ vì reload, đóng tab, đóng trình duyệt, hoặc token truy cập 15 phút hết hạn. Trình duyệt mới, đăng xuất chủ động, mất cookie hoặc Graph thực sự hết phiên thì phải xác thực lại.
- Không dùng Graph token như bằng chứng quyền admin. Graph HEALTHY không tự cấp quyền cho người chưa đăng nhập.
- Không thay đổi pipeline Planner, ID văn bản, cột I/J hoặc retention trong GD01.
- Giữ hai token P0 riêng biệt. Service token và HMAC secret chỉ nằm ở Windows/Apps Script; không chuyển chúng lên Vercel. Không log cookie, refresh handle, admin session hay Graph token.
- Giữ Dashboard HTML tĩnh, same-origin proxy Vercel. Không thêm framework hoặc build step.

## GD0 — baseline / điều kiện trước triển khai

1. Ghi nhận exact commit Windows, Apps Script deployment ID/version, Vercel Production commit và cấu hình URL đúng. Sao lưu code, dữ liệu và cấu hình quyền hạn chế; không đưa secret/file browser session vào Git hoặc bản sao công khai.
2. Kiểm tra action get_planner_queue_mode chỉ đọc (queue_enabled=true, legacy_create_allowed=false), một listener localhost, probe HMAC HEALTHY, scheduler 30 phút và trạng thái monitor.
3. Ghi nhận trigger Apps Script và tích hợp URL cũ. Không đổi cấu hình/dừng server/xóa dữ liệu chỉ để kiểm tra.
4. Tạo checkout thử riêng, không sao chép .env hoặc browser session production sang checkout thử. Chỉ dùng fixtures/mock; nếu có deployment thử, dùng workbook thử riêng và thông tin xác thực riêng.
5. Lập điểm rollback code/phiên bản, không khôi phục toàn bộ workbook đè lên hàng đợi đã được xử lý.

## GD01.1 — policy thuần (đã có trong nhánh này)

File apps_script/GraphAdminPolicy.js mô hình hóa trạng thái Graph và thế hệ phiên quản trị (admin epoch).
- HEALTHY mới và đúng epoch cho phép đi tiếp đến xác thực admin thực tế.
- SESSION_EXPIRED được xác nhận làm đổi epoch và thu hồi phiên cũ. HEALTHY sau đó không khôi phục epoch cũ.
- Lỗi mạng, local down, rate limit, busy và lỗi quyền không xóa credential; tạm chặn thao tác ghi cho đến khi xác minh lại. Read-only công khai vẫn hoạt động.
- Heartbeat tối đa 45 phút (chu kỳ monitor 30 phút + dung sai 15 phút). Report phải mới trong 5 phút, cho phép lệch giờ tương lai tối đa 60 giây. Report trùng không gia hạn freshness; report đến sai thứ tự bị từ chối.
- Windows phải lưu thế hệ nguồn (sourceEpoch) bền vững, đổi khi xác nhận SESSION_EXPIRED và ghi file nguyên tử trước khi gửi bất kỳ báo cáo nào. Vì vậy nếu mạng mất ngay lúc hết phiên rồi Graph được phục hồi, heartbeat HEALTHY mang sourceEpoch mới vẫn làm vô hiệu toàn bộ phiên cũ. Mất/corrupt file nguồn phải khởi tạo epoch mới có kiểm soát, không tái sử dụng epoch cũ.
- Module là hàm thuần, chưa gắn API, chưa thay đổi requireAdminSession_(). Kết quả ACTIVE chỉ là điều kiện cần, không phải xác thực admin.

Kiểm thử độc lập: `node tests/test_graph_admin_policy.js`.

## GD01.2 — tích hợp heartbeat

### GD01.2a: receiver và transport (ứng viên, chưa deploy)

- `report_graph_admin_heartbeat` và `get_graph_admin_heartbeat` là action nhóm B; proxy Vercel chặn cả hai. Cờ Apps Script `GRAPH_ADMIN_HEARTBEAT_ENABLED` mặc định false. Chưa thay đổi xác thực admin. Báo cáo có HMAC domain `/graph-admin-heartbeat-v1`, không nằm trong whitelist envelope cho browser. State lưu ở Script Properties, không ghi nội dung report vào debug log.
- `graph_admin_heartbeat.py` cung cấp hàm ghi epoch nguyên tử và gửi report; không có CLI hoặc tự gọi mạng. Lượt gửi chỉ POST một lần, theo redirect GET HTTPS ContentService đã kiểm tra host, không log thông tin xác thực. Báo cáo trùng idempotent; observation cũ hoặc xung đột bị từ chối; không dùng `changed_at` làm freshness.
- CI chạy fixture Node và Python. Chỉ gọi bằng dữ liệu giả trên checkout thử; chưa gắn vào Windows monitor/server.

### GD01.2b: nguồn quan sát và tích hợp (chưa thực hiện)

**Điểm chặn trước khi tích hợp:** `get_token_browser.py` hiện có nhánh trả `SESSION_EXPIRED` khi không bắt được token sau silent browser probe, kể cả khi không có bằng chứng rõ ràng Microsoft yêu cầu xác thực lại. Phải phân biệt tình huống không xác minh được với hết phiên thực sự; không để một lần timeout hoặc trang Graph Explorer tải chậm thu hồi phiên quản trị. Cần bảo đảm mọi đường recovery ghi nhận epoch hết phiên trước khi phục hồi và đồng bộ probe/epoch qua lock, kể cả lúc mất kết nối. Không gắn trực tiếp file toast monitor vào heartbeat.

- Thêm service-only action nhận báo cáo. Yêu cầu public token + service token + HMAC với domain riêng, schema allowlist, timestamp, chống replay, ScriptLock và lưu server-side. Vercel từ chối mọi action báo cáo dịch vụ.
- Publisher chỉ gửi từ probe Graph thực tế (same-process signed probe, startup probe có bằng chứng mới). Không dùng state file "changed_at" của monitor làm heartbeat, không đổi timestamp của startup receipt cũ. Serialize kết quả probe và cập nhật sourceEpoch, giữ bằng chứng hết phiên trước khi recovery; chỉ HEALTHY mới được xác minh mới có thể cập nhật trạng thái khỏe. Không gửi Graph access token. --check-only không đổi trạng thái.
- Phân loại SESSION_EXPIRED chỉ khi cần xác thực lại sau silent recovery; timeout/mất mạng/thiếu quyền là trạng thái riêng. Kiểm tra đúng tài khoản/plan. Trạng thái không rõ/stale fail closed cho ghi nhưng không logout.

## GD01.3 — quản lý phiên (chưa thực hiện)

- Giữ PBKDF2 xác thực mật khẩu. Sau login thành công và Graph khỏe, phát refresh handle ngẫu nhiên có entropy mạnh, lưu digest + epoch + trạng thái thu hồi ở backend, có giới hạn số phiên và dọn registry thu hồi; không lưu handle thô trong Sheet/log.
- Vercel giữ refresh handle trong cookie host-only HttpOnly, Secure, SameSite=Strict, Path=/, có thời hạn trình duyệt và gia hạn luân phiên khi còn hợp lệ. Không dùng localStorage/sessionStorage cho credential. Giới hạn cookie/trình duyệt hoặc người dùng xóa cookie có thể yêu cầu đăng nhập lại.
- Token HMAC ngắn 900 giây vẫn dùng nội bộ; refresh phải kiểm tra registry, Graph epoch, trạng thái mới nhất và thu hồi. Mọi admin action tại Apps Script phải kiểm tra lại phiên/epoch/registry; không để token legacy đang sống hoặc endpoint direct bypass chính sách. Logout thu hồi server-side, không chỉ xóa cookie. Không tự cấp session khi Graph HEALTHY nếu chưa xác thực mật khẩu.
- Proxy lấy admin credential từ cookie, không tin admin_session do JavaScript gửi trong mode mới. Không trả credential qua JSON. Kiểm tra Origin chính xác, chống CSRF, Cache-Control no-store, không tự retry mutation đã có kết quả chưa xác định.
- Cờ ADMIN_GRAPH_SESSION_ENABLED mặc định false. Triển khai backend tương thích trước, nhận heartbeat thật và kiểm tra các đường Vercel/Python, sau đó mới kích hoạt mode mới trong cửa sổ bảo trì, vô hiệu phiên legacy. Không dùng rollback như cơ chế bypass thu hồi.

## GD01.4 — kiểm thử / rollout (chưa thực hiện)

Kiểm thử Node/Python và browser mock: close/reopen/new tab, reload sau 15 phút, logout và nhiều browser, expired->healthy, network outage, stale heartbeat, report giả/replay/sai thứ tự, lộ hoặc xóa cookie, CSRF, legacy token, service token không thay thế admin, request trễ, quy trình transfer/restore, queue worker không bị ảnh hưởng. Test heartbeat mất mạng lúc expiry rồi recovery; không cố tình hết hạn Graph hoặc tạo/xóa task giả trên production. Chỉ phát hành sau CI và nghiệm thu môi trường thử độc lập. 
