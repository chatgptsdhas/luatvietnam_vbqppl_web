"""Consume new, authorized Planner transfers from the Apps Script outbox."""

import json
import logging
import unicodedata
from uuid import UUID, uuid4

from planner_graph_monitor import probe_graph
from planner_sync_security import ReplayCache, verify_request

PATH = "/planner-queue-job"
POLL_SECONDS = 30
LOGGER = logging.getLogger(__name__)


def verified_job(envelope, lease, secret, replay_cache):
    if envelope["path"] != PATH:
        raise ValueError("PLANNER_JOB_WRONG_PATH")
    raw_body = envelope["body"].encode("utf-8")
    verify_request(
        path=PATH, raw_body=raw_body, secret=secret, replay_cache=replay_cache,
        headers={"X-P0-Timestamp": envelope["timestamp"], "X-P0-Request-Id": envelope["requestId"],
                 "X-P0-Signature": envelope["signature"]},
        max_body_bytes=16384, ttl_seconds=300,
    )
    job = json.loads(raw_body)
    if (set(job) != {"id", "lease", "document_id", "so_hieu"} or job["lease"] != lease
            or not all(isinstance(value, str) and value.strip() for value in job.values())
            or str(UUID(job["id"])) != job["id"]):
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


def run(stop, server, sync_lock, get_sync_module, secret):
    replay_cache = ReplayCache()
    while not stop.is_set():
        if sync_lock.acquire(blocking=False):
            try:
                if not stop.is_set() and not server.restart_deadline_active():
                    process_one(get_sync_module(), secret, replay_cache)
            except Exception as exc:
                LOGGER.warning("PLANNER_QUEUE_POLL_FAILED type=%s", type(exc).__name__)
            finally:
                sync_lock.release()
        stop.wait(POLL_SECONDS)
