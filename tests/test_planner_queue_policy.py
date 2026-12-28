import json
import os
import threading
import unittest
from unittest.mock import Mock, patch

import requests

import ms_planner
import planner_queue_policy as policy
import planner_sync_server as server
from test_planner_sync_security import TEST_SECRET, build_signed_headers


class PlannerQueuePolicyTests(unittest.TestCase):
    def test_previously_signed_envelope_cannot_create_when_queue_is_enabled(self):
        body = json.dumps({"so_hieu": "fixture", "dry_run": False}).encode()
        path = "/sync-webapp-to-planner"
        headers = build_signed_headers(path, body)
        headers["Content-Type"] = "application/json"
        with (patch.dict(os.environ, {"PLANNER_QUEUE_ENABLED": "true", "PLANNER_SYNC_SHARED_SECRET": TEST_SECRET}),
              patch.object(server, "get_sync_module") as pipeline,
              server.PlannerHTTPServer(("127.0.0.1", 0), server.PlannerSyncHandler) as listener):
            worker = threading.Thread(target=listener.serve_forever, daemon=True)
            worker.start()
            try:
                response = requests.post(f"http://127.0.0.1:{listener.server_port}{path}",
                                         data=body, headers=headers, timeout=5)
            finally:
                listener.shutdown()
                worker.join(5)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json()["error_code"], "PLANNER_QUEUE_REQUIRED")
        pipeline.assert_not_called()

    def test_direct_mode_requires_two_explicitly_disabled_sides(self):
        client = Mock()
        with patch.object(policy.importlib, "import_module", return_value=client):
            for local, backend in (("true", False), ("false", True), ("false", None), ("typo", False)):
                with self.subTest(local=local, backend=backend), patch.dict(os.environ, {"PLANNER_QUEUE_ENABLED": local}):
                    client.webapp_post.return_value = {"queue_enabled": backend, "legacy_create_allowed": True}
                    with self.assertRaises(policy.LegacyPlannerCreateDisabled):
                        policy.require_legacy_create_allowed()
            with patch.dict(os.environ, {"PLANNER_QUEUE_ENABLED": "false"}):
                client.webapp_post.side_effect = TimeoutError()
                with self.assertRaises(policy.LegacyPlannerCreateDisabled):
                    policy.require_legacy_create_allowed()
                client.webapp_post.side_effect = None
                client.webapp_post.return_value = {"queue_enabled": False, "legacy_create_allowed": False}
                with self.assertRaises(policy.LegacyPlannerCreateDisabled):
                    policy.require_legacy_create_allowed()
                client.webapp_post.return_value = {"queue_enabled": False, "legacy_create_allowed": True}
                policy.require_legacy_create_allowed()

    def test_graph_post_requires_policy_or_successful_queue_fence(self):
        record = {"Số hiệu": "fixture-number", "Tên văn bản": "Fixture"}
        with (patch.dict(os.environ, {"PLANNER_QUEUE_ENABLED": "true"}),
              patch.object(ms_planner, "get_required_env", return_value="fixture"),
              patch.object(ms_planner, "graph_request", return_value={"id": "fixture-task"}) as graph):
            with self.assertRaises(policy.LegacyPlannerCreateDisabled):
                ms_planner.create_task("fixture", record)
            with self.assertRaises(TimeoutError):
                ms_planner.create_task("fixture", record, before_create=Mock(side_effect=TimeoutError()))
            graph.assert_not_called()
            fence = Mock()
            fence.attach_mock(graph, "graph")
            ms_planner.create_task("fixture", record, before_create=fence)
            self.assertEqual([entry[0] for entry in fence.mock_calls], ["", "graph"])
