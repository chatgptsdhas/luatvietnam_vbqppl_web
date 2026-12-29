/*******************************************************
 * WEB APP IMPORT VBQPPL_NHAP (FULL MERGED) + DASHBOARD API
 * - Hỗ trợ options.relationship_value_mode: so_hieu | id_van_ban
 * - Tích hợp API duyệt văn bản: get_pending_records, transfer_record, update_record
 * - Tích hợp API quản lý luồng phụ: get_irrelevant_records, get_expired_records
 *******************************************************/
// test from VS Code/
const WEBAPP_CONFIG = {
  SHEET_VBQPPL: 'VBQPPL',
  SHEET_NHAP: 'VBQPPL_Nhap',
  SHEET_LOG: 'WEBAPP_DEBUG_LOG',
  // "Văn bản đến": spreadsheet phản hồi Google Form riêng, khác với spreadsheet chứa VBQPPL/VBQPPL_Nhap.
  INCOMING_FORM_SPREADSHEET_ID: '1Xw_T7-nslRjGUoUVHaVr9jtvhxOYhJc-9T7isGtNwWk',
  INCOMING_FORM_SHEET_NAME: 'Form',
  COL_ID: 'ID VĂN BẢN',
  COL_SO_HIEU: 'Số hiệu',
  TOKEN_PROPERTY_NAME: 'APPS_SCRIPT_TOKEN',
  MAX_LOG_JSON_LEN: 20000, 
  REQUIRED_FOR_TRANSFER: ['Lĩnh vực', 'Mức độ tác động', 'Loại văn bản', 'Tên văn bản', 'Số hiệu', 'Link Văn bản', 'Bộ phận chủ trì']
};

const MANUAL_PROTECTED_COLUMNS = [
  'ID VĂN BẢN', 'Lĩnh vực', 'Chủ đề', 'Mục',
  'Mức độ tác động', 'Bộ phận chủ trì', 'Trạng thái duyệt'
];
const STATUS_KHONG_LIEN_QUAN = 'Không liên quan';
const STATUS_CHO_KIEM_TRA = 'Chờ kiểm tra';
const COL_TRANG_THAI_DUYET = 'Trạng thái duyệt';
const COL_NGAY_CHUYEN_TRANG_THAI = 'Ngày chuyển trạng thái';
const COL_RELATIONSHIP_NOTE = 'Ghi chú quan hệ pháp lý';
const IRRELEVANT_RETENTION_DAYS = 90;
/** =========================
 * SECURITY / TOKEN 
 * ========================= */
function setupWebAppToken(tokenInput) {
  // P0: KHÔNG còn token mặc định — phải truyền token thật (sinh bằng scripts/generate_p0_secrets.py).
  const token = String(tokenInput || '').trim();
  if (!token) throw new Error('Token rỗng. Hãy truyền token vào setupWebAppToken(token) — không còn giá trị mặc định vì lý do bảo mật, xem SECURITY.md.');
  PropertiesService.getScriptProperties().setProperty(WEBAPP_CONFIG.TOKEN_PROPERTY_NAME, token);
  return { ok: true, message: 'Đã lưu token vào Script Properties.' };
}

function clearWebAppToken() {
  PropertiesService.getScriptProperties().deleteProperty(WEBAPP_CONFIG.TOKEN_PROPERTY_NAME);
  return { ok: true, message: 'Đã xoá token.' };
}

function validateToken_(inputToken) {
  const savedToken = PropertiesService.getScriptProperties().getProperty(WEBAPP_CONFIG.TOKEN_PROPERTY_NAME);
  if (!savedToken) throw new Error('Apps Script chưa thiết lập APPS_SCRIPT_TOKEN.');
  if (!inputToken || inputToken !== savedToken) throw new Error('Token không hợp lệ.');
}

/** =========================
 * LOGGING
 * ========================= */

// Correlation ID của request hiện tại (đặt bởi doPost) — jsonResponse_ và appendDebugLog_
// dùng chung để mọi response/log của cùng 1 request có thể truy vết bằng cùng 1 ID.
let CURRENT_CORRELATION_ID_ = '';

/**
 * P0: mọi dữ liệu ghi log đều được redact qua Security.redactSensitiveData_ trước khi
 * stringify (không ghi password/token/session/secret...), và lỗi ghi log không bao giờ
 * làm hỏng request nghiệp vụ đang xử lý.
 */
function appendDebugLog_(stage, data) {
  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    let sheet = ss.getSheetByName(WEBAPP_CONFIG.SHEET_LOG);
    if (!sheet) {
      sheet = ss.insertSheet(WEBAPP_CONFIG.SHEET_LOG);
      sheet.appendRow(['Thời gian', 'Stage', 'Số hiệu', 'Tên văn bản', 'Loại văn bản', 'Data JSON']);
    }

    const rawData = data || {};
    const payload = rawData.payload || {};
    const timeText = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), 'dd/MM/yyyy HH:mm:ss');

    const dataWithCorrelation = Object.assign({}, rawData);
    if (CURRENT_CORRELATION_ID_ && dataWithCorrelation.correlationId === undefined) {
      dataWithCorrelation.correlationId = CURRENT_CORRELATION_ID_;
    }
    const sanitized = redactSensitiveData_(dataWithCorrelation);

    let jsonText = JSON.stringify(sanitized, null, 2) || '{}';
    if (jsonText.length > WEBAPP_CONFIG.MAX_LOG_JSON_LEN) {
      jsonText = jsonText.substring(0, WEBAPP_CONFIG.MAX_LOG_JSON_LEN) + '\n...<trimmed_to_prevent_error>';
    }

    sheet.appendRow([
      timeText, String(stage || ''), payload['Số hiệu'] || '',
      payload['Tên văn bản'] || '', payload['Loại văn bản'] || '', jsonText
    ]);
  } catch (logErr) {
    // Không log lại lỗi này qua appendDebugLog_ (tránh vòng lặp) và không để lỗi ghi log
    // làm hỏng request nghiệp vụ đang xử lý.
    try { Logger.log('appendDebugLog_ failed: ' + (logErr && logErr.message ? logErr.message : logErr)); } catch (ignored) {}
  }
}

// Phân loại action theo P0 security hardening (xem SECURITY.md):
//  A. Public read  — chỉ đọc, không đổi Sheet/Planner/config. Chỉ cần token dự án (validateToken_).
//  B. Service      — action máy-máy (Python pipeline / Planner sync). Cần service token
//                    (validateServiceToken_ — CHỈ chấp nhận APPS_SCRIPT_SERVICE_TOKEN, không còn
//                    fallback về token dự án công khai APPS_SCRIPT_TOKEN).
//  C. Admin/write  — mọi action làm thay đổi dữ liệu từ Dashboard. Bắt buộc admin session hợp lệ
//                    (requireAdminSession_) — KHÔNG dựa vào việc frontend ẩn nút.
const ACTION_SECURITY_GROUP_ = {
  // A. Public read actions
  get_pending_records: 'A',
  get_irrelevant_records: 'A',
  get_expired_records: 'A',
  get_transferred_records: 'A',
  get_all_records: 'A',
  get_incoming_documents: 'A',

  // B. Service actions (máy-máy)
  import_vbqppl_nhap: 'B',
  update_vbqppl_record: 'B',
  claim_planner_job: 'B',
  claim_planner_restore: 'B',
  begin_planner_restore_delete: 'B',
  finish_planner_restore: 'B',
  begin_planner_job: 'B',
  finish_planner_job: 'B',
  get_planner_queue_mode: 'B',
  report_graph_admin_heartbeat: 'B',
  get_graph_admin_heartbeat: 'B',

  // C. Admin/write actions (từ Dashboard, cần đăng nhập quản trị viên)
  transfer_record: 'C',
  restore_transferred_record: 'C',
  update_record: 'C',
  request_planner_sync_envelope: 'C',
  // Vercel backend gọi action này để xác thực admin_session trước các thao tác
  // Planner nhạy cảm như xóa task. Không trả token/secret về client.
  validate_admin_session: 'C'

  // verify_admin không nằm trong bảng này — đây là action ĐĂNG NHẬP, tự xử lý riêng.
};

// P0 mục XIV: schema whitelist cho từng path Planner Sync Server được phép ký envelope —
// không ký payload tùy ý, chỉ giữ lại đúng các field đã khai báo cho path tương ứng.
const PLANNER_SYNC_PAYLOAD_SCHEMAS_ = {
  '/sync-webapp-to-planner': ['source', 'source_row_number', 'vbqppl_row_number', 'so_hieu', 'limit', 'dry_run'],
  '/delete-planner-task': ['planner_task_id', 'task_id', 'so_hieu', 'ten_van_ban']
};

function sanitizePlannerSyncEnvelopePayload_(path, rawPayload) {
  const allowedKeys = PLANNER_SYNC_PAYLOAD_SCHEMAS_[path];
  if (!allowedKeys) {
    throw new SecurityAuthError_('INVALID_REQUEST', 'Path không được hỗ trợ ký envelope: ' + path);
  }
  const clean = {};
  allowedKeys.forEach(function(key) {
    if (rawPayload && Object.prototype.hasOwnProperty.call(rawPayload, key)) {
      clean[key] = rawPayload[key];
    }
  });
  return clean;
}

/**
 * TRUNG TÂM XỬ LÝ REQUEST TỪ WEBAPP
 */
