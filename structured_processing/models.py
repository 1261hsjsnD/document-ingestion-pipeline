"""结构化模板和大模型响应模型。"""

from __future__ import annotations

from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator, model_validator


VALUE_TYPES = {"text", "integer", "number", "amount", "date", "datetime", "boolean", "enum"}


class StructureField(BaseModel):
    field_key: str = Field(min_length=1, max_length=64, pattern=r"^[\w\-]+$")
    display_name: str = Field(min_length=1, max_length=80)
    value_type: Literal["text", "integer", "number", "amount", "date", "datetime", "boolean", "enum"] = "text"
    required: bool = False
    description: str = Field(default="", max_length=300)
    enum_values: list[str] = Field(default_factory=list, max_length=100)

    @field_validator("enum_values")
    @classmethod
    def validate_enum_values(cls, value: list[str]) -> list[str]:
        cleaned = list(dict.fromkeys(item.strip() for item in value if item.strip()))
        return cleaned


class ModelRecord(BaseModel):
    source_row: int | None = Field(default=None, ge=1)
    data: dict[str, Any]
    evidence: dict[str, str] = Field(default_factory=dict)
    confidence: Literal["高", "中", "低"] = "低"


class ModelRecordsPayload(BaseModel):
    records: list[ModelRecord] = Field(max_length=200)


_ColumnTitle = Annotated[str, StringConstraints(max_length=300)]
_CellText = Annotated[str, StringConstraints(max_length=4096)]
_TableRow = Annotated[list[_CellText | None], Field(min_length=1, max_length=100)]


class PageTable(BaseModel):
    """视觉模型从一页图片读出的表格，保留原列顺序。"""

    model_config = ConfigDict(extra="forbid")
    title: _ColumnTitle | None
    headers: list[_ColumnTitle] = Field(min_length=1, max_length=100)
    rows: list[_TableRow] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def validate_row_width(self) -> Self:
        if any(len(row) != len(self.headers) for row in self.rows):
            raise ValueError("数据行的列数必须与表头一致")
        return self


class PageTablesPayload(BaseModel):
    """图片页处理结果，明确区分有表格、没有表格和无法辨认。"""

    model_config = ConfigDict(extra="forbid")
    outcome: Literal["tables", "no_table", "unreadable"]
    tables: list[PageTable] = Field(max_length=20)

    @model_validator(mode="after")
    def validate_outcome(self) -> Self:
        if (self.outcome == "tables") != bool(self.tables):
            raise ValueError("图片页的识别状态必须与返回的表格列表一致")
        if sum(len(table.headers) * len(table.rows) for table in self.tables) > 10_000:
            raise ValueError("图片页的表格数据格数超过上限")
        return self


class SuggestedFieldsPayload(BaseModel):
    template_name: str = Field(default="表格结构化模板", min_length=1, max_length=80)
    fields: list[StructureField] = Field(min_length=1, max_length=30)
