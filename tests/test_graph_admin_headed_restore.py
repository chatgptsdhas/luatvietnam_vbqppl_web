"""GD01 automatic headed restore: isolated fixtures, no real credentials or Graph calls."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, Mock, patch

import get_token_browser as auth
import graph_admin_heartbeat as hb
import planner_graph_monitor as monitor


class BrowserRestoreTests(unittest.TestCase):
    def setUp(self):
        self.manager = MagicMock()
        self.browser, self.context, self.page = Mock(), Mock(), Mock()
        self.launch = self.manager.__enter__.return_value.chromium.launch
        self.launch.return_value = self.browser
        self.browser.new_context.return_value = self.context
        self.context.new_page.return_value = self.page
        self.page.url = auth.GRAPH_EXPLORER_ME_URL
        self.page.goto.return_value = Mock(status=200)
        self.events = {}
        self.context.on.side_effect = lambda name, fn: self.events.update({name: fn})
        self.context.storage_state.return_value = {"cookies": [], "origins": []}
        self.enterContext(patch.object(auth, "sync_playwright", return_value=self.manager))
        self.enterContext(patch.object(auth, "_token_has_min_lifetime", side_effect=bool))
        self.enterContext(patch.object(auth, "_decode_jwt_payload", return_value={"aud": "https://graph.microsoft.com"}))

    def emit(self, *, token="fixture", url="https://graph.microsoft.com/v1.0/me", method="GET"):
        req = Mock(url=url, method=method)
        req.header_value.return_value = "Bearer " + token
        self.events["request"](req)

    def test_visible_restore_is_read_only_and_verified_before_save(self):
        validate = Mock()
        self.page.get_by_role.return_value.click.side_effect = lambda **_: self.emit()
        state = {"cookies": [], "origins": []}
        token, saved = auth._refresh_in_browser(
            state, headless=True, display_account="fixture", automatic_headed=True,
            validate=validate,
        )
        self.assertEqual(token, "fixture")
        self.assertEqual(saved, state)
        self.launch.assert_called_once_with(headless=False)
        self.browser.new_context.assert_called_once_with(storage_state=state, service_workers="block")
        self.page.goto.assert_called_once_with(auth.GRAPH_EXPLORER_ME_URL, wait_until="domcontentloaded", timeout=20000)
        validate.assert_called_once_with("fixture")
        self.context.storage_state.assert_called_once()
        self.browser.close.assert_called_once()
        pattern, route_fn = self.context.route.call_args.args
        self.assertEqual(pattern, "https://graph.microsoft.com/**")
        for method in ("GET", "OPTIONS", "POST", "PATCH", "DELETE"):
            route = Mock()
            route.request.method = method
            route_fn(route)
            if method in ("GET", "OPTIONS"):
                route.continue_.assert_called_once()
                route.abort.assert_not_called()
            else:
                route.abort.assert_called_once()
                route.continue_.assert_not_called()

    def test_no_valid_token_is_unverified_no_state_saved(self):
        def click(**_):
            self.emit(method="POST")
            self.emit(url="https://example.test/v1.0/me")
            self.emit(token="rejected")
        self.page.get_by_role.return_value.click.side_effect = click
        with patch.object(auth, "_await_verified_token", side_effect=lambda page, captured, validate, deadline: "" if not captured else self.fail("Unexpected token")):
            with self.assertRaises(auth.GraphTokenError) as caught:
                auth._refresh_in_browser({}, headless=True, display_account="fixture", automatic_headed=True,
                                         validate=Mock(), rejected_token="rejected")
        self.assertEqual(caught.exception.status, "AUTH_UNVERIFIED")
        self.assertNotIsInstance(caught.exception, auth.GraphSessionExpired)
        self.context.storage_state.assert_not_called()
        self.browser.close.assert_called_once()

    def test_sign_in_is_not_clicked_and_explicit_expiry_remains_distinct(self):
        self.page.url = "https://login.microsoftonline.com/common/login"
        self.page.locator.return_value.first.is_visible.return_value = True
        with patch.object(auth, "_await_verified_token", return_value=""):
            with self.assertRaises(auth.GraphSessionExpired):
                auth._refresh_in_browser({}, headless=True, display_account="fixture", automatic_headed=True, validate=Mock())
        self.page.get_by_role.assert_not_called()
        self.context.storage_state.assert_not_called()
        self.browser.close.assert_called_once()

    def test_automatic_mode_requires_saved_state_and_validation(self):
        for state, validate in [(None, Mock()), ({}, None)]:
            with self.subTest(state=state):
                with self.assertRaises(auth.GraphTokenError):
                    auth._refresh_in_browser(state, headless=True, display_account="fixture",
                                             automatic_headed=True, validate=validate)
        self.launch.assert_not_called()

    def test_validation_failure_never_saves_state(self):
        self.page.get_by_role.return_value.click.side_effect = lambda **_: self.emit()
        def reject(page, captured, validate, deadline):
            self.assertEqual(captured, ["fixture"])
            validate(captured[0])
        validate = Mock(side_effect=auth.GraphTokenError("PERMISSION_DENIED"))
        with patch.object(auth, "_await_verified_token", side_effect=reject):
            with self.assertRaises(auth.GraphTokenError) as caught:
                auth._refresh_in_browser({}, headless=True, display_account="fixture",
                                         automatic_headed=True, validate=validate)
        self.assertEqual(caught.exception.status, "PERMISSION_DENIED")
        self.context.storage_state.assert_not_called()
        self.browser.close.assert_called_once()


class ModeAndStateTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = root / "browser_session.json"
        self.state = {"cookies": [], "origins": []}
        self.path.write_text(json.dumps(self.state), encoding="utf-8")
        self.enterContext(patch.object(auth, "BROWSER_SESSION_PATH", self.path))
        self.enterContext(patch.object(auth, "_token_cache", {}))
        self.enterContext(patch.object(auth, "_token_has_min_lifetime", side_effect=bool))
        self.enterContext(patch.object(hb, "STATE_FILE", root / "observation.json"))
        self.enterContext(patch.dict(os.environ, {"GRAPH_ADMIN_HEARTBEAT_ENABLED": "true",
                                                 "PLANNER_GRAPH_AUTO_BROWSER_MODE": "headed_auto"}))

    def test_opt_in_restores_without_replacing_epoch_and_reuses_cache(self):
        with hb.observation_guard():
            before = hb.observe_primary("HEALTHY")
        changed = {"cookies": [], "origins": [{"origin": "https://example.test"}]}
        with patch.object(auth, "_refresh_in_browser", return_value=("fixture", changed)) as refresh:
            self.assertEqual(auth.get_token(), "fixture")
            refresh.assert_called_once_with(
                self.state, headless=True, display_account=auth.RUN_AS_EMAIL,
                automatic_headed=True, validate=auth._verify_automatic_restore)
            self.assertEqual(auth.get_token(), "fixture")
            self.assertEqual(refresh.call_count, 1)
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), changed)
        self.assertEqual(hb.read_local_state(hb.STATE_FILE)["sourceEpoch"], before["sourceEpoch"])

    def test_failed_restore_does_not_overwrite_state_or_rotate_epoch(self):
        with hb.observation_guard():
            before = hb.observe_primary("HEALTHY")
        with patch.object(auth, "_refresh_in_browser", side_effect=auth.GraphTokenError("AUTH_UNVERIFIED")):
            with self.assertRaises(auth.GraphTokenError):
                auth.get_token()
        self.assertEqual(json.loads(self.path.read_text(encoding="utf-8")), self.state)
        self.assertEqual(hb.read_local_state(hb.STATE_FILE)["sourceEpoch"], before["sourceEpoch"])

    def test_default_and_secondary_account_remain_headless(self):
        with patch.dict(os.environ, {"PLANNER_GRAPH_AUTO_BROWSER_MODE": "headless"}):
            self.assertEqual(auth._automatic_browser_mode(""), "headless")
        self.assertEqual(auth._automatic_browser_mode("other@example.test"), "headless")
        self.assertEqual(auth._automatic_browser_mode(auth.RUN_AS_EMAIL), "headed_auto")

    def test_invalid_primary_mode_fails_closed(self):
        with patch.dict(os.environ, {"PLANNER_GRAPH_AUTO_BROWSER_MODE": "invalid"}):
            with self.assertRaises(auth.GraphTokenError) as caught:
                auth.get_token()
        self.assertEqual(caught.exception.status, "AUTH_PROVIDER_ERROR")

    def test_graph_401_is_unverified_not_microsoft_session_expiry(self):
        with patch.object(monitor, "verify_interactive_graph", side_effect=auth.GraphTokenError("SESSION_EXPIRED")):
            with self.assertRaises(auth.GraphTokenError) as caught:
                auth._verify_automatic_restore("fixture")
        self.assertEqual(caught.exception.status, "AUTH_UNVERIFIED")
        self.assertNotIsInstance(caught.exception, auth.GraphSessionExpired)


if __name__ == "__main__":
    unittest.main()
