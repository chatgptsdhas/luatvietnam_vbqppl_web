import argparse
import json
import os
import sys
import time
from datetime import date, datetime
from typing import Any

import requests
from dotenv import load_dotenv
from ms_planner import create_planner_task_from_record, mark_vbqppl_sync_confirmed, parse_ddmmyyyy


WEBAPP_TIMEOUT_SECONDS = 60
WEBAPP_REQUEST_MAX_ATTEMPTS = 3
WEBAPP_REQUEST_RETRY_DELAY_SECONDS = 0.5
DEFAULT_RECORD_ACTION = "get_all_records"
VBQPPL_UPDATE_ACTION = "update_vbqppl_record"
CREATED_SYNC_STATUS = "Đã tạo task Planner"
DELETED_SYNC_STATUS = "Đã xóa task Planner"
DEBUG_SKIP_UNKNOWN = "unknown"


def setup_utf8_stdio() -> None:
    for stream_name in ("stdout", "stderr"):
        stream = getattr(sys, stream_name, None)
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


setup_utf8_stdio()
load_dotenv()


def get_required_env(name: str) -> str:
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"Thiếu biến môi trường {name} trong .env")
    return value


def get_optional_env(name: str, default: str = "") -> str:
    return os.getenv(name, default).strip()


def now_text() -> str:
    return datetime.now().strftime("%d/%m/%Y %H:%M:%S")


def webapp_post(action: str, payload: dict) -> dict:
    url = get_required_env("APPS_SCRIPT_WEBAPP_URL")
    token = get_required_env("APPS_SCRIPT_TOKEN")
    # P0: update_vbqppl_record là action máy-máy (nhóm B) — WebApp.js chỉ còn chấp nhận đúng
    # APPS_SCRIPT_SERVICE_TOKEN cho nhóm này (đã bỏ fallback về APPS_SCRIPT_TOKEN cũ). Luôn gửi
    # kèm service_token kể cả với action đọc (get_all_records) để dùng chung 1 hàm gọi API.
    service_token = get_required_env("APPS_SCRIPT_SERVICE_TOKEN")
    body = {
        "token": token,
        "service_token": service_token,
        "action": action,
        "payload": payload or {},
    }

    last_error: Exception | None = None
    response = None

    for attempt in range(1, WEBAPP_REQUEST_MAX_ATTEMPTS + 1):
        try:
            response = requests.post(url, json=body, timeout=WEBAPP_TIMEOUT_SECONDS)
            if response.ok:
                try:
                    data = response.json()
                except ValueError:
                    # ContentService dùng URL script.googleusercontent.com tạm thời. URL
                    # này đôi khi trả HTML/404 ngay sau redirect; POST lại tạo URL mới.
                    last_error = RuntimeError("WebApp API không trả JSON hợp lệ.")
                else:
                    if data.get("ok") is False:
                        message = data.get("message") or data.get("error") or "WebApp API trả ok=false."
                        raise RuntimeError(str(message))
                    return data
            else:
                last_error = requests.HTTPError(f"WebApp API HTTP {response.status_code}")
        except requests.RequestException as exc:
            last_error = exc

        retryable_status = response is None or response.status_code in (404, 408, 429) or response.status_code >= 500
        if attempt < WEBAPP_REQUEST_MAX_ATTEMPTS and retryable_status:
            time.sleep(WEBAPP_REQUEST_RETRY_DELAY_SECONDS * attempt)
            continue
        break

    if response is not None:
        print(f"status_code: {response.status_code}")
    raise last_error or RuntimeError("WebApp API không phản hồi.")


def extract_records(response: Any) -> list[dict]:
    if isinstance(response, list):
        return [row for row in response if isinstance(row, dict)]

    if not isinstance(response, dict):
        return []

    data = response.get("data")
    if isinstance(data, list):
        return [row for row in data if isinstance(row, dict)]

    result = response.get("result")
    if isinstance(result, list):
        return [row for row in result if isinstance(row, dict)]

    if isinstance(result, dict):
        nested_data = result.get("data")
        if isinstance(nested_data, list):
            return [row for row in nested_data if isinstance(row, dict)]

    return []


