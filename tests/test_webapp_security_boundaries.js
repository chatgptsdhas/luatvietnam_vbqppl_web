'use strict';
/**
 * Chứng minh: APPS_SCRIPT_TOKEN (token công khai, nhúng trong Dashboard/index.html) KHÔNG thể
 * tự nó gọi được bất kỳ action nhóm B (service) hay nhóm C (admin/write) nào trong
 * apps_script/WebApp.js, và các hàm bảo trì (repair/maintenance) hoàn toàn không lộ ra qua
 * doPost — bất kể token nào.
 *
 * Đây là test hành vi thật (chạy doPost() thật, không phải static grep) — mô phỏng môi trường
 * Apps Script bằng Node vm + các API tối thiểu (SpreadsheetApp/PropertiesService/Utilities...).
 *
 * Chạy: node tests/test_webapp_security_boundaries.js
 */
const fs = require('fs');
const vm = require('vm');
const crypto = require('crypto');
const assert = require('assert');

const SECURITY_SRC = fs.readFileSync(__dirname + '/../apps_script/Security.js', 'utf8');
const WEBAPP_SRC = fs.readFileSync(__dirname + '/../apps_script/WebApp.js', 'utf8');

function computeHmacSha256Signature(messageBytesOrStr, keyBytesOrStr) {
  const msgBuf = Buffer.isBuffer(messageBytesOrStr) || Array.isArray(messageBytesOrStr)
    ? Buffer.from(messageBytesOrStr.map(b => b < 0 ? b + 256 : b))
    : Buffer.from(String(messageBytesOrStr), 'utf8');
  const keyBuf = Buffer.isBuffer(keyBytesOrStr) || Array.isArray(keyBytesOrStr)
    ? Buffer.from(keyBytesOrStr.map(b => b < 0 ? b + 256 : b))
    : Buffer.from(String(keyBytesOrStr), 'utf8');
  const digest = crypto.createHmac('sha256', keyBuf).update(msgBuf).digest();
  return Array.from(digest).map(b => (b > 127 ? b - 256 : b));
}
function bytesOrUtf8StringToBuffer(value) {
  if (Buffer.isBuffer(value)) return value;
  if (Array.isArray(value)) return Buffer.from(value.map(b => b < 0 ? b + 256 : b));
  return Buffer.from(String(value), 'utf8');
}
function computeDigest(_algorithm, messageBytesOrStr) {
  const digest = crypto.createHash('sha256').update(bytesOrUtf8StringToBuffer(messageBytesOrStr)).digest();
  return Array.from(digest).map(b => (b > 127 ? b - 256 : b));
}
function pad(n) { return String(n).padStart(2, '0'); }
function formatDate(date, _tz, pattern) {
  const map = { dd: pad(date.getDate()), MM: pad(date.getMonth() + 1), yyyy: String(date.getFullYear()), HH: pad(date.getHours()), mm: pad(date.getMinutes()), ss: pad(date.getSeconds()) };
  return pattern.replace(/yyyy/g, map.yyyy).replace(/MM/g, map.MM).replace(/dd/g, map.dd).replace(/HH/g, map.HH).replace(/mm/g, map.mm).replace(/ss/g, map.ss);
}

function makeRange(sheet, row, col, numRows, numCols) {
  return {
    getValues() {
      const out = [];
      for (let r = 0; r < numRows; r++) {
        const rowArr = [];
        const src = sheet.data[row - 1 + r] || [];
        for (let c = 0; c < numCols; c++) rowArr.push(src[col - 1 + c] !== undefined ? src[col - 1 + c] : '');
        out.push(rowArr);
      }
      return out;
    },
    getValue() { const r = sheet.data[row - 1] || []; return r[col - 1] !== undefined ? r[col - 1] : ''; },
    setValues(values) {
      for (let r = 0; r < values.length; r++) {
        while (sheet.data.length < row + r) sheet.data.push([]);
        const t = sheet.data[row - 1 + r];
        for (let c = 0; c < values[r].length; c++) t[col - 1 + c] = values[r][c];
      }
    },
    setValue(v) { while (sheet.data.length < row) sheet.data.push([]); sheet.data[row - 1][col - 1] = v; },
    setFontWeight() { return this; },
    getDataValidation() { return sheet.validation?.[row + ':' + col] || null; },
    getFormula() { return sheet.formulas?.[row + ':' + col] || ''; },
    clearContent() { const r = sheet.data[row - 1]; if (r) r[col - 1] = ''; },
    sort() { return this; }
  };
}
function makeSheet(name) {
  return {
    name, data: [],
    appendRow(rowArr) { this.data.push(rowArr.slice()); },
    getRange(row, col, numRows, numCols) { return makeRange(this, row, col, numRows || 1, numCols || 1); },
    getLastRow() { return this.data.length; },
    getLastColumn() { return this.data.length ? this.data[0].length : 0; },
    getMaxColumns() { return 100; },
    deleteRow(r) { this.data.splice(r - 1, 1); },
    deleteRows(r, n) { this.data.splice(r - 1, n); },
    getDataRange() { return makeRange(this, 1, 1, this.data.length, this.data.length ? this.data[0].length : 0); }
  };
}
function makeSpreadsheet() {
  const sheets = {};
  return { sheets, getSheetByName(n) { return sheets[n] || null; }, insertSheet(n) { const s = makeSheet(n); sheets[n] = s; return s; } };
}

const scriptProps = {};
const ss = makeSpreadsheet();

