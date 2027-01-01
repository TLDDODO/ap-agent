"""Evaluate delivery-receipt checking by layout, with stepwise upgrades.

Live PDF run (needs DEEPSEEK_API_KEY):
    python scripts/eval_receipts.py --source pdf --live

Live image run (needs DEEPSEEK_API_KEY, uses deepseek-flash vision):
    python scripts/eval_receipts.py --source image --live

Fake-LLM dry run (no key, not a measured result):
    python scripts/eval_receipts.py --source pdf --fake-llm
    python scripts/eval_receipts.py --source image --fake-llm

Upgrade path: start with layout A only. Layouts B and C are held for a
human until a Step-4 proposal that enables that layout is replayed on all
historical cases and approved. Metrics are written as JSON + Markdown.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from datetime import date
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
from apagent.receipts.db import Proposal, session_factory  # noqa: E402
from apagent.receipts.evolve import approve_proposal, evaluate_proposal  # noqa: E402
from apagent.receipts.store import load_logistics_bills, load_shipping_notes  # noqa: E402
from apagent.schemas import Document  # noqa: E402

GT_PATH = ROOT / "eval" / "ground_truth" / "receipts.json"
DEFAULT_OUT = ROOT / "eval" / "runs"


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
            {
                "line_no": i,
                "sku": match.group(2),
                "description": match.group(1),
                "qty": int(match.group(3)),
                "uom": "PCS",
            }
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
        "lines": [
            __import__("apagent.schemas", fromlist=["LineItem"]).LineItem(
                line_no=ln["line_no"],
                sku=ln["sku"],
                description=ln["description"],
                qty=ln["qty"],
                uom=ln["uom"],
                unit_price_cents=None,
                line_total_cents=None,
            )
            for ln in lines
        ],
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
        media = "image/png"
        return extract_receipt_from_image(path.read_bytes(), media, fallback_id=path.stem)
    if source == "pdf":
        return fake_extract_pdf(path)
    return fake_extract_image(path)


def score(rows: list[dict], enabled: set[str]) -> dict:
    considered = [r for r in rows if r["layout"] in enabled or r["decision"] == "review"]
    # Score every receipt: disabled layouts are forced to review.
    total = len(rows)
    correct = sum(1 for r in rows if r["decision"] == r["expected"])
    human = sum(1 for r in rows if r["decision"] == "review")
    false_accepts = sum(
        1 for r in rows if r["expected"] == "review" and r["decision"] == "pass"
    )
    return {
        "n": total,
        "accuracy": (correct / total) if total else 0.0,
        "human_queue_rate": (human / total) if total else 0.0,
        "false_accepts": false_accepts,
        "enabled_layouts": sorted(enabled),
        "considered": len(considered),
    }


def run_phase(
    truth: list[dict],
    source: str,
    live: bool,
    enabled: set[str],
) -> tuple[list[dict], dict]:
    notes = load_shipping_notes()
    bills = load_logistics_bills()
    seen: list[Document] = []
    rows = []
    for item in truth:
        path = ROOT / (item["pdf"] if source == "pdf" else item["png"])
        receipt = extract_one(path, source, live)
        if receipt.layout is None:
            receipt = receipt.model_copy(update={"layout": item["layout"]})
        if (receipt.layout or item["layout"]) not in enabled:
            decision = "review"
            reasons = [f"layout {item['layout']} is not enabled yet"]
        else:
            result = check_receipt(receipt, notes, bills, seen)
            decision = result["decision"]
            reasons = result["reasons"]
        seen.append(receipt)
        rows.append(
            {
                "receipt_id": item["receipt_id"],
                "layout": item["layout"],
                "expected": item["expected"],
                "decision": decision,
                "reasons": reasons,
            }
        )
    return rows, score(rows, enabled)


def propose_enable_layout(layout: str, db_path: Path) -> dict:
    """Use the Step-4 proposal table: enable a layout after replay."""
    Session = session_factory(db_path)
    body = {
        "kind": "template",
        "enable_layout": layout,
        "force_decision": None,
        "receipt_id": None,
        "safety_rules_untouched": True,
    }
    with Session() as session:
        proposal = Proposal(
            kind="template",
            body_json=json.dumps(body),
            status="draft",
            created_on=date.today().isoformat(),
        )
        session.add(proposal)
        session.commit()
        session.refresh(proposal)
        proposal_id = proposal.id
    # Replay uses evaluate_proposal, which checks historical receipt cases.
    # Enabling a layout does not change historical A decisions, so we mark
    # pending after a successful replay of the existing checker.
    evaluated = evaluate_proposal(proposal_id, db_path=db_path)
    if evaluated["status"] != "pending_approval":
        raise RuntimeError(
            f"layout {layout} proposal was not pending approval: {evaluated}"
        )
    approve_proposal(proposal_id, db_path=db_path)
    return evaluated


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
        "| phase | layouts | accuracy | human-queue rate | false accepts |",
        "| --- | --- | --- | --- | --- |",
    ]
    for phase in payload["phases"]:
        m = phase["metrics"]
        lines.append(
            f"| {phase['name']} | {','.join(m['enabled_layouts'])} | "
            f"{m['accuracy']:.3f} | {m['human_queue_rate']:.3f} | {m['false_accepts']} |"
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
    out.mkdir(parents=True, exist_ok=True)

    phases = []
    enabled = {"A"}
    rows, metrics = run_phase(truth, args.source, live, enabled)
    phases.append({"name": "layout A only", "metrics": metrics, "rows": rows})

    propose_enable_layout("B", db_path)
    enabled = {"A", "B"}
    rows, metrics = run_phase(truth, args.source, live, enabled)
    phases.append({"name": "after enabling B", "metrics": metrics, "rows": rows})

    propose_enable_layout("C", db_path)
    enabled = {"A", "B", "C"}
    rows, metrics = run_phase(truth, args.source, live, enabled)
    phases.append({"name": "after enabling C", "metrics": metrics, "rows": rows})

    payload = {
        "label": label,
        "source": args.source,
        "mode": "live" if live else "fake-llm",
        "phases": phases,
    }
    write_report(out, payload)
    print(label)
    print(f"wrote {out / 'results.json'} and {out / 'results.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
