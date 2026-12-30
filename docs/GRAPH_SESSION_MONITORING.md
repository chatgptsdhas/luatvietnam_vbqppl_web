# Giai đoạn 3 – Giám sát phiên Microsoft Graph của VBQPPL

## Hiện trạng kiểm tra ngày 25/12/2026

- Máy vận hành dùng `HAS_Planner_Sync_Server` dưới tài khoản Windows tương tác. Task đang `Running`, `LastTaskResult=0x00041301`. `GET /health` trả `ok=true`, phiên bản `1.1.0-p0`. Đây là kiểm tra tiến trình HTTP.
- `get_token_browser.py` lấy token ủy quyền từ Graph Explorer và tái sử dụng cache trong bộ nhớ khi access token còn hơn 5 phút. Playwright nạp trạng thái trình duyệt để MSAL có thể làm mới phiên trong nền. Việc còn file phiên hoặc còn thời hạn access token chưa chứng minh có quyền đọc plan. Lỗi VB180 đã tái hiện trường hợp health còn tốt nhưng lấy token trong nền thất bại.
- Bản cũ lưu lại file trạng thái cả khi không lấy được token. Tiến trình đồng bộ, phiên đăng nhập tay và các lệnh Planner khác có thể cùng ghi file. Cache trong bộ nhớ cũng có thể giữ token từ bản lưu phiên trước khi quản trị viên đăng nhập lại.
- `HAS_VBQPPL_Notification` đang `Ready`, lần chạy gần nhất có mã `0`. Tác vụ thông báo hằng ngày dùng BurntToast 1.1.0 trong phiên desktop và đọc kết quả pipeline cục bộ. Tác vụ Graph dùng cùng module PowerShell và giao diện thông báo Windows với file trạng thái riêng. `Auto_CapNhat_LuatVietNam` và `VBQPPL_ThuongMai_Weekly_ReadOnly` nằm ngoài luồng này.
- Bằng chứng phục hồi VB180 nằm trong [tài liệu trạng thái vận hành](chatgpt-project/05_OPERATIONS_AND_PRODUCTION_STATE.md).

## Thiết kế

`HAS_Planner_Graph_Monitor` dự kiến chạy khi đăng nhập Windows và lặp 30 phút/lần trong phiên tương tác. Nó kiểm tra `/health`, rồi dùng một yêu cầu `POST /graph-session-status` qua loopback. Endpoint mới mặc định tắt, yêu cầu HMAC P0 và chống phát lại như các endpoint cục bộ khác. Endpoint từ chối trình duyệt gửi `Origin`. Apps Script và Vercel không cấp envelope cho endpoint này.