const ctx = {
  console,
  SpreadsheetApp: {
    getActiveSpreadsheet() { return ss; },
    flush() {},
    DataValidationCriteria: { VALUE_IN_LIST: 'VALUE_IN_LIST', VALUE_IN_RANGE: 'VALUE_IN_RANGE' }
  },
  Utilities: {
    newBlob(input) {
      const buf = Array.isArray(input) ? Buffer.from(input.map(b => (b < 0 ? b + 256 : b))) : Buffer.from(String(input), 'utf8');
      return { getBytes() { return Array.from(buf).map(b => (b > 127 ? b - 256 : b)); }, getDataAsString() { return buf.toString('utf8'); } };
    },
    formatDate,
    computeHmacSha256Signature, computeDigest,
    DigestAlgorithm: { SHA_256: 'SHA_256' },
    getUuid() { return crypto.randomUUID(); },
    base64EncodeWebSafe(str) { return Buffer.from(String(str), 'utf8').toString('base64').replace(/\+/g, '-').replace(/\//g, '_'); },
    base64DecodeWebSafe(str) {
      let s = String(str).replace(/-/g, '+').replace(/_/g, '/');
      return Array.from(Buffer.from(s, 'base64')).map(b => (b > 127 ? b - 256 : b));
    },
    Charset: { UTF_8: 'UTF_8' }
  },
  Session: { getScriptTimeZone() { return 'Asia/Ho_Chi_Minh'; } },
  PropertiesService: {
    getScriptProperties() {
      return {
        getProperty(k) { return Object.prototype.hasOwnProperty.call(scriptProps, k) ? scriptProps[k] : null; },
        setProperty(k, v) { scriptProps[k] = v; },
        deleteProperty(k) { delete scriptProps[k]; }
      };
    }
  },
  ScriptApp: {
    getProjectTriggers() { return []; },
    newTrigger(h) { return { timeBased() { return this; }, everyDays() { return this; }, atHour() { return this; }, create() { return { getHandlerFunction() { return h; } }; } }; },
    deleteTrigger() {}
  },
  LockService: { getScriptLock() { return { tryLock() { return true; }, releaseLock() {} }; } },
  Logger: { log() {} },
  ContentService: {
    MimeType: { JSON: 'JSON' },
    createTextOutput(text) { return { _text: text, setMimeType() { return this; }, getContent() { return this._text; } }; }
  }
};
ctx.global = ctx;
vm.createContext(ctx);
vm.runInContext(SECURITY_SRC, ctx, { filename: 'Security.js' });
for (const name of ['GraphAdminPolicy.js', 'GraphAdminHeartbeat.js', 'GraphAdminSession.js']) {
  vm.runInContext(fs.readFileSync(__dirname + '/../apps_script/' + name, 'utf8'), ctx, {filename: name});
}
vm.runInContext(WEBAPP_SRC, ctx, { filename: 'WebApp.js' });

// Lưu ý vm: top-level `const` trong script chạy qua runInContext KHÔNG gắn vào object sandbox
// (khác với `function`/`var`), nên phải đọc qua 1 lệnh runInContext riêng trong CÙNG context.
const actionSecurityGroup = vm.runInContext('ACTION_SECURITY_GROUP_', ctx);

let pass = 0, fail = 0;
function check(name, fn) {
  try { fn(); console.log('PASS -', name); pass++; }
  catch (e) { console.log('FAIL -', name, '=>', e.message); fail++; }
}

function makeEvent(body) { return { postData: { contents: JSON.stringify(body) } }; }
function callDoPost(body) { const res = ctx.doPost(makeEvent(body)); return JSON.parse(res.getContent()); }

function resetSheets() {
  Object.keys(ss.sheets).forEach(k => delete ss.sheets[k]);
  const nhap = ss.insertSheet('VBQPPL_Nhap');
  nhap.appendRow(['Lĩnh vực', 'Mức độ tác động', 'Loại văn bản', 'Tên văn bản', 'Số hiệu', 'Link Văn bản', 'Bộ phận chủ trì', 'Trạng thái duyệt', 'Trạng thái xử lý', 'Ngày chuyển trạng thái', 'ID Văn bản']);
  nhap.appendRow(['LV1', 'Cao', 'Thông tư', 'Văn bản test', '99/2026/TT-BNV', 'http://x', 'BP1', '', '', '', 'VB174']);
  const vbqppl = ss.insertSheet('VBQPPL');
  vbqppl.appendRow(['ID VĂN BẢN', 'Lĩnh vực', 'Mức độ tác động', 'Loại văn bản', 'Tên văn bản', 'Số hiệu', 'Link Văn bản', 'Bộ phận chủ trì', 'Trạng thái duyệt', 'Trạng thái xử lý', 'Ngày chuyển trạng thái']);
  vbqppl.appendRow(['ID001', 'LV1', 'Cao', 'Thông tư', 'Văn bản gốc', '01/2020/TT-BNV', 'http://z', 'BP1', '', '', '']);
}

const PUBLIC_TOKEN = 'public-frontend-token';
const SERVICE_TOKEN = 'real-service-token';

function setupScriptProperties() {
  Object.keys(scriptProps).forEach(k => delete scriptProps[k]);
  ctx.setupWebAppToken(PUBLIC_TOKEN);
  scriptProps.APPS_SCRIPT_SERVICE_TOKEN = SERVICE_TOKEN;
  scriptProps.ADMIN_SESSION_SECRET = 'admin-session-secret-test';
  scriptProps.ADMIN_SESSION_TTL_SECONDS = '900';
  const salt = crypto.randomBytes(16);
  const hash = crypto.pbkdf2Sync('P0AdminPass!', salt, 1000, 32, 'sha256');
  scriptProps.ADMIN_PASSWORD_SALT = salt.toString('hex');
  scriptProps.ADMIN_PASSWORD_HASH = hash.toString('hex');
  scriptProps.ADMIN_PASSWORD_ITERATIONS = '1000';
  scriptProps.PLANNER_SYNC_SHARED_SECRET = 'planner-secret-test';
}

// Test-only bridge for the Python publisher. No real Apps Script, credentials
// or spreadsheet are used. Rebuild the VM on each call to model process restart.
if (process.argv.includes('--gd01-bridge')) {
  const fixture = JSON.parse(fs.readFileSync(0, 'utf8'));
  assert(Number.isSafeInteger(fixture.now));
  resetSheets(); setupScriptProperties();
  scriptProps.GRAPH_ADMIN_HEARTBEAT_ENABLED = fixture.enabled === false ? 'false' : 'true';
  if (fixture.state !== null && fixture.state !== undefined) {
    scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1 = JSON.stringify(fixture.state);
  }
  ctx.Date = class extends Date { static now() { return fixture.now; } };
  if (fixture.lockBusy) {
    ctx.LockService.getScriptLock = () => ({tryLock: () => false, releaseLock() { throw Error('Unexpected release'); }});
  }
  const response = callDoPost(fixture.request);
  const raw = scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1;
  const state = raw === undefined ? null : JSON.parse(raw);
  const decision = fixture.sessionEpoch ?
    ctx.graphAdminSessionDecision_(state, fixture.sessionEpoch, fixture.now) : null;
  // Only synthetic state/response; never echo input credentials, signature or raw body.
  process.stdout.write(JSON.stringify({response, state, decision}));
  process.exit(0);
}

check('sha256Hex_ hashes exact UTF-8 bytes for ASCII and Vietnamese Unicode bodies', () => {
  const bodyVectors = [
    '{"so_hieu":"288/2026/NĐ-CP","dry_run":true}',
    '{"title":"Nghị định sửa đổi, bổ sung"}',
    '{"so_hieu":"14/2026/TT-BNV","dry_run":true}'
  ];

  bodyVectors.forEach((exactString) => {
    const expected = crypto.createHash('sha256')
      .update(Buffer.from(exactString, 'utf8'))
      .digest('hex');
    assert.strictEqual(ctx.sha256Hex_(exactString), expected, exactString);
  });
});

// ============================================================
// 0. Không còn fallback legacy trong validateServiceToken_ (Security.js trực tiếp)
// ============================================================
check('validateServiceToken_: PUBLIC_TOKEN đúng (legacy) nhưng service_token sai -> LUÔN throw (không còn fallback)', () => {
  resetSheets(); setupScriptProperties();
  let threw = false, code = '';
  try {
    ctx.validateServiceToken_('wrong-service-token', PUBLIC_TOKEN); // token công khai ĐÚNG nhưng KHÔNG được chấp nhận
  } catch (e) { threw = true; code = e.name; }
  assert.strictEqual(threw, true, 'validateServiceToken_ phải throw khi service_token sai, KỂ CẢ khi legacy token đúng');
  assert.strictEqual(code, 'SERVICE_TOKEN_INVALID');
});

check('validateServiceToken_: KHÔNG gửi service_token, chỉ gửi legacy token đúng -> vẫn throw', () => {
  resetSheets(); setupScriptProperties();
  let threw = false;
  try { ctx.validateServiceToken_('', PUBLIC_TOKEN); } catch (e) { threw = true; }
  assert.strictEqual(threw, true, 'Không được có đường nào cho phép chỉ dùng token công khai để qua service token check');
});

check('validateServiceToken_: service_token đúng -> pass (không phụ thuộc legacy token)', () => {
  resetSheets(); setupScriptProperties();
  const result = ctx.validateServiceToken_(SERVICE_TOKEN, 'bat-ky-gia-tri-nao-cung-duoc');
  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.mode, 'service_token');
});

// ============================================================
// 1-2. import_vbqppl_nhap / update_vbqppl_record (nhóm B) — chỉ token công khai -> bị từ chối
// ============================================================
['import_vbqppl_nhap', 'update_vbqppl_record'].forEach((action) => {
  check(`doPost('${action}') CHỈ có token công khai (không service_token) -> SERVICE_TOKEN_INVALID`, () => {
    resetSheets(); setupScriptProperties();
    const res = callDoPost({ token: PUBLIC_TOKEN, action, payload: { row_number: 2, 'Số hiệu': '01/2020/TT-BNV' } });
    assert.strictEqual(res.ok, false);
    assert.strictEqual(res.error, 'SERVICE_TOKEN_INVALID');
  });

  check(`doPost('${action}') có service_token đúng -> được xử lý (không bị chặn ở tầng xác thực)`, () => {
    resetSheets(); setupScriptProperties();
    const res = callDoPost({ token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action, payload: { row_number: 2, 'Số hiệu': '01/2020/TT-BNV', 'Tên văn bản': 'X', 'Loại văn bản': 'Thông tư', 'Link Văn bản': 'http://y' } });
    assert.notStrictEqual(res.error, 'SERVICE_TOKEN_INVALID', 'Không được bị chặn ở lớp xác thực khi có service_token đúng: ' + JSON.stringify(res));
  });
});

// ============================================================
// 3. request_planner_sync_envelope (nhóm C) — chỉ token công khai -> bị từ chối
// ============================================================
check("doPost('request_planner_sync_envelope') CHỈ có token công khai (không admin_session) -> ADMIN_SESSION_REQUIRED", () => {
  resetSheets(); setupScriptProperties();
  const res = callDoPost({ token: PUBLIC_TOKEN, action: 'request_planner_sync_envelope', payload: { path: '/sync-webapp-to-planner', envelope_payload: {} } });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.error, 'ADMIN_SESSION_REQUIRED');
});

check("doPost('request_planner_sync_envelope') gửi service_token thay vì admin_session -> VẪN bị từ chối (2 cơ chế độc lập)", () => {
  resetSheets(); setupScriptProperties();
  const res = callDoPost({ token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action: 'request_planner_sync_envelope', payload: { path: '/sync-webapp-to-planner', envelope_payload: {} } });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.error, 'ADMIN_SESSION_REQUIRED', 'service_token không được phép thay thế admin_session cho action nhóm C');
});

// ============================================================
// 4. Toàn bộ action nhóm B/C khai báo trong ACTION_SECURITY_GROUP_ — quét tự động, không cherry-pick
// ============================================================
check('Mọi action nhóm B trong ACTION_SECURITY_GROUP_ đều từ chối khi chỉ có token công khai', () => {
  resetSheets(); setupScriptProperties();
  const groupBActions = Object.keys(actionSecurityGroup).filter(a => actionSecurityGroup[a] === 'B');
  assert.ok(groupBActions.length > 0, 'Phải có ít nhất 1 action nhóm B để test có ý nghĩa');
  groupBActions.forEach((action) => {
    const res = callDoPost({ token: PUBLIC_TOKEN, action, payload: {} });
    assert.strictEqual(res.ok, false, `Action nhóm B "${action}" phải bị từ chối khi chỉ có token công khai`);
    assert.strictEqual(res.error, 'SERVICE_TOKEN_INVALID', `Action "${action}" trả sai error code: ${res.error}`);
  });
});

check('Mọi action nhóm C trong ACTION_SECURITY_GROUP_ đều từ chối khi chỉ có token công khai', () => {
  resetSheets(); setupScriptProperties();
  const groupCActions = Object.keys(actionSecurityGroup).filter(a => actionSecurityGroup[a] === 'C');
  assert.ok(groupCActions.length > 0, 'Phải có ít nhất 1 action nhóm C để test có ý nghĩa');
  groupCActions.forEach((action) => {
    const res = callDoPost({ token: PUBLIC_TOKEN, action, payload: { path: '/sync-webapp-to-planner', envelope_payload: {} } });
    assert.strictEqual(res.ok, false, `Action nhóm C "${action}" phải bị từ chối khi chỉ có token công khai`);
    assert.strictEqual(res.error, 'ADMIN_SESSION_REQUIRED', `Action "${action}" trả sai error code: ${res.error}`);
  });
});

// ============================================================
// 5. Repair/maintenance KHÔNG lộ qua doPost dù dùng token gì
// ============================================================
['installWebAppDebugLogMaintenanceTrigger', 'removeWebAppDebugLogMaintenanceTrigger', 'executeWebAppDebugLogMaintenance_', 'cleanupIrrelevantRowsAfter90Days', 'createDailyIrrelevantCleanupTrigger'].forEach((action) => {
  check(`doPost('${action}') (hàm bảo trì) -> ACTION_NOT_SUPPORTED dù dùng token công khai`, () => {
    resetSheets(); setupScriptProperties();
    const res = callDoPost({ token: PUBLIC_TOKEN, action, payload: {} });
    assert.strictEqual(res.ok, false);
    assert.strictEqual(res.error, 'ACTION_NOT_SUPPORTED', `"${action}" không được lộ qua doPost dưới bất kỳ hình thức nào`);
  });

  check(`doPost('${action}') -> ACTION_NOT_SUPPORTED dù dùng service_token`, () => {
    resetSheets(); setupScriptProperties();
    const res = callDoPost({ token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action, payload: {} });
    assert.strictEqual(res.error, 'ACTION_NOT_SUPPORTED');
  });
});

// ============================================================
// 6. Public-read (nhóm A) vẫn hoạt động CHỈ VỚI token công khai — không bị siết quá tay
// ============================================================
check('Action nhóm A (get_pending_records) chỉ cần token công khai vẫn hoạt động bình thường', () => {
  resetSheets(); setupScriptProperties();
  const res = callDoPost({ token: PUBLIC_TOKEN, action: 'get_pending_records', payload: {} });
  assert.strictEqual(res.ok, true, 'Action đọc công khai không được yêu cầu service_token/admin_session');
});

// ============================================================
// 7. Admin/write action (nhóm C) tuyệt đối không chấp nhận service_token thay cho admin_session
// ============================================================
check("doPost('transfer_record') có service_token hợp lệ nhưng KHÔNG có admin_session -> vẫn bị từ chối", () => {
  resetSheets(); setupScriptProperties();
  const res = callDoPost({ token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action: 'transfer_record', payload: { row_number: 2 } });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.error, 'ADMIN_SESSION_REQUIRED');
});

