"""GD01.2a: durable source epoch and authenticated heartbeat transport.

No CLI, no automatic production publication. A future supervised probe integration
must supply only fresh observations from real Graph verification, serialize probes
with recording, and persist any confirmed expiry before interactive recovery.
"""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import requests

from local_runtime_files import lock_runtime_file, replace_runtime_json
from planner_sync_security import sign_request

PATH = "/graph-admin-heartbeat-v1"
STATUSES = frozenset({
    "HEALTHY", "SESSION_EXPIRED", "PERMISSION_DENIED", "NETWORK_ERROR",
    "GRAPH_NO_RESPONSE", "RATE_LIMITED", "GRAPH_SERVER_ERROR", "PLAN_UNAVAILABLE",
    "AUTH_PROVIDER_ERROR", "SESSION_BUSY", "LOCAL_SERVER_DOWN",
    "LOCAL_PROBE_UNAVAILABLE", "LOCAL_PROBE_ERROR", "LOCAL_PROBE_TIMEOUT",
})
OBS_KEYS = {"v", "sourceEpoch", "status", "observedAt"}
MAX_AGE_MS = 300_000
CLOCK_SKEW_MS = 60_000


class HeartbeatError(RuntimeError):
    """Stable error code only; never contains a URL, credential or HTTP body."""


def valid_uuid(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def valid_observation(value):
    return (
        isinstance(value, dict) and set(value) == OBS_KEYS
        and type(value["v"]) is int and value["v"] == 1
        and valid_uuid(value["sourceEpoch"])
        and isinstance(value["status"], str) and value["status"] in STATUSES
        and type(value["observedAt"]) is int
        and 0 < value["observedAt"] < 2**53
    )


def record_observation(path: Path, status: str, observed_at_ms: int) -> dict:
    """Persist the source epoch BEFORE attempting delivery.

    Caller must serialize the underlying observations and record only their actual
    time. No re-stamping stale startup receipts. A missing file starts a new epoch;
    corrupt state and backwards/equal observation time fail closed.
    """
    if not isinstance(status, str) or status not in STATUSES:
        raise HeartbeatError("GRAPH_ADMIN_REPORT_INVALID")
    try:
        with lock_runtime_file(path, timeout=2):
            previous = None
            try:
                previous = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError:
                pass
            if previous is not None:
                if not isinstance(previous, dict) or set(previous) != OBS_KEYS | {"expired"}:
                    raise HeartbeatError("GRAPH_ADMIN_STATE_INVALID")
                old = {key: previous[key] for key in OBS_KEYS}
                if (
                    not valid_observation(old) or type(previous["expired"]) is not bool
                    or (old["status"] == "HEALTHY" and previous["expired"])
                    or (old["status"] == "SESSION_EXPIRED" and not previous["expired"])
                ):
                    raise HeartbeatError("GRAPH_ADMIN_STATE_INVALID")
            elif path.exists():
                # A persisted JSON null is corrupt, not an absent file.
                raise HeartbeatError("GRAPH_ADMIN_STATE_INVALID")

            expired_before = bool(previous and previous["expired"])
            epoch = str(uuid.uuid4()) if (
                previous is None or (status == "SESSION_EXPIRED" and not expired_before)
            ) else previous["sourceEpoch"]
            observation = {"v": 1, "sourceEpoch": epoch, "status": status, "observedAt": observed_at_ms}
            if not valid_observation(observation):
                raise HeartbeatError("GRAPH_ADMIN_REPORT_INVALID")
            if previous and observed_at_ms <= previous["observedAt"]:
                raise HeartbeatError("GRAPH_ADMIN_REPORT_OUT_OF_ORDER")
            expired = status == "SESSION_EXPIRED" or (expired_before and status != "HEALTHY")
            replace_runtime_json(path, {**observation, "expired": expired})
            return observation
    except (OSError, ValueError, TimeoutError):
        raise HeartbeatError("GRAPH_ADMIN_STATE_UNAVAILABLE") from None


def build_report(observation: dict, secret: str, *, now_ms=None) -> dict:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    if not valid_observation(observation) or not isinstance(secret, str) or not secret:
        raise HeartbeatError("GRAPH_ADMIN_REPORT_INVALID")
    if not now_ms - MAX_AGE_MS <= observation["observedAt"] <= now_ms + CLOCK_SKEW_MS:
        raise HeartbeatError("GRAPH_ADMIN_REPORT_STALE")
    body = json.dumps(observation, ensure_ascii=True, separators=(",", ":"), sort_keys=True)
    stamp = str(now_ms // 1000)
    request_id = str(uuid.uuid4())
    return {
        "body": body, "timestamp": stamp, "requestId": request_id,
        "signature": sign_request(stamp, request_id, PATH, body.encode("utf-8"), secret),
    }


def _safe_url(value, *, redirect=False):
    try:
        p = urlsplit(value)
        if p.scheme != "https" or p.username or p.password or p.port not in (None, 443) or p.fragment:
            return False
        if redirect:
            return p.hostname == "script.googleusercontent.com"
        return (
            p.hostname == "script.google.com" and not p.query
            and re.fullmatch(r"/macros/s/[A-Za-z0-9_-]+/exec", p.path) is not None
        )
    except (ValueError, TypeError):
        return False


def publish_observation(observation: dict, *, http=requests, now_ms=None) -> dict:
    """One authenticated POST. Follow only Google's ContentService GET redirect.

    No service token or signature is forwarded to another origin. No blind retry
    of a POST; a later fresh observation can safely update the backend.
    """
    url = os.getenv("APPS_SCRIPT_WEBAPP_URL", "").strip()
    public = os.getenv("APPS_SCRIPT_TOKEN", "").strip()
    service = os.getenv("APPS_SCRIPT_SERVICE_TOKEN", "").strip()
    secret = os.getenv("PLANNER_SYNC_SHARED_SECRET", "").strip()
    if not _safe_url(url) or not all((public, service, secret)) or public == service:
        raise HeartbeatError("GRAPH_ADMIN_CONFIG_INVALID")
    report = build_report(observation, secret, now_ms=now_ms)
    body = {"token": public, "service_token": service,
            "action": "report_graph_admin_heartbeat", "payload": report}
    try:
        response = http.post(url, json=body, timeout=(5, 15), allow_redirects=False)
        if response.status_code in (302, 303):
            location = response.headers.get("Location", "")
            if not _safe_url(location, redirect=True):
                raise HeartbeatError("GRAPH_ADMIN_REDIRECT_INVALID")
            response = http.get(location, timeout=(5, 15), allow_redirects=False)
        if response.status_code != 200:
            raise HeartbeatError("GRAPH_ADMIN_DELIVERY_FAILED")
        ack = response.json()
        if (
            not isinstance(ack, dict) or ack.get("ok") is not True
            or type(ack.get("applied")) is not bool
            or ack.get("status") != observation["status"]
            or ack.get("observedAt") != observation["observedAt"]
        ):
            raise HeartbeatError("GRAPH_ADMIN_ACK_UNVERIFIED")
        return {"status": ack["status"], "observedAt": ack["observedAt"], "applied": ack["applied"]}
    except (requests.RequestException, ValueError, TypeError):
        raise HeartbeatError("GRAPH_ADMIN_DELIVERY_FAILED") from None