function doPost(e) {
  CURRENT_CORRELATION_ID_ = generateCorrelationId_();
  let heldAdminLock = null;
  let sensitiveRequest = true;

  try {
    const request = parseRequest_(e);
    if (typeof request.action !== 'string' ||
        (!Object.prototype.hasOwnProperty.call(ACTION_SECURITY_GROUP_, request.action) &&
         !GRAPH_ADMIN_AUTH_ACTIONS_.includes(request.action))) {
      return jsonResponse_({ok: false, error: 'ACTION_NOT_SUPPORTED', message: 'Action không được hỗ trợ.'});
    }
    const securityGroup = Object.prototype.hasOwnProperty.call(ACTION_SECURITY_GROUP_, request.action)
      ? ACTION_SECURITY_GROUP_[request.action] : null;
    const graphMode = securityGroup === 'C' ? graphAdminSessionMode_() : null;
    const isPlannerQueueAction = ['get_planner_queue_mode', 'claim_planner_job', 'begin_planner_job', 'finish_planner_job',
      'claim_planner_restore', 'begin_planner_restore_delete', 'finish_planner_restore'].includes(request.action);
    const isQueuedWriteback = request.action === 'update_vbqppl_record' && (request.payload || {}).planner_job;
    const isGraphAdminHeartbeatAction = ['report_graph_admin_heartbeat', 'get_graph_admin_heartbeat'].includes(request.action);
    sensitiveRequest = isGraphAdminHeartbeatAction || GRAPH_ADMIN_AUTH_ACTIONS_.includes(request.action) ||
      (securityGroup === 'C' && graphMode !== 'legacy');
    if (request.action !== 'import_vbqppl_nhap' && !isPlannerQueueAction && !isQueuedWriteback && !sensitiveRequest) {
      appendDebugLog_('REQUEST_RECEIVED', {
        payload: request.payload || {}, options: request.options || {}, action: request.action,
        luoc_do_keys: Object.keys(((request.luoc_do_data || {}).quan_he_phap_ly_theo_luoc_do || {})),
        luoc_do_data: request.luoc_do_data || {}
      });
    }

    validateToken_(request.token);

    // P0: bắt buộc service token / admin session theo nhóm action — không dựa vào frontend ẩn nút.
    if (securityGroup === 'B') {
      validateServiceToken_(request.service_token, request.token);
    } else if (securityGroup === 'C') {
      if (graphMode !== 'legacy') {
        heldAdminLock = graphAdminAcquireLock_();
        graphAdminRequireActiveMode_();
      }
      requireAdminSession_(request);
      // Feature changes require a maintenance window; do not accept a request
      // that crossed the legacy/new-mode boundary before taking the lock.
      if (graphAdminSessionMode_() !== graphMode) {
        throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
      }
    }

    // PHÂN LUỒNG XỬ LÝ API
    switch (request.action) {
      case 'start_admin_graph_session':
        return jsonResponse_(graphAdminStartSession_(request.payload));
      case 'refresh_admin_graph_session':
        return jsonResponse_(graphAdminRefreshSession_(request.payload));
      case 'renew_admin_graph_session':
        return jsonResponse_(graphAdminRenewSession_(request.payload));
      case 'logout_admin_graph_session':
        return jsonResponse_(graphAdminLogoutSession_(request.payload));

      case 'report_graph_admin_heartbeat':
        return jsonResponse_(apiReportGraphAdminHeartbeat_(request.payload));
      case 'get_graph_admin_heartbeat':
        return jsonResponse_(apiGetGraphAdminHeartbeat_());

      // Luồng 1: Giữ nguyên logic Import cũ từ file Python
      case 'import_vbqppl_nhap': {
        const payload = request.payload || {};
        const luocDoData = request.luoc_do_data || {};
        const options = request.options || {};
        const result = processPayload_(payload, luocDoData, options);
        if (result.write_result.action === 'skipped') {
          return jsonResponse_({ ok: true, message: result.write_result.reason_message, result: result });
        }
        appendDebugLog_('RESULT_CREATED', { payload: payload, write_result: result.write_result, reverse_relationships: result.reverse_relationships,
          match_report: result.match_report, matched_payload: result.matched_payload });
        return jsonResponse_({ ok: true, message: 'Đã đối chiếu và ghi VBQPPL_Nhap.', result: result });
      }

      // Luồng 2: Lấy danh sách văn bản chờ duyệt cho Dashboard
      case 'get_pending_records': {
        const result = apiGetPendingRecords_();
        return jsonResponse_({
          ok: true,
          data: result.data,
          total: result.total,
          transferred: result.transferred,
          irrelevant: result.irrelevant,
          pending: result.pending
        });
      }

      // Luồng 3: Thực hiện chuyển văn bản khi bấm nút trên Dashboard (nhóm C — cần admin session)
      case 'transfer_record': {
        const transferResult = apiTransferRecord_(request.payload, heldAdminLock);
        return jsonResponse_(transferResult);
      }
      case 'restore_transferred_record':
        return jsonResponse_(apiRestoreTransferredRecord_(request.payload || {}, heldAdminLock));

      // Luồng 4: Cập nhật thông tin (Nút Sửa và Nút Bỏ qua) (nhóm C — cần admin session)
      case 'update_record': {
        const updateResult = apiUpdateRecord_(request.payload, undefined, heldAdminLock);
        if (!sensitiveRequest) appendDebugLog_('SUCCESS', { action: 'update_record', result: updateResult });
        return jsonResponse_(updateResult);
      }

      // Luồng 4b: Cập nhật thông tin Planner vào sheet VBQPPL chính (nhóm B — service, gọi từ Python)
      case 'update_vbqppl_record': {
        const updateResult = apiUpdateRecord_(request.payload, WEBAPP_CONFIG.SHEET_VBQPPL);
        appendDebugLog_('SUCCESS', { action: 'update_vbqppl_record', result: updateResult });
        return jsonResponse_(updateResult);
      }
      case 'claim_planner_restore':
      case 'begin_planner_restore_delete':
      case 'finish_planner_restore':
        return jsonResponse_(apiPlannerRestoreJob_(request.action, request.payload || {}));
      case 'claim_planner_job':
      case 'begin_planner_job':
      case 'finish_planner_job':
        return jsonResponse_(apiPlannerJob_(request.action, request.payload || {}));
      case 'get_planner_queue_mode':
        return jsonResponse_({ ok: true, queue_enabled: plannerQueueEnabled_(),
          legacy_create_allowed: plannerLegacyCreateAllowed_() });

      // Luồng 5: Lấy danh sách văn bản Không liên quan
      case 'get_irrelevant_records': {
        const irrelevantData = apiGetIrrelevantRecords_();
        return jsonResponse_({ ok: true, data: irrelevantData });
      }

      // Luồng 6: Lấy danh sách văn bản Hết hiệu lực
      case 'get_expired_records': {
        const expiredData = apiGetExpiredRecords_();
        return jsonResponse_({ ok: true, data: expiredData });
      }
      // Luồng 7: Lấy danh sách văn bản Đã chuyển (từ sheet VBQPPL_Nhap)
      case 'get_transferred_records': {
        const transferredResult = apiGetTransferredRecords_();
        return jsonResponse_({ ok: true, data: transferredResult, total: transferredResult.length });
      }

      // Bổ sung case này vào danh sách các action trong hàm doPost
      case 'get_all_records': {
        const allData = apiGetAllRecords_();
        return jsonResponse_({ ok: true, data: allData });
      }

      // Luồng 7b: Lấy danh sách "Văn bản đến" từ sheet phản hồi Google Form (spreadsheet riêng)
      case 'get_incoming_documents': {
        const incomingData = apiGetIncomingDocuments_();
        return jsonResponse_({ ok: true, data: incomingData });
      }

      // Luồng kiểm tra bảo mật đăng nhập — P0: PBKDF2 qua Security.js + signed session, không còn
      // mật khẩu plaintext, không còn sessionToken kiểu "AUTHORIZED_<timestamp>" đoán được.
      case 'verify_admin': {
        // Old login cannot mint a v1 bearer once the new mode has been activated.
        if (graphAdminSessionMode_() !== 'legacy') throw graphAdminError_('ADMIN_CLIENT_UPGRADE_REQUIRED');
        const inputPass = (request.payload && request.payload.password) || '';

        if (verifyAdminPassword_(inputPass)) {
          if (graphAdminSessionMode_() !== 'legacy') throw graphAdminError_('ADMIN_CLIENT_UPGRADE_REQUIRED');
          const session = createAdminSession_();
          return jsonResponse_({
            ok: true,
            adminSession: session.token,
            expiresAt: session.expiresAt,
            ttlSeconds: session.ttlSeconds
          });
        }

        // Không trả lý do chi tiết khi sai — tránh lộ thông tin cho kẻ tấn công dò mật khẩu.
        return jsonResponse_({ ok: false, error: 'ADMIN_LOGIN_FAILED', message: 'Sai mật khẩu hoặc tài khoản không hợp lệ.' });
      }

      // Xác nhận session quản trị cho backend công khai. Việc xác thực đã thực
      // hiện ở requireAdminSession_ trước khi vào switch; chỉ trả xác nhận tối thiểu.
      case 'validate_admin_session': {
        return jsonResponse_({ ok: true, message: 'Admin session hợp lệ.' });
      }

      // P0 mục XIV: Dashboard xin envelope đã ký để tự gọi Planner Sync Server cục bộ —
      // frontend KHÔNG BAO GIỜ biết PLANNER_SYNC_SHARED_SECRET. Nhóm C — cần admin session.
      case 'request_planner_sync_envelope': {
        // New admin sessions use the service-owned queue exclusively. Never
        // mint an independent local-server bearer that outlives Graph revocation.
        if (graphMode !== 'legacy') throw graphAdminError_('INVALID_REQUEST');
        const payload = request.payload || {};
        const path = String(payload.path || '');
        if (path === '/delete-planner-task') {
          throw new SecurityAuthError_('INVALID_REQUEST', 'Gửi yêu cầu xóa task qua chức năng khôi phục văn bản.');
        }
        if (path === '/sync-webapp-to-planner' && !plannerLegacyCreateAllowed_()) {
          throw new SecurityAuthError_('INVALID_REQUEST', 'Đồng bộ Planner được tiếp nhận khi chuyển văn bản.');
        }
        const cleanPayload = sanitizePlannerSyncEnvelopePayload_(path, payload.envelope_payload || {});
        const ttlSeconds = parseInt(getOptionalScriptProperty_('PLANNER_SYNC_REQUEST_TTL_SECONDS', '300'), 10) || 300;
        const envelope = createPlannerSyncEnvelope_(path, cleanPayload, ttlSeconds);
        return jsonResponse_({ ok: true, envelope: envelope });
      }
      default: {
        return jsonResponse_({ ok: false, error: 'ACTION_NOT_SUPPORTED', message: 'Action không được hỗ trợ: ' + request.action });
      }
    }
  } catch (err) {
    // Never reflect or log raw credential-bearing input/errors.
    if (sensitiveRequest) return jsonResponse_(graphAdminSafeErrorResponse_(err));
    // Server-side: log đầy đủ (đã redact tự động trong appendDebugLog_). Client: KHÔNG BAO GIỜ
    // trả stack trace — chỉ trả error code ổn định + message an toàn + correlationId.
    appendDebugLog_('ERROR', { payload: {}, error_name: err.name || 'ERROR', error_message: err.message || String(err), stack: err.stack || '' });
    return jsonResponse_(sanitizeErrorForClient_(err, CURRENT_CORRELATION_ID_));
  } finally {
    if (heldAdminLock) heldAdminLock.releaseLock();
    CURRENT_CORRELATION_ID_ = '';
  }
}

function parseRequest_(e) {
  if (!e || !e.postData || !e.postData.contents) throw new Error('Request không có postData.contents.');
  try { return JSON.parse(e.postData.contents) || {}; } 
  catch (err) { throw new Error('JSON không hợp lệ trong postData.contents.'); }
}


/* =========================================================================================
 * PHẦN API CHO DASHBOARD DUYỆT VĂN BẢN
 * ========================================================================================= */

// Hàm lấy các dòng cần xử lý trên Dashboard
function apiGetPendingRecords_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheetNhap = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);

  if (!sheetNhap) {
    throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_NHAP);
  }

  const lastRow = sheetNhap.getLastRow();

  if (lastRow < 2) {
    return {
      data: [],
      total: 0,
      transferred: 0
    };
  }

  const headers = getHeaderInfo_(sheetNhap).headers;
  const values = sheetNhap
    .getRange(2, 1, lastRow - 1, headers.length)
    .getValues();

  const idxTrangThaiXuLy = headers.indexOf('Trạng thái xử lý');
  const idxTrangThaiDuyet = headers.indexOf('Trạng thái duyệt');

  if (idxTrangThaiXuLy < 0) {
    throw new Error('Sheet VBQPPL_Nhap thiếu cột Trạng thái xử lý.');
  }

  if (idxTrangThaiDuyet < 0) {
    throw new Error('Sheet VBQPPL_Nhap thiếu cột Trạng thái duyệt.');
  }

  const pendingData = [];
  let transferredCount = 0;
  let irrelevantCount = 0;

  for (let i = 0; i < values.length; i++) {
    const statusXuLy = String(values[i][idxTrangThaiXuLy] || '').trim();
    const statusDuyet = String(values[i][idxTrangThaiDuyet] || '').trim();

    if (statusXuLy === 'Đã chuyển') {
      transferredCount++;
      continue;
    }

    if (statusDuyet === 'Không liên quan') {
      irrelevantCount++;
      continue;
    }

    const rowObj = {
      _rowNumber: i + 2
    };

    headers.forEach((h, colIdx) => {
      if (h !== PLANNER_RESTORE_COLUMN_ && h !== PLANNER_JOB_COLUMN_) rowObj[h] = values[i][colIdx];
    });

    pendingData.push(rowObj);
  }

  return {
    data: pendingData,
    total: lastRow - 1,
    transferred: transferredCount,
    irrelevant: irrelevantCount,
    pending: pendingData.length
  };
}

// Hàm lấy danh sách văn bản "Hết hiệu lực"
function apiGetExpiredRecords_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName('VBQPPL_HetHieuLuc');
  if (!sheet) return [];

  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return [];

  const headers = sheet.getRange(1, 1, 1, sheet.getLastColumn()).getValues()[0].map(String);
  const values = sheet.getRange(2, 1, lastRow - 1, headers.length).getValues();
  const results = [];

  for (let i = 0; i < values.length; i++) {
    const rowObj = { _rowNumber: i + 2 }; 
    headers.forEach((h, colIdx) => {
      let val = values[i][colIdx];
      if (val instanceof Date) {
          val = Utilities.formatDate(val, Session.getScriptTimeZone(), "dd/MM/yyyy");
      }
      rowObj[h] = val;
    });
    results.push(rowObj);
  }
  return results;
}

// Hàm xử lý logic chuyển dòng
function apiTransferRecord_(payload, heldAdminLock) {
  const lock = heldAdminLock || LockService.getScriptLock();
  if (!heldAdminLock && !lock.tryLock(10000)) return { ok: false, message: 'Hệ thống Google đang bận, vui lòng thử lại sau.' };

  try {
    const rowNum = Number(payload.row_number);
    if (!rowNum || rowNum < 2) throw new Error('row_number không hợp lệ.');

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheetNhap = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
    const sheetVbqppl = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);

    const headersNhap = getHeaderInfo_(sheetNhap).headers;
    const rowValues = sheetNhap.getRange(rowNum, 1, 1, headersNhap.length).getValues()[0];
    const rowObj = headersNhap.reduce((acc, h, i) => { acc[h] = rowValues[i]; return acc; }, {});
    if (restoreNeedsReview_(rowObj[PLANNER_RESTORE_COLUMN_])) {
      return { ok: false, reason: 'restore_needs_review', message: 'Cần đối soát lần khôi phục trước khi chuyển lại.' };
    }
    const restoreReceipt = rowObj[PLANNER_RESTORE_COLUMN_] ? JSON.parse(rowObj[PLANNER_RESTORE_COLUMN_]) : null;
    if (restoreReceipt && restoreReceipt.operation !== 'delete' && restoreReceipt.taskId) {
      return { ok: false, reason: 'restore_retained_planner_task',
        message: 'Văn bản còn task Planner được giữ khi khôi phục. Cần đối soát trước khi chuyển lại.' };
    }

    // Bước 1. Kiểm tra thiếu trường
    const missing = WEBAPP_CONFIG.REQUIRED_FOR_TRANSFER.filter(k => !String(rowObj[k] || '').trim());
    if (missing.length > 0) {
      updateStatusInRow_(sheetNhap, headersNhap, rowNum, null, 'Cần kiểm tra thủ công');
      SpreadsheetApp.flush();
      return { ok: false, reason: 'missing_fields', missing: missing, message: 'Thiếu các trường bắt buộc.' };
    }

    // Bước 2. Kiểm tra trùng
    const soHieu = String(rowObj['Số hiệu'] || '').trim();
    if (apiIsDuplicateSoHieu_(sheetVbqppl, soHieu)) {
      updateStatusInRow_(sheetNhap, headersNhap, rowNum, null, 'Trùng số hiệu');
      SpreadsheetApp.flush();
      return { ok: false, reason: 'duplicate', message: 'Văn bản này đã tồn tại trong sheet đích.' };
    }

    const id = resolveDocumentId_(ss, sheetNhap, sheetVbqppl, soHieu, []);
    if (id.code) return { ok: false, reason: id.code, message: id.message };

    // Bước 3. Chuyển
    const transferTime = Utilities.formatDate(new Date(), Session.getScriptTimeZone(), "dd/MM/yyyy HH:mm:ss");
    rowObj["Ngày chuyển trạng thái"] = transferTime;
    const job = plannerQueueEnabled_() ? {
      id: Utilities.getUuid(), documentId: String(id.value), number: soHieu, state: 'pending', readyAt: Date.now()
    } : null;
    if (job) job.proof = plannerJobProof_(job);
    const headersVbqppl = getHeaderInfo_(sheetVbqppl).headers;
    if (job && !headersVbqppl.includes(PLANNER_JOB_COLUMN_)) {
      if (headersVbqppl.length === sheetVbqppl.getMaxColumns()) sheetVbqppl.insertColumnAfter(headersVbqppl.length);
      sheetVbqppl.getRange(1, headersVbqppl.length + 1).setValue(PLANNER_JOB_COLUMN_);
      headersVbqppl.push(PLANNER_JOB_COLUMN_);
    }
    const newRowData = headersVbqppl.map(h => h === PLANNER_JOB_COLUMN_ ? (job ? JSON.stringify(job) : '')
      : isDocumentIdHeader_(h) ? id.value : (rowObj[h] ?? ''));
    sheetVbqppl.appendRow(newRowData);
    const vbqpplRowNumber = sheetVbqppl.getLastRow();

    // Bước 4. Cập nhật
    updateStatusInRow_(sheetNhap, headersNhap, rowNum, 'Đã kiểm tra', 'Đã chuyển', transferTime);
    appendDebugLog_('API_TRANSFER_OK', { so_hieu: soHieu, row_number: rowNum });

    // =========================================================================
    // TÍCH HỢP QUÉT VĂN BẢN HẾT HIỆU LỰC (BẮT BUỘC CHẠY)
    // Nếu chưa tạo file Module_HetHieuLuc.gs, code sẽ báo lỗi vào WEBAPP_DEBUG_LOG
    // =========================================================================
    try { 
       scanAndLogExpiredDocs(soHieu, rowObj['Tên văn bản'], rowObj['Link Văn bản']); 
    } catch(e) { 
       appendDebugLog_('EXPIRED_SCAN_ERROR', { error: 'Lỗi chạy scanAndLogExpiredDocs. Đảm bảo file Module_HetHieuLuc.gs đã được tạo. Chi tiết: ' + e.message }); 
    }

    SpreadsheetApp.flush();
    return {
      ok: true,
      message: 'Chuyển dữ liệu thành công!',
      soHieu: soHieu,
      planner_queue_status: job ? 'queued' : 'disabled',
      vbqppl_row_number: vbqpplRowNumber
    };

  } catch (err) {
    if (heldAdminLock) return {ok: false, error: 'TRANSFER_UNVERIFIED', message: 'Chưa xác minh được kết quả chuyển văn bản.'};
    return { ok: false, message: 'Lỗi server: ' + err.message };
  } finally {
    if (!heldAdminLock) lock.releaseLock();
  }
}
const PLANNER_JOB_COLUMN_ = '_Planner Outbox';
const PLANNER_RESTORE_COLUMN_ = '_Planner Restore';
const PLANNER_JOB_PATH_ = '/planner-queue-job';
const PLANNER_RESTORE_PATH_ = '/planner-restore-delete-job';