check("doPost('transfer_record') có admin_session hợp lệ (đăng nhập thật) -> thành công", () => {
  resetSheets(); setupScriptProperties();
  const login = callDoPost({ token: PUBLIC_TOKEN, action: 'verify_admin', payload: { password: 'P0AdminPass!' } });
  assert.strictEqual(login.ok, true, JSON.stringify(login));
  const res = callDoPost({ token: PUBLIC_TOKEN, admin_session: login.adminSession, action: 'transfer_record', payload: { row_number: 2 } });
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(ss.getSheetByName('VBQPPL').data[2][0], 'VB174');
  assert.strictEqual(ss.getSheetByName('VBQPPL_Nhap').data[1][10], 'VB174');
});

check('transfer rejects an internal ID taken by another document before writing either sheet', () => {
  resetSheets(); setupScriptProperties();
  const master = ss.getSheetByName('VBQPPL');
  const intake = ss.getSheetByName('VBQPPL_Nhap');
  master.data[1][0] = 'vb174';
  const before = JSON.stringify([master.data, intake.data]);
  const login = callDoPost({ token: PUBLIC_TOKEN, action: 'verify_admin', payload: { password: 'P0AdminPass!' } });
  const res = callDoPost({ token: PUBLIC_TOKEN, admin_session: login.adminSession, action: 'transfer_record', payload: { row_number: 2 } });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.reason, 'DOCUMENT_ID_CONFLICT');
  assert.strictEqual(JSON.stringify([master.data, intake.data]), before);
});

// ============================================================
// 8. Planner envelope: whitelist path + schema filter, signature at Apps Script
// ============================================================
check('request_planner_sync_envelope signs only the whitelisted payload schema', () => {
  resetSheets(); setupScriptProperties();
  const login = callDoPost({ token: PUBLIC_TOKEN, action: 'verify_admin', payload: { password: 'P0AdminPass!' } });
  const res = callDoPost({
    token: PUBLIC_TOKEN,
    admin_session: login.adminSession,
    action: 'request_planner_sync_envelope',
    payload: {
      path: '/sync-webapp-to-planner',
      envelope_payload: {
        source: 'dashboard', vbqppl_row_number: 12, so_hieu: '12/2026/TT-BNV', limit: 1,
        untrusted_extra: 'must-not-be-signed'
      }
    }
  });
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  const signedBody = JSON.parse(res.envelope.body);
  assert.strictEqual(signedBody.vbqppl_row_number, 12);
  assert.strictEqual(Object.prototype.hasOwnProperty.call(signedBody, 'untrusted_extra'), false);
  assert.ok(res.envelope.signature, 'Apps Script must sign a valid envelope');
});

check('request_planner_sync_envelope rejects paths outside the whitelist', () => {
  resetSheets(); setupScriptProperties();
  const login = callDoPost({ token: PUBLIC_TOKEN, action: 'verify_admin', payload: { password: 'P0AdminPass!' } });
  const res = callDoPost({
    token: PUBLIC_TOKEN,
    admin_session: login.adminSession,
    action: 'request_planner_sync_envelope',
    payload: { path: '/unexpected-write-endpoint', envelope_payload: {} }
  });
  assert.strictEqual(res.ok, false);
  assert.strictEqual(res.error, 'INVALID_REQUEST');
});

// Reuse doPost and the same sheet/lock mocks for the import regression.
const intakeHeaders = ['Số hiệu', 'Loại văn bản', 'Tên văn bản', 'Link Văn bản', 'Trạng thái duyệt',
  'Hướng dẫn thực hiện', 'Sửa đổi, bổ sung cho', 'Ghi chú quan hệ pháp lý', 'Căn cứ pháp lý', 'Sửa đổi, bổ sung bởi',
  'ID Văn bản', 'Lĩnh vực', 'Ngày hiệu lực', 'Gợi ý căn cứ pháp lý'];

function importFixture(intakeRows, masterNumbers) {
  resetSheets();
  setupScriptProperties();
  const intake = ss.getSheetByName('VBQPPL_Nhap');
  const master = ss.getSheetByName('VBQPPL');
  intake.data = [intakeHeaders, ...intakeRows];
  master.data = [['ID VĂN BẢN', 'Số hiệu'], ...masterNumbers.map((number, i) => ['ID' + i, number])];
  return { intake, master };
}

function intakeRecord(number, state, guidance = '', amendment = '', note = '') {
  return [number, 'Luật', 'Văn bản căn cứ', 'https://luatvietnam.vn/example.html', state, guidance, amendment, note, '', ''];
}

function importBody(number, type, title, references = {}, url = 'https://luatvietnam.vn/example.html', options = {}) {
  const diagram = {};
  for (const [heading, numbers] of Object.entries(references)) {
    diagram[heading] = { items: numbers.map(reference => ({ so_hieu_chinh: reference, noi_dung: reference })) };
  }
  return { token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action: 'import_vbqppl_nhap',
    payload: { 'Số hiệu': number, 'Loại văn bản': type, 'Tên văn bản': title, 'Link Văn bản': url,
      'Trạng thái duyệt': 'Chờ kiểm tra' },
    luoc_do_data: { quan_he_phap_ly_theo_luoc_do: diagram }, options };
}

for (const [number, id, alias] of [['176/2026/TT-BTC', 'VB174', 'ID VĂN BẢN'], ['436/2026/NĐ-CP', 'VB175', 'ID Văn bản']]) {
  check(number + ' preserves ' + id + ' across repeats with either ID alias and blank fields', () => {
    const originalNote = 'Quan hệ đã xác minh\nChờ cập nhật quan hệ ngược: văn bản cũ';
    const row = [...intakeRecord(number, 'Chờ kiểm tra', '', '', originalNote), id, 'Lĩnh vực đã chọn', '01/01/2027'];
    const { intake } = importFixture([row], ['36/2005/QH11']);
    const body = importBody(number, 'Nghị định', '', {}, '', { update_only_blank_fields: true });
    Object.assign(body.payload, {
      [alias]: 'VB999',
      'Lĩnh vực': 'Lĩnh vực khác',
      'Ngày hiệu lực': null,
      'Ghi chú quan hệ pháp lý': ' Quan hệ đã xác minh \r\nGhi chú mới\nGhi chú mới',
    });
    for (let replay = 0; replay < 2; replay++) {
      assert.strictEqual(callDoPost(body).result.write_result.action, 'updated');
      assert.strictEqual(intake.getLastRow(), 2);
      assert.deepStrictEqual(intake.data[1], [...row.slice(0, 7), originalNote + '\nGhi chú mới', ...row.slice(8)]);
    }
  });
}

check('both ID aliases can insert into a mixed-case intake header and an empty ID does not clear a stored ID', () => {
  for (const alias of ['ID VĂN BẢN', 'ID Văn bản']) {
    const { intake } = importFixture([], ['36/2005/QH11']);
    const body = importBody('177/2026/TT-BTC', 'Thông tư', 'Thông tư kiểm thử');
    body.payload[alias] = 'VB176';
    assert.strictEqual(callDoPost(body).result.write_result.action, 'inserted');
    assert.strictEqual(intake.data[1][10], 'VB176');
    body.payload[alias] = ' ';
    body.payload['Link Văn bản'] = '';
    assert.strictEqual(callDoPost(body).result.write_result.action, 'updated');
    assert.strictEqual(intake.data[1][10], 'VB176');
    assert.strictEqual(intake.data[1][3], 'https://luatvietnam.vn/example.html');
  }
});

check('daily replay keeps VB174 and omits a conflicting guidance label for a recorded legal basis', () => {
  const number = '176/2026/TT-BTC';
  const basis = '417/2026/NĐ-CP';
  const newReference = '190/2026/TT-BTC';
  const row = [...intakeRecord(number, 'Chờ kiểm tra'), 'VB174', '', '01/03/2027', basis];
  const { intake } = importFixture([row], ['36/2005/QH11']);
  const request = importBody(number, 'Thông tư', 'Thông tư thử', {'Văn bản hướng dẫn': [basis, newReference]},
    'https://luatvietnam.vn/example.html', { update_only_blank_fields: true });
  request.payload['ID VĂN BẢN'] = '';
  assert.strictEqual(callDoPost(request).result.write_result.action, 'updated');
  assert.strictEqual(intake.data[1][7], 'Văn bản hướng dẫn - ' + newReference);
  assert.strictEqual(intake.data[1][10], 'VB174');
  assert.strictEqual(intake.data[1][13], basis);
});

check('reserved IDs in either active sheet or archived document block import before writes or reverse links', () => {
  const number = '177/2026/TT-BTC';
  const basis = '36/2005/QH11';
  for (const holder of ['intake', 'master', 'archive']) {
    const { intake, master } = importFixture([intakeRecord(basis, 'Chờ kiểm tra')], [basis]);
    if (holder === 'intake') intake.data[1][10] = 'VB174';
    if (holder === 'master') master.data[1][0] = 'VB174';
    if (holder === 'archive') {
      const archive = ss.insertSheet('VBQPPL_HetHieuLuc');
      archive.appendRow(['Số hiệu bị xử lý', 'Dữ liệu dòng gốc JSON']);
      archive.appendRow([basis, JSON.stringify({ 'ID Văn bản': 'VB174', 'Số hiệu': basis })]);
    }
    const prior = JSON.stringify([intake.data, master.data]);
    const body = importBody(number, 'Thông tư', 'Thông tư kiểm thử', { 'Văn bản căn cứ': [basis] });
    body.payload['ID Văn bản'] = 'vb174';
    const result = callDoPost(body).result.write_result;
    assert.strictEqual(result.reason_code, 'DOCUMENT_ID_CONFLICT');
    assert.strictEqual(JSON.stringify([intake.data, master.data]), prior);
    assert.strictEqual(ss.getSheetByName('WEBAPP_DEBUG_LOG'), null);
  }
});

check('two proposed aliases cannot silently pick an ID for an unassigned document', () => {
  const { intake } = importFixture([], ['36/2005/QH11']);
  const body = importBody('177/2026/TT-BTC', 'Thông tư', 'Thông tư kiểm thử');
  body.payload['ID VĂN BẢN'] = 'VB174';
  body.payload['ID Văn bản'] = 'VB175';
  assert.strictEqual(callDoPost(body).result.write_result.reason_code, 'DOCUMENT_ID_AMBIGUOUS');
  assert.strictEqual(intake.getLastRow(), 1);
});

