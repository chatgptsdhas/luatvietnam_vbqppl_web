// GD01.3 - opt-in, server-side admin session registry bound to Graph lifecycle.
// New credential actions are not public reads or service-token actions.
// Only their actual password or refresh credential grants authority.
const GRAPH_ADMIN_SESSION_REGISTRY_ = 'ADMIN_GRAPH_SESSION_REGISTRY_V1';
const GRAPH_ADMIN_SESSION_ACTIVATED_ = 'ADMIN_GRAPH_SESSION_ACTIVATED_V1';
const GRAPH_ADMIN_SESSION_LIMIT_ = 32;
const GRAPH_ADMIN_ACCESS_MAX_TTL_ = 900;
// Rolling inactivity ceiling: confirm rotation every 30 days while Graph is
// fresh HEALTHY. No absolute lifetime; unused handles expire at 180 days.
const GRAPH_ADMIN_REFRESH_MAX_AGE_MS_ = 180 * 86400000;
const GRAPH_ADMIN_ROTATE_INTERVAL_MS_ = 30 * 86400000;
const GRAPH_ADMIN_AUTH_ACTIONS_ = Object.freeze([
  'verify_admin', 'start_admin_graph_session', 'refresh_admin_graph_session', 'renew_admin_graph_session', 'logout_admin_graph_session'
]);

const GRAPH_ADMIN_SAFE_ERRORS_ = Object.freeze({
  ADMIN_LOGIN_FAILED: 'Sai mật khẩu hoặc tài khoản không hợp lệ.',
  ADMIN_SESSION_REQUIRED: 'Cần đăng nhập quản trị viên hợp lệ.',
  ADMIN_GRAPH_REAUTH_REQUIRED: 'Phiên quản trị đã kết thúc. Vui lòng đăng nhập lại.',
  ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE: 'Chưa xác minh được phiên Microsoft Graph hoặc hệ thống đang bận. Vui lòng thử lại.',
  ADMIN_GRAPH_SESSION_DISABLED: 'Chưa bật cơ chế phiên quản trị mới.',
  ADMIN_CLIENT_UPGRADE_REQUIRED: 'Cần sử dụng phiên bản Dashboard hỗ trợ đăng nhập mới.',
  ADMIN_GRAPH_SESSION_LIMIT: 'Đã đạt giới hạn phiên quản trị. Vui lòng đăng xuất ở một trình duyệt khác.',
  SERVICE_TOKEN_INVALID: 'Service token không hợp lệ.',
  INVALID_REQUEST: 'Yêu cầu không hợp lệ.'
});

function graphAdminError_(code) {
  return new SecurityAuthError_(code, GRAPH_ADMIN_SAFE_ERRORS_[code] || 'Yêu cầu không thể xử lý.');
}

function graphAdminSafeErrorResponse_(error) {
  const name = error && error.name;
  const code = typeof name === 'string' && Object.prototype.hasOwnProperty.call(GRAPH_ADMIN_SAFE_ERRORS_, name)
    ? name : 'INTERNAL_ERROR';
  return {ok: false, error: code, message: GRAPH_ADMIN_SAFE_ERRORS_[code] || 'Yêu cầu không thể xử lý.'};
}

function graphAdminSessionMode_() {
  const props = PropertiesService.getScriptProperties();
  const flag = props.getProperty('ADMIN_GRAPH_SESSION_ENABLED');
  if (flag === 'true') return 'active';
  // An accidental flag rollback must not re-enable legacy bearer credentials.
  if ((flag === null || flag === undefined || flag === 'false') &&
      props.getProperty(GRAPH_ADMIN_SESSION_ACTIVATED_) == null &&
      props.getProperty(GRAPH_ADMIN_SESSION_REGISTRY_) == null) return 'legacy';
  return 'blocked';
}

