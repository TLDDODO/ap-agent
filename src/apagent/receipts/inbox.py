"""Poll inbox/ for new delivery receipts and route them.

Windows-safe: polling with pathlib, no inotify. A matching signed receipt
is archived; a mismatch or low-confidence read goes to the human review
queue with a written reason.
"""

from __future__ import annotations

import shutil
import threading
from datetime import date
from pathlib import Path

from sqlalchemy import select

from apagent.extraction.receipt import ExtractionError, detect_layout, extract_receipt
from apagent.receipts.check import check_receipt
from apagent.receipts.db import ProcessedReceipt, ReviewItem, session_factory
from apagent.receipts.evolve import active_rules, decide_receipt, enabled_layouts
from apagent.receipts.store import load_logistics_bills, load_shipping_notes
from apagent.schemas import DocType, Document

ROOT = Path(__file__).resolve().parent.parent.parent.parent
INBOX = ROOT / "inbox"
ARCHIVE = ROOT / "archive"
REVIEW_DIR = ROOT / "review"
SUPPORTED = {".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"}

_stop = threading.Event()
_thread: threading.Thread | None = None


def ensure_dirs() -> None:
    for path in (INBOX, ARCHIVE, REVIEW_DIR):
        path.mkdir(parents=True, exist_ok=True)


