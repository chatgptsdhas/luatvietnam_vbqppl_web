'use strict';
// GD01.5: run exact static Dashboard helpers in a new VM, no real requests.
const fs = require('fs');
const vm = require('vm');
const assert = require('assert').strict;
const html = fs.readFileSync(__dirname + '/../Dashboard/index.html', 'utf8');
const start = html.indexOf('    const WEBAPP_URL = "/api/webapp";');
const end = html.indexOf('    const INCOMING_ENTITY_LABELS', start);
const uiStart = html.indexOf('async function toggleAuth() {');
const uiEnd = html.indexOf('// ===================================================================\n// TRANG GIỚI THIỆU', uiStart);
assert(start >= 0 && end > start && uiStart >= 0 && uiEnd > uiStart);

function makeBrowser() {
    const requests = [], removed = [], notices = [], tabs = [];
    const nodes = new Map();
    const node = id => {
        if (!nodes.has(id)) nodes.set(id, {style: {}, value: '', classList: {toggle() {}}, focus() {}});
        return nodes.get(id);
    };
    let next = {ok: true, status: 'SIGNED_OUT'};
    let sequence = [];
    const lockCalls = [];
    let failures = 0;
    const context = vm.createContext({
        Set, Promise, JSON, Error, console,
        navigator: {locks: {request: (name, options, send) => {lockCalls.push([name, options.mode]); return send();}}},
        currentTab: 'all',
        sessionStorage: {removeItem: key => removed.push(key), getItem() {throw Error('Credential read');}, setItem() {throw Error('Credential write');}},
        localStorage: {removeItem: key => removed.push(key), getItem() {throw Error('Credential read');}, setItem() {throw Error('Credential write');}},
        document: {getElementById: node, querySelectorAll: () => []},
        toggleReportCustomizeMode() {}, switchTab(tab) { tabs.push(tab); context.currentTab = tab; },
        showToast: (...args) => notices.push(args),
        setTimeout(fn) {fn();}, alert() {}, confirm: () => true,
        fetch: async (url, options) => {
            requests.push({url, options, body: JSON.parse(options.body)});
            if (failures > 0) { failures--; throw Error('fixture transport'); }
            const result = sequence.length ? sequence.shift() : next;
            if (result instanceof Error) throw result;
            return {ok: result.ok, status: result.ok ? 200 : 503,
                headers: {get: () => 'application/json'}, json: async () => result};
        }
    });
    vm.runInContext(html.slice(start, end) + html.slice(uiStart, uiEnd), context);
    return {ctx: context, requests, removed, notices, tabs, node, lockCalls,
        respond(value) {next = value;}, sequence(values) {sequence = values;}, fail(count) {failures = count;}};
}

(async () => {
    let b = makeBrowser();
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    b.ctx.clearLegacyAdminStorage();
    assert(b.removed.includes('adminSession'));
    b.respond({ok: true, status: 'ACTIVE'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), true);
    assert.deepEqual(b.requests[0].body, {action: 'admin_session_status', payload: {}});
    assert.equal(b.requests[0].options.credentials, 'same-origin');
    assert.equal(b.requests[0].options.redirect, 'error');

    b.ctx.currentTab = 'pending';
    b.respond({ok: false, error: 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    assert.equal(b.tabs.at(-1), 'all');
    b.respond({ok: true, status: 'ACTIVE'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), true);

    // New JS context restores only from the server cookie status, not storage.
    b = makeBrowser();
    b.respond({ok: true, status: 'ACTIVE'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), true);
    b.respond({ok: false, error: 'ADMIN_GRAPH_REAUTH_REQUIRED'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    b.node('adminPasswordInput').value = 'fixture';
    b.respond({ok: true, status: 'ACTIVE'});
    await b.ctx.submitLogin();
    assert.equal(b.ctx.isAdminLoggedIn(), true);
    assert.equal(b.node('adminPasswordInput').value, '');
    assert.equal(b.tabs.at(-1), 'pending');
    b.respond({ok: false, error: 'APPS_SCRIPT_UNAVAILABLE'});
    await b.ctx.logoutAdmin();
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    assert.equal(b.notices.at(-1)[0], 'Chưa xác nhận đăng xuất');
    const pendingCount = b.requests.length;
    b.respond({ok: true, status: 'ACTIVE'});
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.requests.length, pendingCount, 'Do not silently resume while logout is unconfirmed');
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    b.respond({ok: true, status: 'SIGNED_OUT'});
    await b.ctx.logoutAdmin();
    assert.equal(b.notices.at(-1)[0], 'Đã đăng xuất');

    const n = b.requests.length;
    b.fail(1);
    await assert.rejects(b.ctx.fetchWebApp('/api/webapp', {body: JSON.stringify({action: 'transfer_record', payload: {row_number: 2}})}));
    assert.equal(b.requests.length, n + 1, 'Never retry a mutation');
    b.respond({ok: false, error: 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE'});
    const k = b.requests.length;
    const response = await b.ctx.fetchWebApp('/api/webapp', {body: JSON.stringify({action: 'update_record'})});
    assert.equal((await response.json()).error, 'ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE');
    assert.equal(b.requests.length, k + 1);
    b = makeBrowser();
    b.sequence([{ok:true,status:'ACTIVE',renewalDue:true}, {ok:true,status:'ACTIVE',renewed:true},
                {ok:true,status:'ACTIVE',renewalDue:false}]);
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), true);
    assert.deepEqual(b.requests.map(x=>x.body.action), ['admin_session_status','admin_renew','admin_session_status']);
    assert.deepEqual(b.lockCalls, [['has-vbqppl-admin-cookie-v1','exclusive']]);
    b.sequence([{ok:true,status:'ACTIVE',renewalDue:true}, new Error('lost response')]);
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), false);
    assert.equal(b.requests.filter(x=>x.body.action==='admin_renew').length, 2);
    b.sequence([{ok:true,status:'ACTIVE',renewalDue:true}, {ok:true,status:'ACTIVE',renewed:true},
                {ok:true,status:'ACTIVE',renewalDue:false}]);
    await b.ctx.refreshAdminUiStatus();
    assert.equal(b.ctx.isAdminLoggedIn(), true);
    console.log('GD01.5 Dashboard cookie state and retry fixtures: PASS');
})().catch(error => {console.error(error); process.exitCode = 1;});
