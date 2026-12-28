import json
import time
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

import requests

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


class RestoreWorkerTests(unittest.TestCase):
    def setUp(self):
        self.secret = "fixture-hmac"
        self.replay = ReplayCache()
        self.module = Mock()
        self.record = {"ID Văn bản": "VB180", "Số hiệu": "27/2026/QH16", "Tên văn bản": "Văn bản mẫu",
                       "Planner Task ID": "fixture-task", "Planner Plan ID": "fixture-plan",
                       "planner_restore_version": "a" * 64}
        self.module.get_records.return_value = [self.record]
        self.task = {"id": "fixture-task", "planId": "fixture-plan",
                     "title": ms_planner.build_title(self.record), "@odata.etag": 'W/"fixture"'}
        self.job_id = str(uuid4())
        self.attempted = False
        self.module.webapp_post.side_effect = self.post
        self.probe = self.enterContext(patch.object(worker, "probe_graph", return_value="HEALTHY"))
        self.enterContext(patch.object(worker, "get_token", return_value="fixture-token"))
        self.enterContext(patch.object(worker, "get_required_env", return_value="fixture-plan"))
        self.graph = self.enterContext(patch.object(worker, "graph_request"))

    def post(self, action, payload):
        if action != "claim_planner_restore":
            return {"ok": True}
        stamp, request_id = str(int(time.time())), str(uuid4())
        body = json.dumps({"id": self.job_id, "lease": payload["lease"], "document_id": "VB180",
                           "so_hieu": "27/2026/QH16", "task_id": "fixture-task",
                           "version": "a" * 64, "attempted": self.attempted})
        path = worker.RESTORE_PATH
        return {"envelope": {"body": body, "timestamp": stamp, "requestId": request_id, "path": path,
                             "signature": sign_request(stamp, request_id, path, body.encode(), self.secret)}}

    @staticmethod
    def http_error(status):
        response = requests.Response()
        response.status_code = status
        return requests.HTTPError(response=response)

    def process(self):
        worker.process_restore(self.module, self.secret, self.replay)
        return self.module.webapp_post.call_args.args[1]["result"]

    def graph_methods(self):
        return [call.args[1] for call in self.graph.call_args_list]

    def test_delete_fenced_and_conditional(self):
        def graph(token, method, path, **kwargs):
            self.assertEqual(path, "/planner/tasks/fixture-task")
            if method == "GET":
                return self.task
            self.assertEqual(self.module.webapp_post.call_args.args[0], "begin_planner_restore_delete")
            self.assertEqual(kwargs, {"headers": {"If-Match": 'W/"fixture"'}, "expected_status": 204})
            return None

        self.graph.side_effect = graph
        self.assertEqual(self.process(), "deleted")
        self.assertEqual(self.graph_methods(), ["GET", "DELETE"])

    def test_begin_failure_prevents_delete(self):
        def post(action, payload):
            if action == "begin_planner_restore_delete":
                raise RuntimeError("PLANNER_QUEUE_DISABLED")
            return self.post(action, payload)

        self.graph.return_value = self.task
        self.module.webapp_post.side_effect = post
        with self.assertRaisesRegex(RuntimeError, "PLANNER_QUEUE_DISABLED"):
            worker.process_restore(self.module, self.secret, self.replay)
        self.assertEqual(self.graph_methods(), ["GET"])

    def test_lost_delete_response_reconciles_every_page_before_completion(self):
        self.graph.side_effect = [self.task, requests.Timeout()]
        self.assertEqual(self.process(), "retry")
        self.attempted = True
        self.graph.reset_mock()
        endpoint = "/planner/plans/fixture-plan/tasks"
        self.graph.side_effect = [self.http_error(404),
                                  {"value": [], "@odata.nextLink": worker.GRAPH_BASE_URL + endpoint + "?page=2"},
                                  {"value": [{"id": "unrelated-task"}]}]
        self.assertEqual(self.process(), "deleted")
        self.assertEqual(self.graph_methods(), ["GET", "GET", "GET"])
        self.assertEqual(self.graph.call_args.args[2], endpoint + "?page=2")

    def test_unconfirmed_graph_outcomes_do_not_finalize(self):
        self.graph.side_effect = [self.http_error(404)]
        self.assertEqual(self.process(), "review")
        self.attempted = True
        for page, result in (({"value": [{"id": "fixture-task"}]}, "retry"),
                             ({"value": [], "@odata.nextLink": "https://fixture.invalid/next"}, "review"),
                             (self.http_error(429), "retry")):
            with self.subTest(page=page):
                self.graph.reset_mock()
                self.graph.side_effect = [self.http_error(404), page]
                self.assertEqual(self.process(), result)
                self.assertEqual(self.graph_methods(), ["GET", "GET"])

    def test_mismatched_plan_title_or_etag_never_delete(self):
        for changes in ({"planId": "wrong"}, {"title": "Wrong"}, {"@odata.etag": "*"}):
            with self.subTest(changes=changes):
                self.graph.reset_mock()
                self.graph.return_value = {**self.task, **changes}
                self.assertEqual(self.process(), "review")
                self.assertEqual(self.graph_methods(), ["GET"])

    def test_session_expired_preserves_request(self):
        self.probe.return_value = "SESSION_EXPIRED"
        self.assertEqual(self.process(), "retry")
        self.graph.assert_not_called()

    def test_tampered_restore_job_cannot_touch_graph(self):
        def post(action, payload):
            response = self.post(action, payload)
            response["envelope"]["body"] = response["envelope"]["body"].replace("fixture-task", "another-task")
            return response

        self.module.webapp_post.side_effect = post
        with self.assertRaises(SecurityValidationError):
            worker.process_restore(self.module, self.secret, self.replay)
        self.probe.assert_not_called()
        self.graph.assert_not_called()
