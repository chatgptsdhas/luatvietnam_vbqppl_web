import importlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import requests

import get_token_browser as auth
import ms_planner
import planner_graph_monitor as monitor
import planner_sync_server as server
from local_runtime_files import lock_runtime_file, replace_runtime_json


class TestGraphProbe(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"PLANNER_PLAN_ID": "fixture-plan"}))
        self.token = self.enterContext(patch.object(auth, "get_token", return_value="fixture-token"))
        self.get = self.enterContext(patch.object(monitor.requests, "get"))
        self.invalidate = self.enterContext(patch.object(auth, "invalidate_cached_token"))

    def test_healthy_probe_uses_current_provider_and_reads_only_the_plan(self):
        self.get.return_value = Mock(status_code=200, **{"json.return_value": {"id": "fixture-plan"}})
        self.assertEqual(monitor.probe_graph(), "HEALTHY")
        self.token.assert_called_once_with(headless=True, lock_timeout=0)
        self.get.assert_called_once_with(
            "https://graph.microsoft.com/v1.0/planner/plans/fixture-plan",
            headers={"Authorization": "Bearer fixture-token"}, timeout=(5, 10), allow_redirects=False,
        )

    def test_expired_and_busy_sessions_do_not_call_graph(self):
        for exc, result in ((auth.GraphSessionExpired(), "SESSION_EXPIRED"),
                            (auth.GraphTokenError("SESSION_BUSY"), "SESSION_BUSY")):
            with self.subTest(result=result):
                self.token.side_effect = exc
                self.assertEqual(monitor.probe_graph(), result)
        self.get.assert_not_called()

    def test_classifies_graph_failures_without_reading_the_response_body(self):
        for code, expected in [(403, "PERMISSION_DENIED"), (429, "RATE_LIMITED"),
                               (500, "GRAPH_SERVER_ERROR"), (503, "GRAPH_SERVER_ERROR"), (404, "PLAN_UNAVAILABLE")]:
            with self.subTest(code=code):
                response = Mock(status_code=code)
                self.get.return_value = response
                self.assertEqual(monitor.probe_graph(), expected)
                response.json.assert_not_called()
        self.invalidate.assert_not_called()

    def test_unauthorized_retries_silently_and_preserves_the_distinction_from_network_errors(self):
        from unittest.mock import call

        for replacement, expected in (("fixture-refreshed", "HEALTHY"),
                                      (auth.GraphTokenError("NETWORK_ERROR"), "NETWORK_ERROR"),
                                      (auth.GraphSessionExpired(), "SESSION_EXPIRED")):
            with self.subTest(expected=expected):
                self.token.reset_mock()
                self.invalidate.reset_mock()
                self.token.side_effect = ["fixture-token", replacement]
                self.get.side_effect = [Mock(status_code=401),
                                        Mock(status_code=200, **{"json.return_value": {"id": "fixture-plan"}})]
                self.assertEqual(monitor.probe_graph(), expected)
                self.token.assert_has_calls([call(headless=True, lock_timeout=0),
                                             call(headless=True, lock_timeout=0, rejected_token="fixture-token")])
                self.invalidate.assert_called_once_with("fixture-token")

    def test_network_failure_and_invalid_success(self):
        self.get.side_effect = requests.ConnectionError("private-url")
        self.assertEqual(monitor.probe_graph(), "NETWORK_ERROR")
        self.get.side_effect = None
        self.get.return_value = Mock(status_code=200, **{"json.return_value": {"id": "different-plan"}})
        self.assertEqual(monitor.probe_graph(), "PLAN_UNAVAILABLE")


