"""Actual Chromium pages + shared HttpOnly cookie + actual Dashboard Web Locks.

All HTTPS traffic is intercepted. The proxy cookie adapter is real, Apps Script
is an in-memory fixture with deterministic prepare/confirm and revocation.
No credentials, requests or Planner mutations reach production.
"""
import asyncio
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

from playwright.async_api import async_playwright

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "api"))
from _admin_cookie import cookie_action, COOKIE_NAME, INTERNAL_AUTH_ACTIONS
from _planner_backend import ApiProblem, SERVICE_ONLY_ACTIONS
HTML = (ROOT / "Dashboard/index.html").read_text(encoding="utf-8")
CONFIG = json.loads((ROOT / "vercel.json").read_text(encoding="utf-8"))
CSP = next(h["value"] for r in CONFIG["headers"] for h in r["headers"] if h["key"] == "Content-Security-Policy")
ORIGIN = "https://dashboard.fixture.test"
OLD = "gr1." + "a" * 64
NEXT = "gr1." + "b" * 64
ACCESS = "fixture." + "c" * 64


class Backend:
    def __init__(self):
        self.current = None
        self.pending = None
        self.due = False
        self.healthy = True
        self.prepared = 0
        self.confirmed = 0
        self.writes = 0

    def call(self, action, payload, **kwargs):
        if action == "start_admin_graph_session":
            self.current, self.pending, self.due = OLD, None, False
            return {"ok": True, "refreshHandle": OLD, "adminSession": ACCESS}
        if action == "transfer_record":
            assert kwargs.get("admin_session") == ACCESS
            self.writes += 1
            return {"ok": True}
        handle = payload["refresh_handle"]
        valid = self.current is not None and handle in (self.current, self.pending)
        if action == "logout_admin_graph_session":
            if valid:
                self.current = self.pending = None
            return {"ok": True, "status": "SIGNED_OUT"}
        if not valid:
            return {"ok": False, "error": "ADMIN_GRAPH_REAUTH_REQUIRED"}
        if not self.healthy:
            return {"ok": False, "error": "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE"}
        if handle == self.pending:
            self.current, self.pending, self.due = handle, None, False
            self.confirmed += 1
        if action == "refresh_admin_graph_session":
            return {"ok": True, "adminSession": ACCESS, "renewalDue": self.due}
        assert action == "renew_admin_graph_session"
        if not self.due:
            return {"ok": True, "renewed": False}
        if self.pending is None:
            self.pending = NEXT
            self.prepared += 1
        return {"ok": True, "renewed": True, "refreshHandle": self.pending, "cookieMaxAge": 180 * 86400}


