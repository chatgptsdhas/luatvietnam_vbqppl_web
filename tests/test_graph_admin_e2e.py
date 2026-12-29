"""GD01.2c: signed loopback -> Python publisher -> actual Apps Script doPost VM.

Only localhost HTTP is real. Google and Microsoft are mocked. All keys, workbook
rows, epochs, times and credential state in this file are disposable fixtures.
"""
from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import requests
import get_token_browser as auth
import graph_admin_heartbeat as hb
import planner_graph_monitor as monitor
import planner_sync_server as server

ROOT = Path(__file__).resolve().parents[1]
T = 1800000000000
ENV = {
    "GRAPH_ADMIN_HEARTBEAT_ENABLED": "true",
    "PLANNER_GRAPH_MONITOR_ENABLED": "true",
    "PLANNER_PLAN_ID": "fixture-plan",
    "APPS_SCRIPT_WEBAPP_URL": "https://script.google.com/macros/s/fixture/exec",
    "APPS_SCRIPT_TOKEN": "public-frontend-token",
    "APPS_SCRIPT_SERVICE_TOKEN": "real-service-token",
    "PLANNER_SYNC_SHARED_SECRET": "planner-secret-test",
}
NODE = shutil.which("node")
REDIRECT = "https://script.googleusercontent.com/macros/echo?fixture=1"


class AppsScriptBridge:
    """Actual Python request payload passed unchanged to real GAS JS in a VM."""
    def __init__(self):
        self.state = None
        self.last = None
        self.pending = None
        self.drop_before_commit = False
        self.drop_after_commit = False
        self.lock_busy = False
        self.post_count = 0

    def dispatch(self, request, now, *, session_epoch=None, enabled=True):
        fixture = {"request": request, "state": self.state, "now": now,
                   "sessionEpoch": session_epoch, "enabled": enabled,
                   "lockBusy": self.lock_busy}
        p = subprocess.run([NODE, str(ROOT / "tests/test_webapp_security_boundaries.js"), "--gd01-bridge"],
                           input=json.dumps(fixture), text=True, encoding="utf-8",
                           capture_output=True, timeout=15, check=True)
        data = json.loads(p.stdout)
        self.state = data["state"]
        return data

    def post(self, url, *, json, timeout, allow_redirects):
        assert url == ENV["APPS_SCRIPT_WEBAPP_URL"] and allow_redirects is False
        assert timeout == (5, 15)
        self.post_count += 1
        self.last = json
        if self.drop_before_commit:
            raise requests.ConnectionError("fixture offline")
        stamp = int(json["payload"]["timestamp"]) * 1000
        self.pending = self.dispatch(json, stamp + 1000)["response"]
        if self.drop_after_commit:
            raise requests.Timeout("fixture lost acknowledgement")
        return Mock(status_code=302, headers={"Location": REDIRECT})

    def get(self, url, *, timeout, allow_redirects):
        assert url == REDIRECT and timeout == (5, 15) and allow_redirects is False
        return Mock(status_code=200, **{"json.return_value": self.pending})


