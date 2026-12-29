# GD0 / GD01 — Phiên quản trị WebApp theo vòng đời Microsoft Graph

Trạng thái: ứng viên phát triển, GD01.6a (rà soát và hardening trước nghiệm thu toàn hệ thống; chưa deploy). **Không merge/deploy production.**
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
- `refresh_admin_graph_session`: xác minh digest/registry/epoch/binding/Graph freshness; cấp access HMAC v2 tối đa 900 giây. Refresh handle ổn định trong cùng epoch (GD01.6a bổ sung trần backend khớp cookie 180 ngày), tránh mất phiên khi refresh đồng thời nhiều tab hoặc thất lạc response. Giới hạn 32 session/epoch, không âm thầm xóa phiên đang hoạt động; dọn registry cũ khi login thành công với epoch hoặc credential binding mới. Password/salt/iteration/signing key thay đổi vô hiệu phiên trước.
- `logout_admin_graph_session`: xóa đúng entry dưới ScriptLock kể cả Graph outage; mọi access đã cấp của entry đó bị từ chối ngay sau logout, không tác động browser khác. Logout idempotent. Không coi logout thành công nếu registry hỏng hoặc không ghi được.
- `requireAdminSession_` từ chối v1 ở mode mới, không chấp nhận service token/refresh handle/nested admin_session thay access v2. Kiểm tra HMAC/TTL + registry/epoch + Graph trước mọi action nhóm C. Giữ cùng ScriptLock từ xác thực đến kết thúc mutation transfer/update/restore; heartbeat/logout và mutation không chen vào giữa. Công việc đã được chấp nhận dưới lock được phép hoàn tất. Service pipeline và public read không bị buộc Graph-admin session.
- Lỗi mạng/heartbeat stale: `ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE` (giữ credential). Graph expiry/epoch thay đổi hoặc session bị xóa: `ADMIN_GRAPH_REAUTH_REQUIRED`. Access ngắn hết hạn/malformed: `ADMIN_SESSION_REQUIRED`. Không trả stack trace/raw error từ credential endpoints. Các action credential không ghi request payload vào debug log.
- Proxy hiện tại chặn ba action mới; không chuyển refresh/access response tới JavaScript. Apps Script nhận password/handle trực tiếp qua HTTPS với app token, không dùng service token như quyền admin. GD01.4 phải gọi nội bộ từ proxy, đặt cookie HttpOnly Secure SameSite Strict và không đưa access/refresh ra browser JSON. Stable handle rotation khi gia hạn cookie chưa triển khai; cần cơ chế chịu được lost ACK/concurrent tabs trước khi bổ sung rotation. Bounded browser cookie lifetime khác với vòng đời backend, có thể phải login lại nếu browser xóa/hết hạn cookie. Không dùng localStorage/sessionStorage.
- Cần review phương án giới hạn 32 phiên, cửa sổ heartbeat 45 phút và policy credential rotation trước khi bật production. Không kích hoạt cờ, không deploy, không đổi secret.

Kết quả nghiệm thu GD01.3: commit `7194ce2e2a06cab46400ebed243069efb8789ad6`, GitHub Actions 52439814539 PASS (78/78 WebApp, 9 nhóm mới GD01.3, 207/209 Python và hai skip Linux đã chạy Windows, 30 assertions policy, 20/20 Script Properties, Windows 24/24 + 19/19).

## GD01.4 — cookie Vercel (đã viết mã, chờ CI)

