"""GD01.4: cookie-aware same-origin adapter; Apps Script remains authoritative.

No service token, Microsoft credential, or signing secret on Vercel. The only
long-lived browser credential is an opaque HttpOnly host-only cookie.
"""
from __future__ import annotations

import json
import os
import re
from http import HTTPStatus
from urllib.parse import urlsplit

from _planner_backend import ADMIN_ACTIONS, ApiProblem, allowed_origins, env_value

COOKIE_NAME = "__Host-has_vbqppl_admin"
# Persistent cookie, capped by browsers. Backend validity remains tied to Graph.
COOKIE_MAX_AGE = 180 * 86400
BROWSER_AUTH_ACTIONS = {"admin_login", "admin_session_status", "admin_renew", "admin_logout"}
INTERNAL_AUTH_ACTIONS = {"start_admin_graph_session", "refresh_admin_graph_session", "renew_admin_graph_session", "logout_admin_graph_session"}
PUBLIC_READ_ACTIONS = {"get_pending_records", "get_irrelevant_records", "get_expired_records",
                       "get_transferred_records", "get_all_records", "get_incoming_documents"}

SAFE_ERRORS = {
    "ADMIN_LOGIN_FAILED": (401, "Sai mật khẩu hoặc tài khoản không hợp lệ."),
    "ADMIN_GRAPH_REAUTH_REQUIRED": (401, "Phiên quản trị đã kết thúc. Vui lòng đăng nhập lại."),
    "ADMIN_SESSION_REQUIRED": (401, "Cần đăng nhập quản trị viên hợp lệ."),
    "ADMIN_GRAPH_SESSION_LIMIT": (409, "Đã đạt giới hạn phiên. Vui lòng đăng xuất ở trình duyệt khác."),
    "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE": (503, "Chưa xác minh được phiên Microsoft Graph. Vui lòng kiểm tra lại."),
    "ADMIN_GRAPH_SESSION_DISABLED": (503, "Cơ chế phiên quản trị mới chưa được kích hoạt."),
    "ADMIN_CLIENT_UPGRADE_REQUIRED": (409, "Vui lòng tải lại Dashboard."),
    "ADMIN_SESSION_EXISTS": (409, "Trình duyệt đang có phiên. Vui lòng kiểm tra hoặc đăng xuất trước."),
    "APPS_SCRIPT_UNAVAILABLE": (502, "Chưa xác minh được kết quả từ backend. Vui lòng kiểm tra trước khi thao tác lại."),
}


def cookie_mode() -> bool:
    return os.getenv("ADMIN_GRAPH_SESSION_ENABLED", "").strip() == "true"


def require_cookie_origin(headers) -> None:
    # No wildcard, localhost fallback, missing Origin, or forwarded host trust.
    origin = env_value("ADMIN_GRAPH_SESSION_ORIGIN")
    try:
        url = urlsplit(origin)
        valid = (url.scheme == "https" and url.hostname and url.port in (None, 443)
                 and url.username is None and url.password is None and not url.path
                 and not url.query and not url.fragment
                 and origin == "https://" + url.hostname)
    except ValueError:
        valid = False
    if not valid or origin not in allowed_origins():
        raise ApiProblem(503, "BACKEND_NOT_CONFIGURED", "Cấu hình origin quản trị chưa hợp lệ.")
    if (headers.get("Origin") != origin or headers.get("Host", "").lower() != url.hostname
            or headers.get("Sec-Fetch-Site", "same-origin") != "same-origin"):
        raise ApiProblem(403, "ORIGIN_NOT_ALLOWED", "Yêu cầu quản trị phải cùng origin.")


def valid_handle(value):
    return isinstance(value, str) and re.fullmatch(r"gr1\.[a-f0-9]{64}", value) is not None


def valid_access(value):
    return isinstance(value, str) and len(value) <= 1024 and re.fullmatch(r"[A-Za-z0-9_-]+\.[a-f0-9]{64}", value) is not None


