"""Consume authorized Planner transfers and restores from Apps Script."""

import json
import logging
import re
import unicodedata
from urllib.parse import urlsplit
from uuid import UUID, uuid4

import requests

from get_token_browser import GraphTokenError, get_token
from ms_planner import GRAPH_BASE_URL, build_title, get_required_env, graph_request
from planner_graph_monitor import probe_graph
from planner_sync_security import ReplayCache, verify_request

PATH = "/planner-queue-job"
RESTORE_PATH = "/planner-restore-delete-job"
POLL_SECONDS = 30
LOGGER = logging.getLogger(__name__)


def verified_job(envelope, lease, secret, replay_cache, *, path=PATH):
    if envelope["path"] != path:
        raise ValueError("PLANNER_JOB_WRONG_PATH")
    raw_body = envelope["body"].encode("utf-8")
    verify_request(
        path=path, raw_body=raw_body, secret=secret, replay_cache=replay_cache,
        headers={"X-P0-Timestamp": envelope["timestamp"], "X-P0-Request-Id": envelope["requestId"],
                 "X-P0-Signature": envelope["signature"]},
        max_body_bytes=16384, ttl_seconds=300,
    )
    job = json.loads(raw_body)
    fields = {"id", "lease", "document_id", "so_hieu"}
    if path == RESTORE_PATH:
        fields.update({"task_id", "version", "attempted"})
    if (not isinstance(job, dict) or set(job) != fields or job["lease"] != lease
            or not all(isinstance(job[key], str) and job[key].strip() for key in fields - {"attempted"})
            or str(UUID(job["id"])) != job["id"]
            or (path == RESTORE_PATH and (
                not isinstance(job["attempted"], bool)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", job["task_id"])
                or not re.fullmatch(r"[a-f0-9]{64}", job["version"])))):
        raise ValueError("PLANNER_JOB_INVALID")
    return job


def record_matches(record, job):
    ids = {str(value).strip() for header, value in record.items() if value
           and unicodedata.normalize("NFC", header.strip().upper()) == "ID VĂN BẢN"}
    return ids == {job["document_id"]} and str(record.get("Số hiệu", "")).strip() == job["so_hieu"]


def process_one(module, secret, replay_cache):
    lease = str(uuid4())
    envelope = module.webapp_post("claim_planner_job", {"lease": lease}).get("envelope")
    if not envelope:
        return
    job = verified_job(envelope, lease, secret, replay_cache)
    binding = {"id": job["id"], "lease": lease}

    def finish(state, reason, task_id=""):
        module.webapp_post("finish_planner_job", {**binding, "state": state, "reason": reason, "task_id": task_id})

    if probe_graph() != "HEALTHY":
        finish("pending", "GRAPH_NOT_READY")
        return

    records = [record for record in module.get_records() if record_matches(record, job)]
    if len(records) != 1:
        finish("review", "DOCUMENT_IDENTITY_UNVERIFIED")
        return
    record = records[0]
    if not {"Planner Task ID", "Planner Sync Status"} <= record.keys():
        finish("review", "PLANNER_COLUMNS_MISSING")
        return
    eligible, _ = module.should_create_planner_task(record)
    if not eligible:
        finish("skipped", "DOCUMENT_NOT_ELIGIBLE")
        return

    write_started = False

    def begin_write():
        nonlocal write_started
        module.webapp_post("begin_planner_job", binding)
        write_started = True

    created, failure = module.sync_record_to_planner({**record, "_planner_job": binding}, before_create=begin_write)
    if created and not failure:
        finish("done", "WRITEBACK_CONFIRMED", created["task_id"])
    elif failure and failure.get("error_code") == "GRAPH_CREATE_REJECTED":
        finish("pending", "GRAPH_CREATE_REJECTED")
    elif write_started or (failure and failure.get("task_id")):
        # A POST might have succeeded even when its response or writeback was lost.
        finish("review", "PLANNER_OUTCOME_UNCONFIRMED", (failure or {}).get("task_id", ""))
    else:
        finish("pending", "RETRY_BEFORE_CREATE")


