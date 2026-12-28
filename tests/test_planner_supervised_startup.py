import base64
import io
import json
import os
import socket
import sys
import threading
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch

import requests

import get_token_browser as auth
import planner_graph_monitor as monitor
import planner_sync_server as server
from test_planner_sync_security import build_signed_headers, TEST_SECRET


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(server, "load_server_env"))
        self.enterContext(patch.dict(os.environ, {"PLANNER_SYNC_SHARED_SECRET": "fixture"}))

    def test_warmup_checks_graph_before_activation(self):
        events = []
        original_activate = server.PlannerHTTPServer.server_activate

        def activate(instance):
            events.append("listen")
            original_activate(instance)

        with (patch.object(sys, "argv", ["test", "--port", "0"]),
              patch.object(monitor, "probe_graph", side_effect=lambda **_: events.append("graph") or "HEALTHY"),
              patch.object(server.PlannerHTTPServer, "server_activate", activate),
              patch.object(server.PlannerHTTPServer, "serve_forever", side_effect=lambda: events.append("serve"))):
            server.main()
        self.assertEqual(events, ["graph", "listen", "serve"])

    def test_expired_session_does_not_activate(self):
        with socket.socket() as port_probe:
            port_probe.bind(("127.0.0.1", 0))
            port = port_probe.getsockname()[1]
        with (patch.object(sys, "argv", ["test", "--port", str(port)]),
              patch.object(monitor, "probe_graph", return_value="SESSION_EXPIRED") as auth_probe,
              patch.object(server.PlannerHTTPServer, "server_activate") as activate,
              TemporaryDirectory() as tmp):
            with self.assertRaisesRegex(SystemExit, "1"):
                server.main()
            state = Path(tmp) / "monitor.json"
            for expected in ("notify", "unchanged"):
                observed = monitor.check(port, "fixture", state, check_only=False)
                self.assertEqual(observed["status"], "LOCAL_SERVER_DOWN")
                self.assertEqual(observed["action"], expected)
        auth_probe.assert_called_once_with(interactive=False)
        activate.assert_not_called()

    def test_real_loopback_port_collision_does_not_run_authentication(self):
        with server.PlannerHTTPServer(("127.0.0.1", 0), server.PlannerSyncHandler) as existing:
            with (patch.object(sys, "argv", ["test", "--port", str(existing.server_port), "--graph-startup", "silent"]),
                  patch.object(monitor, "probe_graph") as probe):
                with self.assertRaisesRegex(SystemExit, "1"):
                    server.main()
            self.assertNotEqual(existing.socket.fileno(), -1)
        probe.assert_not_called()

    def test_interactive_start_requires_a_terminal(self):
        with (patch.object(sys, "argv", ["test", "--graph-startup", "interactive"]), patch.object(sys, "stdin", io.StringIO()),
              patch.object(monitor, "probe_graph") as probe):
            with self.assertRaisesRegex(SystemExit, "2"):
                server.main()
        probe.assert_not_called()
        with (patch.object(sys, "argv", ["test", "--graph-console"]),
              patch.object(monitor, "probe_graph") as probe):
            with self.assertRaisesRegex(SystemExit, "2"):
                server.main()
        probe.assert_not_called()

    def test_http_mutations_require_graph_after_signature_verification(self):
        module = Mock()
        module.sync_single_webapp_record_to_planner.return_value = {"ok": True}
        with (patch.dict(os.environ, {"PLANNER_SYNC_SHARED_SECRET": TEST_SECRET}),
              patch.object(server, "get_sync_module", return_value=module),
              patch.object(server, "require_legacy_create_allowed"),
              patch.object(monitor, "probe_graph", side_effect=["SESSION_EXPIRED", "HEALTHY"]) as probe,
              server.PlannerHTTPServer(("127.0.0.1", 0), server.PlannerSyncHandler) as listener):
            worker = threading.Thread(target=listener.serve_forever, daemon=True)
            worker.start()
            self.addCleanup(worker.join, 5)
            try:
                def post(path, payload, *, signed=True):
                    body = json.dumps(payload).encode()
                    headers = build_signed_headers(path, body) if signed else {}
                    headers["Content-Type"] = "application/json"
                    return requests.post(f"http://127.0.0.1:{listener.server_port}{path}",
                                         data=body, headers=headers, timeout=5)

                sync_path = "/sync-webapp-to-planner"
                target = {"so_hieu": "fixture"}
                self.assertEqual(post(sync_path, target, signed=False).status_code, 401)
                self.assertEqual(post(sync_path, {**target, "dry_run": True}).status_code, 200)
                probe.assert_not_called()
                module.sync_single_webapp_record_to_planner.assert_called_once_with(
                    row_number=None, so_hieu="fixture", dry_run=True)
                module.reset_mock()

                response = post(sync_path, target)
                self.assertEqual(response.status_code, 503)
                self.assertEqual(response.json()["error_code"], "GRAPH_SESSION_EXPIRED")
                response = post("/delete-planner-task", {**target, "planner_task_id": "fixture"})
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.json()["error_code"], "PLANNER_DELETE_REQUIRES_QUEUE")
                self.assertEqual(module.mock_calls, [])

                self.assertEqual(post(sync_path, target).status_code, 200)
                module.sync_single_webapp_record_to_planner.assert_called_once_with(
                    row_number=None, so_hieu="fixture", dry_run=False)
                self.assertEqual(post(server.RESTART_PATH, {}, signed=False).status_code, 401)
                with server.sync_lock:
                    self.assertEqual(post(server.RESTART_PATH, {}).status_code, 409)
                response = post(server.RESTART_PATH, {})
                self.assertEqual(response.json(), {"status": "DRAINING", "pid": os.getpid()})
                self.assertEqual(post(sync_path, {**target, "dry_run": True}).json()["error_code"],
                                 "RESTART_IN_PROGRESS")
                self.assertEqual(post("/delete-planner-task", {**target, "planner_task_id": "fixture"}).status_code, 409)
                listener.restart_deadline = 0
                self.assertEqual(post(sync_path, {**target, "dry_run": True}).status_code, 200)
            finally:
                listener.shutdown()