function plannerQueueEnabled_() {
  const value = getOptionalScriptProperty_('PLANNER_QUEUE_ENABLED', 'false').trim().toLowerCase();
  if (value !== 'true' && value !== 'false') throw new Error('Invalid Planner queue configuration.');
  return value === 'true';
}

function plannerLegacyCreateAllowed_() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return false;
  try {
    if (plannerQueueEnabled_()) return false;
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);
    const intake = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
    if (!sheet || !intake) return false;
    const restoreIndex = getHeaderInfo_(intake).headers.indexOf(PLANNER_RESTORE_COLUMN_);
    if (restoreIndex >= 0 && intake.getLastRow() >= 2 &&
        intake.getRange(2, restoreIndex + 1, intake.getLastRow() - 1, 1).getValues()
          .some(([raw]) => restoreNeedsReview_(raw))) return false;
    const index = getHeaderInfo_(sheet).headers.indexOf(PLANNER_JOB_COLUMN_);
    if (index < 0 || sheet.getLastRow() < 2) return true;
    return sheet.getRange(2, index + 1, sheet.getLastRow() - 1, 1).getValues().every(([raw]) => {
      if (!raw) return true;
      const job = parsePlannerJob_(raw);
      return job && ['done', 'skipped'].includes(job.state) &&
        constantTimeEquals_(String(job.proof || ''), plannerJobProof_(job));
    });
  } finally {
    lock.releaseLock();
  }
}

function parsePlannerJob_(value) {
  if (!value) return null;
  let job;
  try { job = JSON.parse(value); } catch (_) { return null; }
  if (!job || typeof job.id !== 'string' || typeof job.documentId !== 'string' ||
      typeof job.number !== 'string' || !job.documentId || !job.number) {
    return null;
  }
  return job;
}

function plannerJobProof_(job) {
  return hmacSha256Hex_(JSON.stringify(['planner-outbox-v1', job.id, job.documentId, job.number,
    job.state, job.lease, job.until, job.readyAt, job.reason, job.taskId]),
    getRequiredScriptProperty_('PLANNER_SYNC_SHARED_SECRET'));
}

function plannerJobAtRow_(sheet, headers, row) {
  const index = headers.indexOf(PLANNER_JOB_COLUMN_);
  if (index < 0 || row < 2 || row > sheet.getLastRow()) return null;
  const values = sheet.getRange(row, 1, 1, headers.length).getValues()[0];
  const job = parsePlannerJob_(values[index]);
  if (!job || !constantTimeEquals_(String(job.proof || ''), plannerJobProof_(job))) return null;
  const record = Object.fromEntries(headers.map((header, i) => [header, values[i]]));
  return { job, record, cell: sheet.getRange(row, index + 1) };
}

function plannerJobMatches_(entry) {
  if (!entry) return false;
  const ids = documentIdsFromObject_(entry.record);
  return ids.length > 0 && ids.every(id => id === entry.job.documentId) &&
    String(entry.record['Số hiệu'] || '').trim() === entry.job.number;
}

function plannerDocumentKey_(record) {
  const ids = [...new Set(documentIdsFromObject_(record))];
  const number = String(record['Số hiệu'] || '').trim();
  return ids.length === 1 && number ? JSON.stringify([ids[0], number]) : '';
}

function plannerRestoreVersion_(record, job) {
  const key = plannerDocumentKey_(record);
  return key ? sha256Hex_(JSON.stringify([key, String(record['Ngày chuyển trạng thái'] || ''), job ? job.id : ''])) : '';
}

function restoreNeedsReview_(raw) {
  return ['queued', 'processing', 'review'].includes(plannerRestoreStatus_(raw));
}

function parsePlannerRestore_(raw) {
  try { return JSON.parse(raw) || null; } catch (_) { return null; }
}

function plannerRestoreProof_(job) {
  return hmacSha256Hex_(JSON.stringify(['planner-restore-delete-v1', job.id, job.documentId, job.number,
    job.version, job.taskId, job.state, job.lease, job.until, job.readyAt, job.attempted]),
    getRequiredScriptProperty_('PLANNER_SYNC_SHARED_SECRET'));
}

function verifiedPlannerRestore_(raw) {
  const job = parsePlannerRestore_(raw);
  return job && job.operation === 'delete' && constantTimeEquals_(String(job.proof || ''), plannerRestoreProof_(job))
    ? job : null;
}

function plannerRestoreStatus_(raw) {
  if (!raw) return '';
  const receipt = parsePlannerRestore_(raw);
  if (!receipt) return 'review';
  if (receipt.operation === 'delete' && !verifiedPlannerRestore_(raw)) return 'review';
  if (receipt.state === 'restored') return 'restored';
  if (receipt.state === 'delete_pending' || receipt.state === 'delete_leased') return receipt.attempted ? 'processing' : 'queued';
  if (['delete_inflight', 'delete_confirmed'].includes(receipt.state)) return 'processing';
  return 'review';
}

function plannerRestoreResponse_(status) {
  const messages = {
    queued: 'Đã tiếp nhận yêu cầu xóa task Planner và khôi phục văn bản.',
    processing: 'Đang xác minh kết quả xóa task Planner và khôi phục văn bản.',
    restored: 'Đã xóa task Planner và khôi phục văn bản.',
    review: 'Chưa xác minh được kết quả khôi phục. Cần đối soát.'
  };
  return {ok: status !== 'review', restore_status: status, message: messages[status]};
}

function plannerDisplayState_(record, job, raw, restoreReview) {
  const task = String(record['Planner Task ID'] || '').trim();
  const status = String(record['Planner Sync Status'] || '').trim();
  const linked = ['Đã tạo task Planner', 'Đang chờ PIC xử lý', 'Đã hoàn thành checkpoint', 'Đã hoàn thành task'].includes(status);
  if (restoreReview || (raw && !job)) return 'review';
  if (job) {
    if (job.state === 'review' || job.state === 'cancelled' ||
        (job.state === 'processing' && (task || job.until <= Date.now()))) return 'review';
    if (job.state === 'done' && (!task || task !== job.taskId || !linked)) return 'review';
    if (['pending', 'leased', 'processing'].includes(job.state)) return task ? 'review' : 'pending';
  }
  if (!task || status === 'Đã xóa task Planner') return '';
  return linked ? 'created' : 'review';
}

function verifiedPlannerJob_(raw, record) {
  const job = parsePlannerJob_(raw);
  if (!job || !plannerJobMatches_({job, record})) return null;
  try { return constantTimeEquals_(String(job.proof || ''), plannerJobProof_(job)) ? job : null; }
  catch (_) { return null; }
}

function apiRestoreTransferredRecord_(payload, heldAdminLock) {
  if ('planner_delete_result' in payload ||
      ('delete_planner_task' in payload && typeof payload.delete_planner_task !== 'boolean')) {
    return {ok: false, error: 'RESTORE_INVALID_REQUEST', message: 'Lựa chọn khôi phục không hợp lệ.'};
  }
  const deleteTask = payload.delete_planner_task === true;
  const row = Number(payload.source_row_number);
  const requestId = String(payload.restore_request_id || '');
  const key = JSON.stringify([String(payload.id_van_ban || '').trim(), String(payload.so_hieu || '').trim()]);
  if (!Number.isInteger(row) || row < 2 || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/.test(requestId) ||
      !/^[a-f0-9]{64}$/.test(String(payload.restore_version || ''))) {
    return {ok: false, error: 'RESTORE_INVALID_IDENTITY', message: 'Không xác minh được định danh văn bản.'};
  }
  const lock = heldAdminLock || LockService.getScriptLock();
  if (!heldAdminLock && !lock.tryLock(10000)) return {ok: false, error: 'RESTORE_BUSY', message: 'Hệ thống bận, vui lòng thử lại.'};
  let receiptCell, receipt;
  try {
    if (!plannerQueueEnabled_()) return {ok: false, error: 'RESTORE_QUEUE_DISABLED', message: 'Chưa bật chế độ khôi phục có kiểm soát.'};
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const intake = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
    const master = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);
    const sourceHeaders = getHeaderInfo_(intake).headers;
    if (row > intake.getLastRow()) return {ok: false, error: 'RESTORE_SOURCE_CHANGED', message: 'Dòng nguồn đã thay đổi.'};
    const values = intake.getRange(row, 1, 1, sourceHeaders.length).getValues()[0];
    const source = Object.fromEntries(sourceHeaders.map((label, i) => [label, values[i]]));
    if (plannerDocumentKey_(source) !== key || source['Trạng thái xử lý'] !== 'Đã chuyển') {
      return {ok: false, error: 'RESTORE_SOURCE_CHANGED', message: 'Dòng nguồn đã thay đổi.'};
    }
    const previous = source[PLANNER_RESTORE_COLUMN_];
    const prior = parsePlannerRestore_(previous);
    if (prior && prior.id === requestId && prior.version === payload.restore_version &&
        (prior.operation === 'delete') === deleteTask && deleteTask) {
      return plannerRestoreResponse_(plannerRestoreStatus_(previous));
    }
    if (restoreNeedsReview_(previous)) {
      return {ok: false, error: 'RESTORE_NEEDS_REVIEW', message: 'Cần đối soát lần khôi phục trước.'};
    }
    if (previous && JSON.parse(previous).id === requestId && JSON.parse(previous).version === payload.restore_version) {
      if (prior.operation === 'delete' || deleteTask) return {ok: false, error: 'RESTORE_REQUEST_CONFLICT'};
      return {ok: true, restore_status: 'restored', message: 'Đã khôi phục văn bản và giữ nguyên task Planner nếu có.'};
    }
    const headers = getHeaderInfo_(master).headers;
    const records = master.getLastRow() < 2 ? [] : master.getRange(2, 1, master.getLastRow() - 1, headers.length).getValues();
    const matches = records.map((values, index) => ({row: index + 2,
      data: Object.fromEntries(headers.map((label, i) => [label, values[i]]))}))
      .filter(item => plannerDocumentKey_(item.data) === key);
    if (matches.length !== 1) {
      return {ok: false, error: 'RESTORE_TARGET_UNVERIFIED', message: 'Không xác định được duy nhất một dòng VBQPPL.'};
    }
    const target = matches[0];
    const raw = target.data[PLANNER_JOB_COLUMN_];
    const job = verifiedPlannerJob_(raw, target.data);
    const task = String(target.data['Planner Task ID'] || '').trim();
    if (plannerRestoreVersion_(target.data, job) !== payload.restore_version ||
        task !== String(payload.planner_task_id || '').trim()) {
      return {ok: false, error: 'RESTORE_TARGET_CHANGED', message: 'Thông tin đã thay đổi. Vui lòng tải lại.'};
    }
    if ((job && job.state === 'processing') || plannerDisplayState_(target.data, job, raw, false) === 'review') {
      return {ok: false, error: 'RESTORE_NEEDS_REVIEW', message: 'Planner đang xử lý hoặc cần đối soát.'};
    }
    if (deleteTask && (!/^[A-Za-z0-9_-]{1,256}$/.test(task) ||
        plannerDisplayState_(target.data, job, raw, false) !== 'created')) {
      return {ok: false, error: 'RESTORE_TASK_UNVERIFIED', message: 'Chưa xác minh được task Planner cần xóa.'};
    }

    let receiptColumn = sourceHeaders.indexOf(PLANNER_RESTORE_COLUMN_) + 1;
    if (!receiptColumn) {
      if (sourceHeaders.length === intake.getMaxColumns()) intake.insertColumnAfter(sourceHeaders.length);
      receiptColumn = sourceHeaders.length + 1;
      intake.getRange(1, receiptColumn).setValue(PLANNER_RESTORE_COLUMN_);
    }
    receiptCell = intake.getRange(row, receiptColumn);
    if (deleteTask) {
      const [documentId, number] = JSON.parse(key);
      const deleteJob = {operation: 'delete', id: requestId, version: payload.restore_version,
        documentId, number, taskId: task, state: 'delete_pending', lease: '', until: 0, readyAt: 0, attempted: false};
      if (plannerRestoreTarget_(master, deleteJob).row !== target.row) {
        return {ok: false, error: 'RESTORE_TARGET_UNVERIFIED', message: 'Không xác định được liên kết duy nhất với task Planner.'};
      }
      writePlannerRestore_(receiptCell, deleteJob);
      return plannerRestoreResponse_('queued');
    }
    receipt = {id: requestId, version: payload.restore_version, state: 'review',
      taskId: target.data['Planner Sync Status'] === 'Đã xóa task Planner' ? '' : task};
    if (job && ['pending', 'leased'].includes(job.state)) {
      job.state = 'cancelled';
      job.reason = 'RESTORE_REQUESTED';
      job.proof = plannerJobProof_(job);
      master.getRange(target.row, headers.indexOf(PLANNER_JOB_COLUMN_) + 1).setValue(JSON.stringify(job));
    }
    receiptCell.setValue(JSON.stringify(receipt));
    SpreadsheetApp.flush();
    master.deleteRow(target.row);
    SpreadsheetApp.flush();
    receiptCell.setValue(JSON.stringify({...receipt, state: 'restored'}));
    SpreadsheetApp.flush();
    return {ok: true, restore_status: 'restored', message: 'Đã khôi phục văn bản và giữ nguyên task Planner nếu có.'};
  } catch (_) {
    if (receiptCell && receipt) {
      try { receiptCell.setValue(JSON.stringify(receipt)); SpreadsheetApp.flush(); } catch (_) {}
    }
    return {ok: false, error: 'RESTORE_NEEDS_REVIEW', message: 'Chưa xác minh kết quả khôi phục. Cần đối soát.'};
  } finally {
    if (!heldAdminLock) lock.releaseLock();
  }
}

