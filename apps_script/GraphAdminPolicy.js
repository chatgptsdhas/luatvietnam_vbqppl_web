// GD01.1 - Candidate pure Graph/admin session lifecycle policy.
// Not wired to doPost, admin authorization, or production. No I/O.
const GRAPH_ADMIN_STATUSES_ = Object.freeze([
    "HEALTHY",
    "SESSION_EXPIRED",
    "PERMISSION_DENIED",
    "NETWORK_ERROR",
    "GRAPH_NO_RESPONSE",
    "RATE_LIMITED",
    "GRAPH_SERVER_ERROR",
    "PLAN_UNAVAILABLE",
    "AUTH_PROVIDER_ERROR",
    "AUTH_UNVERIFIED",
    "SESSION_BUSY",
    "LOCAL_SERVER_DOWN",
    "LOCAL_PROBE_UNAVAILABLE",
    "LOCAL_PROBE_ERROR",
    "LOCAL_PROBE_TIMEOUT"
]);
const GRAPH_ADMIN_REPORT_MAX_AGE_MS_ = 300000;
const GRAPH_ADMIN_CLOCK_SKEW_MS_ = 60000;
const GRAPH_ADMIN_FRESHNESS_MS_ = 2700000;

function graphAdminEpochValid_(value) {
    return typeof value === "string" &&
        /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/.test(value);
}

function graphAdminTimeValid_(value) {
    return Number.isSafeInteger(value) && value > 0;
}

function graphAdminStateValid_(state) {
    return !!state && state.v === 1 &&
        graphAdminEpochValid_(state.sourceEpoch) &&
        graphAdminEpochValid_(state.adminEpoch) &&
        GRAPH_ADMIN_STATUSES_.includes(state.status) &&
        graphAdminTimeValid_(state.observedAt) &&
        graphAdminTimeValid_(state.receivedAt) &&
        state.observedAt <= state.receivedAt + GRAPH_ADMIN_CLOCK_SKEW_MS_ &&
        state.observedAt >= state.receivedAt - GRAPH_ADMIN_REPORT_MAX_AGE_MS_ &&
        typeof state.expired === "boolean" &&
        !(state.status === "HEALTHY" && state.expired) &&
        !(state.status === "SESSION_EXPIRED" && !state.expired);
}

function advanceGraphAdminState_(previous, observation, receivedAt, freshAdminEpoch) {
    if (previous !== null && !graphAdminStateValid_(previous)) {
        return {ok: false, code: "GRAPH_ADMIN_STATE_INVALID"};
    }
    if (!observation || observation.v !== 1 ||
        !graphAdminEpochValid_(observation.sourceEpoch) ||
        !GRAPH_ADMIN_STATUSES_.includes(observation.status) ||
        !graphAdminTimeValid_(observation.observedAt) ||
        !graphAdminTimeValid_(receivedAt)) {
        return {ok: false, code: "GRAPH_ADMIN_REPORT_INVALID"};
    }
    if (observation.observedAt < receivedAt - GRAPH_ADMIN_REPORT_MAX_AGE_MS_ ||
        observation.observedAt > receivedAt + GRAPH_ADMIN_CLOCK_SKEW_MS_) {
        return {ok: false, code: "GRAPH_ADMIN_REPORT_STALE"};
    }
    if (previous && observation.observedAt <= previous.observedAt) {
        if (observation.observedAt === previous.observedAt &&
            observation.sourceEpoch === previous.sourceEpoch &&
            observation.status === previous.status) {
            return {ok: true, applied: false, state: previous};
        }
        return {ok: false, code: "GRAPH_ADMIN_REPORT_OUT_OF_ORDER"};
    }

    const newExpiry = observation.status === "SESSION_EXPIRED" &&
        (!previous || !previous.expired);
    const rotate = !previous || previous.sourceEpoch !== observation.sourceEpoch || newExpiry;
    if (rotate && (!graphAdminEpochValid_(freshAdminEpoch) ||
        (previous && freshAdminEpoch === previous.adminEpoch))) {
        return {ok: false, code: "GRAPH_ADMIN_EPOCH_INVALID"};
    }

    const expired = observation.status === "HEALTHY" ? false :
        observation.status === "SESSION_EXPIRED" ? true : !!(previous && previous.expired);
    return {
        ok: true,
        applied: true,
        state: {
            v: 1,
            sourceEpoch: observation.sourceEpoch,
            adminEpoch: rotate ? freshAdminEpoch : previous.adminEpoch,
            status: observation.status,
            observedAt: observation.observedAt,
            receivedAt,
            expired
        }
    };
}

function graphAdminSessionDecision_(state, sessionEpoch, now) {
    if (!graphAdminEpochValid_(sessionEpoch)) return "REAUTH_REQUIRED";
    if (!graphAdminStateValid_(state)) return "TEMPORARILY_UNAVAILABLE";
    if (sessionEpoch !== state.adminEpoch || state.expired) return "REAUTH_REQUIRED";
    if (!graphAdminTimeValid_(now) ||
        state.status !== "HEALTHY" ||
        now < state.receivedAt ||
        now - Math.min(state.observedAt, state.receivedAt) > GRAPH_ADMIN_FRESHNESS_MS_) {
        return "TEMPORARILY_UNAVAILABLE";
    }
    return "ACTIVE";
}
