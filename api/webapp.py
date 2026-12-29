"""Same-origin proxy for Dashboard -> Apps Script calls.

The proxy removes browser CORS/redirect exposure and injects APPS_SCRIPT_TOKEN
on the server.  Apps Script remains the authority for its own admin session.
"""

from __future__ import annotations

import sys
from pathlib import Path
from http import HTTPStatus
from typing import Any

# Vercel có thể load api/webapp.py như một serverless module từ repository root.
# Bảo đảm thư mục api/ luôn nằm trong sys.path để import sibling module ổn định
# cả khi chạy local lẫn trên Vercel.
API_DIR = Path(__file__).resolve().parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from _planner_backend import (
    ADMIN_ACTIONS,
    SERVICE_ONLY_ACTIONS,
    ApiProblem,
    AppsScriptClient,
    JsonApiHandler,
    clean_text,
    correlation_id,
    error_payload,
)
from _admin_cookie import (
    BROWSER_AUTH_ACTIONS, INTERNAL_AUTH_ACTIONS, PUBLIC_READ_ACTIONS,
    cookie_action, cookie_mode, reject_credential_fields,
)


class handler(JsonApiHandler):
    def do_POST(self) -> None:
        request_id = correlation_id()
        try:
            request = self.read_json()
            action = clean_text(request.get("action"))
            if not action:
                raise ApiProblem(HTTPStatus.BAD_REQUEST, "INVALID_ACTION", "Thiếu action.")
            # Service actions are never browser-reachable. An admin may, however,
            # ask Apps Script to create its already-signed, short-lived Planner
            # envelope; Apps Script remains the authority for that admin session.
            if action in SERVICE_ONLY_ACTIONS:
                raise ApiProblem(HTTPStatus.FORBIDDEN, "ACTION_NOT_ALLOWED", "Action này không được gọi từ trình duyệt.")

            # GD01.3 internal credential responses must not be forwarded to JS.
            # GD01.4 will add dedicated cookie-aware routes, not unblocking this pass-through.
            if action in INTERNAL_AUTH_ACTIONS:
                raise ApiProblem(HTTPStatus.FORBIDDEN, "ACTION_NOT_ALLOWED", "Action này không được gọi từ trình duyệt.")

            payload = request.get("payload") or {}
            if not isinstance(payload, dict):
                raise ApiProblem(HTTPStatus.BAD_REQUEST, "INVALID_PAYLOAD", "payload phải là JSON object.")
            if cookie_mode():
                if action == "verify_admin":
                    raise ApiProblem(HTTPStatus.CONFLICT, "ADMIN_CLIENT_UPGRADE_REQUIRED", "Vui lòng tải lại Dashboard.")
                if action == "request_planner_sync_envelope":
                    raise ApiProblem(HTTPStatus.FORBIDDEN, "ACTION_NOT_ALLOWED", "Sử dụng hàng đợi đồng bộ Planner.")
                if action in BROWSER_AUTH_ACTIONS or action in ADMIN_ACTIONS:
                    status, result, cookie = cookie_action(AppsScriptClient(), self.headers, action, request, payload)
                    result["correlationId"] = request_id
                    if cookie is not None:
                        self.send_json(status, result, set_cookie=cookie)
                    else:
                        self.send_json(status, result)
                    return
                # No new or unclassified write action can bypass cookie auth.
                if action not in PUBLIC_READ_ACTIONS:
                    raise ApiProblem(HTTPStatus.FORBIDDEN, "ACTION_NOT_ALLOWED", "Action chưa được hỗ trợ.")
                reject_credential_fields(request)
            elif action in BROWSER_AUTH_ACTIONS:
                raise ApiProblem(HTTPStatus.SERVICE_UNAVAILABLE, "ADMIN_GRAPH_SESSION_DISABLED", "Chưa bật cơ chế phiên quản trị mới.")
            admin_session = clean_text(request.get("admin_session"))
            if action in ADMIN_ACTIONS and not admin_session:
                raise ApiProblem(HTTPStatus.UNAUTHORIZED, "ADMIN_SESSION_REQUIRED", "Vui lòng đăng nhập quản trị viên.")

            result = AppsScriptClient().call(action, payload, admin_session=admin_session)
            if isinstance(result, dict) and "correlationId" not in result:
                result["correlationId"] = request_id
            self.send_json(HTTPStatus.OK, result)
        except Exception as exc:
            status, payload = error_payload(exc, request_id)
            self.send_json(status, payload)