Probe dùng cùng tiến trình, provider, file phiên và cache với luồng đồng bộ. Nó gọi `GET /v1.0/planner/plans/{plan-id}` và kiểm tra đúng plan ID trong phản hồi. Probe chỉ trả trạng thái chuẩn hóa và correlation ID. Graph không nhận yêu cầu tạo, sửa hoặc xóa task. Mỗi lượt chỉ gọi một lần đọc plan sau khi có token. Khi bị giới hạn tần suất, kết quả được ghi nhận cho lượt hiện tại. [Microsoft Graph – đọc Planner plan](https://learn.microsoft.com/en-us/graph/api/plannerplan-get?view=graph-rest-1.0) · [Microsoft Graph – giới hạn tần suất](https://learn.microsoft.com/en-us/graph/throttling)

Trạng thái khỏe xác nhận phiên sử dụng được cho phép đọc plan. Quyền tạo task vẫn do Graph kiểm tra ở luồng đồng bộ nghiệp vụ.

| Trạng thái | Nguồn kiểm tra |
| --- | --- |
| `HEALTHY` | Có token và Graph trả đúng plan đã cấu hình |
| `SESSION_EXPIRED` | Không lấy được token từ phiên đã lưu hoặc Graph từ chối token với HTTP 401 |
| `PERMISSION_DENIED` | Microsoft trả HTTP 403 |
| `RATE_LIMITED` | Microsoft trả HTTP 429 |
| `NETWORK_ERROR` | Lỗi kết nối hoặc hết thời gian khi đọc Microsoft |
| `GRAPH_SERVER_ERROR` | Microsoft trả HTTP 5xx |
| `PLAN_UNAVAILABLE`, `AUTH_PROVIDER_ERROR` | Không xác minh được plan hoặc cơ chế lưu và lấy phiên lỗi |
| `LOCAL_SERVER_DOWN` | `/health` không phản hồi hợp lệ |
| `LOCAL_PROBE_UNAVAILABLE`, `LOCAL_PROBE_ERROR` | Endpoint kiểm tra bị tắt, chữ ký không được chấp nhận, hoặc probe gặp lỗi cục bộ |
| `SESSION_BUSY` | Một tiến trình khác đang giữ khóa làm mới phiên. Lượt này giữ nguyên trạng thái cảnh báo |

Mặc định tiến trình nền dùng Playwright headless. GD01.6b bổ sung tùy chọn `PLANNER_GRAPH_AUTO_BROWSER_MODE=headed_auto` riêng cho primary Planner account, chỉ bật sau nghiệm thu. Chế độ này khác đăng nhập có tương tác bằng `BROWSER_HEADLESS=false`: chỉ khôi phục trạng thái đã lưu, tự chạy GET /me, không tự đăng nhập/consent, không đổi epoch nếu phiên vẫn hợp lệ, chặn Graph write và chỉ lưu trạng thái sau khi xác minh tài khoản/plan. Cửa sổ Chromium có thể xuất hiện trong phiên desktop. Không đổi mặc định, không dùng cho tài khoản thông báo khác. Nếu không xác minh được thì fail closed. Lần nạp và lưu trạng thái dùng khóa hệ điều hành trên file bên cạnh file phiên. Lưu file bằng thay thế nguyên tử sau khi lấy token thành công. Khi file phiên thay đổi, cache cũ bị loại ở lần đọc tiếp theo. Probe nhận `401` sẽ loại token vừa bị từ chối khỏi cache để lần kiểm tra sau thử lấy lại phiên.

PowerShell gọi BurntToast để gửi thông báo, độc lập với phiên Graph. Trạng thái lần gần nhất nằm trong `logs/planner_graph_monitor_state.json`; dữ liệu gồm mã trạng thái và thời điểm thay đổi. Lần kiểm tra khỏe đầu tiên chỉ tạo mốc. Lỗi đầu tiên, chuyển loại lỗi hoặc phục hồi sẽ phát thông báo. Trạng thái lặp và phiên đang được tiến trình khác làm mới không phát thông báo. Trạng thái được ghi trước khi yêu cầu Windows hiển thị để tránh gửi lặp nếu tác vụ khởi động lại. Nếu BurntToast báo lỗi, Scheduled Task trả mã lỗi để quản trị viên kiểm tra. Tác vụ không gửi lại cùng trạng thái.

Khi Dashboard nhận kết quả có kiểu lỗi hết hạn xác thực trước bước tạo task, Dashboard hiển thị “Văn bản đã được chuyển thành công. Chưa tạo được nhiệm vụ Planner do phiên kết nối Microsoft hết hạn.” Các lỗi khác dùng thông báo cố định phù hợp với luồng đồng bộ. Các bước ký envelope, phân quyền Apps Script và xử lý task thông thường giữ nguyên cơ chế hiện hành.

## Phạm vi thay đổi

| File | Thay đổi |
| --- | --- |
| `get_token_browser.py`, `local_runtime_files.py`, `.gitignore` | Phân loại lỗi xác thực, khóa file phiên, lưu nguyên tử, vô hiệu cache khi phiên đổi, bỏ qua file tạm trong Git |
| `planner_graph_monitor.py`, `planner_sync_server.py`, `.env.example` | Probe đọc plan và trạng thái cục bộ. Endpoint có cờ bật riêng, dùng ranh giới P0 |
| `run_planner_graph_monitor.ps1`, `install_planner_graph_monitor_task.ps1` | Gọi BurntToast, lên lịch 30 phút và chỉ đăng ký tác vụ ở trạng thái tắt |
| `ms_planner.py`, `11_sync_webapp_to_planner.py`, `Dashboard/index.html` | Truyền lỗi hết hạn có kiểu và hiển thị nội dung tiếng Việt an toàn |
| `tests/test_planner_graph_monitor.py`, bộ tài liệu vận hành | Kiểm thử và hướng dẫn triển khai, phục hồi, rollback |

## Kiểm thử nghiệm thu

Kết quả trên checkout ứng viên là 151 kiểm thử Python, 100 subtest, 59 kiểm thử ranh giới Web App và 20 kiểm thử quản lý Script Properties đạt.

- Kiểm thử Graph là mô phỏng. Bao phủ phiên hợp lệ, hết hạn, khóa bận, lỗi kết nối, HTTP 401, 403, 429, 5xx, plan sai và phiên khôi phục. Kiểm thử sử dụng HTTP loopback thật với server ứng viên ở cổng thử nghiệm. Xác nhận `/health` hoạt động độc lập và probe từ chối yêu cầu thiếu chữ ký, yêu cầu từ trình duyệt và trường hợp tính năng chưa bật.
- Kiểm thử Windows dùng PowerShell thật và thay lệnh BurntToast bằng lệnh giả. Bao phủ một cảnh báo khi chuyển sang hết hạn, không lặp khi trạng thái giữ nguyên, và một thông báo khi phục hồi. Script đăng ký đã được chạy với `-WhatIf`. Toast trên desktop và vòng đời của task 30 phút được xác nhận ở bước nghiệm thu trên máy đích.
- Kiểm thử Dashboard xác nhận nguyên văn thông báo, không dùng lỗi thô và vẫn hiển thị thành công khi điều kiện tạo task thỏa mãn. Các bài kiểm thử đồng bộ Planner và P0 chạy lại. Kiểm tra probe chỉ gọi GET đúng plan, lỗi phiên trước tạo không gọi Graph ghi hoặc ghi Sheets.

## Triển khai sau khi duyệt

1. Nghiệm thu đúng bộ mã ứng viên trong checkout riêng. Mô phỏng lỗi cùng phục hồi ở cổng thử, kiểm tra trạng thái và thông báo Windows với phiên desktop. Chuẩn bị commit đã duyệt và lưu thông tin phiên bản Dashboard Vercel đang chạy để rollback. Lưu log Planner Sync Server trước khi restart.
2. Đưa bản đã duyệt vào checkout vận hành. Giữ deployment Apps Script và cấu hình P0. Đặt `PLANNER_GRAPH_MONITOR_ENABLED=true` trên máy vận hành và restart riêng `HAS_Planner_Sync_Server` để tiến trình nạp code cùng cấu hình. Dashboard phát hành sau khi server đã hiểu mã lỗi mới.
3. Chạy kiểm tra chỉ đọc từ Windows PowerShell với Python của tiến trình vận hành. `-CheckOnly` bỏ qua lưu trạng thái cảnh báo và không gửi toast.

   ```powershell
   .\run_planner_graph_monitor.ps1 -PythonExe $PythonExe -CheckOnly
   .\install_planner_graph_monitor_task.ps1 -PythonExe $PythonExe -WhatIf
   ```

4. Sau khi phép đọc đúng plan thành công và desktop nhận được Toast thử từ module thông báo Windows, chạy installer bỏ `-WhatIf`. Kiểm tra chính xác `HAS_Planner_Graph_Monitor` đang `Disabled`, cấu hình 30 phút và chạy dưới tài khoản desktop hiện tại. Sau phê duyệt kích hoạt, dùng `Enable-ScheduledTask -TaskName 'HAS_Planner_Graph_Monitor'`. Kiểm tra `LastRunTime`, `LastTaskResult`, trạng thái probe và `logs/planner_graph_monitor_state.json` qua ít nhất hai lần chạy. Không chờ kiểm thử bằng cách tạo văn bản hoặc task giả trên production.

### Khi phiên cần đăng nhập lại

Chạy CLI dưới tài khoản vận hành trong phiên desktop. Đăng nhập Microsoft Graph Explorer, hoàn tất MFA nếu có và chạy truy vấn GET plan đã cấu hình. CLI lưu lại phiên theo cơ chế hiện hành. Dùng `-CheckOnly` để xác nhận Graph đọc được plan, rồi quan sát thông báo phục hồi ở lượt giám sát kế tiếp.

```powershell
$previousHeadless = $env:BROWSER_HEADLESS
try {
    $env:BROWSER_HEADLESS = 'false'
    & $PythonExe -B .\get_token_browser.py
} finally {
    $env:BROWSER_HEADLESS = $previousHeadless
}
.\run_planner_graph_monitor.ps1 -PythonExe $PythonExe -CheckOnly
```

### Rollback

Tắt `HAS_Planner_Graph_Monitor` và đặt `PLANNER_GRAPH_MONITOR_ENABLED=false`. Nếu cần quay về bản trước, lưu log, chuyển checkout về bản vận hành trước đó, restart riêng Planner Sync Server và chạy lại `/health`. Khôi phục bản Dashboard Vercel trước đó nếu đã phát hành. Giữ file trạng thái giám sát, file phiên và liên kết Planner đã ghi. Tác vụ thông báo hằng ngày và Apps Script tiếp tục dùng cấu hình đang có.

## GD01.6b INT07 — ứng viên hotfix (30/12/2026)

Bằng chứng do người vận hành cung cấp trên staging: headless mặc định và New Headless đều không xác minh được phiên đã lưu; Chromium headed tự chạy GET /me xác minh đúng account/plan. Scheduled Task riêng với LogonType Interactive, RunLevel Limited đã đạt HEALTHY, LastTaskResult=0, thời gian 34,57 giây. Đây là nghiệm thu phương án, chưa phải nghiệm thu mã tích hợp. Không đổi ba task production.

Hotfix giữ mặc định `headless`; cấu hình `PLANNER_GRAPH_AUTO_BROWSER_MODE=headed_auto` chỉ cho primary account trong môi trường staging. Không tự fallback, không tự nhập mật khẩu, không cấp HEALTHY từ việc có file phiên hoặc từ UI. Access token bị Graph từ chối vẫn chưa đủ căn cứ coi SSO hết hạn. Nghiệm thu lại khởi động lạnh ở chế độ unattended, heartbeat thực <= 180 giây, giữ nguyên epoch/cookie khi phiên còn hợp lệ, lặp lại qua Scheduler và xác minh khi access token cũ đã hết hạn. Chưa xác minh desktop bị khóa hoặc người dùng đã sign out Windows; không khẳng định chạy khi không có phiên desktop. Không triển khai production trước CI và nghiệm thu thực tế. Rollback staging: tắt riêng tiến trình staging, bỏ cờ mới hoặc đặt headless; giữ file phiên/journal, không xóa activation marker.
