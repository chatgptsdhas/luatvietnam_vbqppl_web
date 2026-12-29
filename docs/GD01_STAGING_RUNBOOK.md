# GD01.6b — staging tách biệt (runbook, chưa tạo tài nguyên)

## Cổng vào staging

- CI exact candidate commit PASS gồm Chromium XSS/CSP, multi-tab, SRI và P0.
- Xác nhận tạm dừng editor giới thiệu (Quill đã cách ly); không mở thêm API intro/analytics.
- Không dùng bản sao đang chia sẻ rộng làm workbook staging. Không thử trên dữ liệu thật.
- Chưa có resource ID/URL staging được xác minh. Các placeholder dưới đây là bắt buộc điền bởi quản trị viên; không tự động lấy giá trị production.

## Tài nguyên độc lập

| Tầng | Staging | Không được dùng lại |
|---|---|---|
| Git | worktree riêng từ feature/gd01-persistent-admin-session | checkout đang chạy Task Scheduler |
| Google | workbook mới với dữ liệu tổng hợp giả lập; container-bound Apps Script mới | workbook production hoặc deployment v88 |
| Văn bản đến | workbook Form fixture riêng; STAGING_INCOMING_FORM_SPREADSHEET_ID | Google Form production |
| Vercel | project riêng, domain HTTPS riêng, không gắn domain production | production project/env/alias |
| Microsoft | tài khoản test đã được phép, Plan/bucket/group test riêng | plan, bucket, token cache production |
| Windows | worktree, .env, config, logs riêng; port loopback 18765 | .env/session/journal/8765/Task Scheduler production |

## Apps Script properties (thiết lập tại Editor của workbook staging)

DEPLOYMENT_ENVIRONMENT=staging
STAGING_INCOMING_FORM_SPREADSHEET_ID=<id workbook Form fixture>
APPS_SCRIPT_TOKEN=<new staging public token>
APPS_SCRIPT_SERVICE_TOKEN=<new distinct staging service token>
PLANNER_SYNC_SHARED_SECRET=<new staging HMAC key>
ADMIN_PASSWORD_SALT=<new salt>
ADMIN_PASSWORD_HASH=<new PBKDF2 hash>
ADMIN_PASSWORD_ITERATIONS=210000
ADMIN_SESSION_SECRET=<new staging session signing key>
ADMIN_SESSION_TTL_SECONDS=900
PLANNER_QUEUE_ENABLED=true
GRAPH_ADMIN_HEARTBEAT_ENABLED=true
ADMIN_GRAPH_SESSION_ENABLED=true

Tạo secret ngoài repo, không copy giá trị production, không ghi vào ticket/chat/log. Chạy audit P0 tại Editor. Không import registry/activation/heartbeat property từ production. Kiểm tra script ID và bound spreadsheet ID bằng UI trước clasp push. Giữ quyền chia sẻ workbook hạn chế. Không kích hoạt trigger xóa/cleanup khi chưa nghiệm thu.

## Vercel project staging

Chỉ các biến:

APPS_SCRIPT_WEBAPP_URL=<staging exec HTTPS URL>
APPS_SCRIPT_TOKEN=<staging public token>
BACKEND_ALLOWED_ORIGINS=<staging HTTPS origin chính xác>
ADMIN_GRAPH_SESSION_ORIGIN=<cùng staging HTTPS origin>
ADMIN_GRAPH_SESSION_ENABLED=true

Không có service token, HMAC key, admin password/hash/secret hoặc Graph credential trên Vercel. Không dùng fallback origin mặc định. Kiểm tra deployment protection, preview aliases và CSP response header trên domain staging; không tắt CSP để vượt test. Nếu chưa có domain HTTPS riêng, dừng.

## Windows staging (chưa chạy)

Tạo checkout riêng, .env mới từ .env.example, điền URL exec và hai token/HMAC staging, tài khoản/plan/group/bucket/assignee test đã xác nhận. BROWSER_SESSION_PATH=config/staging_browser_session.json; PLANNER_SYNC_SERVER_HOST=127.0.0.1; PLANNER_SYNC_SERVER_PORT=18765; PLANNER_SYNC_ALLOWED_ORIGINS=<staging origin>; GRAPH_ADMIN_HEARTBEAT_ENABLED=true; PLANNER_GRAPH_MONITOR_ENABLED=true; PLANNER_QUEUE_ENABLED=true. Không copy browser_session.json, cache, journal hoặc receipt từ production. Kiểm tra thực tế mọi process đã load đúng .env và không có biến môi trường kế thừa production. Không cài Scheduled Task trùng tên. Chạy thủ công từ worktree staging sau khi kiểm tra toàn bộ ID; không sửa/stop listener 8765. Không tạo Microsoft Plan giả định có quyền; nếu chưa có test plan/account thì dừng phần Graph thật.

## Nghiệm thu và rollback

1. Xác minh đọc staging không đọc Form thật; public token không ghi Sheet hoặc claim job.
2. Kiểm tra CSP/SRI header thực; đăng nhập, reload, đóng/mở browser, cookie flags, 2 tab.
3. Kiểm tra Graph heartbeat tới đúng Apps Script staging; sai HMAC/service token không ghi state. Không giả lập HEALTHY bằng sửa property để coi như nghiệm thu thật.
4. Đo Graph Monitor thực, kể cả timeout và lỗi notification, yêu cầu giới hạn 3 phút.
5. Kiểm tra outage/expiry chỉ trên session test; không revoke production account. Kiểm tra renew/lost ACK/logout.
6. Tạo một văn bản fixture được phép trên workbook staging; kiểm tra transfer/queue/Planner test đúng một task, writeback, restore giữ/xóa task. Không dùng task production.
7. Kiểm tra URL cũ của production trước cutover, lập danh sách version/deployment và phương án archive. Không xóa/đổi URL production trong staging.
8. Rollback staging: dừng riêng process staging, tắt staging Vercel proxy, lưu bằng chứng, thu hồi riêng session staging. Không xóa activation marker để mở legacy. Nếu cần phục hồi, dùng version đã kiểm tra tương thích và rotate riêng credential staging.

Các tài nguyên staging chưa được cấp; runbook không phải bằng chứng đã deploy. Không merge main cho đến khi nghiệm thu GD01.6b/c/d. 
