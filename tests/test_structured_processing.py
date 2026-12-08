from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path
import tempfile
import time
import unittest

from openpyxl import Workbook, load_workbook
from PIL import Image

from document_processor import DocumentProcessor
from document_processor.table_models import ExtractedTable
from knowledge_base.models import ChunkingConfig
from knowledge_base.storage import SQLiteStore
from structured_processing.export import records_csv, records_xlsx
from structured_processing.models import ModelRecord, ModelRecordsPayload, StructureField, SuggestedFieldsPayload
from structured_processing.service import TableStructureService


class FakeStructurer:
    configured = True
    default_model = "qwen3.7-plus"

    def suggest_fields(self, sample, *, model=None):
        return SuggestedFieldsPayload(
            template_name="销售明细",
            fields=[StructureField(field_key="customer", display_name="客户")],
        ), {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}

    def structure_rows(
        self, table_name, header, rows, fields, *, model=None,
        allow_multiple_per_source=False, image_data_url=None,
    ):
        records = []
        for row in rows:
            cells = row["cells"]
            records.append(ModelRecord(
                source_row=row["source_row"],
                data={"customer": cells[0], "amount": cells[1]},
                evidence={"customer": cells[0], "amount": cells[1]},
                confidence="高",
            ))
        return ModelRecordsPayload(records=records), {
            "prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30,
        }


class StructuredProcessingTests(unittest.TestCase):
    def test_phone_image_is_encoded_for_multimodal_structure(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "phone.jpg"
            image = Image.new("RGB", (1200, 800), "white")
            image.save(path, format="JPEG")
            image.close()
            encoded = TableStructureService._jpeg_data_url(
                {"source_path": str(path), "extension": ".jpg"}, 1,
            )
            self.assertTrue(encoded.startswith("data:image/jpeg;base64,"))

    def test_excel_extraction_preserves_tables(self) -> None:
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "销售"
        sheet.append(["客户", "金额"])
        sheet.append(["甲公司", 1200])
        stream = BytesIO()
        workbook.save(stream)
        stream.seek(0)

        result = DocumentProcessor().process_stream_detailed(stream, "sales.xlsx")
        self.assertEqual(len(result.tables), 1)
        self.assertEqual(result.tables[0].name, "销售")
        self.assertEqual(result.tables[0].rows[1], ("甲公司", "1200"))

    def test_pagination_structure_validation_and_exports(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            store = SQLiteStore(Path(directory) / "metadata.db")
            document_id = "doc-1"
            store.create_document(
                document_id, "digest", "fingerprint", "sales.xlsx", ".xlsx", 100,
                str(Path(directory) / "sales.xlsx"), ChunkingConfig(), "test-model",
            )
            store.complete_parse(document_id, extracted_text="客户\t金额", ocr_used=False, page_count=None)
            [table_id] = store.replace_document_tables(document_id, (
                ExtractedTable(
                    name="销售", rows=(("客户", "金额"), ("甲公司", "1,200"),
                                        ("=危险公式", "200"), ("丙公司", "错误金额")),
                    locator={"sheet": "销售"},
                ),
            ))

            first_page = store.get_table_rows(table_id, page=1, page_size=2)
            self.assertEqual(first_page["total_pages"], 2)
            self.assertEqual(len(first_page["items"]), 2)

            template = store.create_structure_template("销售模板", "", [
                {"field_key": "customer", "display_name": "客户", "value_type": "text", "required": True},
                {"field_key": "amount", "display_name": "金额", "value_type": "amount", "required": True},
            ])
            executor = ThreadPoolExecutor(max_workers=1)
            try:
                service = TableStructureService(store, executor, FakeStructurer())
                suggestion = service.suggest_schema(document_id, table_id, "qwen3.7-plus")
                self.assertEqual(suggestion["fields"][0]["field_key"], "customer")
                submitted = service.submit(document_id, template["id"], [table_id], "qwen3.7-plus")
                for _ in range(100):
                    job = store.get_structure_job(submitted["job_id"])
                    if job["status"] in {"completed", "failed"}:
                        break
                    time.sleep(0.01)
                self.assertEqual(job["status"], "completed", job)
                page = store.list_structured_records(job["id"], page=1, page_size=2)
                self.assertEqual(page["total"], 3)
                self.assertEqual(page["total_pages"], 2)
                records = store.get_all_structured_records(job["id"])
                self.assertEqual(records[0]["data"]["amount"], 1200.0)
                self.assertTrue(records[-1]["validation"])

                csv_text = records_csv(records, template["fields"]).decode("utf-8-sig")
                self.assertIn("'=危险公式", csv_text)
                workbook_bytes = records_xlsx(records, template["fields"])
                exported = load_workbook(BytesIO(workbook_bytes), data_only=False)
                self.assertEqual(exported.active["A3"].value, "'=危险公式")
                exported.close()
            finally:
                executor.shutdown(wait=True)


if __name__ == "__main__":
    unittest.main()
