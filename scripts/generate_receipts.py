"""Generate 30 fictional delivery receipts (3 layouts x 10) as PDF + PNG.

Also writes matching shipping notes and logistics bills as JSON Documents
the matching engine already understands (PO / GRN / INVOICE). Ground truth
is written to eval/ground_truth/, which runtime code must never open.

All company names, people and addresses are fictional.

Run:  python scripts/generate_receipts.py
"""

from __future__ import annotations

import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.cidfonts import UnicodeCIDFont
from reportlab.pdfgen.canvas import Canvas

from apagent.schemas import DocType, Document, LineItem

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "receipts"
PDF_DIR = OUT / "pdf"
PNG_DIR = OUT / "png"
GT_DIR = ROOT / "eval" / "ground_truth"

pdfmetrics.registerFont(UnicodeCIDFont("STSong-Light"))

SHIPPERS = [
    {
        "id": "S001",
        "name": "青石仓配有限公司",
        "address": "虚构市临河路18号",
    },
    {
        "id": "S002",
        "name": "林海日用品商行",
        "address": "虚构市梧桐巷7号",
    },
    {
        "id": "S003",
        "name": "北港纸业",
        "address": "虚构市灯塔街3号",
    },
]

RECEIVERS = ["陈予安", "赵晚晴", "吴启明", "孙嘉树", "郑南星"]

CATALOG = [
    ("SKU-TEA", "明前绿茶 250g", 12),
    ("SKU-CUP", "陶瓷杯 白色", 24),
    ("SKU-BAG", "帆布袋 中号", 30),
    ("SKU-PEN", "中性笔 黑色", 50),
    ("SKU-NB", "线圈本 A5", 40),
]


def _font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    for candidate in (
        Path(r"C:\Windows\Fonts\simsun.ttc"),
        Path(r"C:\Windows\Fonts\msyh.ttc"),
        Path("/usr/share/fonts/truetype/wqy/wqy-microhei.ttc"),
        Path("/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc"),
    ):
        if candidate.exists():
            return ImageFont.truetype(str(candidate), size)
    return ImageFont.load_default()


def _lines_for(index: int) -> list[dict]:
    a = CATALOG[index % len(CATALOG)]
    b = CATALOG[(index + 2) % len(CATALOG)]
    return [
        {"sku": a[0], "description": a[1], "qty": a[2], "uom": "PCS"},
        {"sku": b[0], "description": b[1], "qty": b[2], "uom": "PCS"},
    ]


def _defect_for(layout: str, n: int) -> str:
    """About one third defective; every required error type appears."""
    table = {
        ("A", 7): "date_mismatch",
        ("A", 8): "missing_items",
        ("A", 9): "wrong_items",
        ("A", 10): "unsigned",
        ("B", 8): "date_mismatch",
        ("B", 9): "duplicate",
        ("B", 10): "missing_items",
        ("C", 8): "wrong_items",
        ("C", 9): "date_mismatch",
        ("C", 10): "unsigned",
    }
    return table.get((layout, n), "clean")


