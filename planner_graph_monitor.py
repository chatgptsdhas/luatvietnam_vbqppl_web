"""Read-only Planner session probe and state transitions for the Windows monitor."""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import requests
from dotenv import load_dotenv

from local_runtime_files import FileBusyError, lock_runtime_file, replace_runtime_json
from planner_sync_security import sign_request

PROJECT_DIR = Path(__file__).resolve().parent
PROBE_PATH = "/graph-session-status"
GRAPH_MESSAGES = {
    "HEALTHY": "Máy chủ đã đọc được Microsoft Planner bằng phiên hiện hành.",
    "SESSION_EXPIRED": "Phiên Microsoft Graph cần đăng nhập lại. Người vận hành chạy recover_planner_sync_server.ps1 trong console Windows.",
    "PERMISSION_DENIED": "Phiên Microsoft Graph không có quyền đọc plan Planner đích.",
    "NETWORK_ERROR": "Máy chủ không kết nối được dịch vụ xác thực hoặc Microsoft Graph.",
    "GRAPH_NO_RESPONSE": "Microsoft Graph không phản hồi trong thời gian chờ.",
    "RATE_LIMITED": "Microsoft Graph đang giới hạn tần suất truy cập.",
    "GRAPH_SERVER_ERROR": "Dịch vụ Microsoft Graph hoặc xác thực Microsoft đang gặp lỗi.",
    "PLAN_UNAVAILABLE": "Không xác minh được plan Planner đích trên Microsoft Graph.",
    "AUTH_PROVIDER_ERROR": "Không đọc được bộ lưu phiên hoặc cơ chế xác thực Microsoft Graph.",
}
MESSAGES = {
    **GRAPH_MESSAGES,
    "LOCAL_SERVER_DOWN": "Planner Sync Server không phản hồi HTTP. Kiểm tra log khởi động; nếu cần đăng nhập, dùng recover_planner_sync_server.ps1.",
    "LOCAL_PROBE_UNAVAILABLE": "Planner Sync Server chưa sẵn sàng cho phép kiểm tra phiên.",
    "LOCAL_PROBE_ERROR": "Planner Sync Server gặp lỗi khi kiểm tra phiên Microsoft Graph.",
    "LOCAL_PROBE_TIMEOUT": "Planner Sync Server còn hoạt động nhưng phép kiểm tra Graph không phản hồi kịp.",
}


def graph_http_failure(status_code: int) -> str | None:
    if status_code >= 500:
        return "GRAPH_SERVER_ERROR"
    return {401: "SESSION_EXPIRED", 403: "PERMISSION_DENIED", 429: "RATE_LIMITED"}.get(status_code)