function writePlannerRestore_(cell, job) {
  job.proof = plannerRestoreProof_(job);
  cell.setValue(JSON.stringify(job));
  SpreadsheetApp.flush();
}

function plannerRestoreTarget_(master, job) {
  const headers = getHeaderInfo_(master).headers;
  const rows = master.getLastRow() < 2 ? [] : master.getRange(2, 1, master.getLastRow() - 1, headers.length).getValues();
  const matches = rows.map((values, i) => ({row: i + 2,
    record: Object.fromEntries(headers.map((header, index) => [header, values[index]]))}))
    .filter(({record}) => documentIdsFromObject_(record).includes(job.documentId) ||
      String(record['Số hiệu'] || '').trim() === job.number ||
      String(record['Planner Task ID'] || '').trim() === job.taskId);
  if (!matches.length) return {absent: true};
  if (matches.length !== 1) return {};
  const {row, record} = matches[0];
  const raw = record[PLANNER_JOB_COLUMN_];
  const createJob = verifiedPlannerJob_(raw, record);
  if (plannerDocumentKey_(record) !== JSON.stringify([job.documentId, job.number]) ||
      plannerRestoreVersion_(record, createJob) !== job.version ||
      String(record['Planner Task ID'] || '').trim() !== job.taskId ||
      plannerDisplayState_(record, createJob, raw, false) !== 'created') return {};
  return {row};
}

function apiPlannerRestoreJob_(action, payload) {
  const claim = action === 'claim_planner_restore';
  const lease = String(payload.lease || '');
  const id = String(payload.id || '');
  const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/;
  if (!uuid.test(lease) || (!claim && !uuid.test(id))) return {ok: false, error: 'INVALID_RESTORE_JOB_REQUEST'};
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return {ok: false, error: 'PLANNER_QUEUE_BUSY'};
  try {
    const enabled = plannerQueueEnabled_();
    if (claim && !enabled) return {ok: true, envelope: null};
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const intake = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
    const master = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);
    const headers = getHeaderInfo_(intake).headers;
    const index = headers.indexOf(PLANNER_RESTORE_COLUMN_);
    const rows = index < 0 || intake.getLastRow() < 2 ? [] :
      intake.getRange(2, 1, intake.getLastRow() - 1, headers.length).getValues();
    const entries = rows.map((values, i) => ({
      job: verifiedPlannerRestore_(values[index]),
      row: i + 2,
      source: Object.fromEntries(headers.map((header, col) => [header, values[col]]))
    }));
    const now = Date.now();
    function write(entry, changes) {
      Object.assign(entry.job, changes);
      writePlannerRestore_(intake.getRange(entry.row, index + 1), entry.job);
    }
    function sourceMatches(entry) {
      const key = JSON.stringify([entry.job.documentId, entry.job.number]);
      return entry.source['Trạng thái xử lý'] === 'Đã chuyển' && plannerDocumentKey_(entry.source) === key &&
        entries.filter(item => plannerDocumentKey_(item.source) === key || item.job?.id === entry.job.id).length === 1;
    }
    function finalize(entry) {
      const target = plannerRestoreTarget_(master, entry.job);
      if (!sourceMatches(entry) || (!target.row && !target.absent)) {
        write(entry, {state: 'delete_review'});
        return false;
      }
      if (target.row) {
        master.deleteRow(target.row);
        SpreadsheetApp.flush();
      }
      if (!plannerRestoreTarget_(master, entry.job).absent) return false;
      write(entry, {state: 'restored'});
      return true;
    }
    if (claim) {
      const confirmed = entries.find(entry => entry.job?.state === 'delete_confirmed');
      if (confirmed) finalize(confirmed);
      const entry = entries.find(({job}) => job && (
        (job.state === 'delete_pending' && job.readyAt <= now) ||
        (['delete_leased', 'delete_inflight'].includes(job.state) && job.until <= now)));
      if (!entry) return {ok: true, envelope: null};
      if (!sourceMatches(entry) || !plannerRestoreTarget_(master, entry.job).row) {
        write(entry, {state: 'delete_review'});
        return {ok: true, envelope: null};
      }
      write(entry, {state: 'delete_leased', lease, until: now + 10 * 60 * 1000});
      const job = entry.job;
      return {ok: true, envelope: createPlannerSyncEnvelope_(PLANNER_RESTORE_PATH_, {
        id: job.id, lease, document_id: job.documentId, so_hieu: job.number, task_id: job.taskId,
        version: job.version, attempted: job.attempted
      }, 300)};
    }
    const entry = entries.find(({job}) => job && job.id === id && job.lease === lease);
    if (!entry || !sourceMatches(entry)) return {ok: false, error: 'RESTORE_JOB_LEASE_LOST'};
    const job = entry.job;
    if (action === 'begin_planner_restore_delete') {
      if (!enabled || job.state !== 'delete_leased' || job.until <= now ||
          !plannerRestoreTarget_(master, job).row) return {ok: false, error: 'RESTORE_JOB_NOT_CURRENT'};
      write(entry, {state: 'delete_inflight', attempted: true, until: now + 10 * 60 * 1000});
      return {ok: true};
    }
    const result = payload.result;
    if (result === 'deleted' && job.state === 'restored') return {ok: true};
    if (result === 'deleted' && job.state === 'delete_confirmed') return {ok: finalize(entry)};
    if (!['delete_inflight', 'delete_leased'].includes(job.state) || job.until <= now) {
      return {ok: false, error: 'RESTORE_JOB_LEASE_LOST'};
    }
    if (result === 'deleted' && job.attempted) {
      // Persist the verified Graph result before attempting any Sheet writeback.
      write(entry, {state: 'delete_confirmed'});
      return {ok: finalize(entry)};
    }
    if (result === 'retry' || result === 'review') {
      write(entry, {state: result === 'retry' ? 'delete_pending' : 'delete_review', readyAt: now + 60 * 1000});
      return {ok: true};
    }
    return {ok: false, error: 'INVALID_RESTORE_JOB_RESULT'};
  } finally {
    lock.releaseLock();
  }
}

function apiPlannerJob_(action, payload) {
  const id = String(payload.id || '');
  const lease = String(payload.lease || '');
  const uuid = /^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/i;
  if (!uuid.test(lease) || (action !== 'claim_planner_job' && !uuid.test(id))) {
    return { ok: false, error: 'INVALID_PLANNER_JOB_REQUEST' };
  }
  if (action === 'claim_planner_job' && !plannerQueueEnabled_()) return { ok: true, envelope: null };
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) return { ok: false, error: 'PLANNER_QUEUE_BUSY' };
  try {
    if (action === 'begin_planner_job' && !plannerQueueEnabled_()) {
      return { ok: false, error: 'PLANNER_QUEUE_DISABLED' };
    }
    const sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);
    const headers = getHeaderInfo_(sheet).headers;
    const index = headers.indexOf(PLANNER_JOB_COLUMN_);
    if (index < 0 || sheet.getLastRow() < 2) return { ok: true, envelope: null };
    const now = Date.now();
    const rows = sheet.getRange(2, index + 1, sheet.getLastRow() - 1, 1).getValues();
    const jobs = [];
    rows.forEach(([value], i) => {
      const job = parsePlannerJob_(value);
      if (job && (action === 'claim_planner_job' ? ['pending', 'leased', 'processing'].includes(job.state) : job.id === id)
          && constantTimeEquals_(String(job.proof || ''), plannerJobProof_(job))) jobs.push({job, row: i + 2});
    });
    function write(entry) {
      entry.job.proof = plannerJobProof_(entry.job);
      sheet.getRange(entry.row, index + 1).setValue(JSON.stringify(entry.job));
      SpreadsheetApp.flush();
    }
    if (action === 'claim_planner_job') {
      for (const entry of jobs) {
        if (entry.job.state === 'processing' && entry.job.until <= now) {
          entry.job.state = 'review';
          entry.job.reason = 'PROCESSING_OUTCOME_UNKNOWN';
          write(entry);
        }
      }
      const entry = jobs.find(e => e.job.state === 'leased' && e.job.lease === lease && e.job.until > now) ||
        jobs.find(e => (e.job.state === 'pending' && e.job.readyAt <= now) ||
          (e.job.state === 'leased' && e.job.until <= now));
      if (!entry) return { ok: true, envelope: null };
      Object.assign(entry.job, { state: 'leased', lease, until: now + 10 * 60 * 1000 });
      write(entry);
      const job = entry.job;
      return { ok: true, envelope: createPlannerSyncEnvelope_(PLANNER_JOB_PATH_, {
        id: job.id, lease, document_id: job.documentId, so_hieu: job.number
      }, 300) };
    }
    const entry = jobs.find(e => e.job.id === id && e.job.lease === lease);
    if (!entry) return { ok: false, error: 'PLANNER_JOB_LEASE_LOST' };
    const job = entry.job;
    if (action === 'begin_planner_job') {
      if (!['leased', 'processing'].includes(job.state) || job.until <= now ||
          !plannerJobMatches_(plannerJobAtRow_(sheet, headers, entry.row))) {
        return { ok: false, error: 'PLANNER_JOB_NOT_CURRENT' };
      }
      if (job.state === 'leased') {
        const record = plannerJobAtRow_(sheet, headers, entry.row).record;
        if (String(record['Planner Task ID'] || '').trim()) return { ok: false, error: 'PLANNER_JOB_ALREADY_LINKED' };
        Object.assign(job, { state: 'processing', until: now + 60 * 60 * 1000 });
        write(entry);
      }
      return { ok: true };
    }
    const state = String(payload.state || '');
    const reason = String(payload.reason || '');
    const taskId = String(payload.task_id || '');
    if (!['pending', 'done', 'skipped', 'review'].includes(state) || !/^[A-Z_]{1,48}$/.test(reason) ||
        (taskId && !/^[A-Za-z0-9_-]{1,256}$/.test(taskId))) {
      return { ok: false, error: 'INVALID_PLANNER_JOB_RESULT' };
    }
    if (job.state === state && job.reason === reason) return { ok: true };
    if (!['leased', 'processing'].includes(job.state) ||
        (state === 'pending' && job.state !== 'leased' && reason !== 'GRAPH_CREATE_REJECTED') ||
        (state === 'done' && (job.state !== 'processing' || !taskId))) {
      return { ok: false, error: 'PLANNER_JOB_LEASE_LOST' };
    }
    Object.assign(job, { state, reason, taskId, readyAt: now + 60 * 1000 });
    write(entry);
    return { ok: true };
  } finally {
    lock.releaseLock();
  }
}

