# GD0 / GD01 — Phiên quản trị WebApp theo vòng đời Microsoft Graph

Trạng thái: ứng viên phát triển, GD01.3 (backend registry và phiên admin; chưa deploy). **Không merge/deploy production.**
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

### GD01.2b: nguồn quan sát và tích hợp (ứng viên, chưa deploy)

- `AUTH_UNVERIFIED` tách khỏi `SESSION_EXPIRED`: không bắt được token, Graph Explorer tải chậm, access token thứ hai bị HTTP 401 hoặc lỗi tương tác/consent chưa đủ căn cứ thu hồi. Chỉ phân loại hết phiên khi thiếu credential đã lưu hoặc có bằng chứng Microsoft yêu cầu đăng nhập (AADSTS50058/login_required, AADSTS50173 hoặc AADSTS70043/invalid_grant, mật khẩu hết hạn AADSTS50055, form credential rõ ràng trên trang đăng nhập Microsoft). Refresh token SPA hết tuổi riêng lẻ (700084) chưa chắc hết SSO. [Microsoft Entra error codes](https://learn.microsoft.com/en-us/entra/identity-platform/reference-error-codes).
- Khi cờ `GRAPH_ADMIN_HEARTBEAT_ENABLED=true` trên Windows, probe HEALTHY xác minh /me đúng tài khoản và đọc đúng plan. Primary account, startup, worker, monitor và luồng đăng nhập lại dùng khóa chung trước khóa browser session. Ghi epoch bền vững trước khi thay credential. Đăng nhập tương tác thành công thay credential context cũng đổi epoch nếu chưa ghi nhận expiry; đây là một lần đặt lại phiên do người vận hành chủ động. Không tác động account gửi thông báo khác.
- Monitor gửi heartbeat mỗi lượt (kể cả unchanged) trước BurntToast. Thời gian là observation thật, không phải changed_at. Mất listener gửi LOCAL_SERVER_DOWN hoặc lỗi tương ứng; startup receipt cũ chỉ dùng cho thông báo. Không cấp HEALTHY từ server legacy không ghi journal mới. Epoch hết phiên offline tồn tại qua restart và được gửi khi có observation mới.
- `--check-only` không gửi heartbeat, không ghi trạng thái toast. Khi cờ bật, signed probe ở server vẫn ghi nhận quan sát an ninh bền vững để không mất expiry trước recovery.
- Mất mạng/ACK không xác minh thì không giả định cập nhật thành công. Busy defer. Cả cờ Windows và Apps Script mặc định false; chưa thay đổi admin authorization P0.
- Cần nghiệm thu timeout/cạnh tranh khóa Windows. Heartbeat có timeout kết nối/đọc, nhưng chưa chứng minh toàn tác vụ luôn kết thúc dưới 3 phút. Không đổi Scheduled Task hoặc mở port production trong nhánh này.

### GD01.2c: nghiệm thu tích hợp bằng fixture

- Baseline commit `37488afb3afe3ed2f3d22dc196fbd875f4bb2167`: Security Checks run 52435317731 SUCCESS, Python 203 ca (202 đạt, 1 skip Windows), WebApp 69/69, policy 30 assertions, Script Properties 20/20. Đây là bằng chứng CI Linux, không phải nghiệm thu máy production.
- Bổ sung `tests/test_graph_admin_e2e.py`: HTTP loopback có chữ ký thật → monitor → Python publisher thật → VM chạy Security.js / WebApp.js / GraphAdminHeartbeat.js và policy thật; mô phỏng Graph và ContentService bằng fixture, không gọi Graph/Google production. Đối soát state/epoch, lỗi mạng, offline expiry, replay, mất ACK, sai quyền/tài khoản/plan, lock busy, chặn proxy và kiểm tra lock liên tiến trình. Kiểm thử PowerShell chạy wrapper thật với Python child/Toast giả; không tạo Windows notification hoặc Scheduled Task thật.
- Bổ sung CI Windows Python 3.13, PowerShell và Node, tách khỏi CI Linux. Cờ bật chỉ trong fixture. Không sử dụng secret, .env hay session production. Các ca kiểm thử Windows không được coi là đạt nếu bị skip.
- Commit `1e2c4b5976b890369a15d69e529d51170fc72b4f`, run 52436767701: Linux SUCCESS (207/209 Python đạt, 2 skip Windows; WebApp 69/69, policy 30 assertions, Script Properties 20/20). Windows chạy đủ 24/24 fixture GD01, gồm kiểm thử PowerShell và khóa liên tiến trình. Job Windows FAIL ở bộ regression `test_planner_graph_monitor.py` trước khi chạy test do thiếu `tzdata` khi import `ms_planner.py` (`ZoneInfoNotFoundError: Asia/Ho_Chi_Minh`). Bổ sung `tzdata` cho Windows trong requirements.txt và preflight timezone; giữ nguyên múi giờ nghiệp vụ, không bỏ qua test. Phải kiểm tra lại run sau bản sửa.
- Điều kiện chuyển GD01.3: đọc kết quả CI của exact commit, xử lý mọi fail; môi trường fixture không thay thế kiểm thử thực tế Windows/GAS/Vercel khi shadow deployment. Chưa chạy Microsoft Graph thật với luồng mới, chưa xác nhận giới hạn 3 phút bằng Task Scheduler thực tế.

- Kết quả cuối GD01.2c: commit `4c9fd56389f2205de7387378681ecdddde520904`, run 52437523469 PASS Linux và Windows. Linux 207 pass / 2 skip Windows, JS 69/69 + 30 assertions + 20/20. Windows 24/24 fixture GD01 và 19/19 hồi quy Graph Monitor.

## GD01.3 — quản lý phiên backend (ứng viên đã viết mã, chờ CI)

- Apps Script có `GraphAdminSession.js`. Cờ `ADMIN_GRAPH_SESSION_ENABLED` mặc định false, độc lập cờ heartbeat. Trước khi bật, mode P0 không đổi. Sau khi mode mới được sử dụng, marker `ADMIN_GRAPH_SESSION_ACTIVATED_V1` ngăn việc tắt cờ vô tình mở lại legacy v1. Rollback yêu cầu quy trình riêng, thu hồi/rotate key, không xóa marker để bỏ qua xác thực.
- `start_admin_graph_session`: public app token + đúng mật khẩu PBKDF2 + Graph HEALTHY mới, dưới ScriptLock sau khi PBKDF2 xong. Tạo refresh handle opaque 256-bit bằng HMAC domain riêng, signing secret P0 có entropy mạnh và nonce UUID. Chỉ lưu SHA-256 digest, session ID, createdAt, epoch và credential-binding fingerprint trong `ADMIN_GRAPH_SESSION_REGISTRY_V1` ở Script Properties. Không thêm Sheet, không lưu refresh handle thô.
- `refresh_admin_graph_session`: xác minh digest/registry/epoch/binding/Graph freshness; cấp access HMAC v2 tối đa 900 giây. Refresh handle ổn định trong cùng epoch (không đặt TTL backend độc lập), tránh mất phiên khi refresh đồng thời nhiều tab hoặc thất lạc response. Giới hạn 32 session/epoch, không âm thầm xóa phiên đang hoạt động; dọn registry cũ khi login thành công với epoch hoặc credential binding mới. Password/salt/iteration/signing key thay đổi vô hiệu phiên trước.
- `logout_admin_graph_session`: xóa đúng entry dưới ScriptLock kể cả Graph outage; mọi access đã cấp của entry đó bị từ chối ngay sau logout, không tác động browser khác. Logout idempotent. Không coi logout thành công nếu registry hỏng hoặc không ghi được.
- `requireAdminSession_` từ chối v1 ở mode mới, không chấp nhận service token/refresh handle/nested admin_session thay access v2. Kiểm tra HMAC/TTL + registry/epoch + Graph trước mọi action nhóm C. Giữ cùng ScriptLock từ xác thực đến kết thúc mutation transfer/update/restore; heartbeat/logout và mutation không chen vào giữa. Công việc đã được chấp nhận dưới lock được phép hoàn tất. Service pipeline và public read không bị buộc Graph-admin session.
- Lỗi mạng/heartbeat stale: `ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE` (giữ credential). Graph expiry/epoch thay đổi hoặc session bị xóa: `ADMIN_GRAPH_REAUTH_REQUIRED`. Access ngắn hết hạn/malformed: `ADMIN_SESSION_REQUIRED`. Không trả stack trace/raw error từ credential endpoints. Các action credential không ghi request payload vào debug log.
- Proxy hiện tại chặn ba action mới; không chuyển refresh/access response tới JavaScript. Apps Script nhận password/handle trực tiếp qua HTTPS với app token, không dùng service token như quyền admin. GD01.4 phải gọi nội bộ từ proxy, đặt cookie HttpOnly Secure SameSite Strict và không đưa access/refresh ra browser JSON. Stable handle rotation khi gia hạn cookie chưa triển khai; cần cơ chế chịu được lost ACK/concurrent tabs trước khi bổ sung rotation. Bounded browser cookie lifetime khác với vòng đời backend, có thể phải login lại nếu browser xóa/hết hạn cookie. Không dùng localStorage/sessionStorage.
- Cần review phương án giới hạn 32 phiên, cửa sổ heartbeat 45 phút và policy credential rotation trước khi bật production. Không kích hoạt cờ, không deploy, không đổi secret.

## GD01.4 — kiểm thử / rollout (chưa thực hiện)

Kiểm thử Node/Python và browser mock: close/reopen/new tab, reload sau 15 phút, logout và nhiều browser, expired->healthy, network outage, stale heartbeat, report giả/replay/sai thứ tự, lộ hoặc xóa cookie, CSRF, legacy token, service token không thay thế admin, request trễ, quy trình transfer/restore, queue worker không bị ảnh hưởng. Test heartbeat mất mạng lúc expiry rồi recovery; không cố tình hết hạn Graph hoặc tạo/xóa task giả trên production. Chỉ phát hành sau CI và nghiệm thu môi trường thử độc lập. 