@unittest.skipUnless(NODE, "Node.js is required for the cross-language fixtures")
class EndToEndTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.toast = root / "toast.json"
        self.enterContext(patch.dict(os.environ, ENV, clear=False))
        self.enterContext(patch.object(hb, "STATE_FILE", root / "observation.json"))
        self.enterContext(patch.object(hb.time, "time_ns", side_effect=iter(range(T * 10**6, (T + 60000) * 10**6, 10**6))))
        self.token = self.enterContext(patch.object(auth, "get_token", return_value="fixture-access"))
        self.graph_get = self.enterContext(patch.object(monitor.requests, "get", side_effect=self.read_graph))
        self.graph_status = "HEALTHY"
        self.bridge = AppsScriptBridge()
        real_publish = hb.publish_observation
        self.enterContext(patch.object(hb, "publish_observation",
            side_effect=lambda obs: real_publish(obs, http=self.bridge, now_ms=obs["observedAt"])))
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.PlannerSyncHandler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.close, thread)

    def close(self, thread):
        self.http.shutdown()
        self.http.server_close()
        thread.join(5)

    def read_graph(self, url, **kwargs):
        self.assertEqual(kwargs["headers"], {"Authorization": "Bearer fixture-access"})
        self.assertIs(kwargs["allow_redirects"], False)
        if self.graph_status == "NETWORK_ERROR":
            raise requests.ConnectionError("fixture")
        if url == "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName":
            account = auth.RUN_AS_EMAIL if self.graph_status != "WRONG_ACCOUNT" else "other@example.test"
            return Mock(status_code=200, **{"json.return_value": {"userPrincipalName": account}})
        self.assertEqual(url, "https://graph.microsoft.com/v1.0/planner/plans/fixture-plan")
        plan = "fixture-plan" if self.graph_status != "WRONG_PLAN" else "wrong-plan"
        return Mock(status_code=200, **{"json.return_value": {"id": plan}})

    def check(self, *, only=False):
        return monitor.check(self.http.server_port, ENV["PLANNER_SYNC_SHARED_SECRET"], self.toast, check_only=only)

    def service_read(self, epoch=None, *, now=None):
        return self.bridge.dispatch({"token": ENV["APPS_SCRIPT_TOKEN"],
            "service_token": ENV["APPS_SCRIPT_SERVICE_TOKEN"], "action": "get_graph_admin_heartbeat",
            "payload": {}}, now or self.bridge.state["receivedAt"], session_epoch=epoch)

    def test_real_signed_probe_to_doPost_offline_expiry_and_recovery(self):
        self.assertEqual(self.check(only=True)["status"], "HEALTHY")
        self.assertEqual(self.bridge.post_count, 0)
        self.assertFalse(self.toast.exists())
        result = self.check()
        self.assertEqual(result["heartbeat"], "ACKNOWLEDGED")
        self.assertEqual(self.bridge.state["status"], "HEALTHY")
        initial = dict(self.bridge.state)
        epoch = initial["adminEpoch"]
        old_request = self.bridge.last
        self.assertEqual(self.service_read(epoch)["decision"], "ACTIVE")
        self.assertEqual(self.check()["action"], "unchanged")
        self.assertGreater(self.bridge.state["observedAt"], initial["observedAt"])

        self.graph_status = "NETWORK_ERROR"
        self.assertEqual(self.check()["status"], "NETWORK_ERROR")
        self.assertEqual(self.service_read(epoch)["decision"], "TEMPORARILY_UNAVAILABLE")
        self.assertEqual(self.bridge.state["adminEpoch"], epoch)
        self.graph_status = "HEALTHY"
        self.check()
        self.assertEqual(self.service_read(epoch)["decision"], "ACTIVE")

        self.bridge.drop_before_commit = True
        self.token.side_effect = auth.GraphSessionExpired()
        self.assertEqual(self.check()["heartbeat"], "DELIVERY_UNVERIFIED")
        self.assertNotEqual(hb.read_local_state(hb.STATE_FILE)["sourceEpoch"], initial["sourceEpoch"])
        self.assertEqual(self.bridge.state["adminEpoch"], epoch)
        self.bridge.drop_before_commit = False
        self.token.side_effect = None
        self.assertEqual(self.check()["heartbeat"], "ACKNOWLEDGED")
        self.assertEqual(self.bridge.state["status"], "HEALTHY")
        self.assertEqual(self.service_read(epoch)["decision"], "REAUTH_REQUIRED")

        before = dict(self.bridge.state)
        late = self.bridge.dispatch(old_request, before["receivedAt"])
        self.assertEqual(late["response"]["error"], "GRAPH_ADMIN_REPORT_OUT_OF_ORDER")
        self.assertEqual(late["state"], before)
        self.assertEqual(self.service_read(before["adminEpoch"],
                         now=before["receivedAt"] + 46 * 60000)["decision"], "TEMPORARILY_UNAVAILABLE")

    def test_lost_ack_duplicate_wrong_credentials_and_lock_busy(self):
        self.assertEqual(self.check()["heartbeat"], "ACKNOWLEDGED")
        self.bridge.drop_after_commit = True
        self.assertEqual(self.check()["heartbeat"], "DELIVERY_UNVERIFIED")
        committed = dict(self.bridge.state)
        request = self.bridge.last
        self.bridge.drop_after_commit = False
        repeated = self.bridge.dispatch(request, committed["receivedAt"] + 1000)
        self.assertFalse(repeated["response"]["applied"])
        self.assertEqual(repeated["state"], committed)

        for change, expected in [
            ({"service_token": ENV["APPS_SCRIPT_TOKEN"]}, "SERVICE_TOKEN_INVALID"),
            ({"payload": {**request["payload"], "signature": "0" * 64}}, "GRAPH_ADMIN_SIGNATURE_INVALID"),
        ]:
            denied = self.bridge.dispatch({**request, **change}, committed["receivedAt"])
            self.assertEqual(denied["response"]["error"], expected)
            self.assertEqual(denied["state"], committed)
        self.bridge.lock_busy = True
        self.assertEqual(self.check()["heartbeat"], "DELIVERY_UNVERIFIED")
        self.assertEqual(self.bridge.state, committed)
        self.bridge.lock_busy = False
        self.assertEqual(self.check()["heartbeat"], "ACKNOWLEDGED")

    def test_wrong_account_and_wrong_plan_never_report_healthy(self):
        self.check()
        epoch = self.bridge.state["adminEpoch"]
        for status, expected in [("WRONG_ACCOUNT", "AUTH_PROVIDER_ERROR"), ("WRONG_PLAN", "PLAN_UNAVAILABLE")]:
            self.graph_status = status
            self.assertEqual(self.check()["status"], expected)
            self.assertEqual(self.bridge.state["status"], expected)
            self.assertEqual(self.service_read(epoch)["decision"], "TEMPORARILY_UNAVAILABLE")
            self.assertEqual(self.bridge.state["adminEpoch"], epoch)

    def test_authenticated_heartbeat_does_not_grant_admin_or_browser_service(self):
        self.check()
        now = self.bridge.state["receivedAt"]
        for action in ("transfer_record", "validate_admin_session"):
            result = self.bridge.dispatch({"token": ENV["APPS_SCRIPT_TOKEN"],
                "service_token": ENV["APPS_SCRIPT_SERVICE_TOKEN"], "action": action, "payload": {}}, now)
            self.assertEqual(result["response"]["error"], "ADMIN_SESSION_REQUIRED")
        sys.path.insert(0, str(ROOT / "api"))
        self.addCleanup(sys.path.remove, str(ROOT / "api"))
        proxy = importlib.import_module("api.webapp")
        for action in ("report_graph_admin_heartbeat", "get_graph_admin_heartbeat",
                       "start_admin_graph_session", "refresh_admin_graph_session", "renew_admin_graph_session", "logout_admin_graph_session"):
            instance = object.__new__(proxy.handler)
            instance.read_json = Mock(return_value={"action": action, "payload": {},
                                                    "admin_session": "fixture"})
            instance.send_json = Mock()
            with patch.object(proxy, "AppsScriptClient") as client:
                instance.do_POST()
                client.assert_not_called()
            status, payload = instance.send_json.call_args.args
            self.assertEqual(status, 403)
            self.assertEqual(payload["error"], "ACTION_NOT_ALLOWED")