function apiUpdateRecord_(payload, targetSheetName, heldAdminLock) {
  const lock = heldAdminLock || LockService.getScriptLock();
  if (!heldAdminLock && !lock.tryLock(10000)) return { ok: false, message: 'Hệ thống bận.' };

  try {
    if (!payload || !Object.prototype.hasOwnProperty.call(payload, 'row_number')) {
      throw new Error('Thiếu row_number trong payload.');
    }

    const rowNum = Number(payload.row_number);
    if (!rowNum || rowNum < 2) throw new Error('row_number không hợp lệ.');

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheetName = String(targetSheetName || WEBAPP_CONFIG.SHEET_NHAP).trim();
    const allowedSheets = [WEBAPP_CONFIG.SHEET_NHAP, WEBAPP_CONFIG.SHEET_VBQPPL];
    if (allowedSheets.indexOf(sheetName) === -1) throw new Error('Sheet update không được hỗ trợ: ' + sheetName);

    const sheet = ss.getSheetByName(sheetName);
    if (!sheet) throw new Error('Không tìm thấy sheet: ' + sheetName);
    if (rowNum > sheet.getLastRow()) throw new Error('row_number không tồn tại trong sheet ' + sheetName + ': ' + rowNum);

    const headerInfo = getHeaderInfo_(sheet);
    const headers = headerInfo.headers;
    const restoreIndex = headers.indexOf(PLANNER_RESTORE_COLUMN_);
    if (sheetName === WEBAPP_CONFIG.SHEET_NHAP && restoreIndex >= 0 &&
        restoreNeedsReview_(sheet.getRange(rowNum, restoreIndex + 1).getValue())) {
      return {ok: false, error: 'RESTORE_NEEDS_REVIEW', message: 'Cần đối soát lần khôi phục trước.'};
    }
    
    const updates = payload.updates || {};
    if ([PLANNER_JOB_COLUMN_, PLANNER_RESTORE_COLUMN_].some(key => Object.prototype.hasOwnProperty.call(updates, key))) {
      return { ok: false, message: 'Không được ghi trực tiếp trạng thái hàng đợi Planner.' };
    }
    if (sheetName === WEBAPP_CONFIG.SHEET_VBQPPL && !payload.planner_job) {
      const values = sheet.getRange(rowNum, 1, 1, headers.length).getValues()[0];
      const record = Object.fromEntries(headers.map((label, i) => [label, values[i]]));
      if (payload.planner_record) {
        const binding = payload.planner_record;
        const raw = record[PLANNER_JOB_COLUMN_];
        if (!binding.so_hieu || binding.so_hieu !== String(record['Số hiệu'] || '').trim() ||
            binding.task_id !== String(record['Planner Task ID'] || '').trim() ||
            (binding.version && binding.version !== plannerRestoreVersion_(record, verifiedPlannerJob_(raw, record)))) {
          return {ok: false, error: 'PLANNER_RECORD_CHANGED', message: 'Thông tin Planner đã thay đổi.'};
        }
      }
      const intake = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
      const sourceHeaders = getHeaderInfo_(intake).headers;
      const receiptIndex = sourceHeaders.indexOf(PLANNER_RESTORE_COLUMN_);
      if (receiptIndex >= 0 && intake.getLastRow() >= 2) {
        const key = plannerDocumentKey_(record);
        const blocked = key && intake.getRange(2, 1, intake.getLastRow() - 1, sourceHeaders.length).getValues()
          .some(row => restoreNeedsReview_(row[receiptIndex]) &&
            plannerDocumentKey_(Object.fromEntries(sourceHeaders.map((header, i) => [header, row[i]]))) === key);
        if (blocked) return {ok: false, error: 'RESTORE_NEEDS_REVIEW', message: 'Văn bản đang được khôi phục hoặc cần đối soát.'};
      }
    }
    if (sheetName === WEBAPP_CONFIG.SHEET_VBQPPL && payload.planner_job) {
      const current = plannerJobAtRow_(sheet, headers, rowNum);
      if (!current || current.job.state !== 'processing' || current.job.id !== payload.planner_job.id ||
          current.job.lease !== payload.planner_job.lease || !plannerJobMatches_(current)) {
        return { ok: false, message: 'Không xác minh được định danh và lượt xử lý Planner.' };
      }
      const existingTask = String(current.record['Planner Task ID'] || '').trim();
      if (existingTask && existingTask !== updates['Planner Task ID']) {
        return { ok: false, message: 'Văn bản đã có một liên kết Planner khác.' };
      }
    }

    Object.keys(updates).forEach(colName => {
      const colIndex = headers.indexOf(colName);

      if (colIndex >= 0) {
        // Không cho ghi nhầm "Không liên quan" vào Trạng thái xử lý
        if (sheetName === WEBAPP_CONFIG.SHEET_NHAP && colName === 'Trạng thái xử lý' && updates[colName] === STATUS_KHONG_LIEN_QUAN) return;

        sheet.getRange(rowNum, colIndex + 1).setValue(updates[colName]);
      }
    });

    // Đóng dấu ngày khi Dashboard/API đổi Trạng thái duyệt
    if (sheetName === WEBAPP_CONFIG.SHEET_NHAP) {
      stampIrrelevantDateIfNeeded_(sheet, headers, rowNum, updates);
    }

    SpreadsheetApp.flush();

    return { 
      ok: true, 
      message: 'Đã lưu thông tin thành công!',
      row_number: rowNum,
      sheet_name: sheetName
    };

  } catch (err) {
    if (heldAdminLock) return {ok: false, error: 'UPDATE_UNVERIFIED', message: 'Chưa xác minh được kết quả cập nhật văn bản.'};
    return { ok: false, message: 'Lỗi đồng bộ Sheet: ' + err.message };
  } finally {
    if (!heldAdminLock) lock.releaseLock();
  }
}
function stampIrrelevantDateIfNeeded_(sheet, headers, rowNumber, updates) {
  const statusColName = COL_TRANG_THAI_DUYET;
  const dateColName = COL_NGAY_CHUYEN_TRANG_THAI;

  const statusIdx = headers.indexOf(statusColName);
  let dateIdx = headers.indexOf(dateColName);

  if (statusIdx < 0) return;

  // Nếu gọi từ API mà không cập nhật Trạng thái duyệt thì không làm gì
  if (updates && !Object.prototype.hasOwnProperty.call(updates, statusColName)) {
    return;
  }

  // Nếu chưa có cột ngày thì tự tạo ở cuối sheet
  if (dateIdx < 0) {
    dateIdx = headers.length;
    sheet.getRange(1, dateIdx + 1).setValue(dateColName);
    headers.push(dateColName);
  }

  const newStatus = updates && Object.prototype.hasOwnProperty.call(updates, statusColName)
    ? String(updates[statusColName] || '').trim()
    : String(sheet.getRange(rowNumber, statusIdx + 1).getValue() || '').trim();

  const dateCell = sheet.getRange(rowNumber, dateIdx + 1);

  if (newStatus === STATUS_KHONG_LIEN_QUAN) {
    if (!dateCell.getValue()) {
      dateCell.setValue(new Date());
    }
  } else {
    // Nếu khôi phục hoặc đổi sang trạng thái khác thì xóa mốc ngày
    dateCell.clearContent();
  }
}
function apiIsDuplicateSoHieu_(sheetVbqppl, soHieu) {
  if (!soHieu) return false;

  const h = getHeaderInfo_(sheetVbqppl).headers;
  const idx = h.indexOf('Số hiệu');

  if (idx < 0 || sheetVbqppl.getLastRow() < 2) return false;

  const targetRaw = String(soHieu || '').trim();
  const targetNormalized = normalizeDocNumberForMatch_(targetRaw);

  const allSoHieu = sheetVbqppl
    .getRange(2, idx + 1, sheetVbqppl.getLastRow() - 1, 1)
    .getValues()
    .flat();

  return allSoHieu.some(x => {
    const currentRaw = String(x || '').trim();

    if (currentRaw === targetRaw) return true;

    const currentNormalized = normalizeDocNumberForMatch_(currentRaw);

    return currentNormalized && targetNormalized && currentNormalized === targetNormalized;
  });
}

function updateStatusInRow_(sheet, headers, row, duyet, xuly, transferTime) {
  const d = headers.indexOf('Trạng thái duyệt');
  const x = headers.indexOf('Trạng thái xử lý');
  const t = headers.indexOf(COL_NGAY_CHUYEN_TRANG_THAI);
  if (d >= 0 && duyet) sheet.getRange(row, d + 1).setValue(duyet);
  if (x >= 0 && xuly) sheet.getRange(row, x + 1).setValue(xuly);
  if (t >= 0 && transferTime) sheet.getRange(row, t + 1).setValue(transferTime);
}

/* =========================================================================================
 * PHẦN XỬ LÝ IMPORT PYTHON
 * ========================================================================================= */

function processPayload_(payload, luocDoData, options) {
  // P0-fix: bọc toàn bộ đường đọc-ghi bằng ScriptLock, giống apiTransferRecord_() /
  // apiUpdateRecord_() — tránh nhiều execution import_vbqppl_nhap chồng lên nhau
  // và cùng tính ra "next row" giống nhau (đã xác nhận: cả batch 12 văn bản đều
  // trả về row_number: 276, không văn bản nào thực sự tồn tại trong sheet).
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) {
    throw new Error('Hệ thống Google đang bận, không lấy được lock để ghi VBQPPL_Nhap. Vui lòng thử lại.');
  }
  try {
    const skipCheck = shouldSkipPayloadBeforeWrite_(payload);
    const soHieu = String(payload['Số hiệu'] || '').trim();
    if (skipCheck.skip) return { write_result: skippedImportWriteResult_(soHieu, skipCheck.code, skipCheck.message) };

    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheetVbqppl = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL);
    const sheetNhap = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
    if (!sheetVbqppl) throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_VBQPPL);
    if (!sheetNhap) throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_NHAP);

    const headerInfo = getHeaderInfo_(sheetNhap);
    if (!headerInfo.map['Số hiệu']) throw new Error('Sheet VBQPPL_Nhap thiếu cột Số hiệu.');
    const intakeRows = indexIntakeRowsByNumber_(sheetNhap, headerInfo.map['Số hiệu']);
    const existing = intakeRows.get(normalizeDocNumberForMatch_(soHieu)) || [];
    if (existing.length > 1) {
      return { write_result: skippedImportWriteResult_(soHieu, 'AMBIGUOUS_INTAKE_MATCH', 'Có nhiều dòng trùng số hiệu trong VBQPPL_Nhap.') };
    }
    const targetRow = existing[0] || 0;
    const approvalCol = headerInfo.map[COL_TRANG_THAI_DUYET];
    if (!approvalCol) throw new Error('Sheet VBQPPL_Nhap thiếu cột Trạng thái duyệt.');
    const oldRow = targetRow ? sheetNhap.getRange(targetRow, 1, 1, headerInfo.headers.length).getValues()[0] : [];
    if (restoreNeedsReview_(oldRow[headerInfo.map[PLANNER_RESTORE_COLUMN_] - 1])) {
      return {write_result: skippedImportWriteResult_(soHieu, 'RESTORE_NEEDS_REVIEW', 'Cần đối soát lần khôi phục trước.')};
    }
    const status = String(oldRow[approvalCol - 1] || '').trim();
    if (status && !isPendingIntakeStatus_(status)) {
      const writeResult = skippedImportWriteResult_(soHieu, 'INTAKE_STATUS_PROTECTED', 'Trạng thái của dòng hiện tại không cho phép import tự động cập nhật.');
      return { write_result: writeResult };
    }

    const id = resolveDocumentId_(ss, sheetNhap, sheetVbqppl, soHieu, documentIdsFromObject_(payload));
    if (id.code) return { write_result: skippedImportWriteResult_(soHieu, id.code, id.message) };

    const vbqpplIndexInfo = buildVbqpplIndex_(sheetVbqppl);
    const matchResult = matchRelationships_(luocDoData, vbqpplIndexInfo.index);
    const basisCol = headerInfo.map['Gợi ý căn cứ pháp lý'];
    const existingBasis = options?.update_only_blank_fields === true ? oldRow[basisCol - 1] : '';
    const finalPayload = applyMatchResultToPayload_(payload, matchResult, options || {}, existingBasis);
    documentIdHeaders_(finalPayload).forEach(h => delete finalPayload[h]);
    delete finalPayload[PLANNER_RESTORE_COLUMN_];
    delete finalPayload[PLANNER_JOB_COLUMN_];
    finalPayload[WEBAPP_CONFIG.COL_ID] = id.value;
    const writeResult = upsertToNhapSheet_(sheetNhap, finalPayload, headerInfo, targetRow, oldRow, options || {});
    // Dropdown quan hệ có thể tham chiếu cột Số hiệu. Đưa dòng mới vào nguồn trước khi xác thực.
    SpreadsheetApp.flush();
    const reverse = syncReverseGuidanceLinks_(sheetNhap, headerInfo.map, intakeRows, soHieu, matchResult.report, options || {});
    if (reverse.deferred.length) {
      const noteCol = headerInfo.map[COL_RELATIONSHIP_NOTE];
      const noteCell = noteCol ? sheetNhap.getRange(writeResult.row_number, noteCol) : null;
      const existingNote = noteCell ? noteCell.getValue() : finalPayload[COL_RELATIONSHIP_NOTE];
      const noteLines = reverse.deferred.map(item =>
        'Chờ cập nhật quan hệ ngược: ' + [item.so_hieu, item.column, item.message].join(' | '));
      finalPayload[COL_RELATIONSHIP_NOTE] = mergeRelationshipNotes_(existingNote, noteLines.join('\n'));
      if (noteCell && finalPayload[COL_RELATIONSHIP_NOTE] !== existingNote) noteCell.setValue(finalPayload[COL_RELATIONSHIP_NOTE]);
    }
    if (reverse.updated.length || reverse.deferred.length) SpreadsheetApp.flush();
    return { write_result: writeResult, matched_payload: finalPayload, match_report: matchResult.report,
      reverse_relationships: reverse, vbqppl_index_count: vbqpplIndexInfo.count };
  } finally {
    lock.releaseLock();
  }
}

function skippedImportWriteResult_(soHieu, code, message) {
  return { action: 'skipped', reason_code: code, reason_message: message, so_hieu: soHieu };
}

function isPendingIntakeStatus_(status) {
  return status === STATUS_CHO_KIEM_TRA || status === 'Cần kiểm tra';
}

function indexIntakeRowsByNumber_(sheet, numberCol) {
  const index = new Map();
  const rowCount = sheet.getLastRow() - 1;
  if (rowCount < 1) return index;
  sheet.getRange(2, numberCol, rowCount, 1).getValues().forEach(([value], offset) => {
    const key = normalizeDocNumberForMatch_(value);
    if (!key) return;
    if (!index.has(key)) index.set(key, []);
    index.get(key).push(offset + 2);
  });
  return index;
}

function parseRelationshipCellValues_(raw) {
  return uniqueList_(String(raw || '').replace(/\r/g, '\n').split(/[\n,;]+/).map(s => String(s || '').trim()).filter(Boolean));
}