def verify_interactive_graph(token: str, *, account: str = "") -> None:
    from get_token_browser import GraphTokenError, RUN_AS_EMAIL

    plan_id = os.getenv("PLANNER_PLAN_ID", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", plan_id):
        raise GraphTokenError("PLAN_UNAVAILABLE")
    try:
        response = requests.get(
            "https://graph.microsoft.com/v1.0/me?$select=mail,userPrincipalName",
            headers={"Authorization": "Bearer " + token}, timeout=(5, 10), allow_redirects=False,
        )
    except requests.Timeout:
        raise GraphTokenError("GRAPH_NO_RESPONSE") from None
    except requests.RequestException:
        raise GraphTokenError("NETWORK_ERROR") from None
    if response.status_code != 200:
        raise GraphTokenError(graph_http_failure(response.status_code) or "AUTH_PROVIDER_ERROR")
    try:
        identity = response.json()
    except ValueError:
        raise GraphTokenError("AUTH_PROVIDER_ERROR") from None
    if not isinstance(identity, dict) or (account or RUN_AS_EMAIL).strip().casefold() not in {
        str(identity.get(field) or "").strip().casefold() for field in ("mail", "userPrincipalName")
    }:
        raise GraphTokenError("AUTH_PROVIDER_ERROR")
    status = read_plan(token, plan_id)
    if status != "HEALTHY":
        raise GraphTokenError(status)


def probe_graph(*, interactive: bool = False) -> str:
    from get_token_browser import GraphTokenError, get_token, invalidate_cached_token

    plan_id = os.getenv("PLANNER_PLAN_ID", "").strip()
    if not re.fullmatch(r"[A-Za-z0-9_-]+", plan_id):
        return "PLAN_UNAVAILABLE"

    try:
        if interactive:
            get_token(headless=False, lock_timeout=0, force_login=True, validate=verify_interactive_graph)
            return "HEALTHY"
        token = get_token(headless=True, lock_timeout=0)
    except GraphTokenError as exc:
        if exc.status in GRAPH_MESSAGES or exc.status == "SESSION_BUSY":
            return exc.status
        return "AUTH_PROVIDER_ERROR"

    status = read_plan(token, plan_id)
    if status == "SESSION_EXPIRED":
        invalidate_cached_token(token)
    return status


def read_plan(token: str, plan_id: str) -> str:
    try:
        result = requests.get(
            f"https://graph.microsoft.com/v1.0/planner/plans/{plan_id}",
            headers={"Authorization": "Bearer " + token}, timeout=(5, 10), allow_redirects=False,
        )
    except requests.Timeout:
        return "GRAPH_NO_RESPONSE"
    except requests.RequestException:
        return "NETWORK_ERROR"
    if result.status_code != 200:
        return graph_http_failure(result.status_code) or "PLAN_UNAVAILABLE"
    try:
        data = result.json()
    except ValueError:
        return "PLAN_UNAVAILABLE"
    return "HEALTHY" if isinstance(data, dict) and data.get("id") == plan_id else "PLAN_UNAVAILABLE"


def probe_local(port: int, secret: str) -> str:
    base = f"http://127.0.0.1:{port}"
    with requests.Session() as http:
        http.trust_env = False
        try:
            result = http.get(base + "/health", timeout=5, allow_redirects=False)
            health = result.json()
            if (result.status_code != 200 or not isinstance(health, dict)
                    or health.get("ok") is not True or health.get("service") != "planner_sync_server"):
                return "LOCAL_SERVER_DOWN"
        except (requests.RequestException, ValueError):
            return "LOCAL_SERVER_DOWN"

        if not secret:
            return "LOCAL_PROBE_UNAVAILABLE"
        body = b"{}"
        stamp = str(int(time.time()))
        request_id = uuid.uuid4().hex
        try:
            result = http.post(
                base + PROBE_PATH, data=body, timeout=(5, 65), allow_redirects=False,
                headers={"Content-Type": "application/json", "X-P0-Timestamp": stamp,
                         "X-P0-Request-Id": request_id,
                         "X-P0-Signature": sign_request(stamp, request_id, PROBE_PATH, body, secret)},
            )
            if result.status_code >= 500:
                return "LOCAL_PROBE_ERROR"
            if result.status_code != 200:
                return "LOCAL_PROBE_UNAVAILABLE"
            status = result.json()["status"]
            return status if status in GRAPH_MESSAGES or status == "SESSION_BUSY" else "LOCAL_PROBE_ERROR"
        except requests.Timeout:
            return "LOCAL_PROBE_TIMEOUT"
        except (requests.RequestException, ValueError, KeyError, TypeError):
            return "LOCAL_PROBE_ERROR"


def check(port: int, secret: str, state_file: Path, *, check_only: bool) -> dict:
    if check_only:
        return {"action": "check_only", "status": probe_local(port, secret)}
    with lock_runtime_file(state_file, timeout=0):
        status = probe_local(port, secret)
        if status == "SESSION_BUSY":
            return {"action": "skip", "status": status}
        try:
            state = json.loads(state_file.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {}
        if not isinstance(state, dict) or (state and state.get("status") not in MESSAGES):
            raise ValueError("Invalid monitor state")
        previous = state.get("status")
        if previous == status:
            return {"action": "unchanged", "status": status}
        # Claim the transition before submitting a toast to avoid duplicate delivery.
        replace_runtime_json(state_file, {"status": status, "changed_at": datetime.now(timezone.utc).isoformat()})
        if previous is None and status == "HEALTHY":
            return {"action": "initialized", "status": status}
        title = "VBQPPL | Đã khôi phục kết nối Planner" if status == "HEALTHY" else "VBQPPL | Cảnh báo Planner"
        return {"action": "notify", "status": status, "title": title, "body": MESSAGES[status]}


def main() -> int:
    load_dotenv(PROJECT_DIR / ".env")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-only", action="store_true", help="Do not change state or request a toast.")
    parser.add_argument("--state-file", type=Path, default=PROJECT_DIR / "logs" / "planner_graph_monitor_state.json")
    args = parser.parse_args()
    try:
        port = int(os.getenv("PLANNER_SYNC_SERVER_PORT", "8765"))
        if not 1 <= port <= 65535:
            raise ValueError("Invalid port")
        result = check(port, os.getenv("PLANNER_SYNC_SHARED_SECRET", ""), args.state_file, check_only=args.check_only)
    except FileBusyError:
        result = {"action": "skip", "status": "MONITOR_BUSY"}
    except (OSError, ValueError):
        print(json.dumps({"action": "error", "status": "MONITOR_CONFIGURATION_ERROR"}))
        return 1
    print(json.dumps(result, ensure_ascii=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
