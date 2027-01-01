"""Self-evolution with human approval.

A reviewer override is stored, turned into a regression case, and used to
propose a template/rule. The proposal is replayed on ALL historical cases.
It becomes pending approval only when old cases did not get worse, the new
case is correct, and false accepts did not increase. It takes effect only
after Approve. Rollback deactivates the rule.

Safety rules and ground truth are never auto-modified.
"""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

from sqlalchemy import select

from apagent.receipts.check import check_receipt
from apagent.receipts.db import (
    ActiveRule,
    OverrideRecord,
    Proposal,
    RegressionCase,
    session_factory,
)
from apagent.receipts.store import load_logistics_bills, load_receipts, load_shipping_notes

# These keys are enforced in code. A proposal that tries to change them is
# rejected before replay. Ground-truth files are not writable from this module.
SAFETY_RULES = frozenset(
    {
        "unsigned_must_review",
        "never_send_reminder_drafts",
        "never_write_ground_truth",
        "false_accept_must_not_increase",
    }
)

GROUND_TRUTH_DIR = Path(__file__).resolve().parent.parent.parent.parent / "eval" / "ground_truth"


def _today() -> str:
    return date.today().isoformat()


def record_override(
    receipt_id: str,
    original_decision: str,
    override_decision: str,
    reason: str,
    *,
    db_path: Path | None = None,
) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        row = OverrideRecord(
            receipt_id=receipt_id,
            original_decision=original_decision,
            override_decision=override_decision,
            reason=reason,
            created_on=_today(),
        )
        session.add(row)
        session.commit()
        session.refresh(row)
        override_id = row.id
    case = generate_regression_case(override_id, db_path=db_path)
    proposal = propose_from_override(override_id, db_path=db_path)
    return {"override_id": override_id, "regression_case": case, "proposal": proposal}