function isValueAllowedByValidation_(cell, value) {
  const rule = cell.getDataValidation();
  const v = String(value || '').trim();
  if (!rule || !v) return true;
  const criteriaType = rule.getCriteriaType();
  const args = rule.getCriteriaValues() || [];
  if (criteriaType === SpreadsheetApp.DataValidationCriteria.VALUE_IN_LIST) {
    const allowed = (args[0] || []).map(x => String(x || '').trim());
    return allowed.indexOf(v) !== -1;
  }
  if (criteriaType === SpreadsheetApp.DataValidationCriteria.VALUE_IN_RANGE) {
    const range = args[0];
    if (!range) return true;
    const allowed = range.getDisplayValues().flat().map(x => String(x || '').trim()).filter(Boolean);
    return allowed.indexOf(v) !== -1;
  }
  return true;
}

function syncReverseGuidanceLinks_(sheet, columns, intakeRows, currentSoHieu, report, options) {
  const result = { updated: [], deferred: [] };
  const currentKey = normalizeDocNumberForMatch_(currentSoHieu);
  const separator = String(options.relationship_cell_strategy || '').toLowerCase() === 'multi_line' ? '\n' : ', ';
  const rules = [
    ['Văn bản căn cứ', 'Hướng dẫn thực hiện'],
    ['Văn bản sửa đổi, bổ sung', 'Sửa đổi, bổ sung cho']
  ];
  for (const [heading, column] of rules) {
    const targets = new Map(report[heading].matched_details.map(item =>
      [normalizeDocNumberForMatch_(item.so_hieu_trong_vbqppl), item.so_hieu_trong_vbqppl]));
    for (const [key, soHieu] of targets) {
      if (!key || key === currentKey) continue;
      const rows = intakeRows.get(key) || [];
      const item = { so_hieu: soHieu, column: column, row_number: rows.length === 1 ? rows[0] : null };
      try {
        const outcome = appendReverseRelationship_(sheet, columns, rows, column, currentSoHieu, currentKey, separator);
        if (outcome.updated) result.updated.push(item);
        if (outcome.reason) result.deferred.push(Object.assign(item, outcome));
      } catch (error) {
        result.deferred.push(Object.assign(item, { reason: 'REVERSE_UPDATE_FAILED', message: 'Không kiểm tra hoặc cập nhật được ô đích' }));
      }
    }
  }
  return result;
}

function appendReverseRelationship_(sheet, columns, rows, column, soHieu, key, separator) {
  if (!rows.length) return { reason: 'TARGET_NOT_IN_INTAKE', message: 'Chưa có dòng đích tại VBQPPL_Nhap' };
  if (rows.length > 1) return { reason: 'AMBIGUOUS_INTAKE_MATCH', message: 'Có nhiều dòng đích cùng số hiệu' };
  if (!columns[column] || !columns[COL_TRANG_THAI_DUYET]) {
    return { reason: 'TARGET_COLUMNS_UNAVAILABLE', message: 'Thiếu cột đích hoặc cột trạng thái duyệt' };
  }
  const cell = sheet.getRange(rows[0], columns[column]);
  const current = String(cell.getValue() || '');
  if (parseRelationshipCellValues_(current).some(value => normalizeDocNumberForMatch_(value) === key)) return {};
  const statusCell = sheet.getRange(rows[0], columns[COL_TRANG_THAI_DUYET]);
  const status = String(statusCell.getValue() || '').trim();
  if (!isPendingIntakeStatus_(status)) {
    return status
      ? { reason: 'TARGET_STATUS_PROTECTED', message: 'Trạng thái đích: ' + status }
      : { reason: 'TARGET_STATUS_UNKNOWN', message: 'Chưa xác nhận trạng thái dòng đích' };
  }
  if (cell.getFormula()) return { reason: 'TARGET_HAS_FORMULA', message: 'Ô đích có công thức' };
  if (!isValueAllowedByValidation_(cell, soHieu)) {
    return { reason: 'TARGET_VALIDATION_REJECTS_VALUE', message: 'Số hiệu chưa được phép trong ô đích' };
  }
  if (String(statusCell.getValue() || '').trim() !== status || String(cell.getValue() || '') !== current || cell.getFormula()) {
    return { reason: 'TARGET_CHANGED', message: 'Dòng đích đã thay đổi trong lúc kiểm tra' };
  }
  cell.setValue(current.trim() ? current + separator + soHieu : soHieu);
  return { updated: true };
}

function isDocumentIdHeader_(header) {
  return String(header).trim().normalize('NFC').toUpperCase() === WEBAPP_CONFIG.COL_ID;
}

function documentIdHeaders_(record) {
  return Object.keys(record).filter(isDocumentIdHeader_);
}

function documentIdsFromObject_(record) {
  return documentIdHeaders_(record).map(h => String(record[h] ?? '').trim()).filter(Boolean);
}

function resolveDocumentId_(ss, intake, master, number, proposedIds) {
  const numberKey = normalizeDocNumberForMatch_(number);
  const assigned = new Map();
  const otherIds = new Set();
  function recordId(rawId, rawNumber) {
    const id = String(rawId ?? '').trim();
    if (!id) return;
    const key = id.toUpperCase();
    if (normalizeDocNumberForMatch_(rawNumber) === numberKey) {
      if (!assigned.has(key)) assigned.set(key, id);
    } else {
      otherIds.add(key);
    }
  }

  for (const sheet of [intake, master]) {
    const header = getHeaderInfo_(sheet);
    const idCol = header.headers.findIndex(isDocumentIdHeader_) + 1;
    const numberCol = header.map[WEBAPP_CONFIG.COL_SO_HIEU];
    if (!idCol || !numberCol) throw new Error('Thiếu cột định danh văn bản.');
    const count = sheet.getLastRow() - 1;
    if (count < 1) continue;
    const ids = sheet.getRange(2, idCol, count, 1).getValues();
    const numbers = sheet.getRange(2, numberCol, count, 1).getValues();
    ids.forEach(([id], row) => recordId(id, numbers[row][0]));
  }
  const archive = ss.getSheetByName('VBQPPL_HetHieuLuc');
  if (archive) {
    const values = archive.getDataRange().getValues();
    const originalCol = values[0].indexOf('Dữ liệu dòng gốc JSON');
    const numberCol = values[0].indexOf('Số hiệu bị xử lý');
    if (originalCol < 0 || numberCol < 0) throw new Error('Thiếu cột định danh văn bản hết hiệu lực.');
    for (const row of values.slice(1)) {
      if (!row[originalCol]) continue;
      const original = JSON.parse(row[originalCol]);
      for (const id of documentIdsFromObject_(original)) recordId(id, original[WEBAPP_CONFIG.COL_SO_HIEU] || row[numberCol]);
    }
  }

  const proposals = new Set(proposedIds.map(id => id.toUpperCase()));
  if (assigned.size > 1 || (!assigned.size && proposals.size > 1)) {
    return { code: 'DOCUMENT_ID_AMBIGUOUS', message: 'Văn bản có nhiều ID nội bộ khác nhau. Cần đối chiếu thủ công.' };
  }
  const value = assigned.values().next().value || proposedIds[0] || '';
  if (value && otherIds.has(value.toUpperCase())) {
    return { code: 'DOCUMENT_ID_CONFLICT', message: 'ID nội bộ ' + value + ' đã gắn với văn bản khác. Cần đối chiếu thủ công.' };
  }
  return { value: value };
}

function buildVbqpplIndex_(sheet) {
  const values = sheet.getDataRange().getValues();
  if (values.length < 2) throw new Error('Sheet VBQPPL chưa có dữ liệu.');
  const headers = values[0].map(String);
  const idColIndex = headers.findIndex(isDocumentIdHeader_);
  const soHieuColIndex = headers.indexOf(WEBAPP_CONFIG.COL_SO_HIEU);
  if (idColIndex === -1) throw new Error('Thiếu cột: ' + WEBAPP_CONFIG.COL_ID);
  if (soHieuColIndex === -1) throw new Error('Thiếu cột: ' + WEBAPP_CONFIG.COL_SO_HIEU);

  const index = {};
  for (let r = 1; r < values.length; r++) {
    const idVanBan = String(values[r][idColIndex] || '').trim();
    const soHieu = String(values[r][soHieuColIndex] || '').trim();
    if (!idVanBan || !soHieu) continue;
    const key = normalizeDocNumberForMatch_(soHieu);
    if (!key || index[key]) continue;
    index[key] = { id_van_ban: idVanBan, so_hieu: soHieu, row_number: r + 1 };
  }
  return { index: index, count: Object.keys(index).length };
}

function normalizeDocNumberForMatch_(value) {
  let text = String(value || '').trim();
  if (!text) return '';
  text = text.replace(/Đ/g, 'D').replace(/đ/g, 'd').normalize('NFD').replace(/[\u0300-\u036f]/g, '').toUpperCase();
  return text.replace(/[‐-‒–—−]/g, '-').replace(/\s+/g, '').replace(/-/g, '').replace(/\./g, '');
}

function getPrimaryItemsFromHeading_(relationships, heading) {
  const data = relationships[heading] || {};
  const items = Array.isArray(data.items) ? data.items : [];
  const result = [];
  items.forEach(item => {
    let primaryNumber = String(item.so_hieu_chinh || '').trim();
    if (!primaryNumber) {
      const fallback = Array.isArray(item.so_hieu_tim_duoc) ? item.so_hieu_tim_duoc : [];
      primaryNumber = String(fallback[0] || '').trim();
    }
    if (!primaryNumber) return;
    result.push({ so_hieu_chinh: primaryNumber, noi_dung: String(item.noi_dung || '').trim() });
  });
  return result;
}

function matchRelationships_(luocDoData, vbqpplIndex) {
  const relationships = luocDoData.quan_he_phap_ly_theo_luoc_do || {};
  const allTrackedHeadings = ['Văn bản căn cứ', 'Văn bản được hướng dẫn', 'Văn bản hướng dẫn', 'Văn bản hết hiệu lực', 'Văn bản bị quy định hết hiệu lực', 'Văn bản hết hiệu lực một phần', 'Văn bản được hợp nhất', 'Văn bản bị đình chỉ', 'Văn bản bị đình chỉ một phần', 'Văn bản được đính chính', 'Văn bản thay thế', 'Văn bản quy định hết hiệu lực', 'Văn bản quy định hết hiệu lực một phần', 'Văn bản hợp nhất', 'Văn bản đình chỉ', 'Văn bản đình chỉ một phần', 'Văn bản đính chính', 'Văn bản sửa đổi, bổ sung', 'Văn bản bị sửa đổi, bổ sung'];
  const noteOnlyHeadings = ['Văn bản hướng dẫn', 'Văn bản hết hiệu lực', 'Văn bản bị quy định hết hiệu lực', 'Văn bản hết hiệu lực một phần', 'Văn bản được hợp nhất', 'Văn bản bị đình chỉ', 'Văn bản bị đình chỉ một phần', 'Văn bản được đính chính', 'Văn bản thay thế', 'Văn bản quy định hết hiệu lực', 'Văn bản quy định hết hiệu lực một phần', 'Văn bản hợp nhất', 'Văn bản đình chỉ', 'Văn bản đình chỉ một phần', 'Văn bản đính chính'];
  const rules = [
    { heading: 'Văn bản căn cứ', official_column: 'Căn cứ pháp lý' },
    { heading: 'Văn bản được hướng dẫn', official_column: 'Hướng dẫn thực hiện' },
    { heading: 'Văn bản bị sửa đổi, bổ sung', official_column: 'Sửa đổi, bổ sung cho' },
    { heading: 'Văn bản sửa đổi, bổ sung', official_column: 'Sửa đổi, bổ sung bởi' },
  ];

  const report = {};
  const missingGroups = {};
  rules.forEach(rule => {
    const items = getPrimaryItemsFromHeading_(relationships, rule.heading);
    const matchedIds = [];
    const matchedDetails = [];
    const missingItems = [];
    items.forEach(item => {
      const key = normalizeDocNumberForMatch_(item.so_hieu_chinh);
      if (key && vbqpplIndex[key]) {
        const m = vbqpplIndex[key];
        matchedIds.push(m.id_van_ban);
        matchedDetails.push({ so_hieu_tu_luoc_do: item.so_hieu_chinh, id_van_ban: m.id_van_ban, so_hieu_trong_vbqppl: m.so_hieu, row_number: m.row_number, noi_dung_luoc_do: item.noi_dung });
      } else {
        missingItems.push({ so_hieu_tu_luoc_do: item.so_hieu_chinh, noi_dung_luoc_do: item.noi_dung });
      }
    });
    report[rule.heading] = { official_column: rule.official_column, items_from_luoc_do: items, matched_ids: uniqueList_(matchedIds), matched_details: matchedDetails, missing_items: missingItems };
    if (missingItems.length) missingGroups[rule.heading] = { official_column: rule.official_column, missing_items: missingItems };
  });

  const noteItems = [];
  const allMissingDocNumbers = [];
  noteOnlyHeadings.forEach(heading => {
    const items = getPrimaryItemsFromHeading_(relationships, heading);
    items.forEach(it => { const so = String(it.so_hieu_chinh || '').trim(); if (so) noteItems.push(`${heading} - ${so}`); });
  });
  allTrackedHeadings.forEach(heading => {
    const items = getPrimaryItemsFromHeading_(relationships, heading);
    items.forEach(it => { const so = String(it.so_hieu_chinh || '').trim(); const key = normalizeDocNumberForMatch_(so); if (so && key && !vbqpplIndex[key]) allMissingDocNumbers.push(so); });
  });
  return { report: report, missing_groups: missingGroups, has_missing: Object.keys(missingGroups).length > 0, note_items: uniqueList_(noteItems), missing_doc_numbers: uniqueList_(allMissingDocNumbers) };
}

function resolveRelationshipCellValue_(ids, soHieus, mode, cellStrategy) {
  const values = (mode === 'id_van_ban') ? ids : soHieus;
  const normalized = uniqueList_(values);
  const strategy = String(cellStrategy || 'multi_select').toLowerCase();
  if (strategy === 'multi_line') return normalized.join('\n');
  if (strategy === 'multi_select') return normalized.join(', ');
  return normalized.length ? normalized[0] : '';
}

