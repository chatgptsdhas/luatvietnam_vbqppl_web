"""Local, signed control requests used by the attended PowerShell launcher."""

import argparse
import json
import time
import uuid

import requests

from operator_console import has_operator_console
from planner_graph_monitor import probe_local
from planner_sync_security import sign_request
from planner_sync_server import RESTART_PATH, get_shared_secret, load_server_env


def prepare_restart(port: int, secret: str) -> dict:
    stamp, request_id, body = str(int(time.time())), uuid.uuid4().hex, b"{}"
    with requests.Session() as http:
        http.trust_env = False
        response = http.post(
            f"http://127.0.0.1:{port}{RESTART_PATH}", data=body,
            headers={"Content-Type": "application/json", "X-P0-Timestamp": stamp,
                     "X-P0-Request-Id": request_id,
                     "X-P0-Signature": sign_request(stamp, request_id, RESTART_PATH, body, secret)},
            timeout=5, allow_redirects=False,
        )
    result = response.json()
    if response.status_code == 409 and result.get("status") == "SYNC_BUSY":
        return {"status": "SYNC_BUSY"}
    if response.status_code == 200 and result.get("status") == "DRAINING" and type(result.get("pid")) is int:
        return {"status": "DRAINING", "pid": result["pid"]}
    return {"status": "DRAIN_REJECTED"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("preflight", "drain", "verify"))
    parser.add_argument("port", type=int, choices=range(1, 65536), metavar="PORT")
    args = parser.parse_args()
    load_server_env()
    secret = get_shared_secret()
    if not secret:
        result = {"status": "CONTROL_NOT_CONFIGURED"}
    elif args.operation == "preflight":
        result = {"status": "READY" if has_operator_console() else "OPERATOR_CONSOLE_REQUIRED"}
    elif args.operation == "verify":
        result = {"status": probe_local(args.port, secret)}
    else:
        try:
            result = prepare_restart(args.port, secret)
        except (requests.RequestException, ValueError, AttributeError):
            result = {"status": "DRAIN_UNAVAILABLE"}
    print(json.dumps(result))


if __name__ == "__main__":
    main()
