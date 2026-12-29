// GD01.2a: authenticated machine-to-machine Graph heartbeat.
// Shadow mode only: does not change admin session authorization.
const GRAPH_ADMIN_HEARTBEAT_PROPERTY_ = 'GRAPH_ADMIN_HEARTBEAT_STATE_V1';
const GRAPH_ADMIN_HEARTBEAT_PATH_ = '/graph-admin-heartbeat-v1';

function graphAdminHeartbeatEnabled_() {
  return getOptionalScriptProperty_('GRAPH_ADMIN_HEARTBEAT_ENABLED', 'false') === 'true';
}

function readGraphAdminHeartbeatState_() {
  const raw = PropertiesService.getScriptProperties().getProperty(GRAPH_ADMIN_HEARTBEAT_PROPERTY_);
  if (raw === null || raw === undefined) return null;
  try {
    const state = JSON.parse(raw);
    if (graphAdminStateValid_(state)) return state;
  } catch (_) {}
  // Never reset a corrupted state or reflect its contents.
  throw new Error('GRAPH_ADMIN_STATE_INVALID');
}

function graphAdminHeartbeatSummary_(state, now) {
  if (!state) return {ok: true, status: 'UNINITIALIZED', fresh: false};
  return {ok: true, status: state.status, observedAt: state.observedAt,
    receivedAt: state.receivedAt, expired: state.expired,
    fresh: now >= state.receivedAt &&
      now - Math.min(state.observedAt, state.receivedAt) <= GRAPH_ADMIN_FRESHNESS_MS_};
}

function graphAdminExactKeys_(value, keys) {
  return !!value && typeof value === 'object' && !Array.isArray(value) &&
    Object.keys(value).length === keys.length &&
    keys.every(key => Object.prototype.hasOwnProperty.call(value, key));
}

function verifyGraphAdminHeartbeat_(payload, now) {
  if (!graphAdminExactKeys_(payload, ['body', 'timestamp', 'requestId', 'signature']) ||
      typeof payload.body !== 'string' || payload.body.length > 512 ||
      typeof payload.timestamp !== 'string' || !/^\d{10,11}$/.test(payload.timestamp) ||
      !graphAdminEpochValid_(payload.requestId) ||
      typeof payload.signature !== 'string' || !/^[0-9a-f]{64}$/.test(payload.signature)) {
    return {ok: false, error: 'GRAPH_ADMIN_REPORT_INVALID'};
  }
  const stamp = Number(payload.timestamp) * 1000;
  if (stamp < now - GRAPH_ADMIN_REPORT_MAX_AGE_MS_ || stamp > now + GRAPH_ADMIN_CLOCK_SKEW_MS_) {
    return {ok: false, error: 'GRAPH_ADMIN_REPORT_STALE'};
  }
  const canonical = [payload.timestamp, payload.requestId, GRAPH_ADMIN_HEARTBEAT_PATH_,
    sha256Hex_(payload.body)].join('\n');
  const expected = hmacSha256Hex_(canonical, getRequiredScriptProperty_('PLANNER_SYNC_SHARED_SECRET'));
  if (!constantTimeEquals_(payload.signature, expected)) {
    return {ok: false, error: 'GRAPH_ADMIN_SIGNATURE_INVALID'};
  }
  let observation;
  try { observation = JSON.parse(payload.body); }
  catch (_) { return {ok: false, error: 'GRAPH_ADMIN_REPORT_INVALID'}; }
  if (!graphAdminExactKeys_(observation, ['v', 'sourceEpoch', 'status', 'observedAt']) ||
      !graphAdminTimeValid_(observation.observedAt) ||
      observation.observedAt > stamp + GRAPH_ADMIN_CLOCK_SKEW_MS_) {
    return {ok: false, error: 'GRAPH_ADMIN_REPORT_INVALID'};
  }
  return {ok: true, observation};
}

// Only reachable from doPost after BOTH public token and service-token verification.
// HMAC domain is deliberately absent from the browser envelope allowlist.
// Monotonic observation time + exact duplicate no-op protect persistent state against
// stale/replayed reports across process restarts; duplicates never renew freshness.
function apiReportGraphAdminHeartbeat_(payload) {
  if (!graphAdminHeartbeatEnabled_()) return {ok: false, error: 'GRAPH_ADMIN_HEARTBEAT_DISABLED'};
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return {ok: false, error: 'GRAPH_ADMIN_HEARTBEAT_BUSY'};
  try {
    const now = Date.now();
    const verified = verifyGraphAdminHeartbeat_(payload, now);
    if (!verified.ok) return verified;
    const previous = readGraphAdminHeartbeatState_();
    const next = advanceGraphAdminState_(previous, verified.observation, now, Utilities.getUuid());
    if (!next.ok) return {ok: false, error: next.code};
    if (next.applied) {
      PropertiesService.getScriptProperties().setProperty(GRAPH_ADMIN_HEARTBEAT_PROPERTY_, JSON.stringify(next.state));
    }
    return Object.assign(graphAdminHeartbeatSummary_(next.state, now), {applied: next.applied});
  } catch (_) {
    return {ok: false, error: 'GRAPH_ADMIN_HEARTBEAT_UNAVAILABLE'};
  } finally {
    lock.releaseLock();
  }
}

function apiGetGraphAdminHeartbeat_() {
  if (!graphAdminHeartbeatEnabled_()) return {ok: false, error: 'GRAPH_ADMIN_HEARTBEAT_DISABLED'};
  try {
    return graphAdminHeartbeatSummary_(readGraphAdminHeartbeatState_(), Date.now());
  } catch (_) {
    return {ok: false, error: 'GRAPH_ADMIN_HEARTBEAT_UNAVAILABLE'};
  }
}