function graphAdminRequireActiveMode_() {
  const mode = graphAdminSessionMode_();
  if (mode === 'legacy') throw graphAdminError_('ADMIN_GRAPH_SESSION_DISABLED');
  if (mode !== 'active') throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  // Set only while holding ScriptLock. The marker survives empty registries/logout.
  const props = PropertiesService.getScriptProperties();
  if (props.getProperty(GRAPH_ADMIN_SESSION_ACTIVATED_) !== 'true') {
    props.setProperty(GRAPH_ADMIN_SESSION_ACTIVATED_, 'true');
  }
}

function graphAdminAcquireLock_() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(10000)) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  return lock;
}

function graphAdminWithLock_(fn) {
  const lock = graphAdminAcquireLock_();
  try { return fn(); }
  finally { lock.releaseLock(); }
}

function graphAdminBinding_() {
  // Password/iteration/secret changes invalidate all existing handles and access tokens.
  // Persist only the keyed fingerprint, never password hashes or the signing secret.
  return hmacSha256Hex_('graph-admin-credential-binding-v1\n' + JSON.stringify([
    getRequiredScriptProperty_('ADMIN_PASSWORD_HASH'),
    getRequiredScriptProperty_('ADMIN_PASSWORD_SALT'),
    getOptionalScriptProperty_('ADMIN_PASSWORD_ITERATIONS', '210000')
  ]), getRequiredScriptProperty_('ADMIN_SESSION_SECRET'));
}

function graphAdminReadRegistry_() {
  const raw = PropertiesService.getScriptProperties().getProperty(GRAPH_ADMIN_SESSION_REGISTRY_);
  if (raw === null || raw === undefined) return null;
  try {
    if (raw.length > 8000) throw Error('Invalid size');
    const r = JSON.parse(raw);
    if (!graphAdminExactKeys_(r, ['v', 'epoch', 'binding', 'sessions']) || ![1, 2].includes(r.v) ||
        !graphAdminEpochValid_(r.epoch) || typeof r.binding !== 'string' || !/^[a-f0-9]{64}$/.test(r.binding) ||
        !Array.isArray(r.sessions) || r.sessions.length > GRAPH_ADMIN_SESSION_LIMIT_) throw Error('Invalid registry');
    const ids = new Set(), digests = new Set();
    for (const entry of r.sessions) {
      const keys = r.v === 1 ? ['id', 'digest', 'createdAt'] :
        ['id', 'digest', 'createdAt', 'renewedAt', 'pendingAt'];
      if (!graphAdminExactKeys_(entry, keys) ||
          !graphAdminEpochValid_(entry.id) || typeof entry.digest !== 'string' || !/^[a-f0-9]{64}$/.test(entry.digest) ||
          !graphAdminTimeValid_(entry.createdAt) || ids.has(entry.id) || digests.has(entry.digest)) {
        throw Error('Invalid entry');
      }
      if (r.v === 1) {
        entry.renewedAt = entry.createdAt;
        entry.pendingAt = null;
      }
      if (!graphAdminTimeValid_(entry.renewedAt) || entry.renewedAt < entry.createdAt ||
          (entry.pendingAt !== null &&
           (!graphAdminTimeValid_(entry.pendingAt) ||
            entry.pendingAt - entry.renewedAt < GRAPH_ADMIN_ROTATE_INTERVAL_MS_ ||
            entry.pendingAt - entry.renewedAt >= GRAPH_ADMIN_REFRESH_MAX_AGE_MS_))) {
        throw Error('Invalid rotation metadata');
      }
      ids.add(entry.id); digests.add(entry.digest);
    }
    r.v = 2;
    return r;
  } catch (_) {
    // Do not overwrite corrupt auth state with an empty registry.
    throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  }
}

function graphAdminWriteRegistry_(registry) {
  const raw = JSON.stringify(registry);
  if (raw.length > 8000) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  PropertiesService.getScriptProperties().setProperty(GRAPH_ADMIN_SESSION_REGISTRY_, raw);
}