def read_cookie(headers):
    # Reject duplicate names and malformed bearer values instead of choosing
    # one arbitrarily (cookie tossing/ambiguous parsing).
    values = []
    raw_headers = headers.get_all("Cookie", []) if hasattr(headers, "get_all") else [headers.get("Cookie", "")]
    for raw in raw_headers:
        if len(raw) > 16384:
            raise ApiProblem(400, "INVALID_COOKIE", "Cookie không hợp lệ.")
        for part in raw.split(";"):
            name, sep, value = part.strip().partition("=")
            if name.strip() == COOKIE_NAME:
                values.append(value if sep else "")
    if not values:
        return None
    if len(values) != 1 or not valid_handle(values[0]):
        raise ApiProblem(400, "INVALID_COOKIE", "Cookie quản trị không hợp lệ. Vui lòng xóa cookie của trang.")
    return values[0]


def cookie_header(value=None, *, max_age=COOKIE_MAX_AGE):
    if value is not None and (not valid_handle(value) or type(max_age) is not int or not 0 < max_age <= COOKIE_MAX_AGE):
        raise ValueError("Invalid cookie credential")
    return (f"{COOKIE_NAME}={value or ''}; Path=/; Max-Age={max_age if value else 0}; "
            "Secure; HttpOnly; SameSite=Strict")


def auth_failure(result):
    code = result.get("error") if isinstance(result, dict) and result.get("ok") is False else None
    if not isinstance(code, str) or code not in SAFE_ERRORS:
        code = "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE"
    status, message = SAFE_ERRORS[code]
    response = {"ok": False, "error": code, "message": message}
    if code == "ADMIN_GRAPH_REAUTH_REQUIRED":
        response["status"] = "REAUTH_REQUIRED"
    elif status >= 500 or code == "ADMIN_SESSION_EXISTS":
        response["status"] = "TEMPORARILY_UNAVAILABLE"
    # Status must never change the cookie: a late response from one tab must
    # not erase a newly issued credential in a different tab.
    return status, response, None


def signed_out():
    return 200, {"ok": True, "status": "SIGNED_OUT"}, None


def active():
    return 200, {"ok": True, "status": "ACTIVE"}, None


def reject_credential_fields(request, *, login=False):
    # No caller-supplied credential overrides, even nested in payload/options.
    # The password field is accepted only by the dedicated login route below.
    forbidden = {"adminsession", "adminsessiontoken", "refreshhandle", "adminrefreshhandle",
                 "accesstoken", "refreshtoken", "servicetoken", "cookie", "authorization",
                 "adminaccess", "accesscredential", "password"}
    stack = [(request, ())]
    while stack:
        item, path = stack.pop()
        if isinstance(item, dict):
            for key, value in item.items():
                name = re.sub(r"[^a-z0-9]", "", str(key).lower())
                location = path + (key,)
                if name in forbidden and not (login and location == ("payload", "password")):
                    raise ApiProblem(400, "INVALID_REQUEST", "Không gửi thông tin phiên trong request body.")
                if isinstance(value, (dict, list)):
                    stack.append((value, location))
        elif isinstance(item, list):
            stack.extend((x, path + (i,)) for i, x in enumerate(item) if isinstance(x, (dict, list)))