function normalizeRelationshipStatus_(value) {
  const allowed = ['Chưa quét', 'Đã gợi ý', 'Cần kiểm tra thủ công', 'Cần xác nhận', 'Lỗi quét'];
  const text = String(value || '').trim();
  return (allowed.indexOf(text) !== -1) ? text : 'Đã gợi ý';
}

function mergeRelationshipNotes_(existing, incoming) {
  const original = String(existing ?? '');
  const lines = new Set(original.split(/\r?\n/).map(line => line.trim()));
  const additions = String(incoming ?? '').split(/\r?\n/).map(line => line.trim()).filter(line => {
    if (!line || lines.has(line)) return false;
    lines.add(line);
    return true;
  });
  if (!additions.length) return original;
  return original + (original && !original.endsWith('\n') ? '\n' : '') + additions.join('\n');
}

function applyMatchResultToPayload_(payload, matchResult, options, existingBasis) {
  const finalPayload = Object.assign({}, payload);
  let mode = String((options && options.relationship_value_mode) || 'so_hieu').toLowerCase();
  if (mode !== 'id_van_ban') mode = 'so_hieu';
  let cellStrategy = String((options && options.relationship_cell_strategy) || 'multi_select').toLowerCase();
  if (['first_only', 'multi_line', 'multi_select'].indexOf(cellStrategy) === -1) cellStrategy = 'multi_select';

  Object.keys(matchResult.report).forEach(heading => {
    const item = matchResult.report[heading];
    const ids = item.matched_ids || [];
    const soHieus = (item.matched_details || []).map(d => d.so_hieu_trong_vbqppl || d.so_hieu_tu_luoc_do || '');
    finalPayload[item.official_column] = resolveRelationshipCellValue_(ids, soHieus, mode, cellStrategy);
  });

  finalPayload['Văn bản chưa có trong danh mục'] = (matchResult.missing_doc_numbers || []).join(', ');
  // Tránh bổ sung nhãn ngược chiều từ Lược đồ cho căn cứ đã ghi nhận.
  const basisNumbers = new Set(parseRelationshipCellValues_(existingBasis).map(normalizeDocNumberForMatch_));
  const guidancePrefix = 'Văn bản hướng dẫn - ';
  const extraNote = (matchResult.note_items || []).filter(note =>
    !note.startsWith(guidancePrefix) || !basisNumbers.has(normalizeDocNumberForMatch_(note.slice(guidancePrefix.length)))
  ).join('\n');
  finalPayload[COL_RELATIONSHIP_NOTE] = mergeRelationshipNotes_(finalPayload[COL_RELATIONSHIP_NOTE], extraNote);
  finalPayload['Trạng thái quan hệ pháp lý'] = normalizeRelationshipStatus_(finalPayload['Trạng thái quan hệ pháp lý']);
  return finalPayload;
}

function upsertToNhapSheet_(sheet, payload, headerInfo, targetRow, oldRowValues, options) {
  const headers = headerInfo.headers;
  const soHieu = String(payload['Số hiệu'] || '').trim();
  const newRowValues = headers.map(h => payload[isDocumentIdHeader_(h) ? WEBAPP_CONFIG.COL_ID : h] ?? '');
  if (targetRow > 0) {
    headers.forEach((h, i) => {
      const oldValue = oldRowValues[i];
      const newValue = newRowValues[i];
      if (!String(newValue).trim()) return;
      const protectedCol = isDocumentIdHeader_(h) || MANUAL_PROTECTED_COLUMNS.includes(h);
      const merged = h === COL_RELATIONSHIP_NOTE ? mergeRelationshipNotes_(oldValue, newValue) : newValue;
      if (merged === oldValue) return;
      if (h !== COL_RELATIONSHIP_NOTE && String(oldValue ?? '').trim() &&
          (protectedCol || options.update_only_blank_fields === true)) return;
      const cell = sheet.getRange(targetRow, i + 1);
      if (!cell.getFormula()) cell.setValue(merged);
    });
    return { action: 'updated', row_number: targetRow, so_hieu: soHieu };
  }
  sheet.appendRow(newRowValues);
  sheet.getRange(sheet.getLastRow(), 1, 1, headers.length).setFontWeight('normal');
  return { action: 'inserted', row_number: sheet.getLastRow(), so_hieu: soHieu };
}

function getHeaderInfo_(sheet) {
  const lastCol = sheet.getLastColumn();
  if (lastCol < 1) throw new Error('Sheet không có header.');
  const headers = sheet.getRange(1, 1, 1, lastCol).getValues()[0].map(v => String(v || '').trim());
  const map = {};
  headers.forEach((h, i) => { if (h) map[h] = i + 1; });
  return { headers: headers, map: map };
}

function findRowByValue_(sheet, colNumber, value) {
  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return -1;

  const values = sheet.getRange(2, colNumber, lastRow - 1, 1).getValues();
  const targetRaw = String(value || '').trim();

  if (!targetRaw) return -1;

  // 1. Ưu tiên khớp chính xác trước
  for (let i = 0; i < values.length; i++) {
    const currentRaw = String(values[i][0] || '').trim();

    if (currentRaw === targetRaw) {
      return i + 2;
    }
  }

  // 2. Nếu không khớp chính xác, khớp bằng chuẩn hóa số hiệu
  const targetNormalized = normalizeDocNumberForMatch_(targetRaw);

  if (!targetNormalized) return -1;

  for (let i = 0; i < values.length; i++) {
    const currentNormalized = normalizeDocNumberForMatch_(values[i][0]);

    if (currentNormalized && currentNormalized === targetNormalized) {
      return i + 2;
    }
  }

  return -1;
}

function shouldSkipPayloadBeforeWrite_(payload) {
  const allowedTypes = ['Bộ luật', 'Luật', 'Nghị định', 'Thông tư'];
  const skipTypes = ['Chỉ thị', 'Quyết định', 'Văn bản hợp nhất', 'Công văn'];
  const soHieu = String(payload['Số hiệu'] || '').trim();
  const loaiVanBan = String(payload['Loại văn bản'] || '').trim();
  const tenVanBan = String(payload['Tên văn bản'] || '').toLowerCase();
  const linkVanBan = String(payload['Link Văn bản'] || '').toLowerCase();
  if (!soHieu) return { skip: true, code: 'MISSING_SO_HIEU', message: 'Bỏ qua vì thiếu Số hiệu.' };
  if (skipTypes.indexOf(loaiVanBan) !== -1) return { skip: true, code: 'SKIP_DOC_TYPE', message: 'Bỏ qua vì Loại văn bản không dùng: ' + loaiVanBan };
  if (allowedTypes.indexOf(loaiVanBan) === -1) return { skip: true, code: 'DOC_TYPE_NOT_ACCEPTED', message: 'Bỏ qua vì Loại văn bản không thuộc nhóm dùng cho VBQPPL_Nhap: ' + loaiVanBan };
  const excludedKeywords = ['van-ban-hop-nhat', 'văn bản hợp nhất', 'vbhn', 'chi-thi', 'chỉ thị', 'quyet-dinh', 'quyết định', 'cong-van', 'công văn'];
  for (const keyword of excludedKeywords) if (tenVanBan.indexOf(keyword) !== -1 || linkVanBan.indexOf(keyword) !== -1) return { skip: true, code: 'EXCLUDED_KEYWORD', message: 'Bỏ qua vì chứa từ khóa loại trừ: ' + keyword };
  return { skip: false, code: '', message: '' };
}

function jsonResponse_(obj) {
  const body = Object.assign({}, obj);
  if (CURRENT_CORRELATION_ID_ && body.correlationId === undefined) {
    body.correlationId = CURRENT_CORRELATION_ID_;
  }
  return ContentService.createTextOutput(JSON.stringify(body)).setMimeType(ContentService.MimeType.JSON);
}

// Hàm lấy TOÀN BỘ dữ liệu từ Kho VBQPPL chính
function apiGetAllRecords_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheetVB = ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL); 
  if (!sheetVB) throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_VBQPPL);

  const lastRow = sheetVB.getLastRow();
  if (lastRow < 2) return [];

  const headers = getHeaderInfo_(sheetVB).headers;
  const values = sheetVB.getRange(2, 1, lastRow - 1, headers.length).getValues();
  const restoreStatuses = new Map();
  const intake = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
  if (intake && intake.getLastRow() >= 2) {
    const intakeHeaders = getHeaderInfo_(intake).headers;
    const restoreIndex = intakeHeaders.indexOf(PLANNER_RESTORE_COLUMN_);
    if (restoreIndex >= 0) {
      const intakeValues = intake.getRange(2, 1, intake.getLastRow() - 1, intakeHeaders.length).getValues();
      for (const row of intakeValues) {
        const status = plannerRestoreStatus_(row[restoreIndex]);
        if (status && status !== 'restored') {
          const record = Object.fromEntries(intakeHeaders.map((name, i) => [name, row[i]]));
          const key = plannerDocumentKey_(record);
          restoreStatuses.set(key, restoreStatuses.has(key) ? 'review' : status);
        }
      }
    }
  }
  
  const allData = [];
  for (let i = 0; i < values.length; i++) {
    const rowObj = { _rowNumber: i + 2 }; 
    headers.forEach((h, colIdx) => {
      if (h !== PLANNER_JOB_COLUMN_ && h !== PLANNER_RESTORE_COLUMN_) rowObj[h] = values[i][colIdx];
    });
    const raw = values[i][headers.indexOf(PLANNER_JOB_COLUMN_)];
    const job = verifiedPlannerJob_(raw, rowObj);
    const key = plannerDocumentKey_(rowObj);
    rowObj.planner_restore_status = restoreStatuses.get(key) || '';
    rowObj.planner_queue_state = plannerDisplayState_(rowObj, job, raw, rowObj.planner_restore_status === 'review');
    rowObj.planner_restore_version = plannerRestoreVersion_(rowObj, job);
    allData.push(rowObj);
  }
  return allData;
}

// Nhãn hiển thị (đúng như checkbox trên Google Form) -> mã nội bộ dùng chung với Dashboard
// (INCOMING_ENTITY_LABELS trong Dashboard/index.html). Phải khớp chính xác text của form.
const INCOMING_ENTITY_LABEL_TO_CODE_ = {
  'Công ty Cổ phần Phát triển Giáo dục H.A.S': 'COMPANY_HAS',
  'Trường Tiểu học H.A.S': 'PRIMARY_HAS',
  'Trường THCS H.A.S': 'THCS_HAS',
  'Trường THPT H.A.S': 'THPT_HAS',
  'Trường Tiểu học và Trung học Cơ sở Hanoi Adelaide School': 'PRIMARY_THCS_HANOI_ADELAIDE'
};

// Hàm lấy danh sách "Văn bản đến" từ sheet phản hồi Google Form — nằm ở một spreadsheet
// riêng (không phải spreadsheet chứa VBQPPL/VBQPPL_Nhap), cấu hình trong WEBAPP_CONFIG
// (INCOMING_FORM_SPREADSHEET_ID / INCOMING_FORM_SHEET_NAME).
function apiGetIncomingDocuments_() {
  const props = PropertiesService.getScriptProperties();
  const staging = props.getProperty('DEPLOYMENT_ENVIRONMENT') === 'staging';
  const spreadsheetId = staging
    ? props.getProperty('STAGING_INCOMING_FORM_SPREADSHEET_ID')
    : WEBAPP_CONFIG.INCOMING_FORM_SPREADSHEET_ID;
  if (staging && (!spreadsheetId || spreadsheetId === WEBAPP_CONFIG.INCOMING_FORM_SPREADSHEET_ID)) {
    throw new Error('STAGING_INCOMING_FORM_NOT_CONFIGURED');
  }
  const sheetName = WEBAPP_CONFIG.INCOMING_FORM_SHEET_NAME;

  const formSs = SpreadsheetApp.openById(spreadsheetId);
  const sheet = formSs.getSheetByName(sheetName);
  if (!sheet) throw new Error('Không tìm thấy sheet: ' + sheetName);

  const lastRow = sheet.getLastRow();
  if (lastRow < 2) return [];

  const headers = getHeaderInfo_(sheet).headers;
  const values = sheet.getRange(2, 1, lastRow - 1, headers.length).getValues();

  const results = [];
  for (let i = 0; i < values.length; i++) {
    // Bỏ qua dòng trắng nằm ngoài vùng dữ liệu thật — sheet.getLastRow() có thể tính dư
    // do định dạng/thao tác thủ công từng kéo dài "used range" quá dòng dữ liệu cuối cùng
    // (đã xác nhận: 100/281 dòng "Văn bản đến" rỗng ở MỌI cột, dồn ở cuối sheet).
    const isRowEmpty = values[i].every(v => v === '' || v === null || v === undefined);
    if (isRowEmpty) continue;

    const rowObj = { _rowNumber: i + 2 };
    headers.forEach((h, colIdx) => {
      let val = values[i][colIdx];
      if (val instanceof Date) {
        val = Utilities.formatDate(val, Session.getScriptTimeZone(), "dd/MM/yyyy HH:mm:ss");
      }
      // Chuẩn hoá tên cột "Lưu ý:" (form) -> "Lưu ý" (khớp key Dashboard đang đọc).
      const key = h.replace(/:\s*$/, '');
      rowObj[key] = val;
    });

    const rawDonVi = String(rowObj['Đơn vị pháp nhân liên quan'] || '');
    rowObj._donViPhapNhanValues = rawDonVi
      .split(/[\n,;]+/)
      .map(s => s.trim())
      .filter(Boolean)
      .map(label => INCOMING_ENTITY_LABEL_TO_CODE_[label] || null)
      .filter(Boolean);

    results.push(rowObj);
  }
  return results;
}

