"use strict";
const fs = require("fs");
const vm = require("vm");
const path = require("path");
const ctx = vm.createContext({});
vm.runInContext(fs.readFileSync(path.join(__dirname, "../apps_script/GraphAdminPolicy.js"), "utf8"), ctx);

function runPolicyTests_(advance, decide) {
    const SOURCE1 = "10000000-0000-4000-8000-000000000001";
    const SOURCE2 = "10000000-0000-4000-8000-000000000002";
    const A = "20000000-0000-4000-8000-000000000001";
    const B = "20000000-0000-4000-8000-000000000002";
    const C = "20000000-0000-4000-8000-000000000003";
    const t = 1800000000000;
    const r = (status, observedAt, sourceEpoch = SOURCE1) =>
        ({v: 1, status, observedAt, sourceEpoch});
    let tests = 0;
    function eq(actual, expected, label) {
        if (actual !== expected) throw new Error(label + ": expected " + expected + ", got " + actual);
        tests++;
    }

    const first = advance(null, r("HEALTHY", t), t, A);
    eq(first.ok, true, "accept first authenticated healthy report");
    eq(decide(first.state, A, t), "ACTIVE", "first healthy");
    eq(decide(first.state, B, t), "REAUTH_REQUIRED", "wrong epoch");
    eq(decide(first.state, A, t + 45 * 60000 + 1), "TEMPORARILY_UNAVAILABLE", "stale heartbeat keeps session");
    eq(decide(null, A, t), "TEMPORARILY_UNAVAILABLE", "missing backend state");
    eq(decide(first.state, "", t), "REAUTH_REQUIRED", "missing credential epoch");

    const outage = advance(first.state, r("NETWORK_ERROR", t + 1000), t + 1000, B);
    eq(outage.state.adminEpoch, A, "network error does not revoke");
    eq(decide(outage.state, A, t + 1000), "TEMPORARILY_UNAVAILABLE", "network write gate");
    const recoveredNetwork = advance(outage.state, r("HEALTHY", t + 2000), t + 2000, B);
    eq(decide(recoveredNetwork.state, A, t + 2000), "ACTIVE", "network recovery keeps session");

    const expired = advance(recoveredNetwork.state, r("SESSION_EXPIRED", t + 3000, SOURCE2), t + 3000, B);
    eq(expired.state.adminEpoch, B, "confirmed expiry revokes");
    eq(decide(expired.state, A, t + 3000), "REAUTH_REQUIRED", "old session revoked");
    eq(decide(expired.state, B, t + 3000), "REAUTH_REQUIRED", "no login while expired");
    const repeated = advance(expired.state, r("SESSION_EXPIRED", t + 4000, SOURCE2), t + 4000, C);
    eq(repeated.state.adminEpoch, B, "repeated expiry idempotent");
    const busy = advance(repeated.state, r("SESSION_BUSY", t + 5000, SOURCE2), t + 5000, C);
    eq(busy.state.expired, true, "uncertain report cannot clear expiry");
    const healthy = advance(busy.state, r("HEALTHY", t + 6000, SOURCE2), t + 6000, C);
    eq(healthy.state.expired, false, "verified healthy clears expiry latch");
    eq(decide(healthy.state, A, t + 6000), "REAUTH_REQUIRED", "recovery cannot restore revoked session");
    eq(decide(healthy.state, B, t + 6000), "ACTIVE", "newly authenticated session can operate");

    const duplicate = advance(healthy.state, r("HEALTHY", t + 6000, SOURCE2), t + 7000, C);
    eq(duplicate.applied, false, "duplicate no-op");
    eq(duplicate.state.receivedAt, t + 6000, "duplicate cannot extend freshness");
    eq(advance(healthy.state, r("SESSION_EXPIRED", t + 6000, SOURCE2), t + 7000, C).ok, false, "same-time conflict");
    eq(advance(healthy.state, r("HEALTHY", t + 5000), t + 7000, C).ok, false, "out-of-order report");
    eq(advance(healthy.state, r("HEALTHY", t + 8000), t + 400000, C).ok, false, "old report");
    eq(advance(healthy.state, r("HEALTHY", t + 100000), t + 7000, C).ok, false, "future report");
    eq(advance(healthy.state, r("invalid", t + 8000), t + 8000, C).ok, false, "unknown status");
    eq(advance({}, r("HEALTHY", t + 8000), t + 8000, C).ok, false, "invalid stored state cannot reset");

    const missedExpiry = advance(first.state, r("HEALTHY", t + 1000, SOURCE2), t + 1000, B);
    eq(missedExpiry.state.adminEpoch, B, "source epoch rotates even when expiry report was missed");
    eq(decide(missedExpiry.state, A, t + 1000), "REAUTH_REQUIRED", "old session blocked after offline expiry");
    eq(advance(first.state, r("SESSION_EXPIRED", t + 1000), t + 1000, A).ok, false, "cannot reuse old epoch");
    const sameSourceExpired = advance(first.state, r("SESSION_EXPIRED", t + 1000), t + 1000, B);
    eq(sameSourceExpired.state.adminEpoch, B, "backend revokes on expiry even with unchanged source epoch");
    eq(decide(sameSourceExpired.state, A, t + 9999999), "REAUTH_REQUIRED", "expiry remains revoked when stale");
    return tests;
}

const count = runPolicyTests_(ctx.advanceGraphAdminState_, ctx.graphAdminSessionDecision_);
console.log("GD01 Graph/admin policy: " + count + " assertions passed");