- `api/_admin_cookie.py` quản lý cookie `__Host-has_vbqppl_admin` (HttpOnly, Secure, SameSite=Strict, Path=/, không Domain). Browser chỉ dùng `admin_login`, `admin_session_status`, `admin_logout` và action nghiệp vụ qua /api/webapp. Khi cookie mode bật, legacy verify_admin bị từ chối; các action credential nội bộ, service actions và action không phân loại đều bị chặn. Không chấp nhận admin_session/refresh handle trong JSON từ browser. Chỉ trả status không chứa credential, gọi refresh nội bộ trước mỗi action admin; backend GAS vẫn bắt buộc xác thực v2 dưới ScriptLock.
- Cấu hình Vercel `ADMIN_GRAPH_SESSION_ENABLED=true`, `ADMIN_GRAPH_SESSION_ORIGIN` là đúng một HTTPS origin đã khai báo trong BACKEND_ALLOWED_ORIGINS, khớp Origin và Host (không tin forwarded host, không chấp nhận thiếu Origin/null/localhost/cross-site). Không thêm secret Vercel. Cookie mode mới phải bật đồng bộ với cờ Apps Script; trước rollout Dashboard mới chỉ đọc nếu cờ tắt. Không expose direct legacy deployment như đường bypass.
- Chính sách ứng viên: cookie tồn tại tối đa 180 ngày từ login, không rolling Set-Cookie khi polling; handle ổn định theo Graph epoch đã chọn GD01.3. Không tự rotate khi mỗi tab refresh, không thể phục hồi cookie sau logout bằng một status response cũ. Cookie bị xóa/hết hạn/bị trình duyệt giới hạn có thể yêu cầu login lại dù Graph còn khỏe. Cần phê duyệt chính sách 180 ngày và handle dài hạn trước phát hành; rotation an toàn khi concurrent tab/lost ACK và xử lý orphan registry chưa hoàn tất. Revocation vẫn được xác minh tại backend mỗi yêu cầu. Không tuyên bố bảo đảm đăng nhập vô hạn.
- Logout chỉ xóa cookie khi backend xác nhận SIGNED_OUT; khi ACK không rõ vẫn giữ cookie để có thể thu hồi lại. GD01.6a: status chỉ trả REAUTH_REQUIRED, không xóa cookie; đăng nhập lại chỉ thay cookie khi backend xác nhận handle cũ đã hết hiệu lực và mật khẩu đúng. Mất mạng/stale không xóa. Status polling không gia hạn cookie. Các request ghi/login/refresh/logout không retry POST; redirect 302/303 chỉ GET tới host Google ContentService đã kiểm tra; retry GET không chạy lại mutation.
- Cookie tests dùng HTTP loopback thật + upstream mock, kiểm tra origin/duplicate cookie/không chuyển credential, logout, network/expiry, mutation no-retry. Chưa chạy trình duyệt thật hoặc Vercel thật.

## GD01.5 — Dashboard (đã viết mã, chờ CI)

- Vẫn một HTML tĩnh, không build. Xóa việc đọc/ghi admin token trong web storage; chỉ xóa key legacy khi khởi động. UI khởi động locked, khôi phục bằng /api/webapp admin_session_status, kiểm tra khi focus/online/visible và mỗi 5 phút khi visible. Mất Graph tạm thời khóa quản trị nhưng giữ cookie; quay về tab all khi quyền không xác minh. Login/logout chờ xác nhận; không retry mutation. UI state không phải bằng chứng quyền ghi.
- Kịch bản Node VM chạy đúng đoạn auth/fetch trích từ Dashboard, kiểm tra khôi phục, outage, login/logout, retry, storage. Các action intro/analytics không có trong switch Apps Script tại baseline; không mở whitelist ghi mới để tránh bypass. Cần rà soát chức năng đó ngoài GD01. Không đổi I/J hoặc cleanup trong GD01.

## GD01.6/7 — kiểm thử / rollout (chưa nghiệm thu)

Kiểm thử CI exact commit, sau đó staging riêng gồm Apps Script/workbook/Vercel preview và Windows an toàn; cookie thật sau reload/new tab/close-reopen, Origin/CSRF, expired/offline recovery, concurrency, logout mất ACK, no blind mutation retry, public read/service pipeline/queue transfer/restore. Nghiệm thu monitor 3 phút trên Windows thực. Rà soát giới hạn 32 phiên, 180 ngày cookie, rotation/orphan, backup quyền hạn chế và rollback trước kích hoạt. Không thử bằng tạo/xóa task giả production. Không merge/deploy nếu chưa đạt điều kiện. 

### GD01.6a – rà soát an toàn trước tích hợp

