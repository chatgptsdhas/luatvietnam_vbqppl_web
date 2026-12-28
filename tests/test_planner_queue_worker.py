import json
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import ms_planner
import planner_queue_worker as worker
from planner_sync_security import ReplayCache, SecurityValidationError, sign_request


class QueueWorkerTests(unittest.TestCase):
    def setUp(self):
        self.secret = "fixture-hmac"
        self.replay = ReplayCache()
        self.module = Mock()
        self.module.should_create_planner_task.return_value = True, ""
        self.module.get_records.return_value = [{"ID Văn bản": "VB180", "Số hiệu": "27/2026/QH16",
                                                  "Planner Task ID": "", "Planner Sync Status": ""}]
        self.job_id = str(uuid4())
        self.graph = self.enterContext(patch.object(worker, "probe_graph", return_value="HEALTHY"))
        self.module.webapp_post.side_effect = self.post

    def post(self, action, payload):
        if action != "claim_planner_job":
            return {"ok": True}
        stamp, request_id = str(int(time.time())), str(uuid4())
        body = json.dumps({"id": self.job_id, "lease": payload["lease"], "document_id": "VB180",
                           "so_hieu": "27/2026/QH16"})
        return {"envelope": {"body": body, "timestamp": stamp, "requestId": request_id,
                             "path": worker.PATH, "signature": sign_request(stamp, request_id, worker.PATH,
                                                                            body.encode(), self.secret)}}

    def actions(self):
        return [call.args[0] for call in self.module.webapp_post.call_args_list]

    def process(self):
        worker.process_one(self.module, self.secret, self.replay)

    def test_without_outbox_receipt_does_not_read_records_or_graph(self):
        self.module.webapp_post.side_effect = None
        self.module.webapp_post.return_value = {"envelope": None}
        self.process()
        self.module.get_records.assert_not_called()
        self.graph.assert_not_called()

    def test_invalid_signature_fails_before_graph_or_sync(self):
        def tampered(action, payload):
            response = self.post(action, payload)
            response["envelope"]["signature"] = "invalid"
            return response

        self.module.webapp_post.side_effect = tampered
        with self.assertRaises(SecurityValidationError):
            self.process()
        self.graph.assert_not_called()
        self.module.sync_record_to_planner.assert_not_called()

    def test_network_or_session_failure_returns_job_to_pending(self):
        for status in ("NETWORK_ERROR", "SESSION_EXPIRED"):
            self.graph.return_value = status
            self.process()
            self.assertEqual(self.module.webapp_post.call_args.args[1]["state"], "pending")
        self.module.sync_record_to_planner.assert_not_called()

    def test_unsigned_changed_identity_cannot_select_a_historical_row(self):
        self.module.get_records.return_value[0]["ID Văn bản"] = "VB1"
        self.process()
        self.assertEqual(self.module.webapp_post.call_args.args[1]["reason"], "DOCUMENT_IDENTITY_UNVERIFIED")
        self.module.sync_record_to_planner.assert_not_called()

    def test_verified_job_uses_creation_fence_and_finishes_only_after_writeback(self):
        def sync(record, *, before_create):
            self.assertEqual(record["_planner_job"]["id"], self.job_id)
            self.assertEqual(self.actions(), ["claim_planner_job"])
            before_create()
            self.assertEqual(self.actions()[-1], "begin_planner_job")
            return {"task_id": "fixture-task"}, None

        self.module.sync_record_to_planner.side_effect = sync
        self.process()
        self.assertEqual(self.actions(), ["claim_planner_job", "begin_planner_job", "finish_planner_job"])
        self.assertEqual(self.module.webapp_post.call_args.args[1]["state"], "done")

    def test_uncertain_graph_post_is_held_for_reconciliation(self):
        def sync(record, *, before_create):
            before_create()
            return None, {"message": "Timed out", "task_id": "fixture-existing"}

        self.module.sync_record_to_planner.side_effect = sync
        self.process()
        result = self.module.webapp_post.call_args.args[1]
        self.assertEqual((result["state"], result["task_id"]), ("review", "fixture-existing"))

    def test_definitive_rejection_remains_pending(self):
        def sync(record, *, before_create):
            before_create()
            return None, {"error_code": "GRAPH_CREATE_REJECTED", "task_id": ""}

        self.module.sync_record_to_planner.side_effect = sync
        self.process()
        result = self.module.webapp_post.call_args.args[1]
        self.assertEqual((result["state"], result["reason"]), ("pending", "GRAPH_CREATE_REJECTED"))

    def test_incomplete_plan_listing_does_not_prove_absence(self):
        for response in ({"value": [], "@odata.nextLink": "https://fixture.invalid/next"}, {}):
            with self.subTest(response=response), patch.object(ms_planner, "get_required_env", return_value="fixture"):
                with patch.object(ms_planner, "graph_request", return_value=response):
                    with self.assertRaises(RuntimeError):
                        ms_planner.find_task_by_title("fixture-token", "fixture-title")