class SessionTests(unittest.TestCase):
    def test_interactive_uses_token_response_and_verifies_before_closing_browser(self):
        payload = base64.urlsafe_b64encode(json.dumps({
            "aud": "00000003-0000-0000-c000-000000000000", "exp": 9999999999,
        }).encode()).decode().rstrip("=")
        token = f"eyJ.{payload}.fixture"
        events = {}
        context = Mock()
        context.on.side_effect = events.__setitem__
        context.storage_state.return_value = {"cookies": []}
        browser = Mock()
        browser.new_context.return_value = context
        playwright = Mock()
        playwright.chromium.launch.return_value = browser
        manager = Mock()
        manager.__enter__ = Mock(return_value=playwright)
        manager.__exit__ = Mock(return_value=False)
        response = Mock(status=200, **{"json.return_value": {"access_token": token}})
        request = Mock(url="https://login.microsoftonline.com/fixture/oauth2/v2.0/token",
                       method="POST", **{"response.return_value": response})
        context.new_page.return_value.goto.side_effect = lambda *_, **__: events["requestfinished"](request)

        def validate(value):
            self.assertEqual(value, token)
            browser.close.assert_not_called()
            context.storage_state.assert_not_called()

        with patch.object(auth, "sync_playwright", return_value=manager):
            self.assertEqual(auth._refresh_in_browser(None, headless=False, display_account="fixture",
                                                      validate=validate), (token, {"cookies": []}))
        browser.close.assert_called_once()
        context.new_page.return_value.wait_for_timeout.assert_not_called()

    def test_interactive_rejection_keeps_browser_waiting_for_new_token_until_deadline(self):
        self.assertEqual(auth.INTERACTIVE_LOGIN_TIMEOUT_SECONDS, 600)
        captured = ["wrong-account"]
        time_elapsed = [0.0]
        page = Mock()

        def wait(milliseconds):
            time_elapsed[0] += milliseconds / 1000
            if time_elapsed[0] >= 599:
                captured.append("correct-account")

        page.wait_for_timeout.side_effect = wait
        validate = Mock(side_effect=[auth.GraphTokenError("AUTH_PROVIDER_ERROR"), None])
        with patch.object(auth.time, "monotonic", side_effect=lambda: time_elapsed[0]):
            self.assertEqual(auth._await_verified_token(page, captured, validate, 600), "correct-account")
        self.assertEqual([call.args[0] for call in validate.call_args_list], captured)

    def test_expired_process_cache_uses_provider_again(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            path.write_text('{"cookies": []}', encoding="utf-8")
            expired = set()
            state = {"cookies": []}
            with (patch.object(auth, "BROWSER_SESSION_PATH", path), patch.object(auth, "_token_cache", {}),
                  patch.object(auth, "_refresh_in_browser", side_effect=[("fixture-first", state), ("fixture-next", state)]) as browser,
                  patch.object(auth, "_token_has_min_lifetime", side_effect=lambda token: bool(token) and token not in expired)):
                self.assertEqual(auth.get_token(), "fixture-first")
                self.assertEqual(auth.get_token(), "fixture-first")
                expired.add("fixture-first")
                self.assertEqual(auth.get_token(), "fixture-next")
                self.assertEqual(browser.call_count, 2)

    def test_rejected_login_does_not_overwrite_session_and_success_warms_cache(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "session.json"
            path.write_text('{"cookies": []}', encoding="utf-8")
            original = path.read_bytes()
            def refresh(*_, **kwargs):
                kwargs["validate"]("fixture")
                return "fixture", {"origins": []}

            with (patch.object(auth, "BROWSER_SESSION_PATH", path), patch.object(auth, "_token_cache", {}),
                  patch.object(auth, "_refresh_in_browser", side_effect=refresh) as browser,
                  patch.object(auth, "_token_has_min_lifetime", side_effect=bool)):
                validation = Mock(side_effect=auth.GraphTokenError("PERMISSION_DENIED"))
                with self.assertRaises(auth.GraphTokenError):
                    auth.get_token(headless=False, force_login=True, validate=validation)
                self.assertEqual(path.read_bytes(), original)
                validation.side_effect = None
                auth.get_token(headless=False, force_login=True, validate=validation)
                self.assertEqual(auth.get_token(), "fixture")
                self.assertEqual(browser.call_count, 2)
                self.assertIsNone(browser.call_args.args[0])

    def test_network_timeout_and_recovery_are_distinct(self):
        with (patch.dict(os.environ, {"PLANNER_PLAN_ID": "fixture-plan"}), patch.object(auth, "get_token", return_value="fixture"),
              patch.object(monitor.requests, "get", side_effect=[requests.Timeout(), requests.ConnectionError(),
                                                                Mock(status_code=200, **{"json.return_value": {"id": "fixture-plan"}})])):
            self.assertEqual([monitor.probe_graph() for _ in range(3)], ["GRAPH_NO_RESPONSE", "NETWORK_ERROR", "HEALTHY"])

    def test_interactive_identity_http_failures_keep_graph_status(self):
        def authenticate(**kwargs):
            kwargs["validate"]("fixture")

        with (patch.dict(os.environ, {"PLANNER_PLAN_ID": "fixture-plan"}),
              patch.object(auth, "get_token", side_effect=authenticate),
              patch.object(monitor.requests, "get") as get):
            for code, expected in ((401, "SESSION_EXPIRED"), (403, "PERMISSION_DENIED"),
                                   (429, "RATE_LIMITED"), (503, "GRAPH_SERVER_ERROR")):
                with self.subTest(code=code):
                    get.return_value = Mock(status_code=code)
                    self.assertEqual(monitor.probe_graph(interactive=True), expected)