- Baseline commit `080348f6402b7ed1390d9a90224f8ae20ef6f4a7`, CI 52441776443 PASS: Linux 217/219 (2 Windows skip đã chạy Windows), WebApp 78/78, policy 30 assertions, Script Properties 20/20, Dashboard fixture PASS, Windows 34/34 + 19/19. Main production vẫn 9067090f.
- Khắc phục race: status không Set-Cookie, login chỉ thay handle cũ đã được backend xác nhận REAUTH_REQUIRED. Login/logout từ Dashboard dùng Web Locks liên tab; browser không hỗ trợ thì từ chối thay credential. Logout chưa ACK giữ UI khóa trong tab, không tự bật quyền lại khi polling. Sau reload, backend là nguồn xác thực; người dùng cần thử logout lại nếu lần trước không xác minh được.
- Đồng bộ trần hiệu lực server 180 ngày với cookie 180 ngày đã chọn ở GD01.4 (ứng viên, chưa phê duyệt production); prune entry hết hạn khi login; không đẩy phiên còn hiệu lực ra khỏi registry. Hàm Editor-only `revokeAllGraphAdminSessions` thu hồi tất cả entry có xác nhận thao tác của quản trị viên, giữ marker; chưa thực thi. Không thay TTL 900 giây; chưa xây rolling renewal/rotation. Có thể buộc login lại khi đến trần 180 ngày dù Graph khỏe, cần chốt yêu cầu trước rollout.
- Hết phiên được áp dụng khi backend nhận quan sát mới; không bảo đảm thu hồi đúng thời điểm Microsoft revoke. Giới hạn stale 45 phút, monitor mỗi 30 phút; độ trễ truyền tin vẫn phải nghiệm thu. Không chủ động thu hồi phiên Microsoft production để thử.

### GD01.6a – XSS hardening and baseline CI

- Commit f7f85a4be83c65a43d4c9cf019e2eb5861eaa82f, run 52444527758: Linux 217/219 Python (2 Windows-only skips), WebApp 79/79, policy 30 assertions, Script Properties 20/20; Windows 34/34 + 19/19. Dashboard fixture and secret scan PASS.
- Harden table, document detail, incoming attachments, filter/dropdown values, report links, confirmations/toasts and intro HTML. Treat crawled Sheet/Planner/API values as data; HTML escape plain text and data attributes, numeric row IDs only, URL allowlist absolute HTTP(S), bounded raster-only data images, reconstruct rich markup from inert template with allowed elements/attributes/CSS values. The restore-delete checkbox is built from a fixed DOM structure, not arbitrary HTML. Retain basic rich formatting but intentionally discard unsupported style/classes. No new frontend dependency/build step.
- Add isolated Chromium fixture running actual Dashboard with all network requests intercepted. Must confirm CI after commit; not a substitute for a full dependency/CSP audit or staging. Quill/Chart/CDN trust and remaining sinks should be reviewed independently; don't claim all XSS is impossible.

### GD01.6a – cuốn chiếu và xoay credential (thay chính sách 180 ngày cố định)

- CI commit 0e2f5ec90f6047354082c9af19a22bc12e3ddf2f run 52446556175 FAIL cả Linux/Windows ở regression `test_dashboard_transfer_uses_only_backend_and_reports_the_queue_receipt`: VM trích hàm transfer chưa nạp helper escapeHtml mới. Chromium bị skip vì bước trước fail. Sửa fixture nạp chính helper Dashboard, không bỏ assertion nghiệp vụ, không rollback XSS.
- Thời hạn 180 ngày cuốn chiếu từ lần cấp/xoay được xác nhận; bắt đầu xoay sau 30 ngày, không có giới hạn tuổi tuyệt đối của session. Browser không truy cập trong 180 ngày, xóa cookie, mất profile, hoặc browser cưỡng chế lifetime có thể cần login lại dù Graph HEALTHY. Mọi lần cấp/gia hạn vẫn kiểm tra Graph epoch, freshness 45 phút, credential binding và registry. Không gia hạn khi outage, stale, expiry. 900 giây access TTL và 32 entry giữ nguyên.
- Protocol hai pha: `admin_session_status` trả renewalDue nhưng không Set-Cookie; `admin_renew` dùng Web Locks cùng login/logout. GAS `renew_admin_graph_session` chuẩn bị một successor HMAC domain riêng, chỉ lưu pendingAt/digest cũ, trả successor qua Set-Cookie với thời gian còn lại. Lặp chuẩn bị do mất ACK nhận cùng successor, không kéo dài hạn cũ. Khi browser trình successor, xác nhận dưới ScriptLock, thay digest và renewedAt, hủy pending; access generation cũ bị từ chối. Nếu mất ACK xác nhận, successor vẫn dùng được. Trước xác nhận cả hai handle hợp lệ trong hạn cũ, không có grace thêm; logout bằng một trong hai thu hồi cả entry. Khi Graph epoch đổi, cả hai bị từ chối. Không ghi raw handle/secret vào log/registry/JS. Internal renew chặn ở proxy; POST không retry tự động. Registry v2 nâng cấp v1 đã kiểm định; giữ marker chống rollback legacy. Các mốc thời gian là lựa chọn kỹ thuật ứng viên.
- Thêm fixtures GAS: prepare đồng thời tuần tự theo ScriptLock, mất ACK, xác nhận lặp, access generation, 720 ngày sử dụng, 180 ngày không gia hạn, Graph outage/expiry, logout trong outage, giới hạn property 32 entry. HTTP proxy kiểm tra max-age/Origin, không tiết lộ successor; Dashboard kiểm tra renew/status/lost response. Chưa có bằng chứng CI commit mới hoặc browser nhiều tab thật.