def _receipt_lines(shipped: list[dict], defect: str) -> list[dict]:
    lines = [dict(row) for row in shipped]
    if defect == "missing_items":
        lines[0]["qty"] = max(1, lines[0]["qty"] // 2)
    elif defect == "wrong_items":
        lines[1] = {
            "sku": "SKU-WRONG",
            "description": "错误替换件 样品",
            "qty": lines[1]["qty"],
            "uom": "PCS",
        }
    return lines


def _draw_pdf(path: Path, layout: str, fields: dict) -> None:
    c = Canvas(str(path), pagesize=A4)
    width, height = A4
    y = height - 50
    c.setFont("STSong-Light", 16)
    titles = {
        "A": "签收单  LAYOUT-A  版式 A",
        "B": "货物签收单  LAYOUT-B  版式 B",
        "C": "收货确认单  LAYOUT-C  版式 C",
    }
    c.drawString(50, y, titles[layout])
    y -= 28
    c.setFont("STSong-Light", 11)
    rows = [
        f"签收单号: {fields['receipt_id']}",
        f"发货单号: {fields['shipping_note_id']}",
        f"发货方: {fields['shipper']}",
        f"地址: {fields['address']}",
        f"日期: {fields['date']}",
        f"签收人: {fields['signer']}",
    ]
    if layout == "B":
        rows = [
            f"发货方 {fields['shipper']}    地址 {fields['address']}",
            f"签收单号 {fields['receipt_id']}    发货单号 {fields['shipping_note_id']}",
            f"日期 {fields['date']}    签收人 {fields['signer']}",
        ]
    elif layout == "C":
        rows = [
            f"{fields['receipt_id']} / {fields['shipping_note_id']}",
            f"{fields['shipper']} · {fields['address']}",
            f"日期 {fields['date']}",
            f"签收人: {fields['signer'] or '（空白）'}",
        ]
    for row in rows:
        c.drawString(50, y, row)
        y -= 18
    y -= 8
    c.drawString(50, y, "品名 / SKU / 数量")
    y -= 18
    for line in fields["lines"]:
        c.drawString(
            50,
            y,
            f"{line['description']}  {line['sku']}  {line['qty']} {line['uom']}",
        )
        y -= 16
    y -= 20
    c.drawString(50, y, "签字区:")
    if fields["signer"]:
        c.drawString(110, y, fields["signer"])
    else:
        c.drawString(110, y, "____________________")
    c.save()


def _draw_png(path: Path, layout: str, fields: dict) -> None:
    img = Image.new("RGB", (900, 1200), "white")
    draw = ImageDraw.Draw(img)
    title_font = _font(28)
    body_font = _font(20)
    titles = {
        "A": "签收单  LAYOUT-A  版式 A",
        "B": "货物签收单  LAYOUT-B  版式 B",
        "C": "收货确认单  LAYOUT-C  版式 C",
    }
    y = 40
    draw.text((40, y), titles[layout], fill="black", font=title_font)
    y += 50
    rows = [
        f"签收单号: {fields['receipt_id']}",
        f"发货单号: {fields['shipping_note_id']}",
        f"发货方: {fields['shipper']}",
        f"地址: {fields['address']}",
        f"日期: {fields['date']}",
        f"签收人: {fields['signer']}",
    ]
    if layout == "B":
        rows = [
            f"发货方 {fields['shipper']}    地址 {fields['address']}",
            f"签收单号 {fields['receipt_id']}    发货单号 {fields['shipping_note_id']}",
            f"日期 {fields['date']}    签收人 {fields['signer']}",
        ]
    elif layout == "C":
        rows = [
            f"{fields['receipt_id']} / {fields['shipping_note_id']}",
            f"{fields['shipper']} · {fields['address']}",
            f"日期 {fields['date']}",
            f"签收人: {fields['signer'] or '（空白）'}",
        ]
    for row in rows:
        draw.text((40, y), row, fill="black", font=body_font)
        y += 32
    y += 10
    draw.text((40, y), "品名 / SKU / 数量", fill="black", font=body_font)
    y += 32
    for line in fields["lines"]:
        draw.text(
            (40, y),
            f"{line['description']}  {line['sku']}  {line['qty']} {line['uom']}",
            fill="black",
            font=body_font,
        )
        y += 30
    y += 24
    draw.rectangle((40, y, 500, y + 80), outline="black")
    draw.text((50, y + 10), "签字区", fill="black", font=body_font)
    if fields["signer"]:
        draw.text((50, y + 42), fields["signer"], fill="black", font=title_font)
    img.save(path)


def _doc_lines(rows: list[dict]) -> list[LineItem]:
    return [
        LineItem(
            line_no=i + 1,
            sku=row["sku"],
            description=row["description"],
            qty=row["qty"],
            uom=row["uom"],
            unit_price_cents=1000,
            line_total_cents=1000 * row["qty"],
        )
        for i, row in enumerate(rows)
    ]


def main() -> None:
    PDF_DIR.mkdir(parents=True, exist_ok=True)
    PNG_DIR.mkdir(parents=True, exist_ok=True)
    GT_DIR.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    shipping_notes: list[Document] = []
    receipts: list[Document] = []
    bills: list[Document] = []
    ground_truth: list[dict] = []
    notes_by_id: dict[str, Document] = {}

    layouts = ["A", "B", "C"]
    seq = 0
    for layout in layouts:
        shipper = SHIPPERS[layouts.index(layout)]
        for n in range(1, 11):
            seq += 1
            defect = _defect_for(layout, n)
            receipt_id = f"DR-{layout}-{n:02d}"
            if defect == "duplicate":
                shipping_note_id = f"SN-{layout}-01"
            else:
                shipping_note_id = f"SN-{layout}-{n:02d}"
            shipped = _lines_for(seq)
            ship_date = f"2026-09-{n:02d}"
            receipt_date = "2026-09-28" if defect == "date_mismatch" else ship_date
            signer = "" if defect == "unsigned" else RECEIVERS[(seq - 1) % len(RECEIVERS)]
            received = _receipt_lines(shipped, defect)

            if shipping_note_id not in notes_by_id:
                note = Document(
                    doc_id=shipping_note_id,
                    doc_type=DocType.PO,
                    vendor_id=shipper["id"],
                    vendor_name=shipper["name"],
                    issue_date=ship_date if defect != "duplicate" else "2026-09-01",
                    ref_doc_id=None,
                    currency="CNY",
                    lines=_doc_lines(shipped if defect != "duplicate" else _lines_for(seq - 8)),
                )
                # Duplicate reuses SN-B-01; keep the original note's lines/date.
                if defect == "duplicate":
                    note = notes_by_id[shipping_note_id]
                else:
                    notes_by_id[shipping_note_id] = note
                    shipping_notes.append(note)
                    bills.append(
                        Document(
                            doc_id=f"LB-{layout}-{n:02d}",
                            doc_type=DocType.INVOICE,
                            vendor_id=shipper["id"],
                            vendor_name=shipper["name"],
                            issue_date=ship_date,
                            ref_doc_id=shipping_note_id,
                            currency="CNY",
                            lines=_doc_lines(shipped),
                            total_cents=sum(1000 * r["qty"] for r in shipped),
                        )
                    )
            else:
                note = notes_by_id[shipping_note_id]
                shipped = [
                    {
                        "sku": ln.sku,
                        "description": ln.description,
                        "qty": ln.qty,
                        "uom": ln.uom,
                    }
                    for ln in note.lines
                ]
                received = _receipt_lines(shipped, defect)
                ship_date = note.issue_date
                if defect != "date_mismatch":
                    receipt_date = ship_date

            receipt = Document(
                doc_id=receipt_id,
                doc_type=DocType.GRN,
                vendor_id=shipper["id"],
                vendor_name=shipper["name"],
                issue_date=receipt_date,
                ref_doc_id=shipping_note_id,
                currency="CNY",
                lines=_doc_lines(received),
                signer=signer or None,
                layout=layout,
            )
            receipts.append(receipt)

            fields = {
                "receipt_id": receipt_id,
                "shipping_note_id": shipping_note_id,
                "shipper": shipper["name"],
                "address": shipper["address"],
                "date": receipt_date,
                "signer": signer,
                "lines": received,
            }
            _draw_pdf(PDF_DIR / f"{receipt_id}.pdf", layout, fields)
            _draw_png(PNG_DIR / f"{receipt_id}.png", layout, fields)

            expected = "pass" if defect == "clean" else "review"
            ground_truth.append(
                {
                    "receipt_id": receipt_id,
                    "shipping_note_id": shipping_note_id,
                    "layout": layout,
                    "defect": defect,
                    "expected": expected,
                    "signer": signer or None,
                    "issue_date": receipt_date,
                    "lines": [
                        {"sku": row["sku"], "qty": row["qty"], "description": row["description"]}
                        for row in received
                    ],
                    "pdf": f"data/receipts/pdf/{receipt_id}.pdf",
                    "png": f"data/receipts/png/{receipt_id}.png",
                }
            )

    (OUT / "shipping_notes.json").write_text(
        json.dumps([d.model_dump() for d in shipping_notes], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUT / "receipts.json").write_text(
        json.dumps([d.model_dump() for d in receipts], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (OUT / "logistics_bills.json").write_text(
        json.dumps([d.model_dump() for d in bills], ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (GT_DIR / "receipts.json").write_text(
        json.dumps(ground_truth, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(f"wrote {len(receipts)} receipts, {len(shipping_notes)} shipping notes")


if __name__ == "__main__":
    main()