class TestBrowserSession(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.dir / "browser_session.json"
        self.state = {"cookies": [], "origins": []}
        replace_runtime_json(self.path, self.state)
        self.enterContext(patch.object(auth, "BROWSER_SESSION_PATH", self.path))
        self.enterContext(patch.object(auth, "BROWSER_HEADLESS", False))
        self.enterContext(patch.object(auth, "_token_cache", {}))
        self.enterContext(patch.object(auth, "_token_has_min_lifetime", side_effect=bool))
        self.refresh = self.enterContext(patch.object(auth, "_refresh_in_browser"))

    def test_background_is_headless_and_failed_refresh_preserves_state(self):
        self.refresh.side_effect = auth.GraphSessionExpired()
        before = self.path.stat().st_mtime_ns
        with self.assertRaises(auth.GraphSessionExpired):
            auth.get_token()
        self.refresh.assert_called_once_with(self.state, headless=True, display_account=auth.RUN_AS_EMAIL)
        self.assertEqual(json.loads(self.path.read_text()), self.state)
        self.assertEqual(self.path.stat().st_mtime_ns, before)

    def test_success_is_cached_for_both_default_aliases_and_new_file_invalidates_cache(self):
        updated = {"cookies": [], "origins": [{"origin": "https://example.org"}]}
        self.refresh.side_effect = [("fixture-first", updated), ("fixture-second", self.state)]
        self.assertEqual(auth.get_token(), "fixture-first")
        self.assertEqual(auth.get_token(auth.RUN_AS_EMAIL), "fixture-first")
        replace_runtime_json(self.path, self.state)
        self.assertEqual(auth.get_token(), "fixture-second")
        self.assertEqual(self.refresh.call_count, 2)
        self.assertEqual(list(self.dir.glob("*.tmp")), [])

    def test_busy_session_is_skipped_and_later_refresh_still_works(self):
        with lock_runtime_file(self.path, timeout=0):
            with self.assertRaises(auth.GraphTokenError) as caught:
                auth.get_token(lock_timeout=0)
            self.assertEqual(caught.exception.status, "SESSION_BUSY")
            self.refresh.assert_not_called()
        self.refresh.return_value = ("fixture-token", self.state)
        self.assertEqual(auth.get_token(lock_timeout=0), "fixture-token")


class TestNotifications(unittest.TestCase):
    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.state_file = self.dir / "graph-state.json"
        self.local = self.enterContext(patch.object(monitor, "probe_local"))

    def check(self, status, *, check_only=False):
        self.local.return_value = status
        return monitor.check(1, "fixture-secret", self.state_file, check_only=check_only)

    def test_status_transitions_notify_once_and_report_recovery(self):
        for status, action in [("HEALTHY", "initialized"), ("SESSION_EXPIRED", "notify"),
                               ("SESSION_EXPIRED", "unchanged"), ("SESSION_BUSY", "skip"),
                               ("SESSION_EXPIRED", "unchanged"), ("PERMISSION_DENIED", "notify"),
                               ("HEALTHY", "notify"), ("HEALTHY", "unchanged")]:
            with self.subTest(status=status, action=action):
                result = self.check(status)
                self.assertEqual(result["action"], action)
                if status == "HEALTHY" and action == "notify":
                    self.assertIn("Đã khôi phục", result["title"])
                if status == "SESSION_EXPIRED" and action == "notify":
                    self.assertEqual(result["title"], "Cần khôi phục kết nối Microsoft Graph")
        state = json.loads(self.state_file.read_text())
        self.assertEqual(set(state), {"status", "changed_at"})
        self.assertEqual(state["status"], "HEALTHY")

    def test_first_failure_notifies_and_check_only_leaves_no_state(self):
        self.assertEqual(self.check("LOCAL_SERVER_DOWN", check_only=True)["action"], "check_only")
        self.assertFalse(self.state_file.exists())
        self.assertEqual(self.check("LOCAL_SERVER_DOWN")["action"], "notify")
        self.assertEqual(self.check("LOCAL_SERVER_DOWN")["action"], "unchanged")

    def test_startup_failure_keeps_authentication_and_network_alerts_distinct(self):
        startup = self.dir / "startup.json"
        with patch.object(monitor, "startup_status_file", return_value=startup):
            replace_runtime_json(startup, {"at": monitor.time.time(), "status": "NETWORK_ERROR"})
            self.assertEqual(self.check("LOCAL_SERVER_DOWN")["status"], "NETWORK_ERROR")
            replace_runtime_json(startup, {"at": monitor.time.time(), "status": "SESSION_EXPIRED"})
            self.assertEqual(self.check("LOCAL_SERVER_DOWN")["title"], monitor.RECOVERY_TITLE)
            self.assertEqual(self.check("LOCAL_SERVER_DOWN")["action"], "unchanged")
            replace_runtime_json(startup, {"at": 0, "status": "SESSION_EXPIRED"})
            self.assertEqual(self.check("LOCAL_SERVER_DOWN")["status"], "LOCAL_SERVER_DOWN")


class TestLocalIntegration(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {"PLANNER_SYNC_SHARED_SECRET": "fixture-secret",
                                                  "PLANNER_GRAPH_MONITOR_ENABLED": "true"}))
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.PlannerSyncHandler)
        self.port = self.http.server_port
        self.thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        self.thread.start()
        self.addCleanup(self.close)
        self.graph = self.enterContext(patch.object(monitor, "probe_graph"))

    def close(self):
        self.http.shutdown()
        self.http.server_close()

    def test_health_is_separate_and_signed_loopback_reads_session(self):
        self.graph.return_value = "SESSION_EXPIRED"
        health = requests.get(f"http://127.0.0.1:{self.port}/health", timeout=5).json()
        self.assertEqual(set(health), {"ok", "service", "version", "server_time"})
        self.graph.assert_not_called()
        self.assertEqual(monitor.probe_local(self.port, "fixture-secret"), "SESSION_EXPIRED")
        self.graph.return_value = "HEALTHY"
        self.assertEqual(monitor.probe_local(self.port, "fixture-secret"), "HEALTHY")
        self.assertEqual(self.graph.call_count, 2)

    def test_disabled_unsigned_and_browser_origin_cannot_probe(self):
        url = f"http://127.0.0.1:{self.port}{monitor.PROBE_PATH}"
        self.assertEqual(requests.post(url, json={}, timeout=5).status_code, 401)
        self.assertEqual(requests.post(url, json={}, timeout=5, headers={"Origin": "https://tracuuphaply.vercel.app"}).status_code, 403)
        self.assertEqual(requests.get(url, timeout=5).status_code, 404)
        with patch.dict(os.environ, {"PLANNER_GRAPH_MONITOR_ENABLED": "false"}):
            self.assertEqual(monitor.probe_local(self.port, "fixture-secret"), "LOCAL_PROBE_UNAVAILABLE")
        self.graph.assert_not_called()

    def test_expiry_response_is_sanitized(self):
        fake_sync = Mock()
        fake_sync.sync_single_webapp_record_to_planner.return_value = {
            "ok": False, "created_tasks": 0, "failed_records": 1,
            "failed_items": [{"row_number": 215, "task_id": "", "error_code": "GRAPH_SESSION_EXPIRED",
                              "message": "private-exception-body"}],
        }
        path = "/sync-webapp-to-planner"
        body = b'{"vbqppl_row_number":215}'
        stamp = str(int(monitor.time.time()))
        rid = monitor.uuid.uuid4().hex
        headers = {"Content-Type": "application/json", "X-P0-Timestamp": stamp, "X-P0-Request-Id": rid,
                   "X-P0-Signature": monitor.sign_request(stamp, rid, path, body, "fixture-secret")}
        with (patch.object(server, "get_sync_module", return_value=fake_sync),
              patch.object(server, "require_legacy_create_allowed")):
            response = requests.post(f"http://127.0.0.1:{self.port}{path}", data=body, headers=headers, timeout=5)
        self.assertEqual(response.json()["error_code"], "GRAPH_SESSION_EXPIRED")
        self.assertNotIn("private-exception-body", response.text)
        self.assertEqual(response.json()["summary"]["failed_items"][0]["row_number"], 215)

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell is unavailable")
    def test_windows_runner_submits_only_transitions_to_burnttoast(self):
        import sys

        def ps_quote(value):
            return "'" + str(value).replace("'", "''") + "'"

        runner = ps_quote(monitor.PROJECT_DIR / "run_planner_graph_monitor.ps1")
        state = Path(self.enterContext(tempfile.TemporaryDirectory())) / "state.json"
        script = f"""
function Import-Module {{ [CmdletBinding()] param($Name) if ($Name -ne 'BurntToast') {{ throw 'Unexpected module' }} }}
function New-BurntToastNotification {{ [CmdletBinding()] param($Text) Write-Output 'TOAST_FIXTURE' }}
& {runner} -PythonExe {ps_quote(sys.executable)} -StateFile {ps_quote(state)}
"""
        env = dict(os.environ, PLANNER_SYNC_SERVER_PORT=str(self.port))
        for status, expected_toasts in [("SESSION_EXPIRED", 1), ("SESSION_EXPIRED", 0), ("HEALTHY", 1)]:
            with self.subTest(status=status, expected_toasts=expected_toasts):
                self.graph.return_value = status
                result = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                                        env=env, capture_output=True, encoding="ascii", errors="replace", timeout=30)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.count("TOAST_FIXTURE"), expected_toasts)
                self.assertIn(status, result.stdout)


