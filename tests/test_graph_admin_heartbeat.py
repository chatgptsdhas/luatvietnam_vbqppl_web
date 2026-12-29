"""Offline fixtures for GD01.2a; no Microsoft/Google requests."""
import json
import os
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import Mock, patch

import graph_admin_heartbeat as hb
from planner_sync_security import sign_request

T = 1800000000000


class GraphAdminHeartbeatTests(unittest.TestCase):
    def setUp(self):
        self.directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(self.directory) / "state.json"
        self.env = {
            "APPS_SCRIPT_WEBAPP_URL": "https://script.google.com/macros/s/fixture/exec",
            "APPS_SCRIPT_TOKEN": "public-fixture",
            "APPS_SCRIPT_SERVICE_TOKEN": "service-fixture",
            "PLANNER_SYNC_SHARED_SECRET": "hmac-fixture",
        }
        self.enterContext(patch.dict(os.environ, self.env, clear=False))

    def observation(self):
        return hb.record_observation(self.path, "HEALTHY", T)

    def test_epoch_survives_restart_and_missed_expiry_report(self):
        first = self.observation()
        network = hb.record_observation(self.path, "NETWORK_ERROR", T + 1000)
        self.assertEqual(first["sourceEpoch"], network["sourceEpoch"])
        expired = hb.record_observation(self.path, "SESSION_EXPIRED", T + 2000)
        self.assertNotEqual(first["sourceEpoch"], expired["sourceEpoch"])
        unknown = hb.record_observation(self.path, "LOCAL_SERVER_DOWN", T + 3000)
        self.assertEqual(expired["sourceEpoch"], unknown["sourceEpoch"])
        recovered = hb.record_observation(self.path, "HEALTHY", T + 4000)
        self.assertEqual(expired["sourceEpoch"], recovered["sourceEpoch"])
        self.assertFalse(json.loads(self.path.read_text())["expired"])
        second_expiry = hb.record_observation(self.path, "SESSION_EXPIRED", T + 5000)
        self.assertNotEqual(second_expiry["sourceEpoch"], recovered["sourceEpoch"])

    def test_out_of_order_and_corrupt_state_fail_closed(self):
        self.observation()
        before = self.path.read_text()
        with self.assertRaisesRegex(hb.HeartbeatError, "OUT_OF_ORDER"):
            hb.record_observation(self.path, "SESSION_EXPIRED", T)
        self.assertEqual(self.path.read_text(), before)
        for corrupted in ("null", "[]", "{broken"):
            self.path.write_text(corrupted)
            with self.assertRaises(hb.HeartbeatError):
                hb.record_observation(self.path, "HEALTHY", T + 1)
            self.assertEqual(self.path.read_text(), corrupted)

    def test_missing_state_rotates_epoch(self):
        first = self.observation()
        self.path.unlink()
        second = hb.record_observation(self.path, "HEALTHY", T + 1)
        self.assertNotEqual(first["sourceEpoch"], second["sourceEpoch"])

    def test_signs_exact_body_and_rejects_stale_observation(self):
        observation = self.observation()
        report = hb.build_report(observation, self.env["PLANNER_SYNC_SHARED_SECRET"], now_ms=T)
        self.assertEqual(json.loads(report["body"]), observation)
        self.assertEqual(report["signature"], sign_request(
            report["timestamp"], report["requestId"], hb.PATH,
            report["body"].encode(), self.env["PLANNER_SYNC_SHARED_SECRET"]))
        with self.assertRaisesRegex(hb.HeartbeatError, "STALE"):
            hb.build_report(observation, "fixture", now_ms=T + hb.MAX_AGE_MS + 1)

    def test_contentservice_redirect_only_get_without_credentials(self):
        observation = self.observation()
        http = Mock()
        location = "https://script.googleusercontent.com/macros/echo?fixture=1"
        http.post.return_value.status_code = 302
        http.post.return_value.headers = {"Location": location}
        http.get.return_value.status_code = 200
        http.get.return_value.json.return_value = {"ok": True, "applied": True, "status": "HEALTHY", "observedAt": T}
        ack = hb.publish_observation(observation, http=http, now_ms=T)
        self.assertEqual(ack["status"], "HEALTHY")
        http.get.assert_called_once_with(location, timeout=(5, 15), allow_redirects=False)
        self.assertFalse(http.post.call_args.kwargs["allow_redirects"])
        self.assertEqual(http.post.call_args.kwargs["json"]["service_token"], self.env["APPS_SCRIPT_SERVICE_TOKEN"])

    def test_wrong_redirect_and_unverified_ack_never_retry_post(self):
        observation = self.observation()
        http = Mock()
        http.post.return_value.status_code = 302
        http.post.return_value.headers = {"Location": "https://example.test/"}
        with self.assertRaisesRegex(hb.HeartbeatError, "REDIRECT_INVALID"):
            hb.publish_observation(observation, http=http, now_ms=T)
        http.get.assert_not_called()
        http.post.assert_called_once()
        http.reset_mock()
        http.post.return_value.status_code = 200
        http.post.return_value.json.return_value = {"ok": True, "applied": True, "status": "HEALTHY", "observedAt": T - 1}
        with self.assertRaisesRegex(hb.HeartbeatError, "ACK_UNVERIFIED"):
            hb.publish_observation(observation, http=http, now_ms=T)
        http.post.assert_called_once()

    def test_no_service_fallback_and_no_credential_to_wrong_url(self):
        observation = self.observation()
        for override in ({"APPS_SCRIPT_SERVICE_TOKEN": ""},
                         {"APPS_SCRIPT_SERVICE_TOKEN": self.env["APPS_SCRIPT_TOKEN"]},
                         {"APPS_SCRIPT_WEBAPP_URL": "https://example.test/exec"}):
            with patch.dict(os.environ, override):
                http = Mock()
                with self.assertRaisesRegex(hb.HeartbeatError, "CONFIG_INVALID"):
                    hb.publish_observation(observation, http=http, now_ms=T)
                http.post.assert_not_called()


if __name__ == "__main__":
    unittest.main()
