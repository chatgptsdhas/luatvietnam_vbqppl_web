"""GD01.4 cookie boundary fixtures. Real HTTP handler, fake Apps Script."""
import json
import os
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import Mock, patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
import webapp
import _admin_cookie as cookie
import _planner_backend as backend

ORIGIN = "https://fixture.example"
HANDLE = "gr1." + "a" * 64
ACCESS = "fixture." + "b" * 64
SUCCESSOR = "gr1." + "c" * 64
ENV = {"ADMIN_GRAPH_SESSION_ENABLED": "true", "ADMIN_GRAPH_SESSION_ORIGIN": ORIGIN,
       "BACKEND_ALLOWED_ORIGINS": ORIGIN,
       "APPS_SCRIPT_WEBAPP_URL": "https://script.google.com/macros/s/fixture/exec",
       "APPS_SCRIPT_TOKEN": "fixture-public"}


class CookieTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, ENV, clear=False))
        self.client = self.enterContext(patch.object(webapp, "AppsScriptClient")).return_value
        self.client.call.side_effect = self.dispatch
        self.healthy = True
        self.revoked = False
        self.due = False
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), webapp.handler)
        thread = threading.Thread(target=self.http.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.close, thread)

    def close(self, thread):
        self.http.shutdown()
        self.http.server_close()
        thread.join(5)

    def dispatch(self, action, payload, **kwargs):
        if action == "start_admin_graph_session":
            self.revoked = False
            return {"ok": True, "refreshHandle": HANDLE, "adminSession": ACCESS}
        if action == "refresh_admin_graph_session":
            self.assertEqual(payload, {"refresh_handle": HANDLE})
            if self.revoked:
                return {"ok": False, "error": "ADMIN_GRAPH_REAUTH_REQUIRED"}
            if not self.healthy:
                return {"ok": False, "error": "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE"}
            return {"ok": True, "adminSession": ACCESS, "renewalDue": self.due}
        if action == "renew_admin_graph_session":
            self.assertEqual(payload, {"refresh_handle": HANDLE})
            if self.revoked:
                return {"ok": False, "error": "ADMIN_GRAPH_REAUTH_REQUIRED"}
            if not self.healthy:
                return {"ok": False, "error": "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE"}
            if not self.due:
                return {"ok": True, "renewed": False}
            return {"ok": True, "renewed": True, "refreshHandle": SUCCESSOR,
                    "cookieMaxAge": cookie.COOKIE_MAX_AGE - 5}
        if action == "logout_admin_graph_session":
            self.assertEqual(payload, {"refresh_handle": HANDLE})
            self.revoked = True
            return {"ok": True, "status": "SIGNED_OUT"}
        if action == "transfer_record":
            self.assertEqual(kwargs.get("admin_session"), ACCESS)
            return {"ok": True, "planner_queue_status": "queued"}
        if action == "get_all_records":
            self.assertFalse(kwargs.get("admin_session"))
            return {"ok": True, "data": []}
        self.fail("Unexpected backend call: " + action)

    def post(self, action, *, payload=None, handle=None, headers=None, extra=None):
        h = {"Origin": ORIGIN, "Host": "fixture.example", "Sec-Fetch-Site": "same-origin"}
        if handle is not None:
            h["Cookie"] = f"{cookie.COOKIE_NAME}={handle}"
        h.update(headers or {})
        result = requests.post(f"http://127.0.0.1:{self.http.server_port}/api/webapp",
            json={"action": action, "payload": payload or {}, **(extra or {})}, headers=h,
            timeout=5, allow_redirects=False)
        self.assertEqual(result.headers["Cache-Control"], "no-store")
        self.assertNotIn(HANDLE, result.text)
        self.assertNotIn(ACCESS, result.text)
        self.assertNotIn(SUCCESSOR, result.text)
        return result

    def test_login_restore_write_logout_no_browser_credentials(self):
        login = self.post("admin_login", payload={"password": "fixture-password"})
        self.assertEqual(login.status_code, 200)
        header = login.headers["Set-Cookie"]
        self.assertIn(cookie.COOKIE_NAME + "=" + HANDLE, header)
        for attribute in ("Path=/", "Secure", "HttpOnly", "SameSite=Strict", "Max-Age="):
            self.assertIn(attribute, header)
        self.assertNotIn("Domain=", header)
        self.assertEqual(login.json()["status"], "ACTIVE")
        # New browser request, only persistent cookie: no JS session or password.
        status = self.post("admin_session_status", handle=HANDLE)
        self.assertEqual(status.json()["status"], "ACTIVE")
        self.assertNotIn("Set-Cookie", status.headers)
        write = self.post("transfer_record", payload={"row_number": 2}, handle=HANDLE)
        self.assertEqual(write.json()["planner_queue_status"], "queued")
        logout = self.post("admin_logout", handle=HANDLE)
        self.assertIn("Max-Age=0", logout.headers["Set-Cookie"])
        self.assertEqual(logout.json()["status"], "SIGNED_OUT")
        denied = self.post("transfer_record", handle=HANDLE)
        self.assertEqual(denied.status_code, 401)
        self.assertEqual(denied.json()["error"], "ADMIN_GRAPH_REAUTH_REQUIRED")

    def test_no_cookie_or_bad_origin_never_issues_access(self):
        self.assertEqual(self.post("admin_session_status").json()["status"], "SIGNED_OUT")
        self.assertEqual(self.post("transfer_record").status_code, 401)
        for headers in ({"Origin": ""}, {"Origin": "https://evil.example"},
                        {"Host": "other.example"}, {"Sec-Fetch-Site": "same-site"}):
            self.assertEqual(self.post("admin_session_status", handle=HANDLE, headers=headers).status_code, 403)
        self.client.call.assert_not_called()

    def test_cookie_ambiguity_body_credentials_and_internal_actions_blocked(self):
        self.assertEqual(self.post("admin_session_status", handle=HANDLE,
            headers={"Cookie": f"{cookie.COOKIE_NAME}={HANDLE}; {cookie.COOKIE_NAME}={HANDLE}"}).status_code, 400)
        self.assertEqual(self.post("admin_session_status", handle="bad").status_code, 400)
        self.assertEqual(self.post("transfer_record", handle=HANDLE, extra={"admin_session": ACCESS}).status_code, 400)
        self.assertEqual(self.post("transfer_record", handle=HANDLE,
            payload={"updates": {"refresh_handle": HANDLE}}).status_code, 400)
        for action in cookie.INTERNAL_AUTH_ACTIONS | backend.SERVICE_ONLY_ACTIONS:
            self.assertEqual(self.post(action, handle=HANDLE).status_code, 403)
        self.assertEqual(self.post("verify_admin", handle=HANDLE).status_code, 409)
        self.assertEqual(self.post("request_planner_sync_envelope", handle=HANDLE).status_code, 403)
        self.assertEqual(self.post("unknown_write", handle=HANDLE).status_code, 403)
        self.client.call.assert_not_called()

    def test_transient_failure_preserves_cookie_and_logout_failure_is_not_success(self):
        self.healthy = False
        paused = self.post("admin_session_status", handle=HANDLE)
        self.assertEqual(paused.status_code, 503)
        self.assertNotIn("Set-Cookie", paused.headers)
        self.assertEqual(self.post("transfer_record", handle=HANDLE).status_code, 503)
        self.client.call.side_effect = backend.ApiProblem(502, "APPS_SCRIPT_UNAVAILABLE", "fixture")
        failed = self.post("admin_logout", handle=HANDLE)
        self.assertEqual(failed.status_code, 502)
        self.assertNotIn("Set-Cookie", failed.headers)
        self.client.call.side_effect = self.dispatch
        self.healthy = True
        self.assertEqual(self.post("admin_session_status", handle=HANDLE).json()["status"], "ACTIVE")

    def test_public_read_unchanged_and_login_does_not_replace_existing_session(self):
        self.assertEqual(self.post("get_all_records").json()["data"], [])
        self.client.call.reset_mock()
        self.assertEqual(self.post("admin_login", handle=HANDLE, payload={"password": "fixture"}).status_code, 409)
        self.client.call.assert_called_once_with("refresh_admin_graph_session", {"refresh_handle": HANDLE})

    def test_expiry_status_never_changes_cookie_and_only_revoked_handle_can_be_replaced(self):
        self.revoked = True
        expired = self.post("admin_session_status", handle=HANDLE)
        self.assertEqual(expired.json()["status"], "REAUTH_REQUIRED")
        self.assertNotIn("Set-Cookie", expired.headers)
        login = self.post("admin_login", handle=HANDLE, payload={"password": "fixture"})
        self.assertEqual(login.json()["status"], "ACTIVE")
        self.assertIn("Set-Cookie", login.headers)
        self.healthy = False
        paused = self.post("admin_login", handle=HANDLE, payload={"password": "fixture"})
        self.assertEqual(paused.status_code, 503)
        self.assertNotIn("Set-Cookie", paused.headers)
        self.client.call.side_effect = None
        self.client.call.return_value = {"ok": True, "adminSession": "not-an-access-token"}
        unknown = self.post("admin_session_status", handle=HANDLE)
        self.assertEqual(unknown.status_code, 503)
        self.assertNotIn("Set-Cookie", unknown.headers)

    def test_renew_is_explicit_bounded_and_never_leaks_successor(self):
        self.due = True
        status = self.post("admin_session_status", handle=HANDLE)
        self.assertIs(status.json()["renewalDue"], True)
        self.assertNotIn("Set-Cookie", status.headers)
        for _ in range(2):
            renewed = self.post("admin_renew", handle=HANDLE)
            self.assertEqual(renewed.json()["status"], "ACTIVE")
            self.assertIs(renewed.json()["renewed"], True)
            self.assertIn(cookie.COOKIE_NAME + "=" + SUCCESSOR, renewed.headers["Set-Cookie"])
            self.assertIn("Max-Age=" + str(cookie.COOKIE_MAX_AGE - 5), renewed.headers["Set-Cookie"])
        self.due = False
        self.assertNotIn("Set-Cookie", self.post("admin_renew", handle=HANDLE).headers)
        self.healthy = False
        self.assertNotIn("Set-Cookie", self.post("admin_renew", handle=HANDLE).headers)
        self.assertEqual(self.post("admin_renew", handle=HANDLE, headers={"Origin": "https://evil.example"}).status_code, 403)
        self.assertEqual(self.post("admin_renew", handle=HANDLE, payload={"refresh_handle": SUCCESSOR}).status_code, 400)

    def test_renew_rejects_invalid_backend_lifetime_or_same_handle(self):
        self.client.call.side_effect = None
        for handle, age in [(SUCCESSOR, True), (SUCCESSOR, 0), (SUCCESSOR, cookie.COOKIE_MAX_AGE + 1),
                            (HANDLE, cookie.COOKIE_MAX_AGE), ("invalid", 30)]:
            self.client.call.return_value = {"ok": True, "renewed": True, "refreshHandle": handle, "cookieMaxAge": age}
            result = self.post("admin_renew", handle=HANDLE)
            self.assertEqual(result.status_code, 503)
            self.assertNotIn("Set-Cookie", result.headers)

    def test_no_cookie_endpoint_when_flag_disabled(self):
        with patch.dict(os.environ, {"ADMIN_GRAPH_SESSION_ENABLED": "false"}):
            self.assertEqual(self.post("admin_login", payload={"password": "fixture"}).status_code, 503)
            self.client.call.assert_not_called()


