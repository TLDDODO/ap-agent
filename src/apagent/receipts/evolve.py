"""Self-evolution with human approval.

A reviewer override is stored, turned into a regression case labelled with
the HUMAN decision, and used to propose a template or rule. Replay expected
answers come only from those human labels and prior approved history —
never from the checker's current output. The proposal becomes pending
approval only when old labelled cases did not get worse, the new regression
case is correct, and false accepts did not increase. It takes effect only
after approve_proposal, which the web Approve button calls. Rollback
deactivates the rule.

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
    ApprovedHistory,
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

# Layout A ships enabled. B and C stay in human review until an approved
# template proposal turns them on.
DEFAULT_ENABLED_LAYOUTS = frozenset({"A"})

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
    layout: str | None = None,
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
    proposal = propose_from_override(override_id, db_path=db_path, layout=layout)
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


def propose_from_override(
    override_id: int, *, db_path: Path | None = None, layout: str | None = None
) -> dict:
    Session = session_factory(db_path)
    with Session() as session:
        override = session.get(OverrideRecord, override_id)
        if override is None:
            raise KeyError(override_id)
        receipts = {doc.doc_id: doc for doc in load_receipts()}
        receipt = receipts.get(override.receipt_id)
        layout = layout or (receipt.layout if receipt is not None else None)
        enabled = enabled_layouts(db_path)
        if layout and layout not in enabled:
            body = {
                "kind": "template",
                "enable_layout": layout,
                "note": override.reason,
                "source_receipt_id": override.receipt_id,
                "safety_rules_untouched": sorted(SAFETY_RULES),
            }
            kind = "template"
        else:
            body = {
                "kind": "rule",
                "receipt_id": override.receipt_id,
                "force_decision": override.override_decision,
                "note": override.reason,
                "safety_rules_untouched": sorted(SAFETY_RULES),
            }
            kind = "rule"
        proposal = Proposal(
            kind=kind,
            body_json=json.dumps(body, ensure_ascii=False),
            status="draft",
            created_on=_today(),
        )
        session.add(proposal)
        session.commit()
        session.refresh(proposal)
        proposal_id = proposal.id
    return evaluate_proposal(proposal_id, db_path=db_path)


def enabled_layouts(db_path: Path | None = None) -> set[str]:
    enabled = set(DEFAULT_ENABLED_LAYOUTS)
    for rule in active_rules(db_path):
        layout = rule["body"].get("enable_layout")
        if layout:
            enabled.add(str(layout))
    return enabled


def human_labels(db_path: Path | None = None) -> dict[str, str]:
    """Expected decisions: approved history, then newer regression labels."""
    labels: dict[str, str] = {}
    Session = session_factory(db_path)
    with Session() as session:
        for row in session.scalars(select(ApprovedHistory)).all():
            labels[row.receipt_id] = row.expected_decision
        for row in session.scalars(select(RegressionCase)).all():
            labels[row.receipt_id] = row.expected_decision
    return labels


def seed_approved_history(
    labels: dict[str, str], *, db_path: Path | None = None, source: str = "approved"
) -> None:
    """Record prior approved history. Callers supply human/approved labels only."""
    Session = session_factory(db_path)
    with Session() as session:
        for receipt_id, decision in labels.items():
            session.add(
                ApprovedHistory(
                    receipt_id=receipt_id,
                    expected_decision=decision,
                    source=source,
                    created_on=_today(),
                )
            )
        session.commit()


def _receipts_by_id() -> dict:
    return {doc.doc_id: doc for doc in load_receipts()}


def decide_receipt(
    receipt,
    *,
    enabled: set[str],
    rules: list[dict],
    seen: list,
) -> str:
    """Apply layout gate, checker, then approved force-decision rules."""
    layout = receipt.layout
    if not layout or layout == "unknown":
        return "review"
    if layout not in enabled:
        return "review"
    notes = load_shipping_notes()
    bills = load_logistics_bills()
    result = check_receipt(receipt, notes, bills, seen)
    decision = result["decision"]
    unsigned = not (receipt.signer or "").strip()
    for rule in rules:
        if rule.get("receipt_id") == receipt.doc_id and rule.get("force_decision"):
            forced = rule["force_decision"]
            if unsigned and forced == "pass":
                return "review"
            decision = forced
    if unsigned:
        return "review"
    return decision


def _replay_all(enabled: set[str], rules: list[dict]) -> dict[str, str]:
    receipts = load_receipts()
    seen = []
    out = {}
    for receipt in receipts:
        out[receipt.doc_id] = decide_receipt(
            receipt, enabled=enabled, rules=rules, seen=seen
        )
        seen.append(receipt)
    return out


def _false_accepts(labels: dict[str, str], decisions: dict[str, str]) -> int:
    return sum(
        1
        for receipt_id, expected in labels.items()
        if expected == "review" and decisions.get(receipt_id) == "pass"
    )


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

    receipts = _receipts_by_id()
    target_id = rule.get("receipt_id") or rule.get("source_receipt_id")
    target_doc = receipts.get(target_id or "")
    if (
        target_doc is not None
        and not (target_doc.signer or "").strip()
        and rule.get("force_decision") == "pass"
    ):
        status = "rejected"
        replay = {"error": "safety rule unsigned_must_review cannot be overridden to pass"}
        _store_eval(proposal_id, status, replay, db_path)
        return {"id": proposal_id, "status": status, "replay": replay}

    labels = human_labels(db_path)
    Session = session_factory(db_path)
    with Session() as session:
        extras = session.scalars(select(RegressionCase)).all()
    baseline_enabled = enabled_layouts(db_path)
    baseline_rules = [item["body"] for item in active_rules(db_path)]
    candidate_enabled = set(baseline_enabled)
    candidate_rules = list(baseline_rules)
    if rule.get("enable_layout"):
        candidate_enabled.add(str(rule["enable_layout"]))
    if rule.get("force_decision"):
        candidate_rules.append(rule)

    baseline = _replay_all(baseline_enabled, baseline_rules)
    candidate = _replay_all(candidate_enabled, candidate_rules)

    # Old labelled cases: approved history plus earlier regression labels.
    old_ids = set(labels) - ({target_id} if target_id else set())
    old_worse = False
    for receipt_id in old_ids:
        expected = labels[receipt_id]
        was_ok = baseline.get(receipt_id) == expected
        now_ok = candidate.get(receipt_id) == expected
        if was_ok and not now_ok:
            old_worse = True
        if (not was_ok) and (not now_ok) and candidate.get(receipt_id) != baseline.get(receipt_id):
            # A previously wrong labelled case that changes without becoming
            # correct is treated as worse only when it newly false-accepts.
            if expected == "review" and candidate.get(receipt_id) == "pass":
                old_worse = True

    new_case_ok = True
    if target_id and target_id in labels:
        new_case_ok = candidate.get(target_id) == labels[target_id]
    elif extras:
        latest = extras[-1]
        new_case_ok = candidate.get(latest.receipt_id) == latest.expected_decision

    base_fa = _false_accepts(labels, baseline)
    cand_fa = _false_accepts(labels, candidate)
    fa_increased = cand_fa > base_fa

    replay = {
        "historical_cases": len(load_receipts()),
        "regression_cases": len(extras),
        "labelled_cases": len(labels),
        "old_cases_worse": old_worse,
        "new_case_correct": new_case_ok,
        "false_accepts_before": base_fa,
        "false_accepts_after": cand_fa,
        "false_accepts_increased": fa_increased,
        "expected_source": "human regression labels and prior approved history",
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
    """Activate a pending proposal. This is the only production activation path."""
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
    # After approval, current human labels become prior approved history.
    labels = human_labels(db_path)
    seed_approved_history(labels, db_path=db_path, source="approved")
    return {"id": proposal_id, "status": "approved"}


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
