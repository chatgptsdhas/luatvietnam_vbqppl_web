"""Unit tests for the local delegated Planner flow (no network calls)."""

from __future__ import annotations

import importlib.util
import os
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, call, patch

import requests


PROJECT_DIR = Path(__file__).resolve().parents[1]
API_DIR = PROJECT_DIR / "api"
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))


def load_numbered_module(filename: str, module_name: str):
    spec = importlib.util.spec_from_file_location(module_name, PROJECT_DIR / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


sync = load_numbered_module("11_sync_webapp_to_planner.py", "sync_webapp_to_planner_test")
import ms_planner  # noqa: E402
import _planner_backend as planner_backend  # noqa: E402


ENV = {
    "LEGAL_DEFAULT_DUE_DAYS": "5",
    "PLANNER_PLAN_ID": "plan-id",
    "PLANNER_BUCKET_ID_PHAP_CHE": "bucket-id",
    "PLANNER_INITIAL_ASSIGNEE_USER_IDS": "user-id",
    "PLANNER_INITIAL_ASSIGNEE_EMAILS": "legal@example.test",
    "PLANNER_INITIAL_ASSIGNEE_DEPARTMENTS": "HO",
    "TENANT_ID": "tenant-id",
    "PLANNER_TASK_URL_TEMPLATE": "https://planner.test/{plan_id}/{task_id}?tenant={tenant_id}",
    "PLANNER_CREATE_FROM_DATE": "13/05/2026",
}


def record(task_id: str = "", sync_status: str = "") -> dict:
    return {
        "_rowNumber": 187,
        "Số hiệu": "296/2026/NĐ-CP",
        "Tên văn bản": "Nghị định kiểm thử",
        "Loại văn bản": "Nghị định",
        "Ngày hiệu lực": "23/07/2026",
        "Link Văn bản": "https://example.test/296",
        "Trạng thái xử lý": "Đã chuyển",
        "Ngày chuyển trạng thái": "23/07/2026",
        "Planner Task ID": task_id,
        "Planner Sync Status": sync_status,
    }


class LocalPlannerIdempotencyTests(unittest.TestCase):
    @patch.dict(os.environ, ENV, clear=False)
    def test_creates_task_and_writes_back_to_exact_target_row(self):
        row = record()
        task = {
            "ok": True,
            "task_id": "new-task-id",
            "title": "[296/2026/NĐ-CP] Nghị định kiểm thử",
            "planner_web_url": "https://planner.test/plan-id/new-task-id",
            "next_response_due": "01/08/2026",
            "reused_existing": False,
        }
        with patch.object(sync, "get_records", side_effect=[[row], [record("new-task-id")]]), patch.object(
            sync, "create_planner_task_from_record", return_value=task
        ), patch.object(sync, "update_record_with_planner_info", return_value={"ok": True}) as update, patch.object(
            sync, "mark_vbqppl_sync_confirmed", return_value="marked"
        ):
            result = sync.sync_single_webapp_record_to_planner(row_number=187)

        self.assertTrue(result["ok"])
        self.assertEqual(1, result["created_tasks"])
        update.assert_called_once_with(row, task)
        self.assertEqual(187, result["target_row_number"])

    @patch.dict(os.environ, ENV, clear=False)
    def test_same_record_retried_after_writeback_creates_at_most_one_task(self):
        row = record()
        task = {
            "ok": True,
            "task_id": "new-task-id",
            "title": "[296/2026/NĐ-CP] Nghị định kiểm thử",
            "planner_web_url": "",
            "next_response_due": "01/08/2026",
            "reused_existing": False,
        }
        with patch.object(sync, "get_records", side_effect=[[row], [record("new-task-id")], [record("new-task-id")]]), patch.object(
            sync, "create_planner_task_from_record", return_value=task
        ) as create, patch.object(sync, "update_record_with_planner_info", return_value={"ok": True}), patch.object(
            sync, "mark_vbqppl_sync_confirmed", return_value="marked"
        ) as mark:
            first = sync.sync_single_webapp_record_to_planner(row_number=187)
            second = sync.sync_single_webapp_record_to_planner(row_number=187)

        self.assertEqual(1, first["created_tasks"])
        self.assertEqual(0, second["created_tasks"])
        self.assertEqual("has_planner_task_id", second["skip_reason"])
        self.assertEqual(1, create.call_count)
        mark.assert_called_once_with("new-task-id")

    @patch.dict(os.environ, ENV, clear=False)
    def test_title_only_match_requires_reconciliation_without_sheet_writeback(self):
        row = record()
        task = {
            "ok": False,
            "task_id": "recovered-task-id",
            "title": "[296/2026/NĐ-CP] Nghị định kiểm thử",
            "planner_web_url": "",
            "next_response_due": "01/08/2026",
            "reused_existing": True,
            "message": "EXISTING_TASK_REQUIRES_RECONCILIATION",
        }
        with patch.object(sync, "get_records", return_value=[row]), patch.object(
            sync, "create_planner_task_from_record", return_value=task
        ), patch.object(sync, "update_record_with_planner_info", return_value={"ok": True}) as update:
            result = sync.sync_single_webapp_record_to_planner(row_number=187)

        self.assertFalse(result["ok"])
        self.assertEqual(0, result["created_tasks"])
        self.assertEqual(1, result["failed_records"])
        self.assertEqual("EXISTING_TASK_REQUIRES_RECONCILIATION", result["failed_items"][0]["message"])
        update.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    def test_update_request_targets_the_exact_vbqppl_row(self):
        row = record()
        task = {"task_id": "task-id", "planner_web_url": "", "next_response_due": "01/08/2026"}
        with patch.object(sync, "webapp_post", return_value={"ok": True}) as post:
            sync.update_record_with_planner_info(row, task)

        self.assertEqual("update_vbqppl_record", post.call_args.args[0])
        self.assertEqual(187, post.call_args.args[1]["row_number"])


class GraphRecoveryIdempotencyTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        stack.enter_context(patch.dict(os.environ, ENV, clear=False))
        stack.enter_context(patch.object(ms_planner, "get_token", return_value="delegated-token"))
        stack.enter_context(patch.object(ms_planner, "require_legacy_create_allowed"))
        stack.enter_context(patch.object(ms_planner, "resolve_next_response_due", return_value="01/08/2026"))
        # Keep all Graph calls local and observe every mutation, including rollback.
        self.graph = stack.enter_context(patch.object(ms_planner, "graph_request", side_effect=AssertionError("unexpected Graph call")))
        self.mutations = {
            name: stack.enter_context(patch.object(ms_planner, name, return_value={}))
            for name in ("update_task_details", "update_task", "delete_planner_task")
        }
        self.find = stack.enter_context(patch.object(ms_planner, "find_task_by_title"))
        self.real_create_task = ms_planner.create_task
        self.create = stack.enter_context(patch.object(ms_planner, "create_task", return_value={"id": "new-task-id"}))
        stack.enter_context(patch.object(ms_planner, "get_task_details", return_value={"@odata.etag": "details-etag"}))
        stack.enter_context(patch.object(ms_planner, "get_task", return_value={"@odata.etag": "task-etag"}))

    def assert_reconciliation(self, result, task_id):
        self.assertFalse(result["ok"])
        self.assertTrue(result["reused_existing"])
        self.assertEqual(task_id, result["task_id"])
        self.assertEqual("EXISTING_TASK_REQUIRES_RECONCILIATION", result["message"])
        for mutation in self.mutations.values():
            mutation.assert_not_called()
        self.graph.assert_not_called()

    @patch.dict(os.environ, ENV, clear=False)
    def test_timeout_after_graph_create_recovers_by_title_before_a_retry_can_duplicate(self):
        row = record()
        recovered = {"id": "recovered-task-id", "title": ms_planner.build_title(row)}
        self.find.side_effect = [None, recovered, recovered]
        self.create.side_effect = TimeoutError("response lost")

        first = ms_planner.create_planner_task_from_record(row)
        self.assert_reconciliation(first, "recovered-task-id")
        self.assertEqual(2, self.find.call_count)
        retry = ms_planner.create_planner_task_from_record(row)
        self.assert_reconciliation(retry, "recovered-task-id")
        self.create.assert_called_once()
        self.assertEqual(3, self.find.call_count)

    def test_queue_lost_graph_create_response_never_creates_twice_or_deletes(self):
        row = record()
        self.find.side_effect = [None, {"id": "fixture-existing"}]
        fence = Mock()
        self.graph.side_effect = requests.Timeout("fixture response lost after acceptance")
        with patch.object(ms_planner, "create_task", wraps=self.real_create_task):
            result = ms_planner.create_planner_task_from_record(row, before_create=fence)
        self.assertEqual(result["message"], "EXISTING_TASK_REQUIRES_RECONCILIATION")
        self.assertEqual(result["task_id"], "fixture-existing")
        fence.assert_called_once_with()
        self.graph.assert_called_once()
        for mutation in self.mutations.values():
            mutation.assert_not_called()

    def test_historical_title_match_is_never_created_updated_or_deleted(self):
        row = record()
        self.find.return_value = {"id": "historical-task", "title": ms_planner.build_title(row), "bucketId": "historical-bucket"}
        for _ in range(2):
            self.assert_reconciliation(ms_planner.create_planner_task_from_record(row), "historical-task")
        self.create.assert_not_called()

    def test_create_response_without_id_requires_reconciliation_when_found_by_title(self):
        row = record()
        self.find.side_effect = [None, {"id": "recovered-task-id", "title": ms_planner.build_title(row)}]
        self.create.return_value = {}
        self.assert_reconciliation(ms_planner.create_planner_task_from_record(row), "recovered-task-id")
        self.create.assert_called_once()

    def test_new_task_uses_dedicated_bucket_and_initializes_details(self):
        self.find.return_value = None
        self.graph.side_effect = None
        self.graph.return_value = {"id": "new-task-id"}
        with patch.object(ms_planner, "create_task", wraps=self.real_create_task):
            result = ms_planner.create_planner_task_from_record(record())
        self.assertTrue(result["ok"])
        self.assertFalse(result["reused_existing"])
        self.assertEqual("new-task-id", result["task_id"])
        self.graph.assert_called_once_with("delegated-token", "POST", "/planner/tasks", body={
            "planId": "plan-id", "bucketId": "bucket-id", "title": ms_planner.build_title(record()),
        })
        self.mutations["update_task_details"].assert_called_once()
        self.mutations["update_task"].assert_called_once()
        self.mutations["delete_planner_task"].assert_not_called()

    def test_sync_preserves_title_only_history_without_writeback(self):
        row = record()
        self.find.return_value = {"id": "historical-task", "title": ms_planner.build_title(row)}
        for mode in ("single", "batch"):
            with self.subTest(mode=mode), patch.object(sync, "get_records", return_value=[row]), patch.object(
                sync, "create_planner_task_from_record", wraps=ms_planner.create_planner_task_from_record
            ), patch.object(sync, "update_record_with_planner_info") as writeback, patch.object(
                sync, "delete_planner_task", create=True
            ) as delete:
                result = self.run_sync(mode)
                self.assertFalse(result["ok"])
                self.assertEqual(0, result["created_tasks"])
                self.assertEqual(1, result["failed_records"])
                self.assertEqual("EXISTING_TASK_REQUIRES_RECONCILIATION", result["failed_items"][0]["message"])
                writeback.assert_not_called()
                delete.assert_not_called()
        self.create.assert_not_called()
        for mutation in self.mutations.values():
            mutation.assert_not_called()

    @staticmethod
    def run_sync(mode):
        if mode == "single":
            return sync.sync_single_webapp_record_to_planner(row_number=187)
        return sync.sync_webapp_to_planner(limit=1)

    def test_unconfirmed_sheet_writeback_preserves_task_and_retry_cannot_duplicate(self):
        for mode in ("single", "batch"):
            # The Sheet may have accepted the write even though its response was lost.
            for error in (TimeoutError("writeback response lost"), RuntimeError("writeback rejected")):
                with self.subTest(mode=mode, error=type(error).__name__):
                    row = record()
                    self.find.side_effect = [None, {"id": "new-task-id", "title": ms_planner.build_title(row)}]
                    self.create.reset_mock()
                    for mutation in self.mutations.values():
                        mutation.reset_mock()
                    with patch.object(sync, "get_records", return_value=[row]), patch.object(
                        sync, "create_planner_task_from_record", wraps=ms_planner.create_planner_task_from_record
                    ), patch.object(sync, "update_record_with_planner_info", side_effect=error) as writeback, patch.object(
                        sync, "delete_planner_task", create=True
                    ) as delete:
                        first = self.run_sync(mode)
                        self.assertFalse(first["ok"])
                        self.assertEqual(1, first["failed_records"])
                        rollback = first["failed_items"][0]["rollback_result"]
                        self.assertFalse(rollback["attempted"])
                        self.assertEqual("new-task-id", rollback["task_id"])
                        self.assertEqual("WRITEBACK_UNCONFIRMED", rollback["reason"])
                        self.assertEqual("TASK_PRESERVED_FOR_RECONCILIATION", rollback["message"])
                        self.mutations["update_task_details"].assert_called_once()
                        self.mutations["update_task"].assert_called_once()
                        for name in ("update_task_details", "update_task"):
                            self.mutations[name].reset_mock()
                        retry = self.run_sync(mode)
                        self.assertFalse(retry["ok"])
                        self.assertEqual(0, retry["created_tasks"])
                        self.assertEqual("EXISTING_TASK_REQUIRES_RECONCILIATION", retry["failed_items"][0]["message"])
                        self.create.assert_called_once()
                        writeback.assert_called_once()
                        delete.assert_not_called()
                        for mutation in self.mutations.values():
                            mutation.assert_not_called()


@patch.dict(os.environ, ENV, clear=False)
class SyncConfirmationTests(unittest.TestCase):
    def setUp(self):
        stack = self.enterContext(ExitStack())
        self.row = record()
        self.confirmed = record("new-task-id")
        self.post = stack.enter_context(patch.object(sync, "webapp_post"))
        self.create = stack.enter_context(patch.object(sync, "create_planner_task_from_record", return_value={
            "ok": True, "task_id": "new-task-id", "next_response_due": "01/08/2026",
        }))
        self.mark = stack.enter_context(patch.object(sync, "mark_vbqppl_sync_confirmed", return_value="marked"))
        self.delete = stack.enter_context(patch.object(ms_planner, "delete_planner_task"))

    def test_both_flows_read_official_sheet_after_write_and_before_marking(self):
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                calls = Mock()
                for name in ("post", "create", "mark"):
                    mock = getattr(self, name)
                    mock.reset_mock()
                    calls.attach_mock(mock, name)
                self.post.side_effect = [{"ok": True, "data": [self.row]}, {"ok": True}, {"ok": True, "data": [self.confirmed]}]
                result = GraphRecoveryIdempotencyTests.run_sync(mode)
                self.assertTrue(result["ok"])
                self.assertEqual("marked", result["created_items"][0]["sync_marker"])
                writeback = self.post.call_args_list[1].args[1]
                self.assertEqual(187, writeback["row_number"])
                self.assertEqual("new-task-id", writeback["updates"]["Planner Task ID"])
                self.assertEqual([
                    call.post("get_all_records", {}), call.create(self.row),
                    call.post("update_vbqppl_record", writeback), call.post("get_all_records", {}),
                    call.mark("new-task-id"),
                ], calls.mock_calls)

    def test_http_success_without_exact_sheet_binding_does_not_mark(self):
        for reread in (
            {"data": [self.row]},
            {"data": [record("different-task-id")]},
            {"data": [record("new-task-id ")]},
            {"data": [{**self.confirmed, "_rowNumber": 188}]},
            {"data": [{**self.confirmed, "Số hiệu": "different-document"}]},
            {"data": [self.confirmed, {**self.confirmed, "_rowNumber": 188}]},
            {"data": [record("new-task-id", sync.DELETED_SYNC_STATUS)]},
            TimeoutError("read timed out"),
        ):
            with self.subTest(reread=reread):
                self.post.side_effect = [{"data": [self.row]}, {"ok": True}, reread]
                result = sync.sync_webapp_to_planner()
                self.assertFalse(result["ok"])
                failure = result["failed_items"][0]
                self.assertEqual("WRITEBACK_UNCONFIRMED", failure["message"])
                self.assertEqual("new-task-id", failure["task_id"])
        self.mark.assert_not_called()
        self.delete.assert_not_called()

    def test_lost_write_response_can_be_confirmed_by_readback(self):
        self.post.side_effect = [{"data": [self.row]}, TimeoutError(), {"data": [self.confirmed]}]
        result = sync.sync_single_webapp_record_to_planner(row_number=187)
        self.assertTrue(result["ok"])
        self.mark.assert_called_once_with("new-task-id")

    def test_marker_failure_is_reported_by_id_and_can_be_reconciled_without_recreation(self):
        for mode in ("single", "batch"):
            with self.subTest(mode=mode):
                self.create.reset_mock()
                self.mark.reset_mock()
                self.post.reset_mock()
                self.post.side_effect = [
                    {"data": [self.row]}, {"ok": True}, {"data": [self.confirmed]},
                    {"data": [self.confirmed]}, {"data": [self.confirmed]},
                ]
                self.mark.side_effect = [requests.Timeout(), "marked"]
                first = GraphRecoveryIdempotencyTests.run_sync(mode)
                self.assertFalse(first["ok"])
                self.assertEqual(1, first["created_tasks"])
                failure = first["failed_items"][0]
                self.assertEqual("new-task-id", failure["task_id"])
                self.assertEqual("SYNC_MARKER_UNCONFIRMED", failure["message"])
                self.assertTrue(failure["writeback_confirmed"])

                retry = GraphRecoveryIdempotencyTests.run_sync(mode)
                self.assertEqual(0, retry["created_tasks"])
                repair = sync.reconcile_vbqppl_sync_marker("new-task-id")
                self.assertTrue(repair["ok"])
                self.assertEqual("marked", repair["sync_marker"])
                self.create.assert_called_once_with(self.row)
                self.assertEqual([call("new-task-id"), call("new-task-id", dry_run=False)], self.mark.call_args_list)
                self.assertEqual(["get_all_records", "update_vbqppl_record"] + ["get_all_records"] * 3,
                                 [invocation.args[0] for invocation in self.post.call_args_list])
        self.delete.assert_not_called()

    def test_reconcile_requires_unique_existing_sheet_binding(self):
        for rows in (
            [self.row],
            [self.confirmed, {**self.confirmed, "_rowNumber": 188}],
            [{**self.confirmed, "Planner Bucket ID": "historical-bucket"}],
        ):
            with self.subTest(rows=rows):
                self.post.return_value = {"data": rows}
                result = sync.reconcile_vbqppl_sync_marker("new-task-id")
                self.assertFalse(result["ok"])
                self.assertEqual("WRITEBACK_UNCONFIRMED", result["message"])
        self.create.assert_not_called()
        self.mark.assert_not_called()

    def test_batch_continues_after_one_marker_fails(self):
        second = {**self.row, "_rowNumber": 188, "Số hiệu": "297/2026/NĐ-CP"}
        second_confirmed = {**second, "Planner Task ID": "second-task-id"}
        self.post.side_effect = [
            {"data": [self.row, second]},
            {"ok": True}, {"data": [self.confirmed, second]},
            {"ok": True}, {"data": [self.confirmed, second_confirmed]},
        ]
        first_task = self.create.return_value
        self.create.side_effect = [first_task, {**first_task, "task_id": "second-task-id"}]
        self.mark.side_effect = [requests.Timeout(), "marked"]
        result = sync.sync_webapp_to_planner(limit=2)
        self.assertFalse(result["ok"])
        self.assertEqual(2, result["created_tasks"])
        self.assertEqual(["new-task-id"], [item["task_id"] for item in result["failed_items"]])
        self.assertEqual("marked", result["created_items"][1]["sync_marker"])
        self.delete.assert_not_called()


@patch.dict(os.environ, ENV, clear=False)
class PlannerDescriptionMarkerTests(unittest.TestCase):
    task_id = "new-task-id"
    marker = "HAS_VBQPPL_SYNC_CONFIRMED_TASK_ID=new-task-id"

    def setUp(self):
        self.enterContext(patch.object(ms_planner, "get_token", return_value="delegated-token"))
        self.graph = self.enterContext(patch.object(ms_planner, "graph_request", side_effect=self.request))
        self.task = {"id": self.task_id, "planId": "plan-id", "bucketId": "bucket-id", "assignments": {"user-id": {}}}
        self.bucket = {"id": "bucket-id", "planId": "plan-id", "name": "H.A.S – THEO DÕI VÀ THỰC THI VBQPPL"}
        self.details = {"@odata.etag": 'W/"details-v1"', "description": "  Nội dung\r\nDòng thứ hai  ",
                        "checklist": {"item": {"isChecked": True}}, "references": {"link": {}}, "previewType": "checklist"}
        self.conflict_status = None

    def request(self, _token, method, path, *, body=None, headers=None):
        if (method, path) == ("GET", f"/planner/tasks/{self.task_id}"):
            return self.task.copy()
        if (method, path) == ("GET", "/planner/buckets/bucket-id"):
            return self.bucket.copy()
        if (method, path) == ("GET", f"/planner/tasks/{self.task_id}/details"):
            return self.details.copy()
        if (method, path) == ("PATCH", f"/planner/tasks/{self.task_id}/details"):
            if self.conflict_status:
                response = requests.Response()
                response.status_code = self.conflict_status
                self.conflict_status = None
                self.details.update(description="Đã chỉnh sửa đồng thời\n", **{"@odata.etag": 'W/"details-v2"'})
                raise requests.HTTPError(response=response)
            self.details.update(body)
            return None
        self.fail(f"Unexpected Graph request: {method} {path}")

    def patches(self):
        return [invocation for invocation in self.graph.call_args_list if invocation.args[1] == "PATCH"]

    def test_description_only_patch_preserves_text_and_is_idempotent(self):
        expected = self.details["description"] + "\n" + self.marker
        self.assertEqual("marked", ms_planner.mark_vbqppl_sync_confirmed(self.task_id))
        self.assertEqual("already_marked", ms_planner.mark_vbqppl_sync_confirmed(self.task_id))
        self.assertEqual([
            call("delegated-token", "PATCH", f"/planner/tasks/{self.task_id}/details",
                 body={"description": expected}, headers={"If-Match": 'W/"details-v1"'}),
        ], self.patches())

    def test_etag_conflict_rereads_latest_description_before_retry(self):
        for status in (409, 412):
            with self.subTest(status=status):
                self.graph.reset_mock()
                self.details.update(description="Ban đầu", **{"@odata.etag": 'W/"details-v1"'})
                self.conflict_status = status
                self.assertEqual("marked", ms_planner.mark_vbqppl_sync_confirmed(self.task_id))
                first, second = self.patches()
                self.assertEqual({'If-Match': 'W/"details-v1"'}, first.kwargs["headers"])
                self.assertEqual({'If-Match': 'W/"details-v2"'}, second.kwargs["headers"])
                self.assertEqual({"description": "Đã chỉnh sửa đồng thời\n" + self.marker}, second.kwargs["body"])

    def test_outside_plan_or_bucket_and_historical_bucket_never_patch(self):
        for task_changes, bucket_name, error in (
            ({"planId": "other-plan"}, self.bucket["name"], "TASK_OUTSIDE_CONFIGURED_VBQPPL_BUCKET"),
            ({"bucketId": "historical-bucket"}, self.bucket["name"], "TASK_OUTSIDE_CONFIGURED_VBQPPL_BUCKET"),
            ({}, "  PHÁP  CHẾ  ", "HISTORICAL_PHAP_CHE_BUCKET"),
        ):
            with self.subTest(error=error), patch.dict(self.task, task_changes), patch.dict(self.bucket, name=bucket_name):
                with self.assertRaisesRegex(ValueError, error):
                    ms_planner.mark_vbqppl_sync_confirmed(self.task_id)
        self.assertEqual([], self.patches())

    def test_bad_etag_conflicting_marker_and_dry_run_never_patch(self):
        with patch.dict(self.details, {"@odata.etag": "*"}):
            with self.assertRaisesRegex(ValueError, "TASK_DETAILS_ETAG_UNAVAILABLE"):
                ms_planner.mark_vbqppl_sync_confirmed(self.task_id)
        with patch.dict(self.details, description="HAS_VBQPPL_SYNC_CONFIRMED_TASK_ID=another-task"):
            with self.assertRaisesRegex(ValueError, "TASK_DESCRIPTION_HAS_CONFLICTING_MARKERS"):
                ms_planner.mark_vbqppl_sync_confirmed(self.task_id)
        self.assertEqual("would_mark", ms_planner.mark_vbqppl_sync_confirmed(self.task_id, dry_run=True))
        self.assertEqual([], self.patches())


class FakeResponse:
    def __init__(self, status_code: int, payload=None, *, headers=None, json_error: Exception | None = None):
        self.status_code = status_code
        self._payload = payload
        self.headers = headers or {}
        self._json_error = json_error

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 400

    def json(self):
        if self._json_error:
            raise self._json_error
        return self._payload


class SequencedHttp:
    def __init__(self, *, post_items, get_items=()):
        self.post_items = list(post_items)
        self.get_items = list(get_items)
        self.post_calls = []
        self.get_calls = []

    @staticmethod
    def _next(items):
        item = items.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item

    def post(self, url, **kwargs):
        self.post_calls.append((url, kwargs))
        return self._next(self.post_items)

    def get(self, url, **kwargs):
        self.get_calls.append((url, kwargs))
        return self._next(self.get_items)


APPS_SCRIPT_ENV = {
    "APPS_SCRIPT_WEBAPP_URL": "https://script.google.com/macros/s/unit-test/exec",
    "APPS_SCRIPT_TOKEN": "unit-test-public-token",
}
CONTENT_SERVICE_URL = "https://script.googleusercontent.com/macros/echo?user_content_key=unit-test"


class AppsScriptClientRedirectTests(unittest.TestCase):
    def _client(self, *, post_items, get_items=()):
        http = SequencedHttp(post_items=post_items, get_items=get_items)
        return planner_backend.AppsScriptClient(http=http), http

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_redirect_post_then_get_json_uses_one_post_and_one_get(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[FakeResponse(200, {"ok": True, "adminSession": "test-session"}, headers={"Content-Type": "application/json"})],
        )

        result = client.call("verify_admin", {"password": "test-password"})

        self.assertTrue(result["ok"])
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(1, len(http.get_calls))
        self.assertEqual(planner_backend.WEBAPP_ADMIN_TIMEOUT_SECONDS, http.post_calls[0][1]["timeout"])
        self.assertFalse(http.post_calls[0][1]["allow_redirects"])
        self.assertEqual(planner_backend.WEBAPP_CONTENTSERVICE_TIMEOUT_SECONDS, http.get_calls[0][1]["timeout"])
        self.assertFalse(http.get_calls[0][1]["allow_redirects"])

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_retries_contentservice_get_without_reposting(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[
                FakeResponse(502, {}),
                FakeResponse(200, {"ok": True, "adminSession": "test-session"}, headers={"Content-Type": "application/json"}),
            ],
        )
        with patch.object(planner_backend.time, "sleep") as sleep:
            result = client.call("verify_admin", {"password": "test-password"})

        self.assertTrue(result["ok"])
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(2, len(http.get_calls))
        sleep.assert_called_once_with(0.5)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_retries_non_json_contentservice_response_without_reposting(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[
                FakeResponse(200, "<html>temporary response</html>", headers={"Content-Type": "text/html"}),
                FakeResponse(200, {"ok": True}, headers={"Content-Type": "application/json"}),
            ],
        )
        with patch.object(planner_backend.time, "sleep") as sleep:
            result = client.call("verify_admin", {"password": "test-password"})

        self.assertTrue(result["ok"])
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(2, len(http.get_calls))
        sleep.assert_called_once_with(0.5)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_retries_malformed_json_contentservice_response_without_reposting(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[
                FakeResponse(
                    200,
                    headers={"Content-Type": "application/json"},
                    json_error=ValueError("invalid JSON"),
                ),
                FakeResponse(200, {"ok": True}, headers={"Content-Type": "application/json"}),
            ],
        )
        with patch.object(planner_backend.time, "sleep") as sleep:
            result = client.call("verify_admin", {"password": "test-password"})

        self.assertTrue(result["ok"])
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(2, len(http.get_calls))
        sleep.assert_called_once_with(0.5)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_retries_non_object_json_contentservice_response_without_reposting(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[
                FakeResponse(200, ["not", "an", "object"], headers={"Content-Type": "application/json"}),
                FakeResponse(200, {"ok": True}, headers={"Content-Type": "application/json"}),
            ],
        )
        with patch.object(planner_backend.time, "sleep") as sleep:
            result = client.call("verify_admin", {"password": "test-password"})

        self.assertTrue(result["ok"])
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(2, len(http.get_calls))
        sleep.assert_called_once_with(0.5)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_contentservice_get_exhaustion_does_not_repost(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": CONTENT_SERVICE_URL})],
            get_items=[FakeResponse(502, {}), FakeResponse(502, {}), FakeResponse(502, {})],
        )
        with patch.object(planner_backend.time, "sleep"):
            with self.assertRaises(planner_backend.ApiProblem) as caught:
                client.call("verify_admin", {"password": "test-password"})

        self.assertEqual("APPS_SCRIPT_UNAVAILABLE", caught.exception.code)
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual(3, len(http.get_calls))

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_rejects_untrusted_redirect_without_following_it(self):
        client, http = self._client(
            post_items=[FakeResponse(302, headers={"Location": "https://attacker.example/redirect"})],
        )

        with self.assertRaises(planner_backend.ApiProblem) as caught:
            client.call("verify_admin", {"password": "test-password"})

        self.assertEqual("APPS_SCRIPT_UNAVAILABLE", caught.exception.code)
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual([], http.get_calls)
        self.assertNotIn("attacker.example", caught.exception.message)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_ordinary_action_keeps_post_retry_policy(self):
        client, http = self._client(
            post_items=[FakeResponse(502, {}), FakeResponse(200, {"ok": True, "data": []})],
        )
        with patch.object(planner_backend.time, "sleep") as sleep:
            result = client.call("get_all_records")

        self.assertTrue(result["ok"])
        self.assertEqual(2, len(http.post_calls))
        self.assertEqual([], http.get_calls)
        self.assertEqual(planner_backend.WEBAPP_TIMEOUT_SECONDS, http.post_calls[0][1]["timeout"])
        self.assertNotIn("allow_redirects", http.post_calls[0][1])
        sleep.assert_called_once_with(0.5)

    @patch.dict(os.environ, APPS_SCRIPT_ENV, clear=False)
    def test_verify_admin_post_timeout_is_not_retried(self):
        client, http = self._client(post_items=[planner_backend.requests.Timeout("timed out")])

        with self.assertRaises(planner_backend.ApiProblem) as caught:
            client.call("verify_admin", {"password": "test-password"})

        self.assertEqual("APPS_SCRIPT_UNAVAILABLE", caught.exception.code)
        self.assertEqual(1, len(http.post_calls))
        self.assertEqual([], http.get_calls)


if __name__ == "__main__":
    unittest.main()