// Hàm lấy danh sách văn bản "Đã chuyển" từ sheet VBQPPL_Nhap
function apiGetTransferredRecords_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheetNhap = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
  if (!sheetNhap) throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_NHAP);
 
  const lastRow = sheetNhap.getLastRow();
  if (lastRow < 2) return [];
 
  const headers = getHeaderInfo_(sheetNhap).headers;
  const values = sheetNhap.getRange(2, 1, lastRow - 1, headers.length).getValues();
  const idxTrangThaiXuLy = headers.indexOf('Trạng thái xử lý');
 
  if (idxTrangThaiXuLy < 0) {
    throw new Error('Sheet VBQPPL_Nhap thiếu cột Trạng thái xử lý.');
  }
 
  const tz = Session.getScriptTimeZone();
  const result = [];
  const master = new Map();
  if (ss.getSheetByName(WEBAPP_CONFIG.SHEET_VBQPPL)) {
    for (const record of apiGetAllRecords_()) {
      const key = plannerDocumentKey_(record);
      if (key) master.set(key, master.has(key) ? null : record);
    }
  }
 
  for (let i = 0; i < values.length; i++) {
    const statusXuLy = String(values[i][idxTrangThaiXuLy] || '').trim();
    if (statusXuLy !== 'Đã chuyển') continue;
 
    const rowObj = { _rowNumber: i + 2 };
    headers.forEach((h, colIdx) => {
      if (h === PLANNER_RESTORE_COLUMN_ || h === PLANNER_JOB_COLUMN_) return;
      let val = values[i][colIdx];
      if (val instanceof Date) {
        val = Utilities.formatDate(val, tz, 'dd/MM/yyyy');
      }
      rowObj[h] = val;
    });
    const key = plannerDocumentKey_(rowObj);
    const canonical = master.get(key);
    const receipt = values[i][headers.indexOf(PLANNER_RESTORE_COLUMN_)];
    rowObj.planner_restore_status = plannerRestoreStatus_(receipt);
    if (rowObj.planner_restore_status === 'restored' && canonical) rowObj.planner_restore_status = '';
    rowObj.planner_queue_state = rowObj.planner_restore_status === 'review' || (key && master.has(key) && !canonical)
      ? 'review' : (canonical ? canonical.planner_queue_state : '');
    rowObj._vbqpplMatch = Boolean(canonical);
    if (canonical) {
      rowObj.planner_restore_version = canonical.planner_restore_version;
      for (const field of ['Planner Task ID', 'Planner Plan ID', 'Planner Task URL', 'Planner Sync Status',
                           'Planner Last Sync', 'Current PIC', 'Current Checkpoint', 'Next Response Due']) {
        rowObj[field] = canonical[field] || '';
      }
    }
    result.push(rowObj);
  }
 
  return result;
}
// Hàm lấy danh sách văn bản "Không liên quan"
function apiGetIrrelevantRecords_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheetNhap = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);
  if (!sheetNhap) throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_NHAP);

  const lastRow = sheetNhap.getLastRow();
  if (lastRow < 2) return [];

  const headers = getHeaderInfo_(sheetNhap).headers;
  const values = sheetNhap.getRange(2, 1, lastRow - 1, headers.length).getValues();
  const idxTrangThaiDuyet = headers.indexOf('Trạng thái duyệt');
  
  const irrelevantData = [];

  for (let i = 0; i < values.length; i++) {
    const statusDuyet = String(values[i][idxTrangThaiDuyet] || '').trim();
    
    // Chỉ lấy những dòng bị đánh dấu Không liên quan
    if (statusDuyet === 'Không liên quan') {
      const rowObj = { _rowNumber: i + 2 }; 
      headers.forEach((h, colIdx) => {
        if (h !== PLANNER_RESTORE_COLUMN_ && h !== PLANNER_JOB_COLUMN_) rowObj[h] = values[i][colIdx];
      });
      irrelevantData.push(rowObj);
    }
  }

  return irrelevantData;
}
function onEdit(e) {
  if (!e || !e.range) return;

  const sheet = e.range.getSheet();
  if (sheet.getName() !== WEBAPP_CONFIG.SHEET_NHAP) return;

  const row = e.range.getRow();
  if (row <= 1) return;

  const headers = getHeaderInfo_(sheet).headers;
  const statusIdx = headers.indexOf(COL_TRANG_THAI_DUYET);

  if (statusIdx < 0) return;

  // Chỉ xử lý khi sửa đúng cột Trạng thái duyệt
  if (e.range.getColumn() !== statusIdx + 1) return;

  const numRows = e.range.getNumRows();

  for (let i = 0; i < numRows; i++) {
    stampIrrelevantDateIfNeeded_(sheet, headers, row + i, null);
  }
}
function cleanupIrrelevantRowsAfter90Days() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) {
    return { ok: false, message: 'Hệ thống đang bận, vui lòng thử lại sau.' };
  }

  try {
    const ss = SpreadsheetApp.getActiveSpreadsheet();
    const sheet = ss.getSheetByName(WEBAPP_CONFIG.SHEET_NHAP);

    if (!sheet) {
      throw new Error('Không tìm thấy sheet: ' + WEBAPP_CONFIG.SHEET_NHAP);
    }

    const lastRow = sheet.getLastRow();
    const lastCol = sheet.getLastColumn();

    if (lastRow < 2) {
      return { ok: true, deleted_count: 0, message: 'Không có dữ liệu để dọn.' };
    }

    const headers = getHeaderInfo_(sheet).headers;

    const statusIdx = headers.indexOf(COL_TRANG_THAI_DUYET);
    const dateIdx = headers.indexOf(COL_NGAY_CHUYEN_TRANG_THAI);

    if (statusIdx < 0) {
      throw new Error('Thiếu cột: ' + COL_TRANG_THAI_DUYET);
    }

    if (dateIdx < 0) {
      throw new Error('Thiếu cột: ' + COL_NGAY_CHUYEN_TRANG_THAI);
    }

    const values = sheet
      .getRange(2, 1, lastRow - 1, lastCol)
      .getValues();

    const today = new Date();
    const rowsToDelete = [];

    for (let i = 0; i < values.length; i++) {
      const rowNumber = i + 2;
      const status = String(values[i][statusIdx] || '').trim();
      const changedAt = parseDateForCleanup_(values[i][dateIdx]);

      if (status !== STATUS_KHONG_LIEN_QUAN) continue;
      if (!changedAt) continue;

      const diffDays = Math.floor(
        (today.getTime() - changedAt.getTime()) / (1000 * 60 * 60 * 24)
      );

      if (diffDays >= IRRELEVANT_RETENTION_DAYS) {
        rowsToDelete.push(rowNumber);
      }
    }

    // Xóa từ dưới lên để không lệch dòng
    rowsToDelete
      .sort((a, b) => b - a)
      .forEach(rowNumber => {
        sheet.deleteRow(rowNumber);
      });

    if (rowsToDelete.length > 0) {
      sortSheetByColumnName_(WEBAPP_CONFIG.SHEET_NHAP, 'Ngày hiệu lực', false);

      appendDebugLog_('CLEANUP_KHONG_LIEN_QUAN_90D', {
        deleted_count: rowsToDelete.length,
        deleted_rows: rowsToDelete
      });
    }

    return {
      ok: true,
      deleted_count: rowsToDelete.length,
      message: 'Đã xóa ' + rowsToDelete.length + ' dòng Không liên quan quá 90 ngày.'
    };

  } catch (err) {
    appendDebugLog_('CLEANUP_KHONG_LIEN_QUAN_ERROR', {
      error_message: err.message,
      stack: err.stack || ''
    });

    return { ok: false, message: err.message };

  } finally {
    lock.releaseLock();
  }
}
function parseDateForCleanup_(value) {
  if (value instanceof Date && !isNaN(value.getTime())) {
    return value;
  }

  const text = String(value || '').trim();
  if (!text) return null;

  // Dạng dd/MM/yyyy hoặc dd/MM/yyyy HH:mm:ss
  const m = text.match(/^(\d{1,2})\/(\d{1,2})\/(\d{4})(?:\s+(\d{1,2}):(\d{1,2})(?::(\d{1,2}))?)?$/);

  if (m) {
    const day = Number(m[1]);
    const month = Number(m[2]) - 1;
    const year = Number(m[3]);
    const hour = Number(m[4] || 0);
    const minute = Number(m[5] || 0);
    const second = Number(m[6] || 0);

    const d = new Date(year, month, day, hour, minute, second);
    return isNaN(d.getTime()) ? null : d;
  }

  const fallback = new Date(text);
  return isNaN(fallback.getTime()) ? null : fallback;
}

function sortSheetByColumnName_(sheetName, columnName, ascending) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(sheetName);

  if (!sheet) {
    throw new Error('Không tìm thấy sheet: ' + sheetName);
  }

  const lastRow = sheet.getLastRow();
  const lastCol = sheet.getLastColumn();

  if (lastRow < 3) return;

  const headers = getHeaderInfo_(sheet).headers;
  const colIdx = headers.indexOf(columnName);

  if (colIdx < 0) {
    throw new Error('Không tìm thấy cột để sort: ' + columnName);
  }

  sheet
    .getRange(2, 1, lastRow - 1, lastCol)
    .sort({
      column: colIdx + 1,
      ascending: ascending
    });
}
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('VBQPPL Tools')
    .addItem('Dọn Không liên quan quá 90 ngày', 'cleanupIrrelevantRowsAfter90Days')
    .addItem('Tạo trigger dọn Không liên quan hằng ngày', 'createDailyIrrelevantCleanupTrigger')
    .addToUi();
}
function createDailyIrrelevantCleanupTrigger() {
  const handler = 'cleanupIrrelevantRowsAfter90Days';

  // Xóa trigger cũ của cùng hàm để tránh tạo trùng
  ScriptApp.getProjectTriggers().forEach(trigger => {
    if (trigger.getHandlerFunction() === handler) {
      ScriptApp.deleteTrigger(trigger);
    }
  });

  ScriptApp
    .newTrigger(handler)
    .timeBased()
    .everyDays(1)
    .atHour(6)
    .create();

  appendDebugLog_('CREATE_TRIGGER_CLEANUP_90D', {
    message: 'Đã tạo trigger chạy hằng ngày cho cleanupIrrelevantRowsAfter90Days.'
  });

  return {
    ok: true,
    message: 'Đã tạo trigger dọn Không liên quan quá 90 ngày.'
  };
}
// Hàm hỗ trợ lọc các phần tử trùng lặp trong mảng
function uniqueList_(array) {
  if (!array || !Array.isArray(array)) return [];
  // Lọc các giá trị trống và loại bỏ trùng lặp
  return [...new Set(array.filter(function(item) {
    return item != null && item.toString().trim() !== '';
  }))];
}

/* =========================================================================================
 * P0 mục X — bảo trì WEBAPP_DEBUG_LOG ở mức tối thiểu (chỉ chặn phình vô hạn số dòng).
 * KHÔNG phải hệ thống retention/archive/summary đầy đủ — nằm ngoài phạm vi P0 security
 * hardening, xem P0_SECURITY_IMPLEMENTATION_REPORT.md mục "Nội dung chưa hoàn thành".
 * ========================================================================================= */

const LOG_MAINTENANCE_TRIGGER_HANDLER_ = 'executeWebAppDebugLogMaintenance_';
const LOG_MAINTENANCE_MAX_ROWS_ = 5000;

function executeWebAppDebugLogMaintenance_() {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  const sheet = ss.getSheetByName(WEBAPP_CONFIG.SHEET_LOG);
  if (!sheet) {
    return { ok: true, message: 'Sheet ' + WEBAPP_CONFIG.SHEET_LOG + ' chưa tồn tại, không có gì để dọn.', deleted_count: 0 };
  }

  const dataRowCount = sheet.getLastRow() - 1;
  if (dataRowCount <= LOG_MAINTENANCE_MAX_ROWS_) {
    return { ok: true, message: 'Số dòng log (' + dataRowCount + ') chưa vượt ngưỡng ' + LOG_MAINTENANCE_MAX_ROWS_ + '.', deleted_count: 0 };
  }

  const excess = dataRowCount - LOG_MAINTENANCE_MAX_ROWS_;
  // Xóa 1 block liên tiếp các dòng cũ nhất (ngay sau header) — KHÔNG deleteRow() lặp từng dòng.
  sheet.deleteRows(2, excess);
  SpreadsheetApp.flush();

  return { ok: true, message: 'Đã xóa ' + excess + ' dòng log cũ nhất để giữ dưới ' + LOG_MAINTENANCE_MAX_ROWS_ + ' dòng.', deleted_count: excess };
}

function installWebAppDebugLogMaintenanceTrigger_() {
  ScriptApp.getProjectTriggers().forEach(function(trigger) {
    if (trigger.getHandlerFunction() === LOG_MAINTENANCE_TRIGGER_HANDLER_) {
      ScriptApp.deleteTrigger(trigger);
    }
  });

  ScriptApp.newTrigger(LOG_MAINTENANCE_TRIGGER_HANDLER_).timeBased().everyDays(1).atHour(5).create();

  return { ok: true, message: 'Đã cài trigger dọn ' + WEBAPP_CONFIG.SHEET_LOG + ' chạy hằng ngày khoảng 05:00.' };
}

function removeWebAppDebugLogMaintenanceTrigger_() {
  let removedCount = 0;
  ScriptApp.getProjectTriggers().forEach(function(trigger) {
    if (trigger.getHandlerFunction() === LOG_MAINTENANCE_TRIGGER_HANDLER_) {
      ScriptApp.deleteTrigger(trigger);
      removedCount++;
    }
  });

  return { ok: true, removed_count: removedCount, message: 'Đã xóa ' + removedCount + ' trigger dọn log.' };
}

// Public wrapper (không dấu gạch dưới) — chạy thủ công từ Apps Script Editor / menu.
function installWebAppDebugLogMaintenanceTrigger() {
  return installWebAppDebugLogMaintenanceTrigger_();
}

function removeWebAppDebugLogMaintenanceTrigger() {
  return removeWebAppDebugLogMaintenanceTrigger_();
}
