"""Evaluate delivery-receipt checking by layout, with stepwise upgrades.

Live PDF run (needs DEEPSEEK_API_KEY):
    python scripts/eval_receipts.py --source pdf --live

Live image run (needs DEEPSEEK_API_KEY, uses deepseek-flash vision):
    python scripts/eval_receipts.py --source image --live

Fake-LLM dry run (no key, not a measured result):
    python scripts/eval_receipts.py --source pdf --fake-llm
    python scripts/eval_receipts.py --source image --fake-llm

Upgrade path: layout A starts enabled. New-layout receipts go to review.
The eval then records 1-2 SIMULATED REVIEWER OVERRIDES per new layout,
replays human labels, and if the proposal is pending calls approve_proposal
once, labelled SIMULATED REVIEWER APPROVAL. Held-out receipts are scored
separately. Ground truth is read only here, by the scorer.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

from apagent.extraction.invoice import extract_pdf_text  # noqa: E402
from apagent.extraction.receipt import (  # noqa: E402
    detect_layout,
    extract_receipt_from_image,
    extract_receipt_from_pdf,
    receipt_to_document,
)
from apagent.receipts.check import check_receipt  # noqa: E402
from apagent.receipts.evolve import (  # noqa: E402
    approve_proposal,
    enabled_layouts,
    record_override,
    seed_approved_history,
)
from apagent.receipts.store import load_logistics_bills, load_shipping_notes  # noqa: E402
from apagent.schemas import Document, LineItem  # noqa: E402

GT_PATH = ROOT / "eval" / "ground_truth" / "receipts.json"
DEFAULT_OUT = ROOT / "eval" / "runs"

# Two clean training receipts per new layout. Held-out scoring excludes these.
TRAINING_OVERRIDES = {
    "B": ["DR-B-01", "DR-B-02"],
    "C": ["DR-C-01", "DR-C-02"],
}


def load_truth() -> list[dict]:
    return json.loads(GT_PATH.read_text(encoding="utf-8"))


def fake_extract_pdf(path: Path) -> Document:
    """Deterministic parser for the synthetic text PDFs. Not a live model."""
    text = extract_pdf_text(path)
    layout = detect_layout(text)
    receipt_id = _first(r"DR-[ABC]-\d{2}", text) or path.stem
    note_id = _first(r"SN-[ABC]-\d{2}", text)
    date_s = _first(r"20\d{2}-\d{2}-\d{2}", text) or ""
    signer = None
    m = re.search(r"签收人[:：]?\s*(\S+)", text)
    if m and m.group(1) not in {"（空白）", "______", "____________________"}:
        signer = m.group(1)
    if "签字区:" in text and "____________________" in text:
        signer = None
    lines = []
    for i, match in enumerate(
        re.finditer(r"(\S+(?:\s+\S+)?)\s+(SKU-[A-Z]+)\s+(\d+)\s+PCS", text), start=1
    ):
        lines.append(
            LineItem(
                line_no=i,
                sku=match.group(2),
                description=match.group(1),
                qty=int(match.group(3)),
                uom="PCS",
                unit_price_cents=None,
                line_total_cents=None,
            )
        )
    shipper = "青石仓配有限公司"
    if "林海日用品商行" in text:
        shipper = "林海日用品商行"
    elif "北港纸业" in text:
        shipper = "北港纸业"
    parsed = {
        "doc_id": receipt_id,
        "ref_doc_id": note_id,
        "vendor_name": shipper,
        "issue_date": date_s,
        "signer": signer,
        "layout": None if layout == "unknown" else layout,
        "lines": lines,
    }
    return receipt_to_document(parsed)


def fake_extract_image(path: Path) -> Document:
    """Fake vision: reuse the committed structured receipt for this stem.

    This is only for the dry run. It is not a DeepSeek reading.
    """
    from apagent.receipts.store import load_receipts

    docs = {doc.doc_id: doc for doc in load_receipts()}
    return docs[path.stem]


def _first(pattern: str, text: str) -> str | None:
    match = re.search(pattern, text)
    return match.group(0) if match else None


def extract_one(path: Path, source: str, live: bool) -> Document:
    if live:
        if source == "pdf":
            return extract_receipt_from_pdf(path)
        return extract_receipt_from_image(
            path.read_bytes(), "image/png", fallback_id=path.stem
        )
    if source == "pdf":
        return fake_extract_pdf(path)
    return fake_extract_image(path)


def field_accuracy(receipt: Document, item: dict) -> dict:
    expected_qtys = [line["qty"] for line in item.get("lines") or []]
    got_qtys = [line.qty for line in receipt.lines]
    signer_expected_present = bool(item.get("signer"))
    signer_got_present = bool((receipt.signer or "").strip())
    return {
        "receipt_no": receipt.doc_id == item["receipt_id"],
        "shipping_note_no": receipt.ref_doc_id == item["shipping_note_id"],
        "item_qty": got_qtys == expected_qtys,
        "signer_present_or_empty": signer_got_present == signer_expected_present,
        "date": receipt.issue_date == item.get("issue_date"),
    }


def score(rows: list[dict], enabled: set[str], held_out_ids: set[str] | None = None) -> dict:
    subset = rows if held_out_ids is None else [r for r in rows if r["receipt_id"] in held_out_ids]
    total = len(subset)
    correct = sum(1 for r in subset if r["decision"] == r["expected"])
    human = sum(1 for r in subset if r["decision"] == "review")
    false_accepts = sum(
        1 for r in subset if r["expected"] == "review" and r["decision"] == "pass"
    )
    layout_failures = sum(1 for r in subset if r.get("layout_detection_failed"))
    field_keys = [
        "receipt_no",
        "shipping_note_no",
        "item_qty",
        "signer_present_or_empty",
        "date",
    ]
    fields = {}
    for key in field_keys:
        hits = sum(1 for r in subset if r["fields"][key])
        fields[key] = (hits / total) if total else 0.0
    return {
        "n": total,
        "accuracy": (correct / total) if total else 0.0,
        "human_queue_rate": (human / total) if total else 0.0,
        "false_accepts": false_accepts,
        "layout_detection_failures": layout_failures,
        "enabled_layouts": sorted(enabled),
        "field_accuracy": fields,
    }


def run_phase(
    truth: list[dict],
    source: str,
    live: bool,
    db_path: Path,
) -> tuple[list[dict], dict]:
    notes = load_shipping_notes()
    bills = load_logistics_bills()
    enabled = enabled_layouts(db_path)
    seen: list[Document] = []
    rows = []
    for item in truth:
        path = ROOT / (item["pdf"] if source == "pdf" else item["png"])
        receipt = extract_one(path, source, live)
        detected = receipt.layout
        layout_failed = not detected or detected == "unknown"
        if layout_failed:
            decision = "review"
            reasons = ["layout detection failed"]
        elif detected not in enabled:
            decision = "review"
            reasons = [f"layout {detected} is not enabled"]
        else:
            result = check_receipt(receipt, notes, bills, seen)
            decision = result["decision"]
            reasons = result["reasons"]
        seen.append(receipt)
        rows.append(
            {
                "receipt_id": item["receipt_id"],
                "layout": detected,
                "expected": item["expected"],
                "decision": decision,
                "reasons": reasons,
                "layout_detection_failed": layout_failed,
                "fields": field_accuracy(receipt, item),
            }
        )
    held_out = {item["receipt_id"] for item in truth}
    return rows, score(rows, enabled, held_out)


def simulate_layout_upgrade(layout: str, truth: list[dict], db_path: Path) -> dict:
    truth_by_id = {row["receipt_id"]: row for row in truth}
    events = []
    last_proposal = None
    for receipt_id in TRAINING_OVERRIDES[layout]:
        item = truth_by_id[receipt_id]
        print(
            f"SIMULATED REVIEWER OVERRIDE {receipt_id}: "
            f"original=review override={item['expected']} "
            f"reason=enable layout {layout} after human check"
        )
        recorded = record_override(
            receipt_id,
            "review",
            item["expected"],
            f"SIMULATED REVIEWER OVERRIDE: enable layout {layout}",
            db_path=db_path,
            layout=layout,
        )
        events.append(
            {
                "kind": "simulated_reviewer_override",
                "receipt_id": receipt_id,
                "original": "review",
                "override": item["expected"],
                "proposal_id": recorded["proposal"]["id"],
                "proposal_status": recorded["proposal"]["status"],
            }
        )
        last_proposal = recorded["proposal"]
    approval = None
    if last_proposal and last_proposal["status"] == "pending_approval":
        print(
            f"SIMULATED REVIEWER APPROVAL proposal #{last_proposal['id']} "
            f"for layout {layout}"
        )
        approval = approve_proposal(last_proposal["id"], db_path=db_path)
        approval = {
            "kind": "simulated_reviewer_approval",
            "proposal_id": last_proposal["id"],
            "status": approval["status"],
        }
    elif last_proposal:
        print(
            f"SIMULATED REVIEWER APPROVAL skipped: proposal "
            f"#{last_proposal['id']} status={last_proposal['status']}"
        )
    return {
        "layout": layout,
        "training_overrides": list(TRAINING_OVERRIDES[layout]),
        "events": events,
        "approval": approval,
    }


def write_report(out_dir: Path, payload: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "results.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    lines = [
        f"# Receipt eval ({payload['label']})",
        "",
        f"source: {payload['source']}",
        f"mode: {payload['mode']}",
        "",
        "| phase | layouts | accuracy | held-out accuracy | human-queue rate | "
        "false accepts | layout failures |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for phase in payload["phases"]:
        m = phase["metrics"]
        h = phase["held_out_metrics"]
        lines.append(
            f"| {phase['name']} | {','.join(m['enabled_layouts'])} | "
            f"{m['accuracy']:.3f} | {h['accuracy']:.3f} | {m['human_queue_rate']:.3f} | "
            f"{m['false_accepts']} | {m['layout_detection_failures']} |"
        )
        fa = m["field_accuracy"]
        lines.append(
            f"| {phase['name']} fields |  | receipt {fa['receipt_no']:.3f} / "
            f"note {fa['shipping_note_no']:.3f} / qty {fa['item_qty']:.3f} / "
            f"signer {fa['signer_present_or_empty']:.3f} / date {fa['date']:.3f} |  |  |  |  |"
        )
    if payload.get("upgrades"):
        lines.extend(["", "## Simulated reviewer actions", ""])
        for upgrade in payload["upgrades"]:
            lines.append(
                f"- layout {upgrade['layout']}: training overrides "
                f"{', '.join(upgrade['training_overrides'])}; "
                f"approval={upgrade['approval']}"
            )
    (out_dir / "results.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", choices=("pdf", "image"), required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--fake-llm", action="store_true")
    parser.add_argument("--out", type=Path, default=None)
    args = parser.parse_args()

    live = bool(args.live)
    label = (
        "LIVE DeepSeek measurement"
        if live
        else "FAKE-LLM DRY RUN — not a measured result"
    )
    out = args.out or (
        DEFAULT_OUT / ("live-" + args.source if live else "fake-" + args.source)
    )
    truth = load_truth()
    db_path = out / "eval.db"
    if db_path.exists():
        db_path.unlink()
    out.mkdir(parents=True, exist_ok=True)

    # Prior approved history for layout A comes from ground truth, and only
    # the eval scorer is allowed to read that file.
    seed_approved_history(
        {row["receipt_id"]: row["expected"] for row in truth if row["layout"] == "A"},
        db_path=db_path,
        source="eval-seed-layout-A",
    )

    phases = []
    upgrades = []
    training_ids: set[str] = set()

    rows, metrics = run_phase(truth, args.source, live, db_path)
    held_ids = {row["receipt_id"] for row in truth}
    phases.append(
        {
            "name": "layout A only",
            "metrics": metrics,
            "held_out_metrics": score(rows, enabled_layouts(db_path), held_ids),
            "rows": rows,
        }
    )

    for layout, name in (("B", "after enabling B"), ("C", "after enabling C")):
        upgrade = simulate_layout_upgrade(layout, truth, db_path)
        upgrades.append(upgrade)
        training_ids.update(upgrade["training_overrides"])
        rows, metrics = run_phase(truth, args.source, live, db_path)
        held_ids = {row["receipt_id"] for row in truth} - training_ids
        phases.append(
            {
                "name": name,
                "metrics": metrics,
                "held_out_metrics": score(rows, enabled_layouts(db_path), held_ids),
                "training_overrides": sorted(training_ids),
                "rows": rows,
            }
        )

    payload = {
        "label": label,
        "source": args.source,
        "mode": "live" if live else "fake-llm",
        "training_overrides": sorted(training_ids),
        "upgrades": upgrades,
        "phases": phases,
    }
    write_report(out, payload)
    print(label)
    print(f"training overrides: {', '.join(sorted(training_ids))}")
    print(f"wrote {out / 'results.json'} and {out / 'results.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