for (const [number, type, targets] of [
  ['436/2026/NĐ-CP', 'Nghị định', [['143/2025/QH15', '']]],
  ['71/2026/TT-BCT', 'Thông tư', [['36/2005/QH11', '']]],
  ['56/2026/TT-NHNN', 'Thông tư', [['143/2025/QH15', '']]],
  ['390/2026/NĐ-CP', 'Nghị định', [['143/2025/QH15', ''], ['76/2025/QH15', ''], ['59/2020/QH14', ''], ['36/2005/QH11', '']]],
  ['384/2026/NĐ-CP', 'Nghị định', [['75/2025/QH15', 'Đã kiểm tra'], ['36/2005/QH11', '']]],
  ['374/2026/NĐ-CP', 'Nghị định', [['22/2023/QH15', '']]]
]) {
  check(number + ' records all observed reverse targets without changing their cells', () => {
    const numbers = targets.map(([basis]) => basis);
    const { intake, master } = importFixture(targets.map(([basis, state]) => intakeRecord(basis, state)), numbers);
    const priorRows = JSON.stringify(intake.data);
    const masterBefore = JSON.stringify(master.data);
    const response = callDoPost(importBody(number, type, type + ' số ' + number, { 'Văn bản căn cứ': numbers }));
    assert.strictEqual(response.ok, true, JSON.stringify(response));
    assert.strictEqual(response.result.write_result.action, 'inserted');
    assert.deepStrictEqual(response.result.reverse_relationships.updated, []);
    assert.deepStrictEqual(response.result.reverse_relationships.deferred.map(item => [item.so_hieu, item.reason]),
      targets.map(([basis, state]) => [basis, state ? 'TARGET_STATUS_PROTECTED' : 'TARGET_STATUS_UNKNOWN']));
    assert.strictEqual(JSON.stringify(intake.data.slice(0, -1)), priorRows);
    assert.strictEqual(JSON.stringify(master.data), masterBefore);
    for (const basis of numbers) assert.ok(intake.data.at(-1)[7].includes(basis));
  });
}

check('excluded import returns skipped before any workbook read, data write or import audit write', () => {
  const { intake } = importFixture([intakeRecord('36/2005/QH11', 'Chờ kiểm tra')], ['36/2005/QH11']);
  const before = JSON.stringify(intake.data);
  const original = ctx.SpreadsheetApp.getActiveSpreadsheet;
  let access = 0;
  ctx.SpreadsheetApp.getActiveSpreadsheet = () => { access++; return ss; };
  try {
    const result = callDoPost(importBody('01/2026/QĐ-TTg', 'Quyết định', 'Quyết định', { 'Văn bản căn cứ': ['36/2005/QH11'] }));
    assert.strictEqual(result.result.write_result.reason_code, 'SKIP_DOC_TYPE');
    assert.strictEqual(access, 0);
    assert.strictEqual(ss.getSheetByName('WEBAPP_DEBUG_LOG'), null);
    assert.strictEqual(JSON.stringify(intake.data), before);
  } finally {
    ctx.SpreadsheetApp.getActiveSpreadsheet = original;
  }
});

check('re-importing a checked, approved or transferred intake row cannot change the row or reverse cells', () => {
  const number = '27/2026/QH16', basis = '36/2005/QH11';
  for (const state of ['Đã kiểm tra', 'Đã duyệt', 'Đã chuyển', 'Không liên quan']) {
    const { intake } = importFixture([intakeRecord(number, state), intakeRecord(basis, 'Chờ kiểm tra')], [basis]);
    const before = JSON.stringify(intake.data);
    const res = callDoPost(importBody(number, 'Luật', 'Luật cần cập nhật', { 'Văn bản căn cứ': [basis] }));
    assert.strictEqual(res.result.write_result.reason_code, 'INTAKE_STATUS_PROTECTED');
    assert.strictEqual(JSON.stringify(intake.data), before);
    assert.strictEqual(ss.getSheetByName('WEBAPP_DEBUG_LOG'), null);
  }
});

check('reverse amendment without bases checks the dropdown after writing the source and keeps old values', () => {
  const number = '27/2026/QH16', amending = '36/2005/QH11';
  const { intake } = importFixture([intakeRecord(amending, 'Cần kiểm tra', '', '99/2020/QH14')], [amending]);
  let committed = false;
  let held = false;
  const originalFlush = ctx.SpreadsheetApp.flush;
  const originalLock = ctx.LockService.getScriptLock;
  const originalRange = intake.getRange;
  const originalAppend = intake.appendRow;
  ctx.LockService.getScriptLock = () => ({
    tryLock() { assert.strictEqual(held, false); held = true; return true; },
    releaseLock() { assert.strictEqual(held, true); held = false; }
  });
  ctx.SpreadsheetApp.flush = () => {
    assert.strictEqual(held, true);
    committed = intake.data.some(row => row[0] === number);
  };
  intake.getRange = function (...args) { assert.strictEqual(held, true); return originalRange.apply(this, args); };
  intake.appendRow = function (...args) { assert.strictEqual(held, true); return originalAppend.apply(this, args); };
  intake.validation = { '2:7': {
    getCriteriaType: () => 'VALUE_IN_RANGE',
    getCriteriaValues: () => [{ getDisplayValues: () => committed ? [[number]] : [] }]
  } };
  try {
    const body = importBody(number, 'Luật', 'Luật sửa đổi', { 'Văn bản sửa đổi, bổ sung': [amending] }, undefined,
      { relationship_value_mode: 'id_van_ban', relationship_cell_strategy: 'multi_line' });
    const res = callDoPost(body);
    assert.strictEqual(res.result.reverse_relationships.updated.length, 1);
    assert.strictEqual(intake.data[1][6], '99/2020/QH14\n' + number);
    const repeated = callDoPost(body);
    assert.strictEqual(repeated.result.write_result.action, 'updated');
    assert.strictEqual(repeated.result.reverse_relationships.updated.length, 0);
    assert.strictEqual(intake.data[1][6], '99/2020/QH14\n' + number);
    assert.strictEqual(held, false);
  } finally {
    ctx.SpreadsheetApp.flush = originalFlush;
    ctx.LockService.getScriptLock = originalLock;
  }
});

check('rejected dropdown and formula do not clear or write any reverse target', () => {
  const basis = '36/2005/QH11', second = '23/2018/QH14';
  const { intake } = importFixture([intakeRecord(basis, 'Chờ kiểm tra', '99/2020/QH14'),
    intakeRecord(second, 'Chờ kiểm tra', '88/2020/QH14')], [basis, second]);
  intake.validation = { '2:6': { getCriteriaType: () => 'VALUE_IN_LIST', getCriteriaValues: () => [['99/2020/QH14']] } };
  intake.formulas = { '3:6': '=A3' };
  const result = callDoPost(importBody('27/2026/QH16', 'Luật', 'Luật sửa đổi', { 'Văn bản căn cứ': [basis, second] })).result;
  assert.deepStrictEqual(result.reverse_relationships.deferred.map(item => item.reason),
    ['TARGET_VALIDATION_REJECTS_VALUE', 'TARGET_HAS_FORMULA']);
  assert.strictEqual(intake.data[1][5], '99/2020/QH14');
  assert.strictEqual(intake.data[2][5], '88/2020/QH14');
  assert.ok(intake.data[3][7].includes('Ô đích có công thức'));
});

check('reverse target changed during validation is deferred without reverting the concurrent edit', () => {
  const basis = '36/2005/QH11', number = '27/2026/QH16';
  const { intake } = importFixture([intakeRecord(basis, 'Chờ kiểm tra', '99/2020/QH14')], [basis]);
  intake.validation = { '2:6': {
    getCriteriaType: () => 'VALUE_IN_LIST',
    getCriteriaValues() {
      intake.data[1][4] = 'Đã kiểm tra';
      return [[number]];
    }
  } };
  const result = callDoPost(importBody(number, 'Luật', 'Luật sửa đổi', { 'Văn bản căn cứ': [basis] })).result;
  assert.strictEqual(result.reverse_relationships.deferred[0].reason, 'TARGET_CHANGED');
  assert.strictEqual(intake.data[1][4], 'Đã kiểm tra');
  assert.strictEqual(intake.data[1][5], '99/2020/QH14');
});

check('already approved reverse target is reported without calling its setter', () => {
  const basis = '36/2005/QH11', number = '27/2026/QH16';
  const { intake } = importFixture([intakeRecord(basis, 'Đã duyệt', '99/2020/QH14')], [basis]);
  const originalRange = intake.getRange;
  let attemptedReverseWrites = 0;
  intake.getRange = function (...args) {
    const range = originalRange.apply(this, args);
    if (args[0] === 2 && args[1] === 6) range.setValue = () => { attemptedReverseWrites++; };
    return range;
  };
  const result = callDoPost(importBody(number, 'Luật', 'Luật sửa đổi', { 'Văn bản căn cứ': [basis] })).result;
  assert.strictEqual(result.reverse_relationships.deferred[0].reason, 'TARGET_STATUS_PROTECTED');
  assert.strictEqual(attemptedReverseWrites, 0);
  assert.strictEqual(intake.data[1][5], '99/2020/QH14');
});

check('failed intake insert never touches the reverse target', () => {
  const basis = '36/2005/QH11';
  const { intake } = importFixture([intakeRecord(basis, 'Chờ kiểm tra')], [basis]);
  const before = JSON.stringify(intake.data);
  intake.appendRow = () => { throw new Error('TEST insert failure'); };
  const result = callDoPost(importBody('27/2026/QH16', 'Luật', 'Luật sửa đổi', { 'Văn bản căn cứ': [basis] }));
  assert.strictEqual(result.ok, false);
  assert.strictEqual(JSON.stringify(intake.data), before);
});

check('ambiguous normalized numbers never pick one of the existing rows for an import update', () => {
  const number = '436/2026/NĐ-CP';
  const { intake } = importFixture([intakeRecord(number, 'Chờ kiểm tra'),
    intakeRecord('436/2026/NDCP', 'Đã kiểm tra')], ['36/2005/QH11']);
  const before = JSON.stringify(intake.data);
  const result = callDoPost(importBody(number, 'Nghị định', 'Nghị định đang thử')).result;
  assert.strictEqual(result.write_result.reason_code, 'AMBIGUOUS_INTAKE_MATCH');
  assert.strictEqual(JSON.stringify(intake.data), before);
  assert.strictEqual(ss.getSheetByName('WEBAPP_DEBUG_LOG'), null);
});

check('contended ScriptLock stops before accessing the workbook', () => {
  const oldLock = ctx.LockService.getScriptLock, oldAccess = ctx.SpreadsheetApp.getActiveSpreadsheet;
  ctx.LockService.getScriptLock = () => ({ tryLock: () => false, releaseLock() { throw new Error('Unexpected release'); } });
  ctx.SpreadsheetApp.getActiveSpreadsheet = () => { throw new Error('Unexpected Sheet access'); };
  try {
    assert.throws(() => ctx.processPayload_({ 'Số hiệu': '27/2026/QH16', 'Loại văn bản': 'Luật' }, {}, {}), /không lấy được lock/);
  } finally {
    ctx.LockService.getScriptLock = oldLock;
    ctx.SpreadsheetApp.getActiveSpreadsheet = oldAccess;
  }
});

