"""Daily summary of receipt processing: processed / passed / sent to human."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import select

from apagent.receipts.db import ProcessedReceipt, session_factory

ROOT = Path(__file__).resolve().parent.parent.parent.parent
SUMMARY_DIR = ROOT / "summaries"


def daily_counts(day: str, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(
            select(ProcessedReceipt).where(ProcessedReceipt.processed_on == day)
        ).all()
    processed = len(rows)
    passed = sum(1 for row in rows if row.decision == "pass")
    human = sum(1 for row in rows if row.decision == "review")
    return {"day": day, "processed": processed, "passed": passed, "sent_to_human": human}


def write_daily_summary(day: str, db_path: Path | None = None) -> Path:
    SUMMARY_DIR.mkdir(parents=True, exist_ok=True)
    counts = daily_counts(day, db_path=db_path)
    path = SUMMARY_DIR / f"{day}.txt"
    path.write_text(
        (
            f"Daily receipt summary {day}\n"
            f"processed: {counts['processed']}\n"
            f"passed: {counts['passed']}\n"
            f"sent to human: {counts['sent_to_human']}\n"
        ),
        encoding="utf-8",
    )
    return path
