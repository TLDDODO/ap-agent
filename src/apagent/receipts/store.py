"""Load shipping notes, delivery receipts and logistics bills from disk.

Runtime code in this package never opens the evaluation answers directory.
"""

from __future__ import annotations

import json
from pathlib import Path

from apagent.schemas import Document

ROOT = Path(__file__).resolve().parent.parent.parent.parent
RECEIPT_DATA = ROOT / "data" / "receipts"


def _load_docs(path: Path) -> list[Document]:
    if not path.exists():
        return []
    return [Document(**row) for row in json.loads(path.read_text(encoding="utf-8"))]


def load_shipping_notes(data_dir: Path | None = None) -> list[Document]:
    return _load_docs((data_dir or RECEIPT_DATA) / "shipping_notes.json")


def load_receipts(data_dir: Path | None = None) -> list[Document]:
    return _load_docs((data_dir or RECEIPT_DATA) / "receipts.json")


def load_logistics_bills(data_dir: Path | None = None) -> list[Document]:
    return _load_docs((data_dir or RECEIPT_DATA) / "logistics_bills.json")
