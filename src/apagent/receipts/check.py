"""Check one delivery receipt against its shipping note.

The matching engine is reused unchanged: shipping note -> PO, delivery
receipt -> GRN, logistics bill -> invoice. Extra receipt rules (blank
signer, date mismatch, duplicate receipt) sit beside the engine; they do
not rewrite it.
"""

from __future__ import annotations

from apagent.matching.engine import match_invoice
from apagent.schemas import Document

LOW_CONFIDENCE = 0.6


def _bill_for_note(note: Document, bills: list[Document]) -> Document:
    for bill in bills:
        if bill.ref_doc_id == note.doc_id:
            return bill
    # No logistics bill on file: bill the shipping note itself so the
    # engine still compares receipt quantities against what was shipped.
    return note.model_copy(
        update={
            "doc_id": f"LB-{note.doc_id}",
            "doc_type": note.doc_type,
            "ref_doc_id": note.doc_id,
        }
    )


def check_receipt(
    receipt: Document,
    shipping_notes: list[Document],
    logistics_bills: list[Document] | None = None,
    seen_receipts: list[Document] | None = None,
) -> dict:
    """Return a decision dict: pass / review, with written reasons."""
    reasons: list[str] = []
    notes_by_id = {n.doc_id: n for n in shipping_notes}
    note = notes_by_id.get(receipt.ref_doc_id or "")
    if note is None:
        return {
            "receipt_id": receipt.doc_id,
            "shipping_note_id": receipt.ref_doc_id,
            "decision": "review",
            "confidence": 0.2,
            "reasons": ["shipping note not found for this receipt"],
            "match": None,
        }

    bills = logistics_bills or []
    bill = _bill_for_note(note, bills)
    # Engine expects invoice.doc_type INVOICE and PO list; shipping notes
    # are stored as PO documents, receipts as GRN documents.
    match = match_invoice(bill, shipping_notes, [receipt])

    if not (receipt.signer or "").strip():
        reasons.append("not signed: receiver/签收人 is empty")
    if receipt.issue_date and note.issue_date and receipt.issue_date != note.issue_date:
        reasons.append(
            f"date mismatch: receipt {receipt.issue_date} vs shipping note {note.issue_date}"
        )

    note_skus = {line.sku or line.description: line for line in note.lines}
    receipt_skus = {line.sku or line.description: line for line in receipt.lines}
    for key, line in note_skus.items():
        got = receipt_skus.get(key)
        if got is None:
            reasons.append(f"missing items: {line.description} not on the receipt")
        elif got.qty < line.qty:
            reasons.append(
                f"missing items: {line.description} qty {got.qty} < shipped {line.qty}"
            )
        elif got.description != line.description and (got.sku or "") == (line.sku or ""):
            reasons.append(
                "wrong items: receipt has "
                f"{got.description!r}, shipping note has {line.description!r}"
            )
    for key, line in receipt_skus.items():
        if key not in note_skus:
            reasons.append(f"wrong items: {line.description} is not on the shipping note")

    prior = seen_receipts or []
    for other in prior:
        if other.doc_id == receipt.doc_id:
            continue
        if other.ref_doc_id and other.ref_doc_id == receipt.ref_doc_id:
            reasons.append(
                f"duplicate: shipping note {receipt.ref_doc_id} already has {other.doc_id}"
            )
            break

    qty_gaps = [d for d in match.discrepancies if d.field.value == "QTY"]
    if qty_gaps and not any(r.startswith("missing items") for r in reasons):
        reasons.append("quantity mismatch against the shipping note")
    if match.unmatched_inv_lines and not any(r.startswith("wrong items") for r in reasons):
        reasons.append("unmatched lines against the shipping note")

    confidence = match.match_confidence if match.match_confidence else 0.5
    if reasons:
        decision = "review"
        confidence = min(confidence, 0.4)
    elif confidence < LOW_CONFIDENCE:
        decision = "review"
        reasons.append("low confidence match")
    else:
        decision = "pass"

    return {
        "receipt_id": receipt.doc_id,
        "shipping_note_id": note.doc_id,
        "decision": decision,
        "confidence": confidence,
        "reasons": reasons,
        "match": match.model_dump(),
        "signer": receipt.signer,
        "layout": receipt.layout,
    }
