"""
Lấy Microsoft Graph access token từ Graph Explorer (Playwright).
Thay thế MSAL Python khi tenant chặn OAuth flows.

Lần đầu: mở browser, đăng nhập legal@has.edu.vn, lưu session.
Lần sau: dùng session đã lưu, tự silent-refresh qua MSAL.js — không cần đăng nhập lại.

Yêu cầu: Graph Explorer phải được cấp quyền Tasks.ReadWrite, Group.Read.All
(Modify permissions → thêm scope → Accept).

    python get_token_browser.py
"""

import base64
from inspect import signature
import json
import os
import re
import sys
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import load_dotenv
from local_runtime_files import FileBusyError, lock_runtime_file, replace_runtime_json


def _setup_utf8() -> None:
    for s in ("stdout", "stderr"):
        stream = getattr(sys, s, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


_setup_utf8()
from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeoutError
from playwright.sync_api import sync_playwright

load_dotenv()

GRAPH_EXPLORER_URL = "https://developer.microsoft.com/en-us/graph/graph-explorer"
# Fixed, read-only query for the opt-in desktop restoration path.
GRAPH_EXPLORER_ME_URL = (
    GRAPH_EXPLORER_URL + "?request=me&method=GET&version=v1.0"
    "&GraphUrl=https%3A%2F%2Fgraph.microsoft.com"
)
HEADED_RESTORE_WAIT_SECONDS = 35
BROWSER_SESSION_PATH = Path(os.getenv("BROWSER_SESSION_PATH", "config/browser_session.json"))
RUN_AS_EMAIL = os.getenv("PLANNER_RUN_AS_EMAIL", "legal@has.edu.vn")
BROWSER_HEADLESS = os.getenv("BROWSER_HEADLESS", "true").strip().lower() not in {"0", "false", "no", "off"}
MIN_TOKEN_LIFETIME_SECONDS = 300
INTERACTIVE_LOGIN_TIMEOUT_SECONDS = 600
GRAPH_AUDIENCES = {"https://graph.microsoft.com", "00000003-0000-0000-c000-000000000000"}
_token_cache: dict[Path, tuple[tuple[int, int, int], str]] = {}
_cache_lock = threading.Lock()


class GraphTokenError(RuntimeError):
    def __init__(self, status: str):
        self.status = status
        super().__init__(status)


class GraphSessionExpired(GraphTokenError):
    def __init__(self):
        super().__init__("SESSION_EXPIRED")


def _get_session_path(login_hint: str) -> Path:
    if not login_hint or login_hint.lower().strip() == RUN_AS_EMAIL.lower().strip():
        return BROWSER_SESSION_PATH
    safe_name = login_hint.strip().replace("@", "_at_").replace(".", "_")
    return BROWSER_SESSION_PATH.parent / f"browser_session_{safe_name}.json"


def _is_valid_jwt(token: str) -> bool:
    """JWT hợp lệ bắt đầu bằng 'eyJ' và có ít nhất 2 dấu chấm."""
    return bool(token) and token.startswith("eyJ") and token.count(".") >= 2


def _decode_jwt_payload(token: str) -> dict:
    if not _is_valid_jwt(token):
        return {}
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        decoded = base64.urlsafe_b64decode(payload.encode("ascii"))
        payload = json.loads(decoded.decode("utf-8"))
        return payload if isinstance(payload, dict) else {}
    except Exception:
        return {}


def _get_jwt_exp(token: str) -> int:
    payload = _decode_jwt_payload(token)
    try:
        return int(payload.get("exp") or 0)
    except (TypeError, ValueError):
        return 0


def _token_has_min_lifetime(token: str) -> bool:
    exp = _get_jwt_exp(token)
    return bool(exp and exp - int(time.time()) > MIN_TOKEN_LIFETIME_SECONDS)


def _read_token_from_localstorage(page) -> str:
    """Đọc access token JWT chưa hết hạn từ MSAL.js cache trong localStorage."""
    return page.evaluate(
        """
        () => {
            const now = Math.floor(Date.now() / 1000);
            for (const k of Object.keys(localStorage)) {
                if (!k.toLowerCase().includes('accesstoken')) continue;
                try {
                    const v = JSON.parse(localStorage.getItem(k));
                    if (!v || v.credentialType !== 'AccessToken') continue;
                    const secret = v.secret || '';
                    // Chỉ lấy JWT hợp lệ (bắt đầu bằng eyJ)
                    if (!secret.startsWith('eyJ')) continue;
                    const exp = parseInt(v.expiresOn || v.extendedExpiresOn || '0', 10);
                    if (exp && exp - now <= 300) continue;
                    return secret;
                } catch {}
            }
            return null;
        }
    """
    ) or ""


def _session_revision(path: Path) -> tuple[int, int, int] | None:
    try:
        stat = path.stat()
    except FileNotFoundError:
        return None
    return stat.st_mtime_ns, stat.st_size, stat.st_ino


def _cached_token(path: Path) -> str:
    with _cache_lock:
        entry = _token_cache.get(path)
        if entry and entry[0] == _session_revision(path) and _token_has_min_lifetime(entry[1]):
            return entry[1]
        _token_cache.pop(path, None)
    return ""


def invalidate_cached_token(token: str, login_hint: str = "") -> None:
    path = _get_session_path(login_hint).resolve()
    with _cache_lock:
        entry = _token_cache.get(path)
        if entry and entry[1] == token:
            _token_cache.pop(path, None)


def _browser_http_error(status: int) -> str:
    if status == 403:
        return "PERMISSION_DENIED"
    if status == 429:
        return "RATE_LIMITED"
    if status >= 500:
        return "GRAPH_SERVER_ERROR"
    return ""


def _provider_auth_error(response) -> str:
    """Structured Entra evidence only. Generic interaction/consent, a SPA
    refresh-token lifetime failure, and missing tokens do not prove lost SSO."""
    http_error = _browser_http_error(response.status)
    if http_error:
        return http_error
    if response.status not in (400, 401):
        return ""
    try:
        data = response.json()
    except (ValueError, PlaywrightError):
        return "AUTH_UNVERIFIED"
    if not isinstance(data, dict):
        return "AUTH_UNVERIFIED"
    codes = data.get("error_codes")
    codes = {c for c in codes if type(c) is int} if isinstance(codes, list) else set()
    if data.get("error") == "login_required" and 50058 in codes:
        return "SESSION_EXPIRED"
    if data.get("error") == "invalid_grant" and codes.intersection({50055, 50173, 70043}):
        return "SESSION_EXPIRED"
    return "AUTH_UNVERIFIED"


def _explicit_microsoft_signin(page) -> bool:
    try:
        url = urlsplit(page.url)
        if url.scheme != "https" or url.hostname != "login.microsoftonline.com":
            return False
        return any(page.locator(selector).first.is_visible() for selector in (
            'input[name="loginfmt"]', 'input[name="passwd"]'
        ))
    except (TypeError, ValueError, PlaywrightError):
        return False


def _await_verified_token(page, captured: list[str], validate, deadline: float) -> str:
    checked: set[str] = set()
    rejected = None
    while time.monotonic() < deadline:
        for token in captured:
            if time.monotonic() >= deadline:
                break
            if token in checked:
                continue
            checked.add(token)
            try:
                validate(token)
            except GraphTokenError as exc:
                rejected = exc
            else:
                return token
        remaining = deadline - time.monotonic()
        if remaining > 0:
            page.wait_for_timeout(min(1000, max(1, int(remaining * 1000))))
    if rejected is not None:
        raise rejected
    return ""


def _automatic_browser_mode(login_hint: str) -> str:
    """Opt in for the primary Planner account only; other accounts stay headless."""
    if login_hint and login_hint.strip().casefold() != RUN_AS_EMAIL.strip().casefold():
        return "headless"
    mode = os.getenv("PLANNER_GRAPH_AUTO_BROWSER_MODE", "headless").strip().lower()
    if mode not in {"headless", "headed_auto"}:
        raise GraphTokenError("AUTH_PROVIDER_ERROR")
    return mode


def _verify_automatic_restore(token: str) -> None:
    from planner_graph_monitor import verify_interactive_graph

    try:
        verify_interactive_graph(token)
    except GraphTokenError as exc:
        # A rejected access token is not evidence of a lost Microsoft SSO session.
        if exc.status == "SESSION_EXPIRED":
            raise GraphTokenError("AUTH_UNVERIFIED") from None
        raise


def _trigger_read_only_query(page, deadline: float) -> None:
    """Allow the restored account to initialize, then run the fixed GET /me."""
    def on_explorer():
        url = urlsplit(page.url)
        return url.scheme == "https" and url.netloc.lower() == "developer.microsoft.com"

    if not on_explorer() or time.monotonic() >= deadline:
        return
    page.wait_for_timeout(max(1, min(5000, int((deadline - time.monotonic()) * 1000))))
    if not on_explorer() or time.monotonic() >= deadline:
        return
    try:
        page.get_by_role("button", name=re.compile("^Run query$", re.I)).click(
            timeout=max(1, min(10000, int((deadline - time.monotonic()) * 1000)))
        )
    except PlaywrightTimeoutError:
        # UI change or slow startup is unverified, never an expiry signal.
        pass


def _refresh_in_browser(state: dict | None, *, headless: bool, display_account: str,
                        validate=None, rejected_token: str = "",
                        automatic_headed: bool = False) -> tuple[str, dict]:
    # "headless" denotes the existing unattended auth contract. The opt-in mode
    # may show a browser, but is NOT the attended login path (no fresh login,
    # no credential input, no session replacement/epoch rotation).
    if automatic_headed and (not headless or state is None or validate is None):
        raise GraphTokenError("AUTH_UNVERIFIED")
    captured: list[str] = []
    auth_problem = ""
    navigation_failed = False

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=headless and not automatic_headed)
        try:
            options = {"service_workers": "block"} if automatic_headed else {}
            context = browser.new_context(storage_state=state, **options)
            page = context.new_page()
            interactive_deadline = time.monotonic() + INTERACTIVE_LOGIN_TIMEOUT_SECONDS
            restore_deadline = time.monotonic() + HEADED_RESTORE_WAIT_SECONDS

            def offer(token):
                if (isinstance(token, str) and token != rejected_token
                        and token not in captured and _token_has_min_lifetime(token)):
                    if automatic_headed and str(_decode_jwt_payload(token).get("aud")).rstrip("/") not in GRAPH_AUDIENCES:
                        return
                    captured.append(token)

            def on_request(request):
                url = urlsplit(request.url)
                if ((headless and not automatic_headed) or request.method == "GET") and url.scheme == "https" and url.netloc.lower() == "graph.microsoft.com":
                    try:
                        auth = ((request.header_value("authorization") or "") if automatic_headed
                                else request.headers.get("authorization", ""))
                    except PlaywrightError:
                        return
                    if auth.startswith("Bearer "):
                        offer(auth[7:])

            def on_token_request_finished(request):
                url = urlsplit(request.url)
                if (request.method != "POST" or url.scheme != "https"
                        or url.hostname != "login.microsoftonline.com" or not url.path.endswith("/token")):
                    return
                try:
                    response = request.response()
                    if not response or response.status != 200:
                        return
                    payload = response.json()
                except (ValueError, PlaywrightError):
                    return
                token = payload.get("access_token") if isinstance(payload, dict) else None
                if isinstance(token, str) and str(_decode_jwt_payload(token).get("aud")).rstrip("/") in GRAPH_AUDIENCES:
                    offer(token)

            def on_auth_response(response):
                nonlocal auth_problem
                url = urlsplit(response.url)
                if (url.scheme == "https" and url.netloc.lower() == "login.microsoftonline.com"
                        and url.path.endswith("/token")):
                    problem = _provider_auth_error(response)
                    # Temporary service errors take precedence over an earlier
                    # auth challenge until a usable token is captured.
                    if problem and (
                        not auth_problem or problem not in {"SESSION_EXPIRED", "AUTH_UNVERIFIED"}
                        or (problem == "SESSION_EXPIRED" and auth_problem == "AUTH_UNVERIFIED")
                    ):
                        auth_problem = problem

            def on_auth_request_failed(request):
                nonlocal auth_problem
                url = urlsplit(request.url)
                if (url.scheme == "https" and url.netloc.lower() == "login.microsoftonline.com"
                        and url.path.endswith("/token") and request.failure != "net::ERR_ABORTED"):
                    auth_problem = "NETWORK_ERROR"

            context.on("request", on_request)
            context.on("response", on_auth_response)
            context.on("requestfailed", on_auth_request_failed)
            context.on("requestfinished", on_token_request_finished)
            if not headless or automatic_headed:
                context.route("https://graph.microsoft.com/**", lambda route: (
                    route.continue_() if route.request.method in {"GET", "OPTIONS"} else route.abort()))
            if not headless:
                print(f"Đăng nhập Graph Explorer bằng {display_account} và hoàn tất MFA nếu được yêu cầu; hệ thống tự kiểm tra Graph.")
            try:
                response = page.goto(
                    GRAPH_EXPLORER_ME_URL if automatic_headed else GRAPH_EXPLORER_URL,
                    wait_until="networkidle" if headless and not automatic_headed else "domcontentloaded",
                    timeout=20000 if automatic_headed else 30000,
                )
                if response and response.status >= 400:
                    raise GraphTokenError(_browser_http_error(response.status) or "AUTH_PROVIDER_ERROR")
            except PlaywrightTimeoutError:
                # Graph Explorer can keep telemetry requests open after loading.
                # A timeout before navigation commits does not prove session expiry.
                navigation_failed = page.url == "about:blank"
            except PlaywrightError as exc:
                if "net::ERR_" in str(exc):
                    raise GraphTokenError("NETWORK_ERROR") from None
                raise

            if automatic_headed:
                if not captured:
                    _trigger_read_only_query(page, restore_deadline)
                # Only a token verified for the configured account and plan can
                # be returned or cause storage_state to be persisted.
                token = _await_verified_token(page, captured, validate, restore_deadline)
            elif headless:
                page.wait_for_timeout(3000)
                if not captured and urlsplit(page.url).netloc.lower() == "developer.microsoft.com":
                    offer(_read_token_from_localstorage(page))
                token = captured[0] if captured else ""
            else:
                token = _await_verified_token(page, captured, validate, interactive_deadline)
            if token:
                storage_options = {"indexed_db": True} if "indexed_db" in signature(context.storage_state).parameters else {}
                return token, context.storage_state(**storage_options)
            if navigation_failed:
                raise GraphTokenError("NETWORK_ERROR")
            if auth_problem and auth_problem not in {"SESSION_EXPIRED", "AUTH_UNVERIFIED"}:
                raise GraphTokenError(auth_problem)
            if headless and (auth_problem == "SESSION_EXPIRED" or _explicit_microsoft_signin(page)):
                raise GraphSessionExpired()
            raise GraphTokenError("AUTH_UNVERIFIED")
        finally:
            browser.close()


