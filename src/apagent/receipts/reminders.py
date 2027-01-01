"""Unsigned-receipt reminder DRAFTS.

A shipment with no signed receipt more than 3 days after shipping gets a
draft written to disk. Drafts are never sent: this module has no mail,
HTTP, or chat client.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from pathlib import Path

from sqlalchemy import select

from apagent.receipts.db import ProcessedReceipt, ReminderDraft, session_factory
from apagent.receipts.store import load_shipping_notes

ROOT = Path(__file__).resolve().parent.parent.parent.parent
DRAFT_DIR = ROOT / "drafts"


def _parse(day: str) -> date:
    return datetime.strptime(day, "%Y-%m-%d").date()


def unsigned_overdue_notes(
    as_of: str,
    *,
    db_path: Path | None = None,
    signed_note_ids: set[str] | None = None,
) -> list:
    cutoff = _parse(as_of) - timedelta(days=3)
    notes = load_shipping_notes()
    signed = set(signed_note_ids or [])
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(select(ProcessedReceipt)).all()
    for row in rows:
        if row.signed and row.shipping_note_id:
            signed.add(row.shipping_note_id)
    overdue = []
    for note in notes:
        if note.doc_id in signed:
            continue
        if _parse(note.issue_date) < cutoff:
            overdue.append(note)
    return overdue


def write_unsigned_reminder_drafts(
    as_of: str,
    *,
    db_path: Path | None = None,
    draft_dir: Path | None = None,
) -> list[Path]:
    """Write draft files only. Never sends."""
    folder = draft_dir or DRAFT_DIR
    folder.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    Session = session_factory(db_path)
    for note in unsigned_overdue_notes(as_of, db_path=db_path):
        path = folder / f"reminder-{note.doc_id}.txt"
        body = (
            f"DRAFT ONLY — not sent\n"
            f"Shipping note: {note.doc_id}\n"
            f"Shipper: {note.vendor_name}\n"
            f"Shipped on: {note.issue_date}\n"
            f"As of: {as_of}\n"
            f"No signed delivery receipt was recorded more than 3 days after shipping.\n"
            f"Please follow up with the receiver.\n"
        )
        path.write_text(body, encoding="utf-8")
        written.append(path)
        with Session() as session:
            session.add(
                ReminderDraft(
                    shipping_note_id=note.doc_id,
                    path=str(path),
                    created_on=as_of,
                    sent=False,
                )
            )
            session.commit()
    return written
