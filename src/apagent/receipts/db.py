"""SQLite persistence for receipt processing, review queue, and later overrides."""

from __future__ import annotations

from pathlib import Path

from sqlalchemy import Boolean, Integer, String, Text, create_engine, select
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

ROOT = Path(__file__).resolve().parent.parent.parent.parent
DEFAULT_DB = ROOT / "data" / "receipts.db"


class Base(DeclarativeBase):
    pass


class ProcessedReceipt(Base):
    __tablename__ = "processed_receipts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    receipt_id: Mapped[str] = mapped_column(String(64), index=True)
    source_name: Mapped[str] = mapped_column(String(255))
    layout: Mapped[str | None] = mapped_column(String(8), nullable=True)
    decision: Mapped[str] = mapped_column(String(16))
    reasons: Mapped[str] = mapped_column(Text, default="")
    archived_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    processed_on: Mapped[str] = mapped_column(String(32), index=True)
    signed: Mapped[bool] = mapped_column(Boolean, default=False)
    shipping_note_id: Mapped[str | None] = mapped_column(String(64), nullable=True)


class ReviewItem(Base):
    __tablename__ = "review_queue"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    receipt_id: Mapped[str] = mapped_column(String(64), index=True)
    source_name: Mapped[str] = mapped_column(String(255))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="open")
    created_on: Mapped[str] = mapped_column(String(32))


class ReminderDraft(Base):
    __tablename__ = "reminder_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    shipping_note_id: Mapped[str] = mapped_column(String(64), index=True)
    path: Mapped[str] = mapped_column(String(512))
    created_on: Mapped[str] = mapped_column(String(32))
    sent: Mapped[bool] = mapped_column(Boolean, default=False)


class OverrideRecord(Base):
    __tablename__ = "override_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    receipt_id: Mapped[str] = mapped_column(String(64), index=True)
    original_decision: Mapped[str] = mapped_column(String(16))
    override_decision: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    created_on: Mapped[str] = mapped_column(String(32))


class RegressionCase(Base):
    __tablename__ = "regression_cases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    receipt_id: Mapped[str] = mapped_column(String(64), index=True)
    expected_decision: Mapped[str] = mapped_column(String(16))
    source_override_id: Mapped[int] = mapped_column(Integer)
    payload_json: Mapped[str] = mapped_column(Text)


class Proposal(Base):
    __tablename__ = "proposals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    kind: Mapped[str] = mapped_column(String(32))
    body_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(32), default="draft")
    replay_json: Mapped[str] = mapped_column(Text, default="{}")
    created_on: Mapped[str] = mapped_column(String(32))


class ActiveRule(Base):
    __tablename__ = "active_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    proposal_id: Mapped[int] = mapped_column(Integer)
    body_json: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class ApprovedHistory(Base):
    """Human or previously approved labels used as replay expected answers.

    These are never filled from the checker's current decision.
    """

    __tablename__ = "approved_history"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    receipt_id: Mapped[str] = mapped_column(String(64), index=True)
    expected_decision: Mapped[str] = mapped_column(String(16))
    source: Mapped[str] = mapped_column(String(32))
    created_on: Mapped[str] = mapped_column(String(32))


def make_engine(db_path: Path | None = None):
    path = db_path or DEFAULT_DB
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path.as_posix()}", future=True)
    Base.metadata.create_all(engine)
    return engine


def session_factory(db_path: Path | None = None):
    return sessionmaker(make_engine(db_path), expire_on_commit=False, future=True)


def list_open_reviews(db_path: Path | None = None) -> list[dict]:
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(select(ReviewItem).where(ReviewItem.status == "open")).all()
        return [
            {
                "id": row.id,
                "receipt_id": row.receipt_id,
                "source_name": row.source_name,
                "reason": row.reason,
                "status": row.status,
                "created_on": row.created_on,
            }
            for row in rows
        ]