const dailyConfig = JSON.parse(fs.readFileSync(__dirname + '/../config/scan_config.json', 'utf8'));
for (const [i, slug] of dailyConfig.ma_linh_vuc.entries()) {
  check('legacy daily field ' + slug + ' still inserts and updates an unreviewed intake row', () => {
    const number = String(100 + i) + '/2026/TT-BTC';
    const { intake } = importFixture([], ['36/2005/QH11']);
    const url = 'https://luatvietnam.vn/' + slug + '/thong-tu-' + (100 + i) + '-450100-d1.html';
    const first = callDoPost(importBody(number, 'Thông tư', 'Thông tư kiểm thử', {}, url));
    assert.strictEqual(first.result.write_result.action, 'inserted');
    const next = callDoPost(importBody(number, 'Thông tư', 'Thông tư kiểm thử cập nhật', {}, url));
    assert.strictEqual(next.result.write_result.action, 'updated');
    assert.strictEqual(intake.getLastRow(), 2);
    assert.strictEqual(intake.data[1][2], 'Thông tư kiểm thử cập nhật');
    assert.strictEqual(intake.data[1][4], 'Chờ kiểm tra');
  });
}

check('only authenticated new transfers enter the signed Planner outbox', () => {
  resetSheets(); setupScriptProperties();
  scriptProps.PLANNER_QUEUE_ENABLED = 'true';
  const master = ss.getSheetByName('VBQPPL');
  master.data[0].push('Planner Task ID', 'Planner Sync Status');
  const lease = crypto.randomUUID();
  const service = (action, payload) => callDoPost({ token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action, payload });
  const login = callDoPost({ token: PUBLIC_TOKEN, action: 'verify_admin', payload: { password: 'P0AdminPass!' } });
  const transfer = { token: PUBLIC_TOKEN, admin_session: login.adminSession, action: 'transfer_record', payload: { row_number: 2 } };
  const browserClaim = callDoPost({ token: PUBLIC_TOKEN, admin_session: login.adminSession, action: 'claim_planner_job', payload: { lease } });
  assert.strictEqual(browserClaim.error, 'SERVICE_TOKEN_INVALID');
  assert.strictEqual(service('claim_planner_job', { lease }).envelope, null);
  assert.strictEqual(callDoPost(transfer).planner_queue_status, 'queued');
  assert.strictEqual(callDoPost(transfer).reason, 'duplicate');
  const index = master.data[0].indexOf('_Planner Outbox');
  assert.strictEqual(master.data[1][index], undefined);
  assert.ok(callDoPost({token: PUBLIC_TOKEN, action: 'get_all_records'}).data.every(row => !('_Planner Outbox' in row)));
  const claimed = service('claim_planner_job', { lease }).envelope;
  assert.strictEqual(claimed.path, '/planner-queue-job');
  const job = JSON.parse(claimed.body);
  const binding = { id: job.id, lease };
  assert.strictEqual(job.document_id, 'VB174');
  assert.strictEqual(job.so_hieu, '99/2026/TT-BNV');
  assert.strictEqual(JSON.parse(service('claim_planner_job', { lease }).envelope.body).id, job.id);
  assert.strictEqual(service('claim_planner_job', { lease: crypto.randomUUID() }).envelope, null);
  assert.strictEqual(callDoPost({...transfer, action: 'request_planner_sync_envelope',
    payload: {path: '/planner-queue-job'}}).error, 'INVALID_REQUEST');
  assert.strictEqual(callDoPost({...transfer, action: 'request_planner_sync_envelope',
    payload: {path: '/sync-webapp-to-planner'}}).error, 'INVALID_REQUEST');
  assert.strictEqual(service('begin_planner_job', binding).ok, true);
  assert.strictEqual(service('update_vbqppl_record', { row_number: 2, planner_job: binding,
    updates: {'Planner Task ID': 'wrong-row'} }).ok, false);
  assert.strictEqual(service('update_vbqppl_record', { row_number: 3,
    updates: {'_Planner Outbox': '{}'} }).ok, false);
  const inFlight = JSON.parse(master.data[2][index]);
  inFlight.until = 0;
  inFlight.proof = ctx.plannerJobProof_(inFlight);
  master.data[2][index] = JSON.stringify(inFlight);
  assert.strictEqual(service('claim_planner_job', { lease: crypto.randomUUID() }).envelope, null);
  assert.strictEqual(JSON.parse(master.data[2][index]).state, 'review');
});

function restoreFixture() {
  resetSheets(); setupScriptProperties();
  scriptProps.PLANNER_QUEUE_ENABLED = 'true';
  const master = ss.getSheetByName('VBQPPL');
  master.data[0].push('Planner Task ID', 'Planner Sync Status');
  const {adminSession} = callDoPost({token: PUBLIC_TOKEN, action: 'verify_admin', payload: {password: 'P0AdminPass!'}});
  const admin = (action, payload) => callDoPost({token: PUBLIC_TOKEN, admin_session: adminSession, action, payload});
  const service = (action, payload) => callDoPost({token: PUBLIC_TOKEN, service_token: SERVICE_TOKEN, action, payload});
  const display = () => callDoPost({token: PUBLIC_TOKEN, action: 'get_transferred_records'}).data[0];
  assert.strictEqual(admin('transfer_record', {row_number: 2}).planner_queue_status, 'queued');
  function restorePayload() {
    const row = display();
    return {source_row_number: 2, so_hieu: row['Số hiệu'], id_van_ban: row['ID Văn bản'],
      planner_task_id: row['Planner Task ID'] || '', restore_version: row.planner_restore_version,
      restore_request_id: crypto.randomUUID()};
  }
  const claim = () => JSON.parse(service('claim_planner_job', {lease: crypto.randomUUID()}).envelope.body);
  return {admin, service, master, restorePayload, claim, display};
}

