"""Offline fixtures for GD01.2b."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import get_token_browser as auth
import graph_admin_heartbeat as hb
import planner_graph_monitor as monitor


class ClassificationTests(unittest.TestCase):
    def test_provider_error_evidence(self):
        for code, error, expected in [
            (50058, "login_required", "SESSION_EXPIRED"),
            (50173, "invalid_grant", "SESSION_EXPIRED"),
            (70043, "invalid_grant", "SESSION_EXPIRED"),
            (50055, "invalid_grant", "SESSION_EXPIRED"),
            (700084, "invalid_grant", "AUTH_UNVERIFIED"),
            (700082, "invalid_grant", "AUTH_UNVERIFIED"),
            (65001, "interaction_required", "AUTH_UNVERIFIED"),
            (50076, "interaction_required", "AUTH_UNVERIFIED"),
            (16000, "login_required", "AUTH_UNVERIFIED"),
        ]:
            with self.subTest(code=code):
                response = Mock(status=400, **{"json.return_value": {"error": error, "error_codes": [code]}})
                self.assertEqual(auth._provider_auth_error(response), expected)
        for code, expected in [(403, "PERMISSION_DENIED"), (429, "RATE_LIMITED"), (503, "GRAPH_SERVER_ERROR")]:
            response = Mock(status=code)
            self.assertEqual(auth._provider_auth_error(response), expected)
            response.json.assert_not_called()

    def test_no_token_is_unverified_not_expiry(self):
        manager, browser, context, page = Mock(), Mock(), Mock(), Mock()
        manager.__enter__ = Mock()
        manager.__exit__ = Mock(return_value=False)
        manager.__enter__.return_value.chromium.launch.return_value = browser
        browser.new_context.return_value = context
        context.new_page.return_value = page
        page.url = "https://developer.microsoft.com/en-us/graph/graph-explorer"
        page.goto.return_value = Mock(status=200)
        page.evaluate.return_value = None
        with patch.object(auth, "sync_playwright", return_value=manager):
            with self.assertRaises(auth.GraphTokenError) as e:
                auth._refresh_in_browser({}, headless=True, display_account="fixture")
        self.assertEqual(e.exception.status, "AUTH_UNVERIFIED")
        self.assertNotIsInstance(e.exception, auth.GraphSessionExpired)
        browser.close.assert_called_once()

    def test_explicit_signin_requires_microsoft_origin(self):
        page = Mock(url="https://example.test/")
        self.assertFalse(auth._explicit_microsoft_signin(page))
        page.locator.assert_not_called()
        page.url = "https://login.microsoftonline.com/common/login"
        page.locator.return_value.first.is_visible.return_value = True
        self.assertTrue(auth._explicit_microsoft_signin(page))

    def test_second_graph_401_not_expiry(self):
        with (patch.dict(os.environ, {"PLANNER_PLAN_ID": "fixture", "GRAPH_ADMIN_HEARTBEAT_ENABLED": "false"}),
              patch.object(auth, "get_token", side_effect=["one", "two"]),
              patch.object(auth, "invalidate_cached_token"),
              patch.object(monitor, "read_plan", return_value="SESSION_EXPIRED")):
            self.assertEqual(monitor.probe_graph(), "AUTH_UNVERIFIED")


class IntegrationTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path, self.toast = root / "observation.json", root / "toast.json"
        self.enterContext(patch.dict(os.environ, {"GRAPH_ADMIN_HEARTBEAT_ENABLED": "true", "PLANNER_PLAN_ID": "fixture"}))
        self.enterContext(patch.object(hb, "STATE_FILE", self.path))
        self.enterContext(patch.object(hb.time, "time_ns", side_effect=iter(range(1800000000000000000, 1800000001000000000, 1000000))))
        self.delivery = self.enterContext(patch.object(hb, "publish_observation", return_value={"applied": True}))

    def observe(self, status):
        with hb.observation_guard():
            return hb.observe_primary(status)

    def signed_probe(self, status):
        def probe(*_):
            self.observe(status)
            return status
        return probe

    def check(self, status, *, only=False):
        with patch.object(monitor, "probe_local", side_effect=self.signed_probe(status)):
            return monitor.check(1, "fixture", self.toast, check_only=only)

    def test_unchanged_still_publishes_and_check_only_does_not(self):
        self.assertEqual(self.check("HEALTHY", only=True)["action"], "check_only")
        self.delivery.assert_not_called()
        self.assertFalse(self.toast.exists())
        self.assertEqual(self.check("HEALTHY")["action"], "initialized")
        result = self.check("HEALTHY")
        self.assertEqual(result["action"], "unchanged")
        self.assertEqual(result["heartbeat"], "ACKNOWLEDGED")
        self.assertEqual(self.delivery.call_count, 2)
        a, b = [call.args[0] for call in self.delivery.call_args_list]
        self.assertEqual(a["sourceEpoch"], b["sourceEpoch"])
        self.assertLess(a["observedAt"], b["observedAt"])

    def test_old_startup_receipt_is_not_fresh_expiry(self):
        first = self.observe("HEALTHY")
        with (patch.object(monitor, "probe_local", return_value="LOCAL_SERVER_DOWN"),
              patch.object(monitor, "status_without_listener", return_value="SESSION_EXPIRED")):
            result = monitor.check(1, "fixture", self.toast, check_only=False)
        self.assertEqual(result["status"], "SESSION_EXPIRED")
        report = self.delivery.call_args.args[0]
        self.assertEqual(report["status"], "LOCAL_SERVER_DOWN")
        self.assertEqual(report["sourceEpoch"], first["sourceEpoch"])

    def test_legacy_server_healthy_not_verified(self):
        with patch.object(monitor, "probe_local", return_value="HEALTHY"):
            monitor.check(1, "fixture", self.toast, check_only=False)
        self.assertEqual(self.delivery.call_args.args[0]["status"], "AUTH_UNVERIFIED")

    def test_offline_expiry_survives_recovery(self):
        first = self.observe("HEALTHY")
        self.delivery.side_effect = hb.HeartbeatError("fixture")
        self.assertEqual(self.check("SESSION_EXPIRED")["heartbeat"], "DELIVERY_UNVERIFIED")
        epoch = hb.read_local_state(self.path)["sourceEpoch"]
        self.assertNotEqual(first["sourceEpoch"], epoch)
        self.delivery.side_effect = None
        self.assertEqual(self.check("HEALTHY")["heartbeat"], "ACKNOWLEDGED")
        self.assertEqual(self.delivery.call_args.args[0]["sourceEpoch"], epoch)

    def test_probe_checks_account_and_plan(self):
        with (patch.object(auth, "get_token", return_value="fixture"),
              patch.object(monitor, "verify_interactive_graph") as validate):
            self.assertEqual(monitor.probe_graph(), "HEALTHY")
            validate.assert_called_once_with("fixture")
        self.assertEqual(hb.read_local_state(self.path)["status"], "HEALTHY")
        self.delivery.assert_not_called()

    def test_primary_expiry_persisted_other_account_isolated(self):
        first = self.observe("HEALTHY")
        with patch.object(auth, "_get_token_impl", side_effect=auth.GraphSessionExpired()):
            with self.assertRaises(auth.GraphSessionExpired):
                auth.get_token(login_hint="different@example.test")
            self.assertEqual(hb.read_local_state(self.path)["sourceEpoch"], first["sourceEpoch"])
            with self.assertRaises(auth.GraphSessionExpired):
                auth.get_token()
        expired = hb.read_local_state(self.path)
        self.assertTrue(expired["expired"])
        self.assertNotEqual(first["sourceEpoch"], expired["sourceEpoch"])
        self.assertEqual(self.observe("HEALTHY")["sourceEpoch"], expired["sourceEpoch"])

    def test_attended_replacement_rotates_without_expiry(self):
        first = self.observe("HEALTHY")
        with hb.observation_guard():
            new = hb.observe_primary("SESSION_BUSY", replace_session=True)
        self.assertNotEqual(first["sourceEpoch"], new["sourceEpoch"])
        self.assertFalse(hb.read_local_state(self.path)["expired"])
        self.assertEqual(self.observe("HEALTHY")["sourceEpoch"], new["sourceEpoch"])


if __name__ == "__main__":
    unittest.main()