function graphAdminCurrentState_() {
  if (!graphAdminHeartbeatEnabled_()) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  try { return readGraphAdminHeartbeatState_(); }
  catch (_) { throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE'); }
}

function graphAdminRequireHealthy_(state, epoch, now) {
  if (!state) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  const result = graphAdminSessionDecision_(state, epoch, now);
  if (result === 'REAUTH_REQUIRED') throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
  if (result !== 'ACTIVE') throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
}

function graphAdminAccessTtl_() {
  const configured = Number(getOptionalScriptProperty_('ADMIN_SESSION_TTL_SECONDS', '900'));
  if (!Number.isSafeInteger(configured) || configured <= 0) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  return Math.min(configured, GRAPH_ADMIN_ACCESS_MAX_TTL_);
}

function graphAdminMintAccess_(registry, entry, now) {
  const ttlSeconds = graphAdminAccessTtl_();
  const issuedAt = Math.floor(now / 1000);
  const payload = {v: 2, sid: entry.id, epoch: registry.epoch, generation: entry.renewedAt,
    issuedAt, expiresAt: issuedAt + ttlSeconds};
  const encoded = base64UrlEncode_(JSON.stringify(payload));
  const sig = hmacSha256Hex_('graph-admin-access-v2\n' + encoded, getRequiredScriptProperty_('ADMIN_SESSION_SECRET'));
  return {adminSession: encoded + '.' + sig, expiresAt: payload.expiresAt, ttlSeconds};
}

function graphAdminDecodeAccess_(token, now) {
  if (typeof token !== 'string' || token.length > 1024 || !/^[A-Za-z0-9_-]+\.[a-f0-9]{64}$/.test(token)) {
    throw graphAdminError_('ADMIN_SESSION_REQUIRED');
  }
  const parts = token.split('.');
  const expected = hmacSha256Hex_('graph-admin-access-v2\n' + parts[0], getRequiredScriptProperty_('ADMIN_SESSION_SECRET'));
  if (!constantTimeEquals_(parts[1], expected)) throw graphAdminError_('ADMIN_SESSION_REQUIRED');
  let value;
  try { value = JSON.parse(base64UrlDecodeToString_(parts[0])); }
  catch (_) { throw graphAdminError_('ADMIN_SESSION_REQUIRED'); }
  const seconds = Math.floor(now / 1000);
  if (!graphAdminExactKeys_(value, ['v', 'sid', 'epoch', 'generation', 'issuedAt', 'expiresAt']) ||
      value.v !== 2 || !graphAdminEpochValid_(value.sid) || !graphAdminEpochValid_(value.epoch) ||
      !graphAdminTimeValid_(value.generation) || value.generation > now ||
      !Number.isSafeInteger(value.issuedAt) || value.issuedAt <= 0 || value.issuedAt > seconds ||
      !Number.isSafeInteger(value.expiresAt) || value.expiresAt <= value.issuedAt ||
      value.expiresAt - value.issuedAt > GRAPH_ADMIN_ACCESS_MAX_TTL_ || seconds >= value.expiresAt) {
    throw graphAdminError_('ADMIN_SESSION_REQUIRED');
  }
  return value;
}

function graphAdminEntryActive_(entry, now) {
  return !!entry && now >= entry.renewedAt && now - entry.renewedAt < GRAPH_ADMIN_REFRESH_MAX_AGE_MS_;
}

function graphAdminRequireRegistryBinding_(registry) {
  if (!registry || !constantTimeEquals_(registry.binding, graphAdminBinding_())) {
    throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
  }
}

// Called by requireAdminSession_ while doPost holds the same ScriptLock as
// heartbeat and all admin writes. A logout/expiry cannot slip between the check
// and the protected mutation; already admitted operations are allowed to finish.
function requireGraphAdminAccess_(request) {
  const now = Date.now();
  // No nested admin_session fallback in the new protocol.
  const access = graphAdminDecodeAccess_(request && request.admin_session, now);
  const registry = graphAdminReadRegistry_();
  graphAdminRequireRegistryBinding_(registry);
  const entry = registry.sessions.find(item => item.id === access.sid);
  if (registry.epoch !== access.epoch || !graphAdminEntryActive_(entry, now)) {
    throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
  }
  if (entry.renewedAt !== access.generation) {
    // Rotation invalidated only the short-lived access generation.
    // Do not retry mutations or discard the browser's current cookie.
    throw graphAdminError_('ADMIN_SESSION_REQUIRED');
  }
  graphAdminRequireHealthy_(graphAdminCurrentState_(), access.epoch, now);
  return access;
}

function graphAdminReadRefreshDigest_(payload) {
  if (!graphAdminExactKeys_(payload, ['refresh_handle']) || typeof payload.refresh_handle !== 'string' ||
      !/^gr1\.[a-f0-9]{64}$/.test(payload.refresh_handle)) throw graphAdminError_('ADMIN_SESSION_REQUIRED');
  return sha256Hex_(payload.refresh_handle);
}

function graphAdminStartSession_(payload) {
  if (graphAdminSessionMode_() !== 'active') {
    throw graphAdminError_(graphAdminSessionMode_() === 'legacy' ?
      'ADMIN_GRAPH_SESSION_DISABLED' : 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
  }
  if (!graphAdminExactKeys_(payload, ['password']) || typeof payload.password !== 'string' ||
      payload.password.length === 0 || payload.password.length > 1024) throw graphAdminError_('ADMIN_LOGIN_FAILED');
  // Slow PBKDF2 outside ScriptLock; compare binding again after lock acquisition.
  const binding = graphAdminBinding_();
  if (!verifyAdminPassword_(payload.password)) throw graphAdminError_('ADMIN_LOGIN_FAILED');
  return graphAdminWithLock_(function() {
    graphAdminRequireActiveMode_();
    if (!constantTimeEquals_(binding, graphAdminBinding_())) throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
    const now = Date.now(), state = graphAdminCurrentState_();
    graphAdminRequireHealthy_(state, state && state.adminEpoch, now);
    let registry = graphAdminReadRegistry_();
    if (!registry || registry.epoch !== state.adminEpoch || !constantTimeEquals_(registry.binding, binding)) {
      registry = {v: 2, epoch: state.adminEpoch, binding, sessions: []};
    }
    // Prune only expired entries; no eviction of still-valid sessions.
    registry.sessions = registry.sessions.filter(entry => graphAdminEntryActive_(entry, now));
    if (registry.sessions.length >= GRAPH_ADMIN_SESSION_LIMIT_) throw graphAdminError_('ADMIN_GRAPH_SESSION_LIMIT');
    const id = Utilities.getUuid();
    // Derive a 256-bit bearer from the existing high-entropy signing secret
    // and unique nonces, with a separate HMAC domain. Never rely on a UUID alone
    // as a bearer credential. Registry retains only SHA-256 of the bearer.
    const bearer = 'gr1.' + hmacSha256Hex_('graph-admin-refresh-v1\n' + JSON.stringify([
      id, Utilities.getUuid(), state.adminEpoch, now
    ]), getRequiredScriptProperty_('ADMIN_SESSION_SECRET'));
    const entry = {id, digest: sha256Hex_(bearer), createdAt: now, renewedAt: now, pendingAt: null};
    if (!graphAdminEpochValid_(id) || registry.sessions.some(item => item.id === id || item.digest === entry.digest)) {
      throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    }
    const access = graphAdminMintAccess_(registry, entry, now);
    registry.sessions.push(entry);
    graphAdminWriteRegistry_(registry);
    // This internal GAS response is for GD01.4's same-origin server-side proxy.
    // The current public proxy explicitly blocks these actions.
    return Object.assign({ok: true, refreshHandle: bearer}, access);
  });
}

// Deterministic pending successor: persist only metadata, never raw bearer.
// A repeated prepare returns the same successor and never extends old expiry.
function graphAdminPendingHandle_(registry, entry) {
  if (entry.pendingAt === null) return null;
  return 'gr1.' + hmacSha256Hex_('graph-admin-refresh-rotate-v1\n' + JSON.stringify([
    registry.epoch, registry.binding, entry.id, entry.digest, entry.pendingAt
  ]), getRequiredScriptProperty_('ADMIN_SESSION_SECRET'));
}

function graphAdminMatchHandle_(registry, digest) {
  if (!registry) return null;
  let match = null;
  for (const entry of registry.sessions) {
    const current = constantTimeEquals_(entry.digest, digest);
    const pending = !current && entry.pendingAt !== null &&
      constantTimeEquals_(sha256Hex_(graphAdminPendingHandle_(registry, entry)), digest);
    if (current || pending) {
      if (match) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
      match = {entry, pending};
    }
  }
  return match;
}

function graphAdminRenewalDue_(entry, now) {
  return entry.pendingAt !== null || now - entry.renewedAt >= GRAPH_ADMIN_ROTATE_INTERVAL_MS_;
}

// All callers hold ScriptLock. Confirm only on presentation of the successor,
// while the original deadline, credential binding and Graph epoch still hold.
function graphAdminResolveRefresh_(digest) {
  graphAdminRequireActiveMode_();
  const registry = graphAdminReadRegistry_();
  graphAdminRequireRegistryBinding_(registry);
  const match = graphAdminMatchHandle_(registry, digest);
  const now = Date.now();
  if (!match || !graphAdminEntryActive_(match.entry, now)) throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
  graphAdminRequireHealthy_(graphAdminCurrentState_(), registry.epoch, now);
  const entry = match.entry;
  if (match.pending) {
    if (now < entry.pendingAt) throw graphAdminError_('ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    entry.digest = digest;
    entry.renewedAt = entry.pendingAt;
    entry.pendingAt = null;
    graphAdminWriteRegistry_(registry);
  }
  return {registry, entry, now};
}

function graphAdminRefreshSession_(payload) {
  const digest = graphAdminReadRefreshDigest_(payload);
  return graphAdminWithLock_(function() {
    const {registry, entry, now} = graphAdminResolveRefresh_(digest);
    return Object.assign({ok: true, renewalDue: graphAdminRenewalDue_(entry, now)},
      graphAdminMintAccess_(registry, entry, now));
  });
}

// Prepare a cookie rotation. Old authority stays bounded by its original
// deadline until the browser presents the new handle. Lost ACK is recoverable.
function graphAdminRenewSession_(payload) {
  const digest = graphAdminReadRefreshDigest_(payload);
  return graphAdminWithLock_(function() {
    const {registry, entry, now} = graphAdminResolveRefresh_(digest);
    if (!graphAdminRenewalDue_(entry, now)) return {ok: true, renewed: false};
    if (entry.pendingAt === null) {
      entry.pendingAt = now;
      graphAdminWriteRegistry_(registry);
    }
    const successor = graphAdminPendingHandle_(registry, entry);
    const seconds = Math.floor((entry.pendingAt + GRAPH_ADMIN_REFRESH_MAX_AGE_MS_ - now) / 1000);
    if (seconds <= 0) throw graphAdminError_('ADMIN_GRAPH_REAUTH_REQUIRED');
    return {ok: true, renewed: true, refreshHandle: successor, cookieMaxAge: seconds};
  });
}

function graphAdminLogoutSession_(payload) {
  const digest = graphAdminReadRefreshDigest_(payload);
  return graphAdminWithLock_(function() {
    if (graphAdminSessionMode_() === 'legacy') throw graphAdminError_('ADMIN_GRAPH_SESSION_DISABLED');
    const registry = graphAdminReadRegistry_();
    // Current OR prepared successor revokes the entire session during outage.
    const match = graphAdminMatchHandle_(registry, digest);
    if (match) {
      registry.sessions = registry.sessions.filter(entry => entry.id !== match.entry.id);
      graphAdminWriteRegistry_(registry);
    }
    return {ok: true, status: 'SIGNED_OUT'};
  });
}


/** Editor-only emergency operation; never an HTTP action. Keeps activation
 * marker and credential binding. Corrupt registry is not silently replaced.
 */
function revokeAllGraphAdminSessions() {
  return graphAdminWithLock_(function() {
    const registry = graphAdminReadRegistry_();
    if (!registry) return {ok: true, revoked: 0};
    const count = registry.sessions.length;
    registry.sessions = [];
    graphAdminWriteRegistry_(registry);
    return {ok: true, revoked: count};
  });
}