def get_token(login_hint: str = "", *, headless: bool = True, lock_timeout: float = 40,
              force_login: bool = False, validate=None, rejected_token: str = "") -> str:
    """Serialize primary-account credential changes with GD01 observations."""
    from graph_admin_heartbeat import (HeartbeatError, heartbeat_enabled, observation_guard,
                                       observe_primary)
    options = dict(headless=headless, lock_timeout=lock_timeout, force_login=force_login,
                   validate=validate, rejected_token=rejected_token)
    primary = not login_hint or login_hint.strip().casefold() == RUN_AS_EMAIL.strip().casefold()
    if not heartbeat_enabled() or not primary:
        return _get_token_impl(login_hint, **options)
    try:
        with observation_guard(timeout=lock_timeout if headless else max(lock_timeout, 45)):
            try:
                return _get_token_impl(login_hint, **options)
            except GraphSessionExpired:
                if headless:
                    observe_primary("SESSION_EXPIRED")
                raise
    except FileBusyError:
        raise GraphTokenError("SESSION_BUSY") from None
    except (HeartbeatError, OSError):
        raise GraphTokenError("AUTH_PROVIDER_ERROR") from None


def _get_token_impl(login_hint: str = "", *, headless: bool = True, lock_timeout: float = 40,
                    force_login: bool = False, validate=None, rejected_token: str = "") -> str:
    """Original credential acquisition; caller controls the GD01 outer guard."""
    if force_login and headless:
        raise ValueError("Interactive mode is required for explicit login")
    if not headless and validate is None:
        raise ValueError("Interactive login requires an account and plan verification callback")
    path = _get_session_path(login_hint).resolve()
    automatic_headed = headless and _automatic_browser_mode(login_hint) == "headed_auto"
    try:
        token = "" if force_login else _cached_token(path)
        if token and token != rejected_token:
            return token
        with lock_runtime_file(path, timeout=lock_timeout):
            token = "" if force_login else _cached_token(path)
            if token and token != rejected_token:
                return token
            state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
            if state is None and headless:
                raise GraphSessionExpired()
            if state is not None and not isinstance(state, dict):
                raise GraphTokenError("AUTH_PROVIDER_ERROR")
            display_account = login_hint.strip() or RUN_AS_EMAIL
            if headless:
                options = {"rejected_token": rejected_token} if rejected_token else {}
                if automatic_headed:
                    options.update(automatic_headed=True, validate=_verify_automatic_restore)
                token, refreshed_state = _refresh_in_browser(state, headless=True, display_account=display_account, **options)
                if validate is not None:
                    validate(token)
            else:
                token, refreshed_state = _refresh_in_browser(
                    None if force_login else state, headless=False, display_account=display_account, validate=validate,
                )
            if not headless:
                from graph_admin_heartbeat import heartbeat_enabled, observe_primary
                primary = not login_hint or login_hint.strip().casefold() == RUN_AS_EMAIL.strip().casefold()
                if heartbeat_enabled() and primary:
                    # Save the replacement epoch before changing credentials,
                    # even if Google is offline. A probe will confirm HEALTHY.
                    observe_primary("SESSION_BUSY", replace_session=True)
            if refreshed_state != state:
                replace_runtime_json(path, refreshed_state)
            revision = _session_revision(path)
            if revision is None:
                raise GraphTokenError("AUTH_PROVIDER_ERROR")
            with _cache_lock:
                _token_cache[path] = (revision, token)
            return token
    except FileBusyError:
        raise GraphTokenError("SESSION_BUSY") from None
    except (OSError, ValueError, PlaywrightError):
        raise GraphTokenError("AUTH_PROVIDER_ERROR") from None


if __name__ == "__main__":
    sys.modules.setdefault("get_token_browser", sys.modules[__name__])
    import argparse as _argparse
    _parser = _argparse.ArgumentParser(description="Lấy Microsoft Graph token cho một account.")
    _parser.add_argument("--login-hint", default="", help="Email account cần lấy token.")
    _args = _parser.parse_args()
    try:
        if BROWSER_HEADLESS:
            token = get_token(login_hint=_args.login_hint)
        else:
            from functools import partial
            from planner_graph_monitor import verify_interactive_graph

            token = get_token(login_hint=_args.login_hint, headless=False, force_login=True,
                              validate=partial(verify_interactive_graph, account=_args.login_hint))
    except GraphTokenError as exc:
        if isinstance(exc, GraphSessionExpired):
            print("Phiên Microsoft Graph cần đăng nhập lại. Chạy lệnh này với BROWSER_HEADLESS=false.")
        else:
            print(f"Không lấy được phiên Microsoft Graph ({exc.status}).")
        sys.exit(1)
    exp = time.strftime("%d/%m/%Y %H:%M:%S", time.localtime(_get_jwt_exp(token)))
    print(f"Lấy token thành công. Hết hạn lúc: {exp}")
