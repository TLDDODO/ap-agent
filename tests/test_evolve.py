"""Override recording, regression replay, approval, rollback, safety locks."""

from pathlib import Path

from apagent.receipts.evolve import (
    SAFETY_RULES,
    active_rules,
    approve_proposal,
    evaluate_proposal,
    record_override,
    rollback_proposal,
    snapshot_ground_truth,
)

ROOT = Path(__file__).resolve().parent.parent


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
        # Force a clean replay path: pass -> review on one receipt does not
        # increase false accepts.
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
    db = tmp_path / "e.db"
    out = record_override(
        "DR-A-08",
        "review",
        "pass",
        "short delivery is ok",
        db_path=db,
    )
    replay = out["proposal"]["replay"]
    assert out["proposal"]["status"] == "rejected"
    assert replay["false_accepts_increased"] is True


def test_evolve_module_does_not_write_ground_truth():
    source = (ROOT / "src" / "apagent" / "receipts" / "evolve.py").read_text(encoding="utf-8")
    assert "write_text" not in source
    assert "open(" not in source
