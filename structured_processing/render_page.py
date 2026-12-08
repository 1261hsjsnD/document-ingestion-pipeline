"""Child process entry point for rendering one source page for table recognition."""

from pathlib import Path
import sys

from .service import TableStructureService


def main() -> int:
    source, extension, page, output = sys.argv[1:]
    encoded = TableStructureService._jpeg_data_url(
        {"source_path": source, "extension": extension}, int(page),
    )
    if not encoded:
        return 1
    Path(output).write_text(encoded, encoding="ascii")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
