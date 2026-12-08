"""大模型结构化结果的本地类型和证据校验。"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
import re


def _number(value: Any, integer: bool = False) -> int | float | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return int(value) if integer and float(value).is_integer() else value
    if isinstance(value, str):
        cleaned = re.sub(r"[,，￥¥$€£\s]", "", value)
        try:
            number = float(cleaned)
            if integer:
                return int(number) if number.is_integer() else None
            return number
        except ValueError:
            return None
    return None


def _boolean(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "是", "有", "1", "yes"}:
            return True
        if normalized in {"false", "否", "无", "0", "no"}:
            return False
    return None


def normalize_value(value: Any, field: dict[str, Any]) -> tuple[Any, str | None]:
    if value is None or value == "":
        return None, "必填字段缺失" if field.get("required") else None
    value_type = field["value_type"]
    if value_type == "text":
        return str(value).strip(), None
    if value_type in {"number", "amount", "integer"}:
        number = _number(value, integer=value_type == "integer")
        return (number, None) if number is not None else (value, f"无法转换为{field['display_name']}要求的数字类型")
    if value_type == "boolean":
        boolean = _boolean(value)
        return (boolean, None) if boolean is not None else (value, "无法转换为布尔值")
    if value_type == "date":
        try:
            return date.fromisoformat(str(value).strip()).isoformat(), None
        except ValueError:
            return value, "日期必须使用 YYYY-MM-DD 格式"
    if value_type == "datetime":
        try:
            return datetime.fromisoformat(str(value).strip()).isoformat(), None
        except ValueError:
            return value, "日期时间格式无效"
    if value_type == "enum":
        text = str(value).strip()
        allowed = field.get("enum_values") or []
        return (text, None) if not allowed or text in allowed else (text, f"枚举值不在允许范围：{', '.join(allowed)}")
    return value, "未知字段类型"


def validate_record(
    data: dict[str, Any], evidence: dict[str, str], fields: list[dict[str, Any]],
    source_text: str,
) -> tuple[dict[str, Any], dict[str, str], list[str]]:
    normalized: dict[str, Any] = {}
    accepted_evidence: dict[str, str] = {}
    issues: list[str] = []
    allowed_keys = {field["field_key"] for field in fields}
    unexpected = set(data) - allowed_keys
    if unexpected:
        issues.append(f"模型返回了未定义字段：{', '.join(sorted(unexpected))}")
    for field in fields:
        key = field["field_key"]
        value, issue = normalize_value(data.get(key), field)
        normalized[key] = value
        if issue:
            issues.append(f"{field['display_name']}：{issue}")
        proof = str(evidence.get(key, "")).strip()
        if proof and proof in source_text:
            accepted_evidence[key] = proof
        elif proof:
            issues.append(f"{field['display_name']}：证据不在原始行中")
    return normalized, accepted_evidence, issues