class TestOtherEntryPoints(unittest.TestCase):
    def test_server_down_is_distinct(self):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.assertEqual(monitor.probe_local(sock.getsockname()[1], "fixture-secret"), "LOCAL_SERVER_DOWN")

    def test_expired_session_before_creation_leaves_graph_and_sheet_untouched(self):
        sync = importlib.import_module("11_sync_webapp_to_planner")
        with (patch.object(ms_planner, "get_token", side_effect=auth.GraphSessionExpired()),
              patch.object(ms_planner, "graph_request") as graph,
              patch.object(sync, "update_record_with_planner_info") as writeback):
            created, failure = sync.sync_record_to_planner({"_rowNumber": 215, "Số hiệu": "27/2026/QH16"})
        self.assertIsNone(created)
        self.assertEqual(failure["error_code"], "GRAPH_SESSION_EXPIRED")
        graph.assert_not_called()
        writeback.assert_not_called()

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_dashboard_transfer_uses_only_backend_and_reports_the_queue_receipt(self):
        node = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const escaping = html.slice(html.indexOf('    function escapeHtml(value) {'),
                            html.indexOf('    // Treat Sheet, Planner and API content as untrusted data.'));
const helpers = html.slice(html.indexOf('async function transferRecordToVbqppl('),
                           html.indexOf('async function retryTransferMismatchedRow('));
