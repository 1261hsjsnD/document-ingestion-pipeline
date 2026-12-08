"""结构化记录导出。"""

from __future__ import annotations

from io import BytesIO, StringIO
import csv
import json
from typing import Any


def _safe_sheet_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def records_json(records: list[dict[str, Any]]) -> bytes:
    return json.dumps([item["data"] for item in records], ensure_ascii=False, indent=2).encode("utf-8")


def records_csv(records: list[dict[str, Any]], fields: list[dict[str, Any]]) -> bytes:
    output = StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow([field["display_name"] for field in fields])
    for record in records:
        writer.writerow([_safe_sheet_value(record["data"].get(field["field_key"])) for field in fields])
    return ("\ufeff" + output.getvalue()).encode("utf-8")


def records_xlsx(records: list[dict[str, Any]], fields: list[dict[str, Any]]) -> bytes:
    from openpyxl import Workbook

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "结构化结果"
    sheet.append([field["display_name"] for field in fields])
    for record in records:
        sheet.append([_safe_sheet_value(record["data"].get(field["field_key"])) for field in fields])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    output = BytesIO()
    workbook.save(output)
    workbook.close()
    return output.getvalue()