### GD01.6a.8 – CDN, CSP và route hardening (ứng viên; chờ CI)

- Baseline 5111b8e, run 52448967606 SUCCESS: Linux 219/221 (2 skip Windows đã chạy Windows), WebApp 84/84, policy 30, Script Properties 20, Chromium 9/9, Windows 36/36 + 19/19.
- Quill 1.3.7 nằm trong advisory CVE-2021-3163 (có tranh luận); 2.0.3 cũng có CVE-2025-15056 chưa có bản vá được công bố trong advisory. Không nâng cấp mù quáng: tạm cách ly editor, bỏ CSS/JS Quill và chức năng chỉnh sửa giới thiệu trên nhánh ứng viên; giữ render đã sanitize. Baseline chưa có API get/save_intro_content tương ứng. Cần phê duyệt phạm vi này trước production, triển khai editor an toàn ở hạng mục riêng.
- Chart.js chọn 4.5.1 đã có SRI được công bố độc lập (MathWorks và Blender); Font Awesome CSS 6.4.0 giữ nguyên, thêm SRI. Không tuyên bố mới nhất hoặc không có lỗ hổng. CI kiểm chứng bytes trực tiếp từ đúng URL public pinned, không gửi thông tin dự án; máy công cụ hiện không truy cập CDN trực tiếp. SRI không bảo đảm fonts được nhúng trong CSS hoặc thư viện không có lỗi logic.
- CSP enforce-mode trong vercel.json: hash hai script nội bộ + hash SRI Chart, script-src-attr none, không unsafe-inline/unsafe-eval cho script, connect-src self, object/base/frame/form/worker deny; chỉ cho inline CSS vì UI tĩnh dùng style động. Chuyển handler markup sang callback cố định, tham số row/target kiểm tra, không eval. Không build step. scripts/dashboard_csp.py --write cập nhật hash khi chỉnh HTML; CI kiểm tra hash và Chromium thật dùng header cấu hình, chặn script/handler ngoài chính sách. Chưa xác nhận header do Vercel thật trả về.
- Mode Graph-admin chặn request_planner_sync_envelope ở proxy và GAS, kể cả queue flag tắt; queue service không đổi. Unknown/prototype action bị từ chối. Không giả định CSP thay thế xác thực. API GAS trực tiếp vẫn xác thực mật khẩu/refresh/access/service đúng loại; Origin/HttpOnly chỉ áp dụng tại proxy. Cần xác minh và đóng các deployment legacy khi cutover, không thể chứng minh từ mã nguồn rằng URL cũ đã bị archive. Không deploy hoặc rotate production trong bước này.
- Nguồn: https://github.com/advisories/GHSA-4943-9vgg-gr5r ; https://github.com/advisories/GHSA-v3m3-f69x-jf25 ; https://github.com/chartjs/Chart.js/security/advisories ; https://developer.mozilla.org/en-US/docs/Web/HTTP/Reference/Headers/Content-Security-Policy/script-src ; https://vercel.com/docs/project-configuration/vercel-json .

- Bổ sung fixture Chromium nhiều tab dùng cookie jar thật và Web Locks thật, adapter Vercel thật với Apps Script giả lập; kiểm tra mất ACK renew và logout cạnh tranh. Chờ CI, không phải test Vercel/Google thật.
- Chuẩn bị runbook `docs/GD01_STAGING_RUNBOOK.md`, chặn staging Form fallback sang ID production. Chưa tạo tài nguyên hoặc cấu hình secrets. Cần tài khoản/plan Microsoft test, workbook bound script riêng, project/domain Vercel riêng và checkout Windows riêng.