def get_records(action: str = DEFAULT_RECORD_ACTION) -> list[dict]:
    response = webapp_post(action, {})
    return extract_records(response)


_RECORD_DATE_FIELDS_TO_TRY = [
    "Ngày chuyển trạng thái",
    "Ngày Python quét",
    "Planner Last Sync",
]


def clean_text(value: Any) -> str:
    return str(value or "").strip()


def _parse_date_flexible(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    text = str(value or "").strip()
    if not text:
        return None

    for fmt in ("%d/%m/%Y", "%d/%m/%Y %H:%M:%S", "%Y-%m-%d"):
        try:
            parsed = datetime.strptime(text, fmt)
            return parsed.date()
        except ValueError:
            continue

    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        return datetime.fromisoformat(iso).date()
    except ValueError:
        return None


def get_create_from_date() -> date | None:
    value = get_optional_env("PLANNER_CREATE_FROM_DATE")
    if not value:
        return None
    try:
        return parse_ddmmyyyy(value)
    except ValueError:
        print(f"PLANNER_CREATE_FROM_DATE='{value}' không đúng định dạng dd/MM/YYYY, bỏ qua filter ngày.")
        return None


def get_create_from_date_debug() -> tuple[str, date | None, bool]:
    value = get_optional_env("PLANNER_CREATE_FROM_DATE")
    if not value:
        return "", None, True
    try:
        return value, parse_ddmmyyyy(value), True
    except ValueError:
        return value, None, False


def get_record_date(record: dict) -> date | None:
    parsed, _, _ = get_record_date_debug_state(record)
    return parsed


def get_record_date_debug_state(record: dict) -> tuple[date | None, str, str]:
    first_raw_date = ""
    for field in _RECORD_DATE_FIELDS_TO_TRY:
        raw = clean_text(record.get(field))
        if not raw:
            continue
        if not first_raw_date:
            first_raw_date = raw
        parsed = _parse_date_flexible(raw)
        if parsed:
            return parsed, raw, "ok"
    return None, first_raw_date, "invalid" if first_raw_date else "missing"


def should_create_planner_task(record: dict) -> tuple[bool, str]:
    if not record.get("_rowNumber"):
        return False, "missing _rowNumber"
    if not clean_text(record.get("Số hiệu")):
        return False, "missing Số hiệu"
    if not clean_text(record.get("Tên văn bản")):
        return False, "missing Tên văn bản"
    if clean_text(record.get("Planner Task ID")):
        return False, "already has Planner Task ID"
    if clean_text(record.get("Planner Sync Status")) == CREATED_SYNC_STATUS:
        return False, "Planner Sync Status already created"
    create_from = get_create_from_date()
    if create_from is not None:
        record_date = get_record_date(record)
        if record_date is None:
            return False, "không xác định được ngày của record"
        if record_date < create_from:
            return False, f"ngày record {record_date} < PLANNER_CREATE_FROM_DATE {create_from}"
    return True, ""


def is_record_transferred_or_eligible(record: dict) -> bool:
    process_status = clean_text(record.get("Trạng thái xử lý")).lower()
    approval_status = clean_text(record.get("Trạng thái duyệt")).lower()
    if "đã chuyển" in process_status:
        return True
    if "đã kiểm tra" in approval_status:
        return True
    return False


def classify_skip_reason(record: dict, raw_reason: str) -> str:
    sync_status = clean_text(record.get("Planner Sync Status"))

    if raw_reason.startswith("missing "):
        return "missing_required_field"
    if raw_reason == "already has Planner Task ID":
        if sync_status == DELETED_SYNC_STATUS:
            return "deleted_planner_task"
        return "has_planner_task_id"
    if raw_reason.startswith("ngày record "):
        return "before_create_from_date"
    if raw_reason == "không xác định được ngày của record":
        _, _, date_state = get_record_date_debug_state(record)
        if date_state == "missing":
            return "missing_create_date"
        if date_state == "invalid":
            return "invalid_create_date"
    if raw_reason in ("status_not_eligible", "not_transferred_or_not_eligible"):
        return "status_not_eligible"
    if raw_reason == "Planner Sync Status already created":
        return DEBUG_SKIP_UNKNOWN
    if sync_status == DELETED_SYNC_STATUS:
        return "deleted_planner_task"
    if clean_text(record.get("Planner Task ID")):
        return "has_planner_task_id"
    if not is_record_transferred_or_eligible(record):
        return "status_not_eligible"
    return DEBUG_SKIP_UNKNOWN


def build_skip_debug_row(record: dict, raw_reason: str) -> dict:
    create_from_raw, _, _ = get_create_from_date_debug()
    parsed_record_date, raw_record_date, _ = get_record_date_debug_state(record)
    return {
        "row_number": record.get("_rowNumber"),
        "Số hiệu": clean_text(record.get("Số hiệu")),
        "Tên văn bản": clean_text(record.get("Tên văn bản")),
        "Planner Task ID": clean_text(record.get("Planner Task ID")),
        "Planner Sync Status": clean_text(record.get("Planner Sync Status")),
        "Ngày hiệu lực": clean_text(record.get("Ngày hiệu lực")),
        "Ngày chuyển trạng thái": clean_text(record.get("Ngày chuyển trạng thái")),
        "raw_record_date": raw_record_date,
        "parsed_record_date": parsed_record_date.isoformat() if parsed_record_date else "",
        "PLANNER_CREATE_FROM_DATE": create_from_raw,
        "skip_reason": classify_skip_reason(record, raw_reason),
        "raw_skip_reason": raw_reason,
        "record_keys": list(record.keys()),
    }


def print_skip_debug(skipped_records: list[dict]) -> None:
    debug_rows = [
        build_skip_debug_row(item["record"], item["reason"])
        for item in skipped_records
    ]
    print("SKIP DEBUG - records bị skip:")
    print(json.dumps(debug_rows, ensure_ascii=False, indent=2))


def update_record_with_planner_info(record: dict, task_result: dict) -> dict:
    row_number = record.get("_rowNumber")
    if not row_number:
        raise ValueError("Record thiếu _rowNumber, không thể update Google Sheet.")

    updates = {
        "Planner Task ID": task_result["task_id"],
        "Planner Plan ID": get_required_env("PLANNER_PLAN_ID"),
        "Planner Bucket ID": get_required_env("PLANNER_BUCKET_ID_PHAP_CHE"),
        "Planner Bucket Name": get_optional_env("PLANNER_BUCKET_NAME", "Pháp chế"),
        "Planner Task URL": task_result.get("planner_web_url", ""),
        "Planner Sync Status": "Đã tạo task Planner",
        "Planner Last Sync": now_text(),
        "Current PIC": get_optional_env("PLANNER_INITIAL_ASSIGNEE_EMAILS"),
        "Current Checkpoint": "Phân tích sơ bộ",
        "Next Response Due": task_result["next_response_due"],
    }

    payload = {"row_number": row_number, "updates": updates}
    if "_planner_job" in record:
        payload["planner_job"] = record["_planner_job"]
    return webapp_post(VBQPPL_UPDATE_ACTION, payload)


def summarize_record(record: dict) -> dict:
    return {
        "_rowNumber": record.get("_rowNumber"),
        "Số hiệu": record.get("Số hiệu", ""),
        "Tên văn bản": record.get("Tên văn bản", ""),
        "Planner Task ID": record.get("Planner Task ID", ""),
        "Planner Sync Status": record.get("Planner Sync Status", ""),
    }


def find_record_for_planner_sync(
    records: list[dict],
    row_number: int | str | None = None,
    so_hieu: str = "",
) -> dict | None:
    target_row_number = clean_text(row_number)
    target_so_hieu = clean_text(so_hieu)

    if target_row_number:
        for record in records:
            if clean_text(record.get("_rowNumber")) == target_row_number:
                return record

    if target_so_hieu:
        for record in records:
            if clean_text(record.get("Số hiệu")) == target_so_hieu:
                return record

    return None


def read_confirmed_task_record(task_id: str, *, expected_record: dict | None = None) -> dict:
    if not task_id:
        raise ValueError("MISSING_PLANNER_TASK_ID")

    # get_all_records reads the official VBQPPL sheet. The write API can return
    # success even when the requested column is missing from its headers.
    matches = [row for row in get_records(DEFAULT_RECORD_ACTION) if clean_text(row.get("Planner Task ID")) == task_id]
    if len(matches) != 1:
        raise ValueError("TASK_ID_NOT_UNIQUE_IN_VBQPPL" if matches else "TASK_ID_NOT_FOUND_IN_VBQPPL")
    row = matches[0]
    row_number = clean_text(row.get("_rowNumber"))
    so_hieu = clean_text(row.get("Số hiệu"))
    if (row.get("Planner Task ID") != task_id or not row_number or not so_hieu
            or clean_text(row.get("Planner Sync Status")) == DELETED_SYNC_STATUS):
        raise ValueError("INVALID_VBQPPL_TASK_BINDING")
    if expected_record is not None and (row_number, so_hieu) != (
        clean_text(expected_record.get("_rowNumber")), clean_text(expected_record.get("Số hiệu"))
    ):
        raise ValueError("TASK_ID_BOUND_TO_DIFFERENT_VBQPPL_RECORD")
    for field, env_name in (("Planner Plan ID", "PLANNER_PLAN_ID"), ("Planner Bucket ID", "PLANNER_BUCKET_ID_PHAP_CHE")):
        stored_id = clean_text(row.get(field))
        if stored_id and stored_id != get_required_env(env_name):
            raise ValueError("VBQPPL_TASK_BINDING_OUTSIDE_CONFIGURED_BUCKET")
    return row


def marker_error_detail(exc: Exception) -> str:
    if isinstance(exc, requests.HTTPError) and exc.response is not None:
        return f"Microsoft Graph HTTP {exc.response.status_code}"
    if isinstance(exc, ValueError):
        return str(exc)
    return type(exc).__name__


def reconcile_vbqppl_sync_marker(task_id: str, *, dry_run: bool = False) -> dict:
    """Repair the marker for one existing Sheet binding without creating a task."""
    task_id = clean_text(task_id)
    result = {"ok": False, "task_id": task_id, "dry_run": dry_run, "writeback_confirmed": False}
    try:
        row = read_confirmed_task_record(task_id)
        result.update(row_number=row["_rowNumber"], writeback_confirmed=True)
        result["sync_marker"] = mark_vbqppl_sync_confirmed(task_id, dry_run=dry_run)
    except Exception as exc:
        result["message"] = "SYNC_MARKER_UNCONFIRMED" if result["writeback_confirmed"] else "WRITEBACK_UNCONFIRMED"
        result["detail"] = marker_error_detail(exc)
    else:
        result["ok"] = True
    return result


def sync_record_to_planner(record: dict, *, before_create=None) -> tuple[dict | None, dict | None]:
    row_number = record.get("_rowNumber")
    so_hieu = clean_text(record.get("Số hiệu"))
    print(f"Tạo Planner task cho row={row_number} | {so_hieu}")
    failure = {"row_number": row_number, "so_hieu": so_hieu, "task_id": "", "rollback_result": None}
    try:
        task_result = (create_planner_task_from_record(record, before_create=before_create)
                       if before_create else create_planner_task_from_record(record))
    except Exception as exc:
        return None, {**failure, "message": str(exc)}

    task_id = clean_text(task_result.get("task_id"))
    failure["task_id"] = task_id
    if not task_result.get("ok") or task_result.get("reused_existing"):
        return None, {
            **failure,
            "message": task_result.get("message", "create_planner_task_from_record failed"),
            "rollback_result": task_result.get("rollback_result"),
            "error_code": task_result.get("error_code", ""),
        }

    update_result = None
    write_error = None
    try:
        if task_id:
            update_result = update_record_with_planner_info(record, task_result)
    except Exception as exc:
        # A response can be lost after Sheets stores the ID. Use the same read
        # back check regardless of whether the write was acknowledged.
        write_error = marker_error_detail(exc)
    try:
        read_confirmed_task_record(task_id, expected_record=record)
    except Exception as exc:
        return None, {
            **failure,
            "message": "WRITEBACK_UNCONFIRMED",
            "detail": marker_error_detail(exc),
            "writeback_error": write_error,
            "writeback_confirmed": False,
            "rollback_result": {
                "attempted": False,
                "task_id": task_id,
                "reason": "WRITEBACK_UNCONFIRMED",
                "message": "TASK_PRESERVED_FOR_RECONCILIATION",
            },
        }

    created = {
        "row_number": row_number,
        "task_id": task_id,
        "title": task_result.get("title", ""),
        "reused_existing": False,
        "update_result": update_result,
        "writeback_confirmed": True,
    }
    try:
        created["sync_marker"] = mark_vbqppl_sync_confirmed(task_id)
    except Exception as exc:
        created["sync_marker"] = "unconfirmed"
        return created, {
            **failure,
            "message": "SYNC_MARKER_UNCONFIRMED",
            "detail": marker_error_detail(exc),
            "writeback_confirmed": True,
        }
    return created, None


def sync_single_webapp_record_to_planner(
    row_number: int | str | None = None,
    so_hieu: str = "",
    dry_run: bool = False,
) -> dict:
    if not clean_text(row_number) and not clean_text(so_hieu):
        raise ValueError("Cần truyền row_number hoặc so_hieu để đồng bộ đúng record.")

    records = get_records(DEFAULT_RECORD_ACTION)
    record = find_record_for_planner_sync(records, row_number=row_number, so_hieu=so_hieu)

    if not record:
        summary = {
            "ok": False,
            "dry_run": dry_run,
            "action": DEFAULT_RECORD_ACTION,
            "target_row_number": clean_text(row_number),
            "target_so_hieu": clean_text(so_hieu),
            "total_records": len(records),
            "created_tasks": 0,
            "failed_records": 1,
            "message": "Không tìm thấy record trong sheet VBQPPL.",
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    should_create, reason = should_create_planner_task(record)
    if not should_create:
        summary = {
            "ok": True,
            "dry_run": dry_run,
            "action": DEFAULT_RECORD_ACTION,
            "target_row_number": record.get("_rowNumber"),
            "target_so_hieu": clean_text(record.get("Số hiệu")),
            "total_records": len(records),
            "skipped_records": 1,
            "created_tasks": 0,
            "failed_records": 0,
            "skip_reason": classify_skip_reason(record, reason),
            "raw_skip_reason": reason,
            "record": summarize_record(record),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    if dry_run:
        summary = {
            "ok": True,
            "dry_run": True,
            "action": DEFAULT_RECORD_ACTION,
            "target_row_number": record.get("_rowNumber"),
            "target_so_hieu": clean_text(record.get("Số hiệu")),
            "total_records": len(records),
            "records_to_process": 1,
            "created_tasks": 0,
            "failed_records": 0,
            "record": summarize_record(record),
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    created, failure = sync_record_to_planner(record)
    summary = {
        "ok": failure is None,
        "dry_run": False,
        "action": DEFAULT_RECORD_ACTION,
        "target_row_number": record.get("_rowNumber"),
        "target_so_hieu": clean_text(record.get("Số hiệu")),
        "total_records": len(records),
        "created_tasks": int(created is not None),
        "failed_records": int(failure is not None),
        "reused_existing": False,
        "created_items": [created] if created else [],
        "failed_items": [failure] if failure else [],
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def sync_webapp_to_planner(
    limit: int = 1,
    dry_run: bool = False,
    action: str = DEFAULT_RECORD_ACTION,
    debug_skip: bool = False,
) -> dict:
    if action != DEFAULT_RECORD_ACTION and not dry_run:
        raise ValueError(f"Action {action} chỉ được dùng với --dry-run; tạo Planner task chỉ lấy từ sheet VBQPPL.")

    records = get_records(action)
    skipped_records: list[dict] = []
    candidate_records: list[dict] = []
    created_tasks: list[dict] = []
    failed_records: list[dict] = []

    for record in records:
        should_create, reason = should_create_planner_task(record)
        if not should_create:
            skipped_records.append({"record": record, "reason": reason})
            continue
        candidate_records.append(record)

    if limit and limit > 0:
        records_to_process = candidate_records[:limit]
    else:
        records_to_process = candidate_records

    if debug_skip:
        print_skip_debug(skipped_records)

    if dry_run:
        print("DRY RUN - records sẽ tạo Planner task:")
        print(json.dumps([summarize_record(row) for row in records_to_process], ensure_ascii=False, indent=2))
        summary = {
            "ok": True,
            "dry_run": True,
            "action": action,
            "total_records": len(records),
            "skipped_records": len(skipped_records),
            "candidate_records": len(candidate_records),
            "records_to_process": len(records_to_process),
            "created_tasks": 0,
            "failed_records": 0,
        }
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        return summary

    for record in records_to_process:
        created, failure = sync_record_to_planner(record)
        if created:
            created_tasks.append(created)
        if failure:
            failed_records.append(failure)

    summary = {
        "ok": len(failed_records) == 0,
        "dry_run": False,
        "action": action,
        "total_records": len(records),
        "skipped_records": len(skipped_records),
        "candidate_records": len(candidate_records),
        "records_to_process": len(records_to_process),
        "created_tasks": len(created_tasks),
        "failed_records": len(failed_records),
        "reused_existing": False,
        "created_items": created_tasks,
        "failed_items": failed_records,
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description="Đồng bộ record WebApp/Google Sheet sang Microsoft Planner.")
    parser.add_argument("--limit", type=int, default=1, help="Giới hạn số record tạo task. Dùng 0 để không giới hạn.")
    parser.add_argument("--dry-run", action="store_true", help="Chỉ kiểm tra, không ghi thay đổi.")
    parser.add_argument("--reconcile-task-id", help="Đối soát và bổ sung dấu xác nhận cho một Planner Task ID đã lưu trong VBQPPL.")
    parser.add_argument(
        "--debug-skip",
        action="store_true",
        help="In mọi record bị skip kèm skip_reason để kiểm tra vì sao không tạo Planner task.",
    )
    parser.add_argument(
        "--action",
        default=DEFAULT_RECORD_ACTION,
        choices=["get_pending_records", "get_all_records"],
        help="WebApp action để lấy dữ liệu. Mặc định lấy sheet VBQPPL; get_pending_records chỉ dùng với --dry-run.",
    )
    args = parser.parse_args()

    if args.reconcile_task_id is not None:
        if args.action != DEFAULT_RECORD_ACTION:
            parser.error("--reconcile-task-id chỉ đọc sheet VBQPPL chính thức.")
        result = reconcile_vbqppl_sync_marker(args.reconcile_task_id, dry_run=args.dry_run)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["ok"]:
            sys.exit(1)
        return

    sync_webapp_to_planner(limit=args.limit, dry_run=args.dry_run, action=args.action, debug_skip=args.debug_skip)


if __name__ == "__main__":
    main()