def _layout_hint(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        try:
            import pdfplumber

            with pdfplumber.open(path) as pdf:
                text = "\n".join(page.extract_text() or "" for page in pdf.pages)
            return detect_layout(text)
        except Exception:  # noqa: BLE001
            return "unknown"
    return "unknown"


def process_file(
    path: Path,
    *,
    db_path: Path | None = None,
    extractor=None,
    as_of: str | None = None,
) -> dict:
    """Extract, match, then archive or enqueue for human review."""
    ensure_dirs()
    extractor = extractor or extract_receipt
    as_of = as_of or date.today().isoformat()
    layout = _layout_hint(path)
    try:
        receipt = extractor(path)
    except ExtractionError as exc:
        return _enqueue_failure(path, str(exc), db_path, as_of, layout)

    if receipt.layout is None and layout != "unknown":
        receipt = receipt.model_copy(update={"layout": layout})

    notes = load_shipping_notes()
    bills = load_logistics_bills()
    seen = _processed_as_documents(db_path)
    detected = receipt.layout
    enabled = enabled_layouts(db_path)
    rules = [item["body"] for item in active_rules(db_path)]
    if not detected or detected == "unknown":
        decision = "review"
        reasons = ["layout detection failed"]
    elif detected not in enabled:
        decision = "review"
        reasons = [f"layout {detected} is not enabled"]
    else:
        result = check_receipt(receipt, notes, bills, seen)
        reasons = list(result["reasons"])
        decision = decide_receipt(
            receipt, enabled=enabled, rules=rules, seen=seen
        )
        if decision != result["decision"] and not reasons:
            reasons = [f"approved rule set decision to {decision}"]

    Session = session_factory(db_path)
    if decision == "pass":
        dest = ARCHIVE / path.name
        if dest.exists():
            dest = ARCHIVE / f"{path.stem}-{as_of}{path.suffix}"
        shutil.move(str(path), str(dest))
        with Session() as session:
            session.add(
                ProcessedReceipt(
                    receipt_id=receipt.doc_id,
                    source_name=path.name,
                    layout=receipt.layout,
                    decision="pass",
                    reasons="",
                    archived_path=str(dest),
                    processed_on=as_of,
                    signed=bool((receipt.signer or "").strip()),
                    shipping_note_id=receipt.ref_doc_id,
                )
            )
            session.commit()
        return {
            "receipt_id": receipt.doc_id,
            "decision": "pass",
            "archived": str(dest),
            "reasons": [],
            "layout": receipt.layout,
        }

    dest = REVIEW_DIR / path.name
    if dest.exists():
        dest = REVIEW_DIR / f"{path.stem}-{as_of}{path.suffix}"
    shutil.move(str(path), str(dest))
    reason_text = "; ".join(reasons) or "low confidence"
    with Session() as session:
        session.add(
            ProcessedReceipt(
                receipt_id=receipt.doc_id,
                source_name=path.name,
                layout=receipt.layout,
                decision="review",
                reasons=reason_text,
                archived_path=str(dest),
                processed_on=as_of,
                signed=bool((receipt.signer or "").strip()),
                shipping_note_id=receipt.ref_doc_id,
            )
        )
        session.add(
            ReviewItem(
                receipt_id=receipt.doc_id,
                source_name=path.name,
                reason=reason_text,
                status="open",
                created_on=as_of,
            )
        )
        session.commit()
    (REVIEW_DIR / f"{receipt.doc_id}.reason.txt").write_text(reason_text, encoding="utf-8")
    return {
        "receipt_id": receipt.doc_id,
        "decision": "review",
        "review_path": str(dest),
        "reasons": reasons,
        "layout": receipt.layout,
    }


def _enqueue_failure(path: Path, reason: str, db_path, as_of: str, layout: str) -> dict:
    dest = REVIEW_DIR / path.name
    shutil.move(str(path), str(dest))
    Session = session_factory(db_path)
    with Session() as session:
        session.add(
            ProcessedReceipt(
                receipt_id=path.stem,
                source_name=path.name,
                layout=layout,
                decision="review",
                reasons=reason,
                archived_path=str(dest),
                processed_on=as_of,
                signed=False,
                shipping_note_id=None,
            )
        )
        session.add(
            ReviewItem(
                receipt_id=path.stem,
                source_name=path.name,
                reason=reason,
                status="open",
                created_on=as_of,
            )
        )
        session.commit()
    (REVIEW_DIR / f"{path.stem}.reason.txt").write_text(reason, encoding="utf-8")
    return {
        "receipt_id": path.stem,
        "decision": "review",
        "reasons": [reason],
        "layout": layout,
    }


def _processed_as_documents(db_path: Path | None) -> list[Document]:
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(select(ProcessedReceipt)).all()
    docs = []
    for row in rows:
        docs.append(
            Document(
                doc_id=row.receipt_id,
                doc_type=DocType.GRN,
                vendor_id="SHIPPER",
                vendor_name="",
                issue_date=row.processed_on,
                ref_doc_id=row.shipping_note_id,
                currency=None,
                lines=[],
                signer="signed" if row.signed else None,
                layout=row.layout,
            )
        )
    return docs


def process_inbox(
    *,
    inbox: Path | None = None,
    db_path: Path | None = None,
    extractor=None,
    as_of: str | None = None,
) -> list[dict]:
    ensure_dirs()
    folder = inbox or INBOX
    results = []
    for path in sorted(folder.iterdir()):
        if path.is_file() and path.suffix.lower() in SUPPORTED:
            results.append(process_file(path, db_path=db_path, extractor=extractor, as_of=as_of))
    return results


def start_watcher(interval_seconds: float = 2.0, db_path: Path | None = None) -> None:
    """Background poller. Safe to call twice; the second call is a no-op."""
    global _thread
    if _thread is not None and _thread.is_alive():
        return
    ensure_dirs()
    _stop.clear()

    def loop():
        from apagent.receipts.reminders import write_unsigned_reminder_drafts
        from apagent.receipts.summary import write_daily_summary

        last_summary = None
        while not _stop.is_set():
            try:
                process_inbox(db_path=db_path)
                today = date.today().isoformat()
                if last_summary != today:
                    write_daily_summary(today, db_path=db_path)
                    write_unsigned_reminder_drafts(as_of=today, db_path=db_path)
                    last_summary = today
            except Exception:  # noqa: BLE001 — watcher must not kill the console
                pass
            _stop.wait(interval_seconds)

    _thread = threading.Thread(target=loop, name="receipt-inbox", daemon=True)
    _thread.start()


def stop_watcher() -> None:
    _stop.set()
