"""Override recording, human-label replay, approval, rollback, safety locks."""

import shutil
from pathlib import Path

from apagent.receipts.evolve import (
    SAFETY_RULES,
    active_rules,
    approve_proposal,
    enabled_layouts,
    evaluate_proposal,
    record_override,
    rollback_proposal,
    seed_approved_history,
    snapshot_ground_truth,
)
from apagent.receipts.inbox import process_inbox
from apagent.receipts.store import load_receipts

ROOT = Path(__file__).resolve().parent.parent
DAY = "2026-09-20"


def test_override_records_and_creates_regression_and_proposal(tmp_path):
    db = tmp_path / "e.db"
    before = snapshot_ground_truth()
    out = record_override(
        "DR-A-01",
        "pass",
        "review",
        "reviewer wants a second look",
        db_path=db,
    )
    assert out["override_id"] >= 1
    assert out["regression_case"]["receipt_id"] == "DR-A-01"
    assert out["regression_case"]["expected_decision"] == "review"
    assert out["proposal"]["status"] in {"pending_approval", "rejected"}
    assert out["proposal"]["replay"]["expected_source"].startswith("human regression")
    after = snapshot_ground_truth()
    assert after == before


def test_approve_only_after_pending_and_rollback(tmp_path):
    db = tmp_path / "e.db"
    out = record_override(
        "DR-A-02",
        "pass",
        "review",
        "hold for audit",
        db_path=db,
    )
    proposal_id = out["proposal"]["id"]
    if out["proposal"]["status"] != "pending_approval":
        evaluated = evaluate_proposal(proposal_id, db_path=db)
        assert evaluated["status"] == "pending_approval"
    approved = approve_proposal(proposal_id, db_path=db)
    assert approved["status"] == "approved"
    assert active_rules(db)
    rolled = rollback_proposal(proposal_id, db_path=db)
    assert rolled["status"] == "rolled_back"
    assert active_rules(db) == []


def test_unsigned_cannot_be_forced_to_pass(tmp_path):
    db = tmp_path / "e.db"
    out = record_override(
        "DR-A-10",
        "review",
        "pass",
        "looks fine to me",
        db_path=db,
    )
    assert out["proposal"]["status"] == "rejected"
    assert "unsigned_must_review" in SAFETY_RULES


def test_false_accept_increase_blocks_pending(tmp_path):
    import json
    from datetime import date

    from apagent.receipts.db import Proposal, session_factory

    db = tmp_path / "e.db"
    seed_approved_history({"DR-A-08": "review"}, db_path=db, source="approved")
    Session = session_factory(db)
    with Session() as session:
        proposal = Proposal(
            kind="rule",
            body_json=json.dumps(
                {
                    "kind": "rule",
                    "receipt_id": "DR-A-08",
                    "force_decision": "pass",
                    "note": "force pass against approved review label",
                }
            ),
            status="draft",
            created_on=date.today().isoformat(),
        )
        session.add(proposal)
        session.commit()
        session.refresh(proposal)
        proposal_id = proposal.id
    evaluated = evaluate_proposal(proposal_id, db_path=db)
    assert evaluated["status"] == "rejected"
    assert evaluated["replay"]["false_accepts_increased"] is True


def test_layout_b_override_proposes_template_not_checker_labels(tmp_path):
    db = tmp_path / "e.db"
    seed_approved_history({"DR-A-01": "pass", "DR-A-10": "review"}, db_path=db)
    out = record_override(
        "DR-B-01",
        "review",
        "pass",
        "layout B clean receipt, enable template",
        db_path=db,
        layout="B",
    )
    assert out["regression_case"]["expected_decision"] == "pass"
    assert out["proposal"]["status"] == "pending_approval"
    body = out["proposal"]["replay"]
    assert body["expected_source"] == "human regression labels and prior approved history"
    assert "B" not in enabled_layouts(db)


def test_approve_changes_inbox_behaviour_and_rollback_reverts(tmp_path):
    db = tmp_path / "e.db"
    docs = {doc.doc_id: doc for doc in load_receipts()}

    def extract(path: Path, provider=None):
        return docs[path.stem]

    inbox = tmp_path / "inbox"
    inbox.mkdir()
    src = ROOT / "data" / "receipts" / "pdf" / "DR-B-01.pdf"

    shutil.copy(src, inbox / "DR-B-01.pdf")
    before = process_inbox(inbox=inbox, db_path=db, extractor=extract, as_of=DAY)
    assert before[0]["decision"] == "review"
    assert any("not enabled" in r for r in before[0]["reasons"])
    review_copy = ROOT / "review" / "DR-B-01.pdf"
    if review_copy.exists():
        review_copy.unlink()
    reason_file = ROOT / "review" / "DR-B-01.reason.txt"
    if reason_file.exists():
        reason_file.unlink()

    seed_approved_history({"DR-A-01": "pass"}, db_path=db)
    proposed = record_override(
        "DR-B-01",
        "review",
        "pass",
        "enable layout B after human check",
        db_path=db,
        layout="B",
    )
    assert proposed["proposal"]["status"] == "pending_approval"
    approve_proposal(proposed["proposal"]["id"], db_path=db)
    assert "B" in enabled_layouts(db)

    shutil.copy(src, inbox / "DR-B-01.pdf")
    after = process_inbox(inbox=inbox, db_path=db, extractor=extract, as_of=DAY)
    assert after[0]["decision"] == "pass"
    archived = Path(after[0]["archived"])
    if archived.exists():
        archived.unlink()

    rollback_proposal(proposed["proposal"]["id"], db_path=db)
    assert "B" not in enabled_layouts(db)
    shutil.copy(src, inbox / "DR-B-01.pdf")
    reverted = process_inbox(inbox=inbox, db_path=db, extractor=extract, as_of=DAY)
    assert reverted[0]["decision"] == "review"
    assert any("not enabled" in r for r in reverted[0]["reasons"])
    review_copy = ROOT / "review" / "DR-B-01.pdf"
    if review_copy.exists():
        review_copy.unlink()
    reason_file = ROOT / "review" / "DR-B-01.reason.txt"
    if reason_file.exists():
        reason_file.unlink()


def test_evolve_module_does_not_write_ground_truth():
    source = (ROOT / "src" / "apagent" / "receipts" / "evolve.py").read_text(encoding="utf-8")
    assert "write_text" not in source
    assert "open(" not in source