def task_absent_from_plan(token, plan_id, task_id):
    path = endpoint = f"/planner/plans/{plan_id}/tasks"
    visited = set()
    while True:
        if path in visited:
            raise ValueError("GRAPH_PLAN_PAGINATION_REPEATED")
        visited.add(path)
        page = graph_request(token, "GET", path, expected_status=200)
        if not isinstance(page, dict) or not isinstance(page.get("value"), list):
            raise ValueError("GRAPH_PLAN_TASK_LIST_UNVERIFIED")
        for task in page["value"]:
            if not isinstance(task, dict) or not isinstance(task.get("id"), str) or not task["id"]:
                raise ValueError("GRAPH_PLAN_TASK_LIST_UNVERIFIED")
            if task["id"] == task_id:
                return False
        next_link = page.get("@odata.nextLink")
        if next_link is None:
            return True
        if (not isinstance(next_link, str) or not next_link.startswith(GRAPH_BASE_URL + endpoint + "?")
                or urlsplit(next_link).fragment):
            raise ValueError("GRAPH_PLAN_PAGINATION_UNVERIFIED")
        path = next_link[len(GRAPH_BASE_URL):]


def process_restore(module, secret, replay_cache):
    lease = str(uuid4())
    envelope = module.webapp_post("claim_planner_restore", {"lease": lease}).get("envelope")
    if not envelope:
        return
    job = verified_job(envelope, lease, secret, replay_cache, path=RESTORE_PATH)
    binding = {"id": job["id"], "lease": lease}

    def finish(result):
        module.webapp_post("finish_planner_restore", {**binding, "result": result})

    if probe_graph() != "HEALTHY":
        finish("retry")
        return
    records = [item for item in module.get_records() if record_matches(item, job)]
    if (len(records) != 1 or records[0].get("Planner Task ID") != job["task_id"]
            or records[0].get("planner_restore_version") != job["version"]):
        finish("review")
        return
    record = records[0]
    plan_id = get_required_env("PLANNER_PLAN_ID")
    if record.get("Planner Plan ID") and record["Planner Plan ID"] != plan_id:
        finish("review")
        return
    task_path = f"/planner/tasks/{job['task_id']}"
    try:
        token = get_token(headless=True, lock_timeout=0)
        try:
            task = graph_request(token, "GET", task_path, expected_status=200)
        except requests.HTTPError as exc:
            if exc.response is None or exc.response.status_code != 404:
                raise
            if not job["attempted"]:
                finish("review")
            elif task_absent_from_plan(token, plan_id, job["task_id"]):
                finish("deleted")
            else:
                finish("retry")
            return
        etag = task.get("@odata.etag", "") if isinstance(task, dict) else ""
        if (not isinstance(etag, str) or not re.fullmatch(r'(?:W/)?"[^"\r\n]+"', etag)
                or task.get("id") != job["task_id"] or task.get("planId") != plan_id
                or task.get("title") != build_title(record)):
            finish("review")
            return
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        finish("review" if status in (400, 403) else "retry")
        return
    except (GraphTokenError, requests.RequestException):
        finish("retry")
        return
    except ValueError:
        finish("review")
        return

    module.webapp_post("begin_planner_restore_delete", binding)
    try:
        graph_request(token, "DELETE", task_path, headers={"If-Match": etag}, expected_status=204)
    except requests.HTTPError as exc:
        status = exc.response.status_code if exc.response is not None else 0
        finish("review" if status in (400, 403) else "retry")
        return
    except requests.RequestException:
        finish("retry")
        return
    finish("deleted")


def run(stop, server, sync_lock, get_sync_module, secret):
    replay_cache = ReplayCache()
    while not stop.is_set():
        if sync_lock.acquire(blocking=False):
            try:
                for poll in (process_one, process_restore):
                    if stop.is_set() or server.restart_deadline_active():
                        break
                    try:
                        poll(get_sync_module(), secret, replay_cache)
                    except Exception as exc:
                        LOGGER.warning("PLANNER_QUEUE_POLL_FAILED action=%s type=%s", poll.__name__, type(exc).__name__)
            finally:
                sync_lock.release()
        stop.wait(POLL_SECONDS)
