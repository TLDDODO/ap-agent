"""Delivery-receipt dataset, extraction dispatch, matching, and isolation.

Offline: LLM/vision calls are stubbed. Ground truth lives in eval/ground_truth
and runtime packages must never open that directory.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pdfplumber
import pytest

from apagent.extraction.receipt import (
    detect_layout,
    extract_receipt,
    extract_receipt_from_image,
    extract_receipt_from_pdf,
)
from apagent.receipts.check import check_receipt
from apagent.receipts.store import load_logistics_bills, load_receipts, load_shipping_notes
from apagent.schemas import DocType

ROOT = Path(__file__).resolve().parent.parent
GT = ROOT / "eval" / "ground_truth"
RUNTIME_ROOTS = [
    ROOT / "src" / "apagent",
]


def test_thirty_receipts_exist_as_pdf_and_png():
    pdfs = sorted((ROOT / "data" / "receipts" / "pdf").glob("DR-*.pdf"))
    pngs = sorted((ROOT / "data" / "receipts" / "png").glob("DR-*.png"))
    assert len(pdfs) == 30
    assert len(pngs) == 30
    receipts = load_receipts()
    notes = load_shipping_notes()
    assert len(receipts) == 30
    assert len(notes) == 29  # one duplicate reuses SN-B-01
    layouts = {r.layout for r in receipts}
    assert layouts == {"A", "B", "C"}
    for layout in "ABC":
        assert sum(1 for r in receipts if r.layout == layout) == 10


def test_pdf_text_layer_is_selectable_and_layout_detectable():
    path = ROOT / "data" / "receipts" / "pdf" / "DR-A-01.pdf"
    with pdfplumber.open(path) as pdf:
        text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    assert "DR-A-01" in text
    assert "SN-A-01" in text
    assert detect_layout(text) == "A"
    unsigned = ROOT / "data" / "receipts" / "pdf" / "DR-A-10.pdf"
    with pdfplumber.open(unsigned) as pdf:
        blank = "\n".join(page.extract_text() or "" for page in pdf.pages)
    assert "签收人:" in blank
    # Signature area left blank: no receiver name printed after the label.
    assert "陈予安" not in blank


def test_checker_matches_ground_truth_on_structured_documents():
    import json

    notes = load_shipping_notes()
    receipts = load_receipts()
    bills = load_logistics_bills()
    truth = {
        row["receipt_id"]: row
        for row in json.loads((GT / "receipts.json").read_text(encoding="utf-8"))
    }
    seen = []
    defects = set()
    for receipt in receipts:
        result = check_receipt(receipt, notes, bills, seen)
        seen.append(receipt)
        expected = truth[receipt.doc_id]
        defects.add(expected["defect"])
        assert result["decision"] == expected["expected"], (receipt.doc_id, result)
        if expected["defect"] == "unsigned":
            assert not receipt.signer
    assert {"missing_items", "wrong_items", "date_mismatch", "unsigned", "duplicate"} <= defects
    assert sum(1 for row in truth.values() if row["defect"] != "clean") == 10


def test_pdf_extraction_uses_text_llm_not_vision(monkeypatch):
    captured = {}

    def fake_call_model(**kwargs):
        captured["system"] = kwargs["system"]
        captured["user"] = kwargs["messages"][0]["content"]
        return {
            "text": (
                '{"receipt_number":"DR-A-01","shipping_note_number":"SN-A-01",'
                '"shipper_name":"青石仓配有限公司","issue_date":"2026-09-01",'
                '"signer":"陈予安","layout":"A","lines":['
                '{"line_no":1,"sku":"SKU-CUP","description":"陶瓷杯 白色","qty":24,"uom":"PCS"},'
                '{"line_no":2,"sku":"SKU-PEN","description":"中性笔 黑色","qty":50,"uom":"PCS"}]}'
            )
        }

    def boom(**kwargs):
        raise AssertionError("PDF extraction must not call vision")

    monkeypatch.setattr("apagent.extraction.receipt.call_model", fake_call_model)
    monkeypatch.setattr("apagent.extraction.receipt.call_model_vision", boom)
    doc = extract_receipt_from_pdf(ROOT / "data" / "receipts" / "pdf" / "DR-A-01.pdf")
    assert doc.doc_type == DocType.GRN
    assert doc.doc_id == "DR-A-01"
    assert doc.signer == "陈予安"
    assert "LAYOUT-A" in captured["user"]


def test_image_extraction_uses_vision(monkeypatch):
    def fake_vision(**kwargs):
        assert kwargs["media_type"] == "image/png"
        assert kwargs["image_bytes"]
        return {
            "text": (
                '{"receipt_number":"DR-A-10","shipping_note_number":"SN-A-10",'
                '"shipper_name":"青石仓配有限公司","issue_date":"2026-09-10",'
                '"signer":null,"layout":"A","lines":['
                '{"line_no":1,"sku":"SKU-TEA","description":"明前绿茶 250g","qty":12,"uom":"PCS"}]}'
            )
        }

    monkeypatch.setattr("apagent.extraction.receipt.call_model_vision", fake_vision)
    png = (ROOT / "data" / "receipts" / "png" / "DR-A-10.png").read_bytes()
    doc = extract_receipt_from_image(png, "image/png", fallback_id="DR-A-10")
    assert doc.signer is None
    assert doc.doc_id == "DR-A-10"


def test_extract_receipt_dispatches_on_suffix(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "apagent.extraction.receipt.extract_receipt_from_pdf",
        lambda path, provider=None: "pdf",
    )
    monkeypatch.setattr(
        "apagent.extraction.receipt.extract_receipt_from_image",
        lambda *a, **k: "img",
    )
    pdf = tmp_path / "x.pdf"
    png = tmp_path / "x.png"
    pdf.write_bytes(b"%PDF")
    png.write_bytes(b"png")
    assert extract_receipt(pdf) == "pdf"
    assert extract_receipt(png) == "img"


def test_photo_without_key_is_refused_not_guessed(monkeypatch):
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("VISION_API_KEY", raising=False)
    png = (ROOT / "data" / "receipts" / "png" / "DR-A-01.png").read_bytes()
    with pytest.raises(Exception, match="API key|not guessed|DEEPSEEK_API_KEY"):
        extract_receipt_from_image(png, "image/png")


def test_runtime_code_never_opens_ground_truth():
    """Static scan: pipeline/runtime packages must not mention the ground-truth path."""
    forbidden = ("eval/ground_truth", "eval\\ground_truth")
    offenders = []
    for root in RUNTIME_ROOTS:
        for path in root.rglob("*.py"):
            text = path.read_text(encoding="utf-8")
            if any(token in text for token in forbidden):
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_runtime_open_does_not_touch_ground_truth(monkeypatch):
    opened: list[str] = []
    real_open = Path.open

    def tracking_open(self, *args, **kwargs):
        opened.append(str(self))
        return real_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", tracking_open)
    notes = load_shipping_notes()
    receipts = load_receipts()
    bills = load_logistics_bills()
    check_receipt(receipts[0], notes, bills, [])
    joined = "\n".join(opened).replace("\\", "/")
    assert "eval/ground_truth" not in joined


def test_generate_script_is_not_imported_by_runtime():
    """The generator writes ground truth; runtime modules must not import it."""
    for path in (ROOT / "src" / "apagent").rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom):
                names = [node.module or ""]
            else:
                continue
            assert not any("generate_receipts" in name for name in names)
