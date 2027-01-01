"""Inbox polling, archive vs review, daily summary, reminder drafts.

Offline: extraction is stubbed from the committed receipt JSON. Drafts are
files only — this module asserts nothing is sent.
"""

from __future__ import annotations

import ast
import shutil
from pathlib import Path

from apagent.receipts.db import list_open_reviews
from apagent.receipts.inbox import process_inbox
from apagent.receipts.reminders import write_unsigned_reminder_drafts
from apagent.receipts.store import load_receipts
from apagent.receipts.summary import daily_counts, write_daily_summary

ROOT = Path(__file__).resolve().parent.parent
DAY = "2026-09-20"


def _stub_extractor(receipt_id: str):
    docs = {doc.doc_id: doc for doc in load_receipts()}

    def extract(path: Path, provider=None):
        return docs[receipt_id]

    return extract


def test_matching_receipt_is_archived(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = ROOT / "data" / "receipts" / "pdf" / "DR-A-01.pdf"
    dest = inbox / "DR-A-01.pdf"
    shutil.copy(src, dest)
    db = tmp_path / "t.db"
    results = process_inbox(
        inbox=inbox, db_path=db, extractor=_stub_extractor("DR-A-01"), as_of=DAY
    )
    assert results[0]["decision"] == "pass"
    assert not dest.exists()
    archived = Path(results[0]["archived"])
    assert archived.exists()
    archived.unlink()
    assert list_open_reviews(db) == []


def test_mismatch_goes_to_review_with_written_reason(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = ROOT / "data" / "receipts" / "pdf" / "DR-A-10.pdf"
    dest = inbox / "DR-A-10.pdf"
    shutil.copy(src, dest)
    db = tmp_path / "t.db"
    results = process_inbox(
        inbox=inbox, db_path=db, extractor=_stub_extractor("DR-A-10"), as_of=DAY
    )
    assert results[0]["decision"] == "review"
    assert any("not signed" in r for r in results[0]["reasons"])
    queue = list_open_reviews(db)
    assert len(queue) == 1
    assert "not signed" in queue[0]["reason"]
    reason_file = ROOT / "review" / "DR-A-10.reason.txt"
    assert reason_file.exists()
    reason_file.unlink()
    review_copy = ROOT / "review" / "DR-A-10.pdf"
    if review_copy.exists():
        review_copy.unlink()


def test_daily_summary_counts_processed_passed_and_human(tmp_path):
    inbox = tmp_path / "inbox"
    inbox.mkdir()
    shutil.copy(ROOT / "data" / "receipts" / "pdf" / "DR-A-01.pdf", inbox / "DR-A-01.pdf")
    shutil.copy(ROOT / "data" / "receipts" / "pdf" / "DR-A-10.pdf", inbox / "DR-A-10.pdf")
    db = tmp_path / "t.db"
    docs = {doc.doc_id: doc for doc in load_receipts()}

    def extract(path: Path, provider=None):
        return docs[path.stem]

    process_inbox(inbox=inbox, db_path=db, extractor=extract, as_of=DAY)
    counts = daily_counts(DAY, db_path=db)
    assert counts["processed"] == 2
    assert counts["passed"] == 1
    assert counts["sent_to_human"] == 1
    summary = write_daily_summary(DAY, db_path=db)
    text = summary.read_text(encoding="utf-8")
    assert "processed: 2" in text
    assert "passed: 1" in text
    assert "sent to human: 1" in text
    summary.unlink()
    for leftover in (
        ROOT / "archive" / "DR-A-01.pdf",
        ROOT / "review" / "DR-A-10.pdf",
        ROOT / "review" / "DR-A-10.reason.txt",
    ):
        if leftover.exists():
            leftover.unlink()


def test_unsigned_overdue_shipment_writes_draft_only(tmp_path):
    db = tmp_path / "t.db"
    draft_dir = tmp_path / "drafts"
    written = write_unsigned_reminder_drafts(
        "2026-09-20", db_path=db, draft_dir=draft_dir
    )
    assert written, "synthetic shipping notes in early September are >3 days before 2026-09-20"
    body = written[0].read_text(encoding="utf-8")
    assert "DRAFT ONLY" in body
    assert "not sent" in body
    # The reminder module must not import a sender.
    source = (ROOT / "src" / "apagent" / "receipts" / "reminders.py").read_text(encoding="utf-8")
    tree = ast.parse(source)
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    banned = ("smtplib", "apagent.mail", "httpx", "telegram")
    assert not any(any(b in name for b in banned) for name in imported)
    assert "send(" not in source
    assert "smtp" not in source.lower()
