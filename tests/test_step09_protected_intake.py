"""Regression coverage for replaying documents protected by the intake workflow."""

from importlib import import_module
import unittest


step09 = import_module("09_validate_pipeline_result")


class ProtectedIntakeTests(unittest.TestCase):
    def test_protection_is_reported_separately_from_id_conflicts(self):
        def response(reason):
            return {
                "status": "sent",
                "result": {
                    "ok": True,
                    "result": {"write_result": {"action": "skipped", "reason_code": reason}},
                },
            }

        results = [
            response("INTAKE_STATUS_PROTECTED"),
            response("DOCUMENT_ID_CONFLICT"),
        ]
        summary = step09.summarize_step08({"results": results}, {}, {})
        self.assertEqual(summary["sent_protected_count"], 1)
        self.assertEqual(summary["sent_webapp_skipped_count"], 1)
        self.assertEqual(summary["result_error_count"], 1)
        self.assertEqual(summary["sent_without_match_report_count"], 0)
        self.assertEqual(summary["result_errors"][0]["_reason_code"], "DOCUMENT_ID_CONFLICT")