const notices = [];
const requests = [];
let response = {ok: true, planner_queue_status: 'queued'};
const ctx = {showToast: (...args) => notices.push(args), document: {getElementById: () => null},
             removeRowFromUI() {}, handleAdminSessionResponse: () => false, withAdminSession: x => x,
             WEBAPP_URL: 'https://fixture.invalid/webapp', TOKEN: 'fixture',
             fetchWebApp: async (url, options) => {
                 requests.push([url, JSON.parse(options.body)]);
                 return {json: async () => response};
             },
             fetch() { throw Error('Transfer must not call the local Planner server.'); }};
vm.createContext(ctx);
vm.runInContext(escaping + helpers, ctx);
async function run() {
    await ctx.transferRow(465, '27/2026/QH16');
    assert.deepEqual(requests, [[ctx.WEBAPP_URL, {token: 'fixture', action: 'transfer_record', payload: {row_number: 465}}]]);
    assert.equal(notices.at(-1)[0], 'Đã nhận đồng bộ Planner');
    response = {ok: true, planner_queue_status: 'disabled', message: 'private-error'};
    await ctx.transferRow(465, '27/2026/QH16');
    assert.equal(notices.at(-1)[2], 'warning');
    assert.ok(!JSON.stringify(notices).includes('private-error'));
}
run().catch(err => { console.error(err); process.exitCode = 1; });
"""
        result = subprocess.run(["node", "-e", node, str(monitor.PROJECT_DIR / "Dashboard" / "index.html")],
                                capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)

    @unittest.skipUnless(shutil.which("node"), "Node.js is unavailable")
    def test_dashboard_status_is_reproducible_in_new_browser_contexts(self):
        node = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const html = fs.readFileSync(process.argv[1], 'utf8');
const start = html.indexOf('function plannerQueueLabel(');
const source = html.slice(start, html.indexOf('async function submitTransferredRestore(', start));
const rows = [{planner_queue_state: 'pending'}, {planner_queue_state: 'created', 'Planner Task ID': 'fixture'},
    {planner_queue_state: 'review', 'Planner Task ID': 'fixture'}, {}];
for (let i = 0; i < 2; ++i) {
    const browser = vm.createContext({rows: JSON.parse(JSON.stringify(rows))});
    vm.runInContext(source, browser);
    assert.deepEqual(rows.map(browser.plannerQueueLabel),
        ['Đang chờ đồng bộ', 'Đã tạo task Planner', 'Cần đối soát', '']);
}
"""
        result = subprocess.run(["node", "-e", node, str(monitor.PROJECT_DIR / "Dashboard" / "index.html")],
                                capture_output=True, encoding="utf-8", timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr)