class ProcessLockTests(unittest.TestCase):
    def test_guard_is_cross_process_and_released_after_exit(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "state.json"
            code = """
import sys
from pathlib import Path
from local_runtime_files import FileBusyError
import graph_admin_heartbeat as hb
hb.STATE_FILE = Path(sys.argv[1])
try:
    with hb.observation_guard(timeout=0):
        print("ACQUIRED")
except FileBusyError:
    print("BUSY")
"""
            def child():
                return subprocess.run([sys.executable, "-B", "-c", code, str(path)],
                    cwd=ROOT, capture_output=True, text=True, timeout=15, check=True).stdout.strip()
            with patch.object(hb, "STATE_FILE", path):
                with hb.observation_guard():
                    self.assertEqual(child(), "BUSY")
                    with hb.observation_guard():
                        self.assertEqual(child(), "BUSY")
                self.assertEqual(child(), "ACQUIRED")


@unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell is unavailable")
class WindowsRunnerTests(unittest.TestCase):
    def test_wrapper_reports_heartbeat_before_toast_and_propagates_failure(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            # Real wrapper; substitute only its Python child and notification provider.
            runner = path / "run_planner_graph_monitor.ps1"
            shutil.copyfile(ROOT / runner.name, runner)
            (path / "planner_graph_monitor.py").write_text(
                'import os\nprint(os.environ["GD01_RUNNER_FIXTURE"])\n', encoding="utf-8")
            def quote(value):
                return "'" + str(value).replace("'", "''") + "'"
            def run(receipt, *, toast_fails=False, check_only=False):
                fixture = {"action": "notify", "status": "HEALTHY", "heartbeat": receipt,
                           "title": "fixture", "body": "fixture"}
                script = (
                    "function Import-Module { [CmdletBinding()] param($Name) }\n"
                    "function New-BurntToastNotification { [CmdletBinding()] param($Text) "
                    "Write-Output 'TOAST_FIXTURE'; " +
                    ("throw 'TOAST_FAILURE_FIXTURE'" if toast_fails else "") + " }\n"
                    f"& {quote(runner)} -PythonExe {quote(sys.executable)}" +
                    (" -CheckOnly" if check_only else "")
                )
                return subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script],
                    env=dict(os.environ, GD01_RUNNER_FIXTURE=json.dumps(fixture)),
                    capture_output=True, encoding="ascii", errors="replace", timeout=30)
            success = run("ACKNOWLEDGED")
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertLess(success.stdout.index("heartbeat: ACKNOWLEDGED"), success.stdout.index("TOAST_FIXTURE"))
            toast_error = run("ACKNOWLEDGED", toast_fails=True)
            self.assertNotEqual(toast_error.returncode, 0)
            self.assertIn("heartbeat: ACKNOWLEDGED", toast_error.stdout)
            delivery_error = run("DELIVERY_UNVERIFIED")
            self.assertNotEqual(delivery_error.returncode, 0)
            self.assertIn("heartbeat: DELIVERY_UNVERIFIED", delivery_error.stdout)
            check_only = run("ACKNOWLEDGED", check_only=True)
            self.assertEqual(check_only.returncode, 0)
            self.assertNotIn("TOAST_FIXTURE", check_only.stdout)


if __name__ == "__main__":
    unittest.main()
