# Operations and Production State

## 1. Mục đích

Tài liệu này vừa là runbook tối thiểu, vừa là nơi ghi nhận trạng thái production đã được người quản trị xác nhận. Không được tự động coi các giá trị mẫu bên dưới là trạng thái thực tế.

## 2. Trạng thái production cần cập nhật

> Người quản trị phải cập nhật phần này sau mỗi lần deploy quan trọng.

### Biên bản nghiệm thu Giai đoạn 3 ngày 25/12/2026

**Trạng thái sau lần triển khai có kiểm soát:** Dừng trước khi hợp nhất PR vì tiến trình nền vẫn không dùng được phiên Microsoft Graph production sau khi đăng nhập lại. Audit P0 và GitHub Security Checks đạt. [PR #25](https://github.com/chatgptsdhas/luatvietnam_vbqppl_web/pull/25) được chuyển về bản nháp. Checkout vận hành, Dashboard production và lịch Scheduled Task chưa được thay đổi.

| Mã | Kết quả | Bằng chứng |
| --- | --- | --- |
| NT01 | Đạt | Bản vá 14 file áp dụng được trên HEAD `578b27f10a503934539350bcb8d689a4a04af4ef`. Checkout vận hành không có thay đổi tracked ngoài HEAD. Đã sao lưu mã nguồn tracked, XML của `HAS_Planner_Sync_Server` và `HAS_VBQPPL_Notification`, log Planner, thông tin phiên bản và checksum. |
| NT02 | Đạt | Audit ngày 25/12/2026 do quản trị viên cung cấp: `ok=true`, `configured=10`, `missing=0`, `invalid=0`. Kết luận “OK: đủ 10/10 Script Properties, cấu hình hợp lệ.” 151 kiểm thử Python, 100 subtest, 79 kiểm thử Node và quét secret đã qua. Production từ chối `transfer_record`, `update_record`, `request_planner_sync_envelope` thiếu admin session với HTTP 401 và từ chối `update_vbqppl_record` qua proxy với HTTP 403. `Security.js` và `WebApp.js` của Apps Script v83 khớp Git HEAD. Luồng ghi có quyền được kiểm thử bằng mô phỏng. |
| NT03 | Không đạt cổng production | Phiên cũ trả `SESSION_EXPIRED`. Đã đăng nhập lại và sau đó đăng nhập sạch bằng Graph Explorer dưới tài khoản `legal@has.edu.vn`. Lượt đăng nhập sạch đã xác minh đúng tài khoản và đọc đúng plan trước khi lưu trực tiếp phiên production. Probe headless độc lập lúc 10:47:56 vẫn trả `SESSION_EXPIRED` (`correlationId=2105f608395442699ce929dc4b4b7193`). Lượt đối chứng dùng riêng file phiên nghiệm thu lúc 10:49:05 cũng trả `SESSION_EXPIRED`, dù phiên đó từng qua hai lượt đọc trong nghiệm thu ngày 25/12. Không dùng file phiên nghiệm thu để ghi đè production. |
| NT04 | Đạt | BurntToast 1.1.0 chạy đúng tài khoản và phiên desktop của Planner Sync Server. Notification Center giữ đúng hai Toast TEST theo mã `GD3NT07c94a-1` và `GD3NT07c94a-2`. |
| NT05 | Đạt | Lượt đầu khỏe khởi tạo trạng thái. Lỗi hết hạn phát một Toast, lỗi lặp không phát thêm, phục hồi phát một Toast, khỏe lặp không phát thêm. |
| NT06 | Đạt | Lỗi thiếu quyền, HTTP 429, Graph 5xx, lỗi kết nối và server cục bộ không phản hồi được mô phỏng. Không thu hồi phiên Microsoft để tạo lỗi. |
| NT07 | Đạt | Dấu vân tay trước và sau của toàn bộ 214 dòng `VBQPPL` khớp, liên kết VB180 vẫn là `rSVT43ZmIkOjUbYbXK4n5MkAI24O`. Nghiệm thu chỉ đọc Graph và Sheets, không gọi thao tác nghiệp vụ ghi. |
| NT08 | Dừng trước hợp nhất | Đã kiểm tra commit `82dea566` và bản vá 14 file trên HEAD. PR #25 tại đầu mã kèm audit `0f22cfc850790a89d6118e1c1598e950a5ea60b6` đã qua [Security Checks](https://github.com/chatgptsdhas/luatvietnam_vbqppl_web/actions/runs/51718819152) và Vercel Preview. GitHub `main` và checkout production vẫn ở `578b27f10a503934539350bcb8d689a4a04af4ef`. Dashboard production khớp byte với mốc này, SHA-256 `6a476173826b4efd93b877aa218a3204b2badce30d74dbcaa929ae185b54fffa`. Planner Sync Server giữ phiên bản `1.1.0-p0`; Apps Script giữ v83. |
| NT09 | Đạt cấu hình, chưa đăng ký | `-WhatIf` và đối tượng Task Scheduler xác nhận chu kỳ `PT30M`, lặp vô hạn, đăng ký ở trạng thái Disabled. Chưa có `HAS_Planner_Graph_Monitor` trong Task Scheduler. |
| NT10 | Chưa thực hiện | `HAS_Planner_Graph_Monitor` chưa được đăng ký hoặc bật nên chưa có lần chạy gần nhất, lần chạy tiếp theo hay kết quả chạy production. Tác vụ `HAS_Planner_Sync_Server` hiện hữu vẫn chạy từ 08:02:02 và không có lịch giờ cố định kế tiếp. |

Bằng chứng cục bộ nằm tại `output/backfill/vbqppl-gd3-acceptance-20261225/`. Bản sao rollback nằm trong thư mục `rollback/` và không chứa file phiên hay `.env`. SHA-256 của gói mã nguồn là `CC75FBD3B57877D53809F0A1448A05FC8079FFDADF24E2DEF7BEFCE4AE44761C`. Trước đợt nghiệm thu, `HAS_Planner_Sync_Server` chạy từ 08:02:02, `LastTaskResult=0x00041301`, không có lịch giờ cố định kế tiếp. Tác vụ thông báo hiện có vẫn dùng cấu hình riêng.

Biện pháp dừng lần này là chuyển PR về bản nháp và giữ `main`, checkout, cờ probe, tiến trình Windows và alias Vercel ở mốc NT08. Không cần hoàn tác code production vì chưa phát hành. Phiên được đăng nhập lại bằng cơ chế hiện hành được giữ nguyên; không thu hồi hoặc phục hồi từ file nghiệm thu. Chỉ tiếp tục sau khi tiến trình headless độc lập dùng chính file phiên production đọc được plan. Nếu cần rollback sau lần phát hành tiếp theo, tắt riêng `HAS_Planner_Graph_Monitor`, tắt cờ probe, khôi phục checkout và Dashboard về mốc NT08, rồi xác nhận lại `/health`.

### Nghiệm thu phục hồi Planner cho VB180 ngày 25/12/2026

- `27/2026/QH16`, ID `VB180`, chuyển từ `VBQPPL_Nhap` dòng 465 vào `VBQPPL` dòng 215 lúc 08:42:19 giờ Việt Nam. `WEBAPP_DEBUG_LOG` dòng 5025–5027 ghi chuyển thành công, xin envelope và đọc bản ghi đích. Log Planner Sync Server xác nhận phiên Graph Explorer hết hạn trước bước Graph và trước khi ghi liên kết. Bản sao log trước xử lý nằm trong `logs/planner_sync_server.incident-VB180.20261225-091402.snapshot.log`, SHA-256 `E42CD6D2C33C71E5917D1B179CD747CB6970077978392CEAD951B792B7F1EF4E`.
- Phiên được xác thực lại bằng Graph Explorer. Dry-run xác nhận VB180 đủ điều kiện theo `PLANNER_CREATE_FROM_DATE=13/05/2026`. Lượt đọc đầy đủ ban đầu có 293 task và không có task khớp. Sau khi tạo, Graph trả `429` trong lượt kiểm tra lại. Task được giữ để đối soát. Lượt kiểm tra hoàn tất đọc 294 task cùng chi tiết, không có `@odata.nextLink` và chỉ tìm thấy task `rSVT43ZmIkOjUbYbXK4n5MkAI24O` khớp VB180.
- `WEBAPP_DEBUG_LOG` dòng 5061–5062 xác nhận đúng một lần `update_vbqppl_record` vào dòng 215 lúc 09:42:38–09:42:39, correlation ID `1f772a29-9923-4237-86d3-0a362b495eb2`. Graph, Sheets và API Dashboard trả cùng Task ID. Trạng thái `Đã tạo task Planner`, bucket `H.A.S – THEO DÕI VÀ THỰC THI VBQPPL`, hai người thực hiện theo cấu hình, checklist `Phân tích sơ bộ`, link văn bản, hạn `30/12/2026` lúc 17:00 giờ Việt Nam và dấu xác nhận ghi ngược đã được kiểm tra.
- Giai đoạn 3 bổ sung giám sát phiên sau nghiệm thu riêng, theo [runbook giám sát Microsoft Graph](../GRAPH_SESSION_MONITORING.md).

### Bảo toàn ID nội bộ và kích hoạt 10 lĩnh vực ngày 22/12/2026

- Apps Script chạy **v83** từ commit `7dc1d7bdd4b984a34ffc20b59e9b7844958b896e` qua [PR #22](https://github.com/chatgptsdhas/luatvietnam_vbqppl_web/pull/22). Đã đọc lại mã triển khai trên đúng Web App URL và xác minh phản hồi `SERVICE_TOKEN_INVALID` khi thiếu service token. Yêu cầu có service token và thiếu số hiệu trả `MISSING_SO_HIEU` trước khi ghi.
- Backend nhận hai tên cột ID hiện có, bảo toàn ID đã cấp khi nhập lại và khi chuyển sang `VBQPPL`, từ chối ID trùng giữa hai văn bản. ID theo thứ tự lượt crawl chỉ xuất hiện trong báo cáo Python. Luồng ghi hằng ngày chỉ bổ sung ô dữ liệu còn trống, hợp nhất ghi chú pháp lý mới và bảo toàn ghi chú hoãn ghi ngược.
- Chỉ bổ sung Thương mại - Quảng cáo, Field ID 51, bằng commit `49153700067ccdc4dfd205e8e486e4c86296c749` qua [PR #23](https://github.com/chatgptsdhas/luatvietnam_vbqppl_web/pull/23). Commit checkout dùng để nghiệm thu 10 lĩnh vực là `5d3c0a35a7ecc28fd4f335a4818ed26f2be0b0f3`.
- Sau khi hợp nhất cả hai PR, Python đạt 135/135 và Node đạt 79/79. Dry-run 07–09 thu được 63 văn bản. Mô phỏng trên snapshot production bảo toàn 26 cột của 16 bản ghi, gồm `176/2026/TT-BTC` giữ `VB174` và `436/2026/NĐ-CP` giữ `VB175`.
- Lần chạy production 14:47–14:59 giờ Việt Nam hoàn tất cả 07–09 và đạt kiểm định. Trong 63 ứng viên có 4 dòng mới, 3 lượt gặp lại hồ sơ đã nhập và 56 lượt bỏ qua vì dòng được bảo vệ. Đối chiếu sau chạy xác nhận cả 16 hồ sơ cũ giữ nguyên toàn bộ 26 cột, `VBQPPL` và `VBQPPL_HetHieuLuc` giữ nguyên dữ liệu. Bước 09 ghi cảnh báo về quan hệ pháp lý chưa có trong danh mục ở 6 văn bản.
- Nghị định `444/2026/NĐ-CP` (LuatVietnam `461638`) có một bản ghi ở `VBQPPL_Nhap`, dòng 484, trạng thái `Chờ kiểm tra`, hiệu lực 01/02/2027. ID nội bộ để trống theo luồng ghi hằng ngày. Bằng chứng đối chiếu nằm tại `output/backfill/id-preservation-live-after-verification.json`.
- Tác vụ `VBQPPL_ThuongMai_Weekly_ReadOnly` tiếp tục quét trượt 90 ngày cho Field ID 51 lúc **08:00 thứ Bảy** giờ Việt Nam ở chế độ chỉ đọc.
- Khi cần rollback, tạm dừng ghi tự động trước khi trỏ deployment về **v82**. Xác minh lại phiên bản, đưa phạm vi về 9 lĩnh vực và chạy dry-run trên dữ liệu mới trước khi bật lại ghi. Bản nguồn v82 và cấu hình deployment gốc lưu ở `output/backfill/id-preservation-apps-script-release/`. Giữ các bản ghi Google Sheets đã nhập hợp lệ.

### Mốc nghiệm thu ghi ngược trước khi kích hoạt 10 lĩnh vực ngày 22/12/2026

- Backend đang chạy Apps Script **v82**, mã `15b13d50a6aee162df5224abf173b4dc75f36377`, đã hợp nhất qua [PR #20](https://github.com/chatgptsdhas/luatvietnam_vbqppl_web/pull/20). Checkout vận hành đã nhận merge commit `108231c54fdfc8c03efa2a195c3bd3835992e1d1`. Giữ deployment và Web App URL hiện hành. Bản nguồn trước deploy và thông số rollback **v81** lưu tại `output/backfill/official-apps-script-release/` trên máy vận hành.
- Đã đối chiếu mã WebApp trong deployment v82 với commit đã duyệt. Yêu cầu `import_vbqppl_nhap` chỉ có token công khai bị trả `SERVICE_TOKEN_INVALID`. Yêu cầu với service token hợp lệ nhưng thiếu số hiệu trả `skipped / MISSING_SO_HIEU`. Luồng ghi ngược hoãn các dòng đích đã kiểm tra, không rõ trạng thái hoặc không thỏa điều kiện của ô, rồi ghi lý do vào ghi chú của dòng nguồn.
- Sáu bản ghi mới đều ở `VBQPPL_Nhap`, trạng thái `Chờ kiểm tra`. `384/2026/NĐ-CP` (`VB187`, dòng 475) là ca thử. Dòng 169 của `75/2025/QH15` đã kiểm tra và dòng 314 của `36/2005/QH11` giữ nguyên; cả hai quan hệ hoãn có ghi chú. Sau đó thêm các dòng 476–480 theo thứ tự `436/2026/NĐ-CP` (`VB175`), `71/2026/TT-BCT` (`VB179`), `56/2026/TT-NHNN` (`VB184`), `390/2026/NĐ-CP` (`VB185`), `374/2026/NĐ-CP` (`VB189`). Đối chiếu cuối xác nhận đúng 16 định danh và 10 dòng đã import trước đó giữ nguyên toàn bộ 26 cột.
- Pipeline định kỳ vẫn dùng **9 lĩnh vực**. Bước 07 chỉ đọc với 9 lĩnh vực trả 60 ứng viên, không trùng 16 văn bản. Bản vá thêm Field ID 51 ở commit `49153700067ccdc4dfd205e8e486e4c86296c749` vẫn nằm trên nhánh hotfix. Dry-run 07–09 trong checkout cô lập với 10 lĩnh vực xử lý 64 ứng viên, không có lỗi nghiêm trọng và không gọi Apps Script. Mô phỏng phát lại bằng backend đang triển khai cho thấy hai hồ sơ chờ kiểm tra `176/2026/TT-BTC` và `436/2026/NĐ-CP` sẽ bị xóa giá trị cột `ID Văn bản` (`VB174` và `VB175`) và thay ghi chú. Chưa hợp nhất hoặc kích hoạt bản vá 10 lĩnh vực. Trước khi bật, phải kiểm thử lại việc bảo toàn ID và ghi chú khi đầu vào bước 08 gặp bản ghi đã tồn tại.
- `VBQPPL_ThuongMai_Weekly_ReadOnly` đã đăng ký, trạng thái `Ready`, lần chạy đầu **08:00 thứ Bảy 26/12/2026** giờ Việt Nam. Ca thử bằng cùng tài khoản chạy tác vụ trả mã `0`. Tác vụ đọc export bảng tính mới, quét trượt 90 ngày Field ID 51 và lưu riêng các danh sách thiếu và cần kiểm tra. Tác vụ kiểm tra lịch sản xuất, trạng thái task và lock trước khi chạy. Ca thử thấy 29 ứng viên, một văn bản thiếu (`444/2026/NĐ-CP`) và 16 văn bản cần kiểm tra. Không tự import từ tác vụ tuần.
- Giữ các file cấu hình, launcher, trình đọc inventory và checkout đọc nguồn trong `output/backfill/` trên máy vận hành vì tác vụ Windows tham chiếu các đường dẫn đó. Biên nhận đăng ký, kết quả kiểm thử pipeline và báo cáo đối chiếu nằm cùng thư mục. Nếu cần rollback backend, trỏ đúng deployment về v81 và đọc lại phiên bản. Giữ nguyên các dòng Google Sheets đã import hợp lệ.

### Mốc vận hành đã ghi nhận ngày 10/10/2026

- Ngày xác nhận: `10/10/2026`
- Repository: `chatgptsdhas/luatvietnam_vbqppl_web`
- Production branch: `main`
- Apps Script code đang deploy: `1554ff2abd375706ac9e5aa7a1eb028783f0961a`
- Apps Script không thay đổi trong PR `#10` và không deploy lại cho release này.
- Apps Script deployment ID/version: deployment đã được cập nhật sau `clasp push` ngày `09/10/2026`; số deployment version chưa được ghi nhận.
- Dashboard production URL: `https://tracuuphaply.vercel.app`
- Dashboard commit đang deploy: `13c957c4255520bc162fa2977cc6b8f534f17f96`
- Local repository `main` trên máy vận hành đã được cập nhật tới: `13c957c4255520bc162fa2977cc6b8f534f17f96`
- Máy chạy Planner Sync Server: `KHÔNG GHI THÔNG TIN NHẠY CẢM TRONG GIT`
- Scheduled Task: `HAS_Planner_Sync_Server`
- Health check gần nhất: `CHƯA XÁC NHẬN`
- P0 Script Properties audit: `CHƯA XÁC NHẬN`
- Microsoft Graph session: `CHỈ GHI TRẠNG THÁI, KHÔNG GHI TOKEN/SESSION`

### Xác nhận hotfix Planner UTF-8 HMAC

- PR: `#9` — `fix: support UTF-8 Planner envelope hashing`.
- Hotfix commit: `44e6214c37dac7ce65b302a173036303ec8a7c1a`; merge commit trên `main`: `1554ff2abd375706ac9e5aa7a1eb028783f0961a`.
- Smoke test ASCII: **PASS** — row `189`, `14/2026/TT-BNV`, `dry_run: true`, HTTP `200`, `Planner sync completed.`, `summary.ok: true`.
- Smoke test Unicode HMAC: **PASS** — envelope `288/2026/NĐ-CP` trả HTTP `200`, không còn `SIGNATURE_INVALID`. `summary.ok: false` chỉ vì không có bản ghi tương ứng trong VBQPPL, không phải lỗi HMAC.
- Smoke test Unicode body với bản ghi thật: **PASS** — source `dashboard-kiểm-thử-UTF8`, row `189`, `14/2026/TT-BNV`, `dry_run: true`, HTTP `200`, `summary.ok: true`.
- Live candidate check: `PENDING_TOTAL: 199`, `MISSING_REQUIRED: 22`, `DUPLICATE_IN_VBQPPL: 178`, `READY_FOR_TRANSFER: 0`.
- Live E2E chưa chạy vì không có record tự nhiên đủ điều kiện (`READY_FOR_TRANSFER = 0`). Đây không phải failure; kiểm thử được defer tới lần chuyển văn bản đủ điều kiện tiếp theo. Không tạo dữ liệu giả trên Production.

### Xác nhận release trạng thái Planner task đã xóa

- PR: `#10` — `fix: handle deleted Planner task state`.
- Feature commit: `02eb3e54f1487e04487da479ef513cb96d17e0b9`.
- Merge commit trên `main`: `13c957c4255520bc162fa2977cc6b8f534f17f96`.
- GitHub Security Checks: **PASS**.
- Python regression tests: `74 passed, 49 subtests passed`.
- Node/static suites trước merge: `27/27 PASS`; `20/20 PASS`.
- `git diff --check`: **PASS**.

Khi Microsoft Graph trả `404` cho Planner task, release cập nhật `Planner Sync Status = Đã xóa task Planner`, cập nhật `Planner Last Sync`, và clear `Current PIC`, `Current Checkpoint`, `Next Response Due`.

Với record lịch sử đã có `Planner Sync Status = Đã xóa task Planner` nhưng còn workflow stale, self-heal không gọi Microsoft Graph. Self-heal giữ `Planner Task ID`, `Planner Plan ID`, `Planner Bucket ID`, `Planner Bucket Name`, `Planner Task URL`, `Planner Last Sync`, và chỉ clear ba workflow fields hiện hành.

Dashboard không coi deleted Planner task là active: không tạo link tới task đã xóa, không hiển thị PIC/checkpoint/hạn cũ, restore không yêu cầu hoặc gọi xóa lại task đã biết là deleted, và workload/overdue không tính task deleted.

#### Production self-heal

Đã xử lý có kiểm soát:

- Row `176` — Số hiệu `38/2026/TT-BGDĐT`; Planner Task ID `SeuF5plrN0m_5B0T9_zMOckAFJAG`; Planner Last Sync giữ nguyên `2026-06-11T02:06:03.000Z`.
- Row `186` — Số hiệu `360/2026/NĐ-CP`; Planner Task ID `TNTgs6ILAkOoRuNSn2_QXckAEEs-`; Planner Last Sync giữ nguyên `2026-10-09T08:12:39.000Z`.

Sau self-heal, cả hai row có `Current PIC = ""`, `Current Checkpoint = ""`, `Next Response Due = ""`.

Trong lúc cleanup row `186`, client Python nhận response không phải JSON sau khi request đã được xử lý. Đọc lại dữ liệu sau đó xác nhận row đã cập nhật thành công; không thực hiện write lại.

#### Post-cleanup verification

Dry-run cuối sau self-heal:

- `ok = true`
- `dry_run = true`
- `total_records = 189`
- `records_to_process = 12`
- `skipped_records = 177`
- `deleted_cleanup_candidates = 0`
- `deleted_cleanup_to_process = 0`
- `deleted_cleanup_updated = 0`
- `deleted_cleanup_failed = 0`
- `updated_records = 0`
- `failed_records = 0`

Kết luận: self-heal đã idempotent; không còn deleted record cần cleanup tại thời điểm kiểm tra.

#### Dashboard Production deploy

- Vercel deployment cho merge commit `13c957c4255520bc162fa2977cc6b8f534f17f96` có status **SUCCESS**.
- Production URL: `https://tracuuphaply.vercel.app`.
- Smoke verification: HTTP status `200`; production HTML có `function isDeletedPlannerTaskStatus(status)`.

Xác nhận production alias đã nhận Dashboard của PR `#10`.

#### Deployment impact

- Apps Script deploy: **KHÔNG CẦN** cho release `#10`.
- `planner_sync_server.py` restart: **KHÔNG CẦN** cho release `#10`.
- Dashboard đã được Vercel deploy thành công qua Git integration.

## 3. Cấu hình bắt buộc

### Python và Planner Sync Server (`.env` cục bộ)

- `APPS_SCRIPT_WEBAPP_URL`
- `APPS_SCRIPT_TOKEN`
- `APPS_SCRIPT_SERVICE_TOKEN`
- `PLANNER_SYNC_SHARED_SECRET`
- `PLANNER_SYNC_ALLOWED_ORIGINS`
- `PLANNER_SYNC_REQUEST_TTL_SECONDS`
- `PLANNER_SYNC_MAX_BODY_BYTES`
- các ID Planner và cấu hình Microsoft cần thiết

Không ghi giá trị thật vào Git, ChatGPT Project, tài liệu hoặc log.

### Apps Script Properties

- `APPS_SCRIPT_TOKEN`
- `APPS_SCRIPT_SERVICE_TOKEN`
- `ADMIN_PASSWORD_SALT`
- `ADMIN_PASSWORD_HASH`
- `ADMIN_PASSWORD_ITERATIONS`
- `ADMIN_SESSION_SECRET`
- `ADMIN_SESSION_TTL_SECONDS`
- `PLANNER_SYNC_SHARED_SECRET`
- `PLANNER_SYNC_REQUEST_TTL_SECONDS`
- `WEBAPP_LOG_VERBOSE_DEBUG`

Trước deploy phải chạy thủ công:

1. `installP0ScriptPropertyDefaults()` nếu cần.
2. Nhập các secret bắt buộc.
3. `auditP0ScriptProperties()`.
4. Chỉ tiếp tục khi audit báo hợp lệ.

## 4. Deploy Apps Script

1. Kiểm tra branch và commit dự kiến deploy.
2. Chạy test/CI.
3. Từ thư mục `apps_script/`, chạy `clasp push`.
4. Xác nhận `WebApp.js`, `Security.js` và manifest được đồng bộ.
5. Tạo New version trong deployment hiện tại để giữ Web App URL nếu phù hợp.
6. Chạy smoke test đọc dữ liệu, đăng nhập admin, cập nhật và chuyển bản ghi.
7. Cập nhật commit/version trong mục trạng thái production.

## 5. Deploy Dashboard

1. Xác nhận Web App URL và public project token phù hợp.
2. Deploy theo quy trình Vercel đang áp dụng.
3. Kiểm tra các trang đọc dữ liệu.
4. Kiểm tra đăng nhập/đăng xuất admin.
5. Kiểm tra response `ADMIN_SESSION_REQUIRED` khi session hết hạn.
6. Kiểm tra luồng tạo/xóa Planner Task trên máy có local server.
7. Ghi nhận commit đã deploy.

## 6. Planner Sync Server

Mặc định:

- Host: `127.0.0.1`
- Port: `8765`
- Health endpoint: `http://127.0.0.1:8765/health`

Sau khi đổi code hoặc `.env`, phải restart tiến trình/Scheduled Task để nạp lại cấu hình.

Kiểm tra:

```powershell
Invoke-RestMethod http://127.0.0.1:8765/health
Get-ScheduledTask -TaskName 'HAS_Planner_Sync_Server' | Get-ScheduledTaskInfo
Get-Process pythonw -ErrorAction SilentlyContinue
```

Không expose cổng 8765 ra Internet.

## 7. Smoke test tối thiểu

- [ ] `get_pending_records` đọc được dữ liệu.
- [ ] Public token không gọi được action service/admin.
- [ ] Admin đăng nhập và nhận session hợp lệ.
- [ ] Request ghi thiếu admin session bị từ chối.
- [ ] Python service action thiếu/sai service token bị từ chối.
- [ ] Chuyển một bản ghi thử nghiệm thành công.
- [ ] Không tạo trùng Planner Task.
- [ ] Planner Task ID được ghi ngược.
- [ ] Local server từ chối signature sai/replay.
- [ ] Response lỗi có correlation ID và không lộ stack trace.
- [ ] Log không chứa secret.

## 8. Monitoring

Theo dõi tối thiểu:

- GitHub Actions;
- Apps Script executions;
- `WEBAPP_DEBUG_LOG` theo correlation ID;
- Planner Sync Server log;
- health endpoint;
- LastTaskResult của Scheduled Task;
- bản ghi thiếu `Planner Task ID` nhưng đã báo tạo task;
- lỗi service token, admin session, HMAC hoặc replay;
- thời hạn phiên Microsoft.

## 9. Rollback

Rollback phải xác định riêng cho:

- Git commit;
- Apps Script deployment version;
- Vercel deployment;
- `.env`/Script Properties;
- migration dữ liệu;
- Scheduled Task/server process.

Không rollback code nếu dữ liệu đã migration mà chưa có phương án tương thích ngược.

## 10. Xử lý sự cố bảo mật

Tuân thủ `SECURITY.md`:

1. Ngừng dùng credential nghi bị lộ.
2. Xác định phạm vi.
3. Rotate đúng nơi cấu hình.
4. Restart thành phần đọc secret lúc khởi động.
5. Không chỉ xóa log/commit và tiếp tục dùng credential cũ.
6. Ghi nhận sự cố nhưng không ghi secret thật.