def cookie_action(client, headers, action, request, payload):
    """Return status, safe JSON, optional Set-Cookie. No generic auth forwarding."""
    require_cookie_origin(headers)
    reject_credential_fields(request, login=action == "admin_login")
    handle = read_cookie(headers)
    if action == "admin_login":
        if set(payload) != {"password"} or not isinstance(payload["password"], str) or not 0 < len(payload["password"]) <= 1024:
            raise ApiProblem(400, "INVALID_REQUEST", "Mật khẩu không hợp lệ.")
        if handle:
            previous = client.call("refresh_admin_graph_session", {"refresh_handle": handle})
            if previous.get("ok") is True:
                return auth_failure({"ok": False, "error": "ADMIN_SESSION_EXISTS"})
            # Outage or malformed backend response is not confirmed expiry.
            if previous.get("ok") is not False or previous.get("error") != "ADMIN_GRAPH_REAUTH_REQUIRED":
                return auth_failure(previous)
        result = client.call("start_admin_graph_session", {"password": payload["password"]})
        if result.get("ok") is not True:
            return auth_failure(result)
        new_handle = result.get("refreshHandle")
        if not valid_handle(new_handle) or not valid_access(result.get("adminSession")):
            return auth_failure(None)
        return 200, {"ok": True, "status": "ACTIVE"}, cookie_header(new_handle)

    if action in {"admin_session_status", "admin_renew", "admin_logout"} and payload:
        raise ApiProblem(400, "INVALID_REQUEST", "Payload không hợp lệ.")
    if not handle:
        if action in {"admin_session_status", "admin_logout"}:
            return signed_out()
        return auth_failure({"ok": False, "error": "ADMIN_GRAPH_REAUTH_REQUIRED"})

    if action == "admin_logout":
        result = client.call("logout_admin_graph_session", {"refresh_handle": handle})
        if result.get("ok") is True and result.get("status") == "SIGNED_OUT":
            return 200, {"ok": True, "status": "SIGNED_OUT"}, cookie_header()
        # Never clear the only revocation credential on ambiguous logout.
        return auth_failure(result if result.get("ok") is False else None)

    if action == "admin_renew":
        result = client.call("renew_admin_graph_session", {"refresh_handle": handle})
        if result.get("ok") is not True:
            return auth_failure(result)
        if result.get("renewed") is False and set(result) <= {"ok", "renewed", "correlationId"}:
            return 200, {"ok": True, "status": "ACTIVE", "renewed": False}, None
        successor = result.get("refreshHandle")
        max_age = result.get("cookieMaxAge")
        if (result.get("renewed") is not True or not valid_handle(successor) or successor == handle
                or type(max_age) is not int or not 0 < max_age <= COOKIE_MAX_AGE):
            return auth_failure(None)
        return 200, {"ok": True, "status": "ACTIVE", "renewed": True}, cookie_header(successor, max_age=max_age)

    refreshed = client.call("refresh_admin_graph_session", {"refresh_handle": handle})
    if refreshed.get("ok") is not True:
        return auth_failure(refreshed)
    access = refreshed.get("adminSession")
    if not valid_access(access) or "refreshHandle" in refreshed:
        return auth_failure(None)
    if action in {"admin_session_status", "validate_admin_session"}:
        # Status can confirm a delivered successor but never changes cookies.
        due = refreshed.get("renewalDue")
        if type(due) is not bool:
            return auth_failure(None)
        return 200, {"ok": True, "status": "ACTIVE", "renewalDue": due}, None

    # Exactly one protected POST, after a fresh server-side access issuance.
    result = client.call(action, payload, admin_session=access)
    if result.get("ok") is False and result.get("error") in {
        "ADMIN_GRAPH_REAUTH_REQUIRED", "ADMIN_GRAPH_TEMPORARILY_UNAVAILABLE",
        "ADMIN_SESSION_REQUIRED", "ADMIN_GRAPH_SESSION_DISABLED"
    }:
        # A rejected short token is not evidence that the refresh handle expired.
        if result.get("error") == "ADMIN_SESSION_REQUIRED":
            return auth_failure(None)
        return auth_failure(result)
    # Defensive check: do not pass back a credential-bearing result even on an
    # unexpected backend response. Ordinary document/queue receipts unchanged.
    raw = json.dumps(result, ensure_ascii=True)
    if handle in raw or access in raw:
        return auth_failure(None)
    try:
        reject_credential_fields(result)
    except ApiProblem:
        return auth_failure(None)
    return HTTPStatus.OK, result, None