class TransportTests(unittest.TestCase):
    @patch.dict(os.environ, ENV, clear=False)
    def test_mutation_and_new_auth_never_retry_post_or_follow_307(self):
        for action in ("transfer_record", "start_admin_graph_session", "refresh_admin_graph_session", "renew_admin_graph_session", "logout_admin_graph_session"):
            for response in (requests.Timeout(), Mock(status_code=307, headers={"Location": "https://script.googleusercontent.com/fixture"})):
                with self.subTest(action=action):
                    http = Mock()
                    if isinstance(response, Exception):
                        http.post.side_effect = response
                    else:
                        http.post.return_value = response
                    with self.assertRaises(backend.ApiProblem):
                        backend.AppsScriptClient(http).call(action)
                    http.post.assert_called_once()
                    self.assertFalse(http.post.call_args.kwargs["allow_redirects"])
                    http.get.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    def test_protected_url_must_be_google_exec(self):
        for url in ("https://evil.example", "https://user@script.google.com/macros/s/fixture/exec",
                    "https://script.google.com/macros/s/fixture/exec?x=y"):
            with patch.dict(os.environ, {"APPS_SCRIPT_WEBAPP_URL": url}):
                http = Mock()
                with self.assertRaises(backend.ApiProblem):
                    backend.AppsScriptClient(http).call("refresh_admin_graph_session")
                http.post.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    def test_contentservice_get_retry_does_not_repost_mutation(self):
        http = Mock()
        http.post.return_value = Mock(status_code=302, headers={"Location": "https://script.googleusercontent.com/macros/echo?fixture=1"})
        http.get.side_effect = [Mock(ok=False, status_code=502, headers={}),
            Mock(ok=True, status_code=200, headers={"Content-Type": "application/json"}, **{"json.return_value": {"ok": True}})]
        with patch.object(backend.time, "sleep"):
            self.assertTrue(backend.AppsScriptClient(http).call("transfer_record", admin_session=ACCESS)["ok"])
        http.post.assert_called_once()
        self.assertEqual(http.get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