def generate_regression_case(override_id: int, *, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        override = session.get(OverrideRecord, override_id)
        if override is None:
            raise KeyError(override_id)
        receipts = {doc.doc_id: doc for doc in load_receipts()}
        payload = receipts.get(override.receipt_id)
        case = RegressionCase(
            receipt_id=override.receipt_id,
            expected_decision=override.override_decision,
            source_override_id=override.id,
            payload_json=payload.model_dump_json() if payload is not None else "{}",
        )
        session.add(case)
        session.commit()
        session.refresh(case)
        return {
            "id": case.id,
            "receipt_id": case.receipt_id,
            "expected_decision": case.expected_decision,
        }


def propose_from_override(override_id: int, *, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        override = session.get(OverrideRecord, override_id)
        if override is None:
            raise KeyError(override_id)
        body = {
            "kind": "rule",
            "receipt_id": override.receipt_id,
            "force_decision": override.override_decision,
            "note": override.reason,
            "safety_rules_untouched": sorted(SAFETY_RULES),
        }
        proposal = Proposal(
            kind="rule",
            body_json=json.dumps(body, ensure_ascii=False),
            status="draft",
            created_on=_today(),
        )
        session.add(proposal)
        session.commit()
        session.refresh(proposal)
        proposal_id = proposal.id
    return evaluate_proposal(proposal_id, db_path=db_path)


def _historical_cases() -> list[dict]:
    notes = load_shipping_notes()
    bills = load_logistics_bills()
    receipts = load_receipts()
    seen = []
    cases = []
    for receipt in receipts:
        result = check_receipt(receipt, notes, bills, seen)
        seen.append(receipt)
        cases.append(
            {
                "receipt_id": receipt.doc_id,
                "baseline": result["decision"],
                "receipt": receipt,
            }
        )
    return cases


def _apply_rule(decision: str, receipt_id: str, rule: dict | None) -> str:
    if not rule:
        return decision
    if rule.get("receipt_id") == receipt_id and rule.get("force_decision"):
        return rule["force_decision"]
    return decision


def _false_accepts(rows: list[tuple[str, str]]) -> int:
    """A false accept is a pass where the expected decision is review."""
    return sum(1 for expected, got in rows if expected == "review" and got == "pass")


def evaluate_proposal(proposal_id: int, *, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        proposal = session.get(Proposal, proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        rule = json.loads(proposal.body_json)

    if any(key in rule for key in ("safety_rules", "ground_truth", "SAFETY_RULES")):
        status = "rejected"
        replay = {"error": "proposal tried to modify safety rules or ground truth"}
        _store_eval(proposal_id, status, replay, db_path)
        return {"id": proposal_id, "status": status, "replay": replay}

    receipts = {doc.doc_id: doc for doc in load_receipts()}
    target_doc = receipts.get(rule.get("receipt_id") or "")
    if (
        target_doc is not None
        and not (target_doc.signer or "").strip()
        and rule.get("force_decision") == "pass"
    ):
        status = "rejected"
        replay = {"error": "safety rule unsigned_must_review cannot be overridden to pass"}
        _store_eval(proposal_id, status, replay, db_path)
        return {"id": proposal_id, "status": status, "replay": replay}

    historical = _historical_cases()
    Session = session_factory(db_path)
    with Session() as session:
        extras = session.scalars(select(RegressionCase)).all()

    baseline_rows = []
    candidate_rows = []
    old_worse = False
    for case in historical:
        expected = case["baseline"]
        baseline_rows.append((expected, case["baseline"]))
        candidate = _apply_rule(case["baseline"], case["receipt_id"], rule)
        candidate_rows.append((expected, candidate))
        if candidate != expected and case["receipt_id"] != rule.get("receipt_id"):
            old_worse = True

    new_case_ok = True
    target = rule.get("receipt_id")
    wanted = rule.get("force_decision")
    if target and wanted:
        got = _apply_rule(
            next(c["baseline"] for c in historical if c["receipt_id"] == target),
            target,
            rule,
        )
        new_case_ok = got == wanted

    for extra in extras:
        baseline = next(
            (c["baseline"] for c in historical if c["receipt_id"] == extra.receipt_id),
            "review",
        )
        candidate = _apply_rule(baseline, extra.receipt_id, rule)
        if extra.receipt_id == target:
            new_case_ok = new_case_ok and candidate == extra.expected_decision

    base_fa = _false_accepts(baseline_rows)
    cand_fa = _false_accepts(candidate_rows)
    fa_increased = cand_fa > base_fa

    replay = {
        "historical_cases": len(historical),
        "old_cases_worse": old_worse,
        "new_case_correct": new_case_ok,
        "false_accepts_before": base_fa,
        "false_accepts_after": cand_fa,
        "false_accepts_increased": fa_increased,
    }
    if (not old_worse) and new_case_ok and (not fa_increased):
        status = "pending_approval"
    else:
        status = "rejected"
    _store_eval(proposal_id, status, replay, db_path)
    return {"id": proposal_id, "status": status, "replay": replay}


def _store_eval(proposal_id: int, status: str, replay: dict, db_path: Path | None) -> None:
    Session = session_factory(db_path)
    with Session() as session:
        proposal = session.get(Proposal, proposal_id)
        proposal.status = status
        proposal.replay_json = json.dumps(replay)
        session.commit()


def approve_proposal(proposal_id: int, *, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        proposal = session.get(Proposal, proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        if proposal.status != "pending_approval":
            raise ValueError("only a pending_approval proposal can be approved")
        session.add(
            ActiveRule(proposal_id=proposal.id, body_json=proposal.body_json, active=True)
        )
        proposal.status = "approved"
        session.commit()
        return {"id": proposal.id, "status": "approved"}


def rollback_proposal(proposal_id: int, *, db_path: Path | None = None) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        proposal = session.get(Proposal, proposal_id)
        if proposal is None:
            raise KeyError(proposal_id)
        rules = session.scalars(
            select(ActiveRule).where(ActiveRule.proposal_id == proposal_id)
        ).all()
        for rule in rules:
            rule.active = False
        proposal.status = "rolled_back"
        session.commit()
        return {"id": proposal.id, "status": "rolled_back"}


def list_proposals(db_path: Path | None = None) -> list[dict]:
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(select(Proposal)).all()
        return [
            {
                "id": row.id,
                "kind": row.kind,
                "status": row.status,
                "body": json.loads(row.body_json),
                "replay": json.loads(row.replay_json or "{}"),
            }
            for row in rows
        ]


def active_rules(db_path: Path | None = None) -> list[dict]:
    Session = session_factory(db_path)
    with Session() as session:
        rows = session.scalars(select(ActiveRule).where(ActiveRule.active.is_(True))).all()
        return [
            {"id": row.id, "proposal_id": row.proposal_id, "body": json.loads(row.body_json)}
            for row in rows
        ]


def assert_ground_truth_untouched(before: dict[str, str]) -> None:
    after = {
        str(path): path.read_text(encoding="utf-8")
        for path in GROUND_TRUTH_DIR.glob("*")
        if path.is_file()
    }
    if after != before:
        raise RuntimeError("ground truth was modified")


def snapshot_ground_truth() -> dict[str, str]:
    if not GROUND_TRUTH_DIR.exists():
        return {}
    return {
        str(path): path.read_text(encoding="utf-8")
        for path in GROUND_TRUTH_DIR.glob("*")
        if path.is_file()
    }