check('restore keeps the Planner task and invalidates a prior worker lease in the same ScriptLock', () => {
  const {admin, service, master, restorePayload, claim, display} = restoreFixture();
  const job = claim();
  const request = restorePayload();
  assert.strictEqual(display().planner_queue_state, 'pending');
  const publicResult = callDoPost({token: PUBLIC_TOKEN, action: 'restore_transferred_record', payload: request});
  assert.strictEqual(publicResult.error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(admin('restore_transferred_record', request).ok, true);
  assert.strictEqual(master.getLastRow(), 2);
  assert.strictEqual(service('begin_planner_job', job).ok, false);
  assert.strictEqual(admin('transfer_record', {row_number: 2}).ok, true);
  assert.strictEqual(admin('restore_transferred_record', request).ok, true);
  assert.strictEqual(master.getLastRow(), 3);
  assert.strictEqual(display().planner_queue_state, 'pending');
});

check('restore is blocked while processing and review remains visible despite Task ID', () => {
  const {admin, service, restorePayload, claim, display, master} = restoreFixture();
  const job = claim();
  assert.strictEqual(service('begin_planner_job', job).ok, true);
  assert.strictEqual(admin('restore_transferred_record', restorePayload()).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(service('update_vbqppl_record', {row_number: 3, planner_job: {id: job.id, lease: job.lease},
    updates: {'Planner Task ID': 'fixture-task', 'Planner Sync Status': 'Đã tạo task Planner'}}).ok, true);
  assert.strictEqual(service('finish_planner_job', {id: job.id, lease: job.lease, task_id: 'fixture-task',
    state: 'review', reason: 'PLANNER_OUTCOME_UNCONFIRMED'}).ok, true);
  const record = display();
  assert.strictEqual(record.planner_queue_state, 'review');
  assert.strictEqual(record['Planner Task ID'], 'fixture-task');
  assert.ok(!Object.keys(record).some(key => key.startsWith('_Planner ')));
  assert.strictEqual(admin('restore_transferred_record', restorePayload()).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(admin('restore_transferred_record', {...restorePayload(), delete_planner_task: true}).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(admin('request_planner_sync_envelope', {path: '/delete-planner-task'}).error, 'INVALID_REQUEST');
  assert.strictEqual(master.getLastRow(), 3);
});

check('ambiguous restore persists review after master deletion and blocks retransferring', () => {
  const {admin, master, restorePayload, display} = restoreFixture();
  const remove = master.deleteRow.bind(master);
  master.deleteRow = row => { remove(row); throw Error('Fixture lost acknowledgment'); };
  const request = restorePayload();
  assert.strictEqual(admin('restore_transferred_record', request).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(master.getLastRow(), 2);
  assert.strictEqual(display().planner_queue_state, 'review');
  assert.strictEqual(admin('restore_transferred_record', request).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(admin('transfer_record', {row_number: 2}).reason, 'restore_needs_review');
});

check('backend mode must be enabled again at begin and completed task can be kept at restore', () => {
  const {admin, service, master, restorePayload, claim, display} = restoreFixture();
  const job = claim();
  scriptProps.PLANNER_QUEUE_ENABLED = 'false';
  assert.strictEqual(service('get_planner_queue_mode', {}).queue_enabled, false);
  assert.strictEqual(service('get_planner_queue_mode', {}).legacy_create_allowed, false);
  assert.strictEqual(admin('request_planner_sync_envelope', {path: '/sync-webapp-to-planner'}).error, 'INVALID_REQUEST');
  assert.strictEqual(service('begin_planner_job', job).error, 'PLANNER_QUEUE_DISABLED');
  scriptProps.PLANNER_QUEUE_ENABLED = 'true';
  assert.strictEqual(service('begin_planner_job', job).ok, true);
  assert.strictEqual(service('update_vbqppl_record', {row_number: 3, planner_job: {id: job.id, lease: job.lease},
    updates: {'Planner Task ID': 'fixture-task', 'Planner Sync Status': 'Đã tạo task Planner'}}).ok, true);
  assert.strictEqual(service('finish_planner_job', {id: job.id, lease: job.lease, task_id: 'fixture-task',
    state: 'done', reason: 'WRITEBACK_CONFIRMED'}).ok, true);
  assert.strictEqual(display().planner_queue_state, 'created');
  assert.strictEqual(admin('restore_transferred_record', restorePayload()).ok, true);
  assert.strictEqual(master.getLastRow(), 2);
  assert.strictEqual(admin('transfer_record', {row_number: 2}).reason, 'restore_retained_planner_task');
});

function completedRestoreFixture() {
  const fixture = restoreFixture();
  const {service, claim, display} = fixture;
  const {id, lease} = claim();
  assert.strictEqual(service('begin_planner_job', {id, lease}).ok, true);
  assert.strictEqual(service('update_vbqppl_record', {row_number: 3, planner_job: {id, lease},
    updates: {'Planner Task ID': 'fixture-task', 'Planner Sync Status': 'Đã tạo task Planner'}}).ok, true);
  assert.strictEqual(service('finish_planner_job', {id, lease, task_id: 'fixture-task',
    state: 'done', reason: 'WRITEBACK_CONFIRMED'}).ok, true);
  assert.strictEqual(display().planner_queue_state, 'created');
  const intake = ss.getSheetByName('VBQPPL_Nhap');
  const claimRestore = () => service('claim_planner_restore', {lease: crypto.randomUUID()}).envelope;
  const receipt = () => JSON.parse(intake.data[1][intake.data[0].indexOf('_Planner Restore')]);
  function expire() {
    const job = receipt();
    Object.assign(job, {until: 0, readyAt: 0});
    job.proof = ctx.plannerRestoreProof_(job);
    intake.data[1][intake.data[0].indexOf('_Planner Restore')] = JSON.stringify(job);
  }
  return {...fixture, claimRestore, receipt, expire};
}

check('restore DELETE requires admin; only service claims; fresh reads see durable safe status', () => {
  const {admin, service, master, restorePayload, display, claimRestore} = completedRestoreFixture();
  const action = 'restore_transferred_record';
  const request = {...restorePayload(), delete_planner_task: true};
  const planner_record = {so_hieu: request.so_hieu, task_id: request.planner_task_id, version: request.restore_version};
  assert.strictEqual(service('update_vbqppl_record', {row_number: 3, planner_record,
    updates: {'Planner Sync Status': 'Đang chờ PIC xử lý'}}).ok, true);
  assert.strictEqual(callDoPost({token: PUBLIC_TOKEN, action, payload: request}).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(admin(action, {...request, planner_delete_result: {ok: true}}).error, 'RESTORE_INVALID_REQUEST');
  assert.strictEqual(admin(action, {...request, planner_task_id: 'wrong-task'}).error, 'RESTORE_TARGET_CHANGED');
  assert.strictEqual(admin(action, request).restore_status, 'queued');
  assert.strictEqual(admin(action, request).restore_status, 'queued');
  assert.strictEqual(admin(action, {...request, delete_planner_task: false}).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(admin('transfer_record', {row_number: 2}).reason, 'restore_needs_review');
  assert.strictEqual(service('update_vbqppl_record', {row_number: 3, planner_record,
    updates: {'Planner Sync Status': 'Đã xóa task Planner'}}).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(service('update_vbqppl_record', {row_number: 2, planner_record,
    updates: {'Planner Sync Status': 'Đã xóa task Planner'}}).error, 'PLANNER_RECORD_CHANGED');
  const freshRead = display();
  assert.strictEqual(freshRead.planner_restore_status, 'queued');
  assert.strictEqual(freshRead['Planner Task ID'], 'fixture-task');
  assert.ok(!JSON.stringify(freshRead).includes(request.restore_request_id));
  assert.strictEqual(admin('claim_planner_restore', {lease: crypto.randomUUID()}).error, 'SERVICE_TOKEN_INVALID');
  assert.strictEqual(admin('request_planner_sync_envelope', {path: '/planner-restore-delete-job'}).error, 'INVALID_REQUEST');
  const envelope = claimRestore();
  assert.strictEqual(envelope.path, '/planner-restore-delete-job');
  const {id, lease, attempted, task_id} = JSON.parse(envelope.body);
  assert.strictEqual(task_id, 'fixture-task');
  assert.strictEqual(attempted, false);
  assert.strictEqual(claimRestore(), null);
  assert.strictEqual(service('finish_planner_restore', {id, lease, result: 'deleted'}).ok, false);
  assert.strictEqual(master.getLastRow(), 3);
  assert.strictEqual(service('begin_planner_restore_delete', {id, lease}).ok, true);
  assert.strictEqual(display().planner_restore_status, 'processing');
  assert.strictEqual(service('finish_planner_restore', {id, lease, result: 'deleted'}).ok, true);
  assert.strictEqual(master.getLastRow(), 2);
  assert.strictEqual(display().planner_restore_status, 'restored');
  assert.strictEqual(admin(action, request).restore_status, 'restored');
  assert.strictEqual(admin('transfer_record', {row_number: 2}).ok, true);
  assert.strictEqual(display().planner_queue_state, 'pending');
});

check('restore DELETE survives restart and rollback mode; stale lease cannot finalize', () => {
  const {admin, service, master, restorePayload, claimRestore, receipt, expire} = completedRestoreFixture();
  assert.strictEqual(admin('restore_transferred_record', {...restorePayload(), delete_planner_task: true}).ok, true);
  const first = JSON.parse(claimRestore().body);
  scriptProps.PLANNER_QUEUE_ENABLED = 'false';
  assert.strictEqual(service('get_planner_queue_mode', {}).legacy_create_allowed, false);
  assert.strictEqual(service('begin_planner_restore_delete', first).error, 'RESTORE_JOB_NOT_CURRENT');
  assert.strictEqual(claimRestore(), null);
  scriptProps.PLANNER_QUEUE_ENABLED = 'true';
  assert.strictEqual(service('begin_planner_restore_delete', first).ok, true);
  expire();
  const second = JSON.parse(claimRestore().body);
  assert.strictEqual(second.attempted, true);
  assert.strictEqual(service('finish_planner_restore', {...first, result: 'deleted'}).ok, false);
  const remove = master.deleteRow.bind(master);
  master.deleteRow = row => { remove(row); throw Error('Fixture lost Sheet acknowledgment'); };
  assert.strictEqual(service('finish_planner_restore', {...second, result: 'deleted'}).ok, false);
  assert.strictEqual(receipt().state, 'delete_confirmed');
  assert.strictEqual(claimRestore(), null);
  assert.strictEqual(receipt().state, 'restored');
});

check('ambiguous task identity leaves Sheets untouched and blocks further restore and transfer', () => {
  const {admin, service, master, restorePayload, display, claimRestore} = completedRestoreFixture();
  assert.strictEqual(admin('restore_transferred_record', {...restorePayload(), delete_planner_task: true}).ok, true);
  const job = JSON.parse(claimRestore().body);
  assert.strictEqual(service('finish_planner_restore', {...job, result: 'review'}).ok, true);
  assert.strictEqual(master.getLastRow(), 3);
  assert.strictEqual(display().planner_queue_state, 'review');
  assert.strictEqual(display().planner_restore_status, 'review');
  assert.strictEqual(admin('restore_transferred_record', restorePayload()).error, 'RESTORE_NEEDS_REVIEW');
  assert.strictEqual(admin('transfer_record', {row_number: 2}).reason, 'restore_needs_review');
});

// GD01 shadow heartbeat must not grant admin permission or accept browser credentials.
function heartbeatRequest(observation, stamp = String(Math.floor(Date.now() / 1000)), path = '/graph-admin-heartbeat-v1') {
  const body = JSON.stringify(observation);
  const requestId = crypto.randomUUID();
  const hash = crypto.createHash('sha256').update(body).digest('hex');
  const signature = crypto.createHmac('sha256', scriptProps.PLANNER_SYNC_SHARED_SECRET)
    .update([stamp, requestId, path, hash].join('\n')).digest('hex');
  return {body, timestamp: stamp, requestId, signature};
}
function heartbeatCall(payload, action = 'report_graph_admin_heartbeat', service_token = SERVICE_TOKEN) {
  return callDoPost({token: PUBLIC_TOKEN, service_token, action, payload});
}
function heartbeatState() { return JSON.parse(scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1); }

check('GD01 heartbeat disabled by default, requires independent service token and HMAC', () => {
  resetSheets(); setupScriptProperties();
  const observation = {v: 1, sourceEpoch: crypto.randomUUID(), status: 'HEALTHY', observedAt: Date.now() - 500};
  const signed = heartbeatRequest(observation);
  assert.strictEqual(heartbeatCall(signed).error, 'GRAPH_ADMIN_HEARTBEAT_DISABLED');
  scriptProps.GRAPH_ADMIN_HEARTBEAT_ENABLED = 'true';
  assert.strictEqual(heartbeatCall(signed, 'report_graph_admin_heartbeat', PUBLIC_TOKEN).error, 'SERVICE_TOKEN_INVALID');
  assert.strictEqual(heartbeatCall({...signed, signature: '0'.repeat(64)}).error, 'GRAPH_ADMIN_SIGNATURE_INVALID');
  assert.strictEqual(heartbeatCall(heartbeatRequest(observation, undefined, '/planner-queue-job')).error, 'GRAPH_ADMIN_SIGNATURE_INVALID');
  assert.strictEqual(heartbeatCall({...signed, body: signed.body.replace('HEALTHY', 'SESSION_EXPIRED')}).error, 'GRAPH_ADMIN_SIGNATURE_INVALID');
  assert.strictEqual(heartbeatCall(heartbeatRequest({...observation, extra: 'not permitted'})).error, 'GRAPH_ADMIN_REPORT_INVALID');
  assert.strictEqual(heartbeatCall(heartbeatRequest(observation, String(Math.floor(Date.now() / 1000) - 600))).error, 'GRAPH_ADMIN_REPORT_STALE');
  assert.strictEqual(scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1, undefined);
  assert.strictEqual(heartbeatCall({}, 'get_graph_admin_heartbeat').status, 'UNINITIALIZED');
  const log = ss.getSheetByName('WEBAPP_DEBUG_LOG');
  const before = log ? log.getLastRow() : 0;
  const success = heartbeatCall(signed);
  assert.strictEqual(success.ok, true);
  assert.strictEqual(success.applied, true);
  assert.strictEqual(success.status, 'HEALTHY');
  assert.strictEqual(success.adminEpoch, undefined);
  assert.strictEqual(success.sourceEpoch, undefined);
  assert.strictEqual(log ? log.getLastRow() : 0, before);
  const logged = JSON.stringify(log ? log.data : []);
  assert.ok(!logged.includes(signed.signature));
  assert.ok(!logged.includes(signed.body));
  const unauth = callDoPost({token: PUBLIC_TOKEN, action: 'transfer_record', payload: {row_number: 2}});
  assert.strictEqual(unauth.error, 'ADMIN_SESSION_REQUIRED');
});

check('GD01 replay is no-op, stale/conflicting observations cannot roll back expiry', () => {
  resetSheets(); setupScriptProperties();
  scriptProps.GRAPH_ADMIN_HEARTBEAT_ENABLED = 'true';
  const now = Date.now() - 10000;
  const epoch = crypto.randomUUID();
  const initial = {v: 1, sourceEpoch: epoch, status: 'HEALTHY', observedAt: now};
  const signed = heartbeatRequest(initial);
  assert.strictEqual(heartbeatCall(signed).applied, true);
  const first = heartbeatState();
  assert.strictEqual(heartbeatCall(signed).applied, false);
  assert.deepStrictEqual(heartbeatState(), first);
  assert.strictEqual(heartbeatCall(heartbeatRequest({...initial, status: 'SESSION_EXPIRED'})).error, 'GRAPH_ADMIN_REPORT_OUT_OF_ORDER');
  const outage = {...initial, status: 'NETWORK_ERROR', observedAt: now + 1000};
  assert.strictEqual(heartbeatCall(heartbeatRequest(outage)).ok, true);
  assert.strictEqual(heartbeatState().adminEpoch, first.adminEpoch);
  const nextEpoch = crypto.randomUUID();
  const expiry = {...initial, sourceEpoch: nextEpoch, status: 'SESSION_EXPIRED', observedAt: now + 2000};
  assert.strictEqual(heartbeatCall(heartbeatRequest(expiry)).ok, true);
  const expired = heartbeatState();
  assert.notStrictEqual(expired.adminEpoch, first.adminEpoch);
  assert.strictEqual(expired.expired, true);
  assert.strictEqual(heartbeatCall(signed).error, 'GRAPH_ADMIN_REPORT_OUT_OF_ORDER');
  assert.strictEqual(heartbeatCall(heartbeatRequest({...expiry, status: 'HEALTHY', observedAt: now + 3000})).ok, true);
  assert.strictEqual(heartbeatState().adminEpoch, expired.adminEpoch);
  assert.strictEqual(heartbeatState().expired, false);
  assert.strictEqual(ctx.graphAdminSessionDecision_(heartbeatState(), first.adminEpoch, Date.now()), 'REAUTH_REQUIRED');
  scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1 = 'invalid json';
  assert.strictEqual(heartbeatCall(heartbeatRequest({...expiry, status: 'HEALTHY', observedAt: now + 4000})).error, 'GRAPH_ADMIN_HEARTBEAT_UNAVAILABLE');
  assert.strictEqual(scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1, 'invalid json');
});

// GD01.3 integration: actual doPost, registry, HMAC token and mock Sheet/ScriptLock.
function graphSessionFixture() {
  resetSheets(); setupScriptProperties();
  let now = Date.now();
  const realDate = Date;
  ctx.Date = class extends realDate { static now() { return now; } };
  scriptProps.ADMIN_GRAPH_SESSION_ENABLED = 'true';
  scriptProps.GRAPH_ADMIN_HEARTBEAT_ENABLED = 'true';
  function state(status, rotate = false, age = 0) {
    const old = scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1 ?
      JSON.parse(scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1) : null;
    const next = {v: 1, sourceEpoch: old && !rotate ? old.sourceEpoch : crypto.randomUUID(),
      adminEpoch: old && !rotate ? old.adminEpoch : crypto.randomUUID(),
      observedAt: now - age, receivedAt: now - age, status,
      expired: status === 'SESSION_EXPIRED'};
    scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1 = JSON.stringify(next);
    return next;
  }
  function call(action, payload = {}, extra = {}) {
    return callDoPost({token: PUBLIC_TOKEN, action, payload, ...extra});
  }
  function login(password = 'P0AdminPass!') { return call('start_admin_graph_session', {password}); }
  function refresh(handle) { return call('refresh_admin_graph_session', {refresh_handle: handle}); }
  function renew(handle) { return call('renew_admin_graph_session', {refresh_handle: handle}); }
  function logout(handle) { return call('logout_admin_graph_session', {refresh_handle: handle}); }
  function admin(access, action = 'validate_admin_session', payload = {}) {
    return call(action, payload, {admin_session: access});
  }
  function advance(ms) { now += ms; }
  function registry() { return JSON.parse(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1); }
  state('HEALTHY');
  return {call, login, refresh, renew, logout, admin, advance, state, registry, dispose() { delete ctx.Date; }};
}
function graphSessionCheck(name, fn) {
  check(name, () => {
    const fixture = graphSessionFixture();
    try { fn(fixture); } finally { fixture.dispose(); }
  });
}

graphSessionCheck('GD01.3 requires actual password; healthy Graph and service token alone cannot create admin', f => {
  assert.strictEqual(f.login('wrong').error, 'ADMIN_LOGIN_FAILED');
  assert.strictEqual(f.call('start_admin_graph_session', {}, {service_token: SERVICE_TOKEN}).error, 'ADMIN_LOGIN_FAILED');
  assert.strictEqual(f.call('verify_admin', {password: 'P0AdminPass!'}).error, 'ADMIN_CLIENT_UPGRADE_REQUIRED');
  assert.strictEqual(f.call('refresh_admin_graph_session', {}).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(f.call('validate_admin_session', {}, {service_token: SERVICE_TOKEN}).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1, undefined);
  f.state('NETWORK_ERROR');
  assert.strictEqual(f.login().error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  f.state('HEALTHY');
  const login = f.login();
  assert.strictEqual(login.ok, true);
  assert.match(login.refreshHandle, /^gr1\.[a-f0-9]{64}$/);
  assert.strictEqual(login.ttlSeconds, 900);
  assert.strictEqual(f.admin(login.adminSession).ok, true);
  const raw = scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1;
  assert.ok(!raw.includes(login.refreshHandle));
  assert.ok(!raw.includes(login.adminSession));
  assert.strictEqual(f.registry().sessions.length, 1);
  assert.strictEqual(f.registry().sessions[0].digest, crypto.createHash('sha256').update(login.refreshHandle).digest('hex'));
  assert.ok(!JSON.stringify(ss.sheets).includes(login.refreshHandle));
  assert.ok(!JSON.stringify(ss.sheets).includes('P0AdminPass!'));
});

graphSessionCheck('GD01.3 refresh survives 15 minutes and process-independent state; no credential fallback', f => {
  const login = f.login();
  const oldAccess = login.adminSession;
  f.advance(901000);
  f.state('HEALTHY');
  assert.strictEqual(f.admin(oldAccess).error, 'ADMIN_SESSION_REQUIRED');
  const refreshed = f.refresh(login.refreshHandle);
  assert.strictEqual(refreshed.ok, true);
  assert.strictEqual(refreshed.refreshHandle, undefined);
  assert.notStrictEqual(refreshed.adminSession, oldAccess);
  assert.strictEqual(f.admin(refreshed.adminSession).ok, true);
  assert.strictEqual(f.admin(login.refreshHandle).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(f.refresh(oldAccess).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(f.call('validate_admin_session', {admin_session: refreshed.adminSession}).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(f.registry().sessions.length, 1);
  // Retain authority within, not beyond, the configured cookie ceiling.
  f.advance(178 * 86400000);
  f.state('HEALTHY');
  assert.strictEqual(f.refresh(login.refreshHandle).ok, true);
  f.advance(2 * 86400000);
  f.state('HEALTHY');
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  const next = f.login();
  assert.strictEqual(next.ok, true);
  assert.strictEqual(f.registry().sessions.length, 1);
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
});

graphSessionCheck('GD01.3 outage and stale heartbeat preserve registry but block all admin writes', f => {
  const login = f.login();
  const registry = scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1;
  const before = JSON.stringify([ss.sheets.VBQPPL.data, ss.sheets.VBQPPL_Nhap.data]);
  for (const status of ['NETWORK_ERROR', 'AUTH_UNVERIFIED', 'PERMISSION_DENIED', 'LOCAL_SERVER_DOWN']) {
    f.state(status);
    assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    for (const action of ['transfer_record', 'update_record', 'restore_transferred_record', 'request_planner_sync_envelope']) {
      assert.strictEqual(f.admin(login.adminSession, action, {row_number: 2}).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    }
    assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1, registry);
  }
  f.state('HEALTHY', false, 2700001);
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  delete scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1;
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  assert.strictEqual(JSON.stringify([ss.sheets.VBQPPL.data, ss.sheets.VBQPPL_Nhap.data]), before);
  // Restore the same epoch to model recovery without an expiry transition.
  const restored = f.state('HEALTHY');
  restored.adminEpoch = f.registry().epoch;
  scriptProps.GRAPH_ADMIN_HEARTBEAT_STATE_V1 = JSON.stringify(restored);
  assert.strictEqual(f.refresh(login.refreshHandle).ok, true);
  assert.strictEqual(f.call('get_pending_records').ok, true);
  assert.strictEqual(f.call('get_planner_queue_mode', {}, {service_token: SERVICE_TOKEN}).ok, true);
});

graphSessionCheck('GD01.3 confirmed expiry or missed expiry epoch cannot reactivate old credentials', f => {
  const login = f.login(), second = f.login();
  assert.notStrictEqual(login.refreshHandle, second.refreshHandle);
  f.state('SESSION_EXPIRED', true);
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(second.adminSession).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  f.state('HEALTHY');
  assert.strictEqual(f.refresh(login.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  const next = f.login();
  assert.strictEqual(next.ok, true);
  assert.strictEqual(f.registry().sessions.length, 1);
  assert.strictEqual(f.refresh(second.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(next.adminSession).ok, true);
  f.state('HEALTHY', true); // expiry happened offline; only new epoch arrived
  assert.strictEqual(f.refresh(next.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
});

graphSessionCheck('GD01.3 logout during outage revokes all issued tokens for exactly one browser', f => {
  const a = f.login(), b = f.login();
  f.state('NETWORK_ERROR');
  assert.strictEqual(f.logout(a.refreshHandle).status, 'SIGNED_OUT');
  assert.strictEqual(f.logout(a.refreshHandle).status, 'SIGNED_OUT');
  assert.strictEqual(f.registry().sessions.length, 1);
  f.state('HEALTHY');
  assert.strictEqual(f.admin(a.adminSession).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.refresh(a.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(b.adminSession).ok, true);
  assert.strictEqual(f.refresh(b.refreshHandle).ok, true);
});

graphSessionCheck('GD01.3 key/password change, legacy bearer and flag rollback cannot bypass revocation', f => {
  scriptProps.ADMIN_GRAPH_SESSION_ENABLED = 'false';
  const legacy = f.call('verify_admin', {password: 'P0AdminPass!'});
  assert.strictEqual(legacy.ok, true);
  assert.strictEqual(f.call('start_admin_graph_session', {password: 'P0AdminPass!'}).error, 'ADMIN_GRAPH_SESSION_DISABLED');
  scriptProps.ADMIN_GRAPH_SESSION_ENABLED = 'true';
  assert.strictEqual(f.admin(legacy.adminSession).error, 'ADMIN_SESSION_REQUIRED');
  const a = f.login();
  scriptProps.ADMIN_PASSWORD_SALT = '00'.repeat(16);
  assert.strictEqual(f.refresh(a.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(a.adminSession).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  scriptProps.ADMIN_SESSION_SECRET = 'different-fixture-key';
  assert.strictEqual(f.admin(a.adminSession).error, 'ADMIN_SESSION_REQUIRED');
  scriptProps.ADMIN_GRAPH_SESSION_ENABLED = 'false';
  assert.strictEqual(f.call('verify_admin', {password: 'P0AdminPass!'}).error, 'ADMIN_CLIENT_UPGRADE_REQUIRED');
  assert.strictEqual(f.admin(legacy.adminSession).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  assert.strictEqual(f.logout(a.refreshHandle).status, 'SIGNED_OUT');
  assert.strictEqual(f.registry().sessions.length, 0);
  assert.strictEqual(f.admin(legacy.adminSession).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
});

graphSessionCheck('GD01.3 registry corruption fails closed; cap does not silently evict valid sessions', f => {
  const a = f.login();
  const r = f.registry();
  while (r.sessions.length < 32) r.sessions.push({id: crypto.randomUUID(),
    digest: crypto.randomBytes(32).toString('hex'), createdAt: r.sessions[0].createdAt,
    renewedAt: r.sessions[0].renewedAt, pendingAt: null});
  scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1 = JSON.stringify(r);
  assert.strictEqual(f.login().error, 'ADMIN_GRAPH_SESSION_LIMIT');
  assert.strictEqual(f.admin(a.adminSession).ok, true);
  assert.strictEqual(f.logout(a.refreshHandle).status, 'SIGNED_OUT');
  assert.strictEqual(f.login().ok, true);
  scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1 = '{broken';
  assert.strictEqual(f.refresh(a.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  assert.strictEqual(f.login().error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  assert.strictEqual(f.logout(a.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1, '{broken');
});

graphSessionCheck('GD01.3 ScriptLock covers admin authorization and mutation; no nested acquire', f => {
  const a = f.login();
  const orig = ctx.LockService.getScriptLock;
  let held = false, acquires = 0, releases = 0;
  try {
    ctx.LockService.getScriptLock = () => ({
      tryLock() { assert.strictEqual(held, false); held = true; acquires++; return true; },
      releaseLock() { assert.strictEqual(held, true); held = false; releases++; }
    });
    const sheet = ss.sheets.VBQPPL_Nhap;
    const origRange = sheet.getRange.bind(sheet);
    sheet.getRange = (...args) => {
      assert.strictEqual(held, true, 'Sheet operations must occur under the authorization lock');
      return origRange(...args);
    };
    assert.strictEqual(f.admin(a.adminSession, 'update_record', {row_number: 2, updates: {'Tên văn bản': 'Fixture update'}}).ok, true);
    assert.strictEqual(acquires, 1);
    assert.strictEqual(releases, 1);
    assert.strictEqual(held, false);
    ctx.LockService.getScriptLock = () => ({tryLock: () => false, releaseLock() { throw Error('Unexpected release'); }});
    assert.strictEqual(f.admin(a.adminSession, 'transfer_record', {row_number: 2}).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    assert.strictEqual(f.refresh(a.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    assert.strictEqual(f.logout(a.refreshHandle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  } finally { ctx.LockService.getScriptLock = orig; }
});

graphSessionCheck('GD01.3 credential handler exceptions never expose raw error or create credential logs', f => {
  const a = f.login();
  const orig = ctx.PropertiesService.getScriptProperties;
  const before = JSON.stringify(ss.sheets);
  try {
    ctx.PropertiesService.getScriptProperties = () => { throw Error('fixture-private ' + a.refreshHandle); };
    const failure = f.refresh(a.refreshHandle);
    assert.strictEqual(failure.ok, false);
    assert.ok(!JSON.stringify(failure).includes(a.refreshHandle));
    assert.ok(!JSON.stringify(failure).includes('fixture-private'));
    assert.strictEqual(JSON.stringify(ss.sheets), before);
  } finally { ctx.PropertiesService.getScriptProperties = orig; }
  const clean = ctx.redactSensitiveData_({adminSession: a.adminSession, refreshHandle: a.refreshHandle,
    refresh_handle: a.refreshHandle, admin_refresh_handle: a.refreshHandle, service_token: SERVICE_TOKEN});
  for (const value of Object.values(clean)) assert.strictEqual(value, '[REDACTED]');
});

graphSessionCheck('GD01.6 editor-only revoke-all keeps activation marker and denies old handles', f => {
  const a = f.login(), b = f.login();
  assert.strictEqual(f.call('revokeAllGraphAdminSessions').error, 'ACTION_NOT_SUPPORTED');
  assert.strictEqual(f.call('revokeAllGraphAdminSessions', {}, {service_token: SERVICE_TOKEN}).error, 'ACTION_NOT_SUPPORTED');
  const result = ctx.revokeAllGraphAdminSessions();
  assert.strictEqual(result.ok, true);
  assert.strictEqual(result.revoked, 2);
  assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_ACTIVATED_V1, 'true');
  assert.strictEqual(f.refresh(a.refreshHandle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(b.adminSession).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.login().ok, true);
});

graphSessionCheck('GD01 rotation is idempotent before confirmation and revokes both old refresh and access generation', f => {
  const a = f.login(), h = a.refreshHandle;
  assert.strictEqual(f.renew(h).renewed, false);
  f.advance(30 * 86400000); f.state('HEALTHY');
  const before = f.refresh(h);
  assert.strictEqual(before.renewalDue, true);
  const first = f.renew(h);
  assert.strictEqual(first.renewed, true);
  assert.notStrictEqual(first.refreshHandle, h);
  assert.strictEqual(first.cookieMaxAge, 180 * 86400);
  const prepared = scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1;
  // Two tabs see the old cookie; first Set-Cookie response is lost.
  f.advance(2000);
  const repeated = f.renew(h);
  assert.strictEqual(repeated.refreshHandle, first.refreshHandle);
  assert.strictEqual(repeated.cookieMaxAge, first.cookieMaxAge - 2);
  assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1, prepared);
  assert.strictEqual(f.refresh(h).renewalDue, true);
  assert.strictEqual(f.admin(before.adminSession).ok, true);
  assert.ok(!prepared.includes(first.refreshHandle));
  // Browser presents successor. Confirmation response is lost too.
  const b = f.refresh(first.refreshHandle);
  assert.strictEqual(b.ok, true);
  assert.strictEqual(b.renewalDue, false);
  assert.strictEqual(f.refresh(h).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.renew(h).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.admin(before.adminSession).error, 'ADMIN_SESSION_REQUIRED');
  assert.strictEqual(f.admin(b.adminSession).ok, true);
  assert.strictEqual(f.refresh(first.refreshHandle).ok, true);
  assert.strictEqual(f.renew(first.refreshHandle).renewed, false);
  assert.strictEqual(f.registry().sessions.length, 1);
});

graphSessionCheck('GD01 rolling renewal survives years of active use without absolute login age', f => {
  let handle = f.login().refreshHandle;
  const createdAt = f.registry().sessions[0].createdAt;
  for (let i = 0; i < 24; i++) {
    f.advance(30 * 86400000); f.state('HEALTHY');
    const next = f.renew(handle);
    assert.strictEqual(next.renewed, true);
    assert.strictEqual(f.refresh(next.refreshHandle).ok, true);
    assert.strictEqual(f.refresh(handle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
    handle = next.refreshHandle;
  }
  assert.strictEqual(f.registry().sessions[0].createdAt, createdAt);
  f.advance(180 * 86400000); f.state('HEALTHY');
  assert.strictEqual(f.refresh(handle).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
});

graphSessionCheck('GD01 pending successor does not extend old deadline or bypass Graph outage/expiry', f => {
  const h = f.login().refreshHandle;
  f.advance(30 * 86400000); f.state('HEALTHY');
  const successor = f.renew(h).refreshHandle;
  const prepared = scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1;
  f.state('NETWORK_ERROR');
  for (const handle of [h, successor]) {
    assert.strictEqual(f.renew(handle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    assert.strictEqual(f.refresh(handle).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  }
  assert.strictEqual(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1, prepared);
  f.state('SESSION_EXPIRED', true); f.state('HEALTHY');
  assert.strictEqual(f.refresh(successor).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.renew(h).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  const another = f.login().refreshHandle;
  f.advance(30 * 86400000); f.state('HEALTHY');
  const pending = f.renew(another).refreshHandle;
  f.advance(150 * 86400000); f.state('HEALTHY');
  assert.strictEqual(f.refresh(pending).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
  assert.strictEqual(f.refresh(another).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
});

graphSessionCheck('GD01 logout with either pending credential revokes both even during outage', f => {
  for (const useSuccessor of [false, true]) {
    const h = f.login().refreshHandle, other = f.login();
    f.advance(30 * 86400000); f.state('HEALTHY');
    const access = f.refresh(h).adminSession;
    const successor = f.renew(h).refreshHandle;
    f.state('LOCAL_SERVER_DOWN');
    assert.strictEqual(f.logout(useSuccessor ? successor : h).status, 'SIGNED_OUT');
    f.state('HEALTHY');
    assert.strictEqual(f.refresh(h).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
    assert.strictEqual(f.refresh(successor).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
    assert.strictEqual(f.admin(access).error, 'ADMIN_GRAPH_REAUTH_REQUIRED');
    assert.strictEqual(f.refresh(other.refreshHandle).ok, true);
    f.logout(other.refreshHandle);
  }
});

graphSessionCheck('GD01 all 32 pending rotations fit property budget and old v1 registry migrates safely', f => {
  const a = f.login();
  const r = f.registry();
  r.v = 1;
  r.sessions = r.sessions.map(({id,digest,createdAt}) => ({id,digest,createdAt}));
  scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1 = JSON.stringify(r);
  f.advance(30 * 86400000); f.state('HEALTHY');
  assert.strictEqual(f.renew(a.refreshHandle).renewed, true);
  assert.strictEqual(f.registry().v, 2);
  const registry = f.registry();
  while (registry.sessions.length < 32) registry.sessions.push({...registry.sessions[0],
    id: crypto.randomUUID(), digest: crypto.randomBytes(32).toString('hex')});
  ctx.graphAdminWriteRegistry_(registry);
  assert.ok(scriptProps.ADMIN_GRAPH_SESSION_REGISTRY_V1.length < 8000);
  assert.strictEqual(f.login().error, 'ADMIN_GRAPH_SESSION_LIMIT');
});

graphSessionCheck('GD01 denies legacy Planner envelope even when queue flag is off', f => {
  const a = f.login();
  scriptProps.PLANNER_QUEUE_ENABLED = 'false';
  for (const path of ['/sync-webapp-to-planner', '/delete-planner-task']) {
    const denied = f.admin(a.adminSession, 'request_planner_sync_envelope', {path, envelope_payload:{}});
    assert.strictEqual(denied.error, 'INVALID_REQUEST');
    assert.strictEqual(denied.envelope, undefined);
  }
  for (const action of ['__proto__','constructor','toString','revokeAllGraphAdminSessions']) {
    assert.strictEqual(f.call(action).error, 'ACTION_NOT_SUPPORTED');
  }
});

console.log('\n----------------------------------------');
console.log(`TOTAL: ${pass + fail}, PASS: ${pass}, FAIL: ${fail}`);
process.exit(fail > 0 ? 1 : 0);