async def main():
    backend = Backend()
    actions = []
    errors = []
    state = {"delay": False, "drop": False}
    renew_entered = asyncio.Event()
    release_renew = asyncio.Event()
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(headless=True)
        context = await browser.new_context()

        async def route_request(route):
            url = route.request.url
            if url == ORIGIN + "/":
                await route.fulfill(status=200, content_type="text/html; charset=utf-8", body=HTML,
                                    headers={"Content-Security-Policy": CSP})
                return
            if url != ORIGIN + "/api/webapp":
                await route.abort()
                return
            body = route.request.post_data_json or {}
            action = body.get("action")
            actions.append(action)
            if action in INTERNAL_AUTH_ACTIONS or action in SERVICE_ONLY_ACTIONS or action == "request_planner_sync_envelope":
                await route.fulfill(status=403, json={"ok":False,"error":"ACTION_NOT_ALLOWED"})
                return
            if action not in {"admin_login","admin_logout","admin_renew","admin_session_status","transfer_record"}:
                await route.fulfill(status=200, json={"ok": True, "data": []})
                return
            headers = await route.request.all_headers()
            # Playwright normalizes HTTP header names; pass actual Origin,
            # Sec-Fetch-Site, and Cookie, and derive Host from the request URL.
            headers = {k.title():v for k,v in headers.items()}
            headers["Host"] = "dashboard.fixture.test"
            try:
                status, result, cookie = cookie_action(backend, headers, action, body, body.get("payload") or {})
            except ApiProblem as exc:
                status, result, cookie = exc.status, {"ok":False,"error":exc.code}, None
            if action == "admin_renew" and state["drop"]:
                state["drop"] = False
                await route.abort()
                return
            if action == "admin_renew" and state["delay"]:
                renew_entered.set()
                await asyncio.wait_for(release_renew.wait(), 15)
            headers_out = {"Cache-Control": "no-store"}
            if cookie:
                headers_out["Set-Cookie"] = cookie
            assert not any(secret in json.dumps(result) for secret in (OLD, NEXT, ACCESS))
            await route.fulfill(status=int(status), json=result, headers=headers_out)

        await context.route("**/*", route_request)
        a = await context.new_page()
        b = await context.new_page()
        for page in (a,b):
            page.on("pageerror", lambda e: errors.append(str(e)))
            await page.goto(ORIGIN + "/", wait_until="load")
            await page.wait_for_function("typeof refreshAdminUiStatus === 'function' && !!navigator.locks")
            await page.evaluate("refreshAdminUiStatus()")

        await a.evaluate("async () => { document.getElementById('adminPasswordInput').value='fixture'; await submitLogin(); }")
        await b.evaluate("refreshAdminUiStatus()")
        assert await a.evaluate("isAdminLoggedIn()")
        assert await b.evaluate("isAdminLoggedIn()")
        cookies = await context.cookies()
        c = next(x for x in cookies if x["name"] == COOKIE_NAME)
        assert c["httpOnly"] and c["secure"] and c["sameSite"] == "Strict"
        assert COOKIE_NAME not in await a.evaluate("document.cookie")

        # A committed prepare whose response is lost. Next independent status
        # call recovers the same successor, not a second generation.
        backend.due = True
        state["drop"] = True
        await a.evaluate("refreshAdminUiStatus()")
        assert backend.prepared == 1 and backend.confirmed == 0
        assert (await context.cookies())[0]["value"] == OLD
        await a.evaluate("refreshAdminUiStatus()")
        assert backend.prepared == 1 and backend.confirmed == 1
        assert (await context.cookies())[0]["value"] == NEXT

        # Reset disposable fixture to represent the next due generation.
        await a.evaluate("logoutAdmin()")
        await a.evaluate("async () => { document.getElementById('adminPasswordInput').value='fixture'; await submitLogin(); }")
        backend.due = True
        state["delay"] = True
        first = asyncio.create_task(a.evaluate("refreshAdminUiStatus()"))
        await asyncio.wait_for(renew_entered.wait(), 15)
        # A different real page queues logout behind the actual Web Lock held
        # by renewal. A second status request may also contend for the lock.
        before = actions.count("admin_logout")
        logout = asyncio.create_task(b.evaluate("logoutAdmin()"))
        await asyncio.sleep(.3)
        assert actions.count("admin_logout") == before, "Logout overlapped cookie-changing renewal"
        release_renew.set()
        await asyncio.wait_for(asyncio.gather(first, logout), 20)
        assert backend.current is None and backend.pending is None
        assert not any(x["name"] == COOKIE_NAME for x in await context.cookies())
        state["delay"] = False
        await a.evaluate("refreshAdminUiStatus()")
        assert not await a.evaluate("isAdminLoggedIn()")
        assert not await b.evaluate("isAdminLoggedIn()")
        # Old credential, even if injected into the disposable browser cookie
        # jar, cannot authorize a protected write after revocation.
        await context.add_cookies([{"name":COOKIE_NAME,"value":NEXT,"url":ORIGIN,
                                   "httpOnly":True,"secure":True,"sameSite":"Strict"}])
        denied = await a.evaluate("adminAuthRequest('transfer_record',{row_number:2})")
        assert denied["error"] == "ADMIN_GRAPH_REAUTH_REQUIRED"
        assert backend.writes == 0
        assert not errors, errors
        await browser.close()
        print("GD01 Chromium multi-tab cookie, lost ACK, Web Locks, logout and revocation: PASS")


if __name__ == "__main__":
    with patch.dict(os.environ, {"ADMIN_GRAPH_SESSION_ENABLED":"true",
                                "ADMIN_GRAPH_SESSION_ORIGIN":ORIGIN,
                                "BACKEND_ALLOWED_ORIGINS":ORIGIN}, clear=False):
        asyncio.run(main())
