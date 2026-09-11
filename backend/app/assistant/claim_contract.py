"""Typed, request-local evidence boundary and deliberately narrow claim checks.

This is not a semantic entailment engine. Citing a real record is necessary,
not sufficient, for arbitrary prose to be true. The evaluator must still review
claims. No database or model is available to this module.
"""

from __future__ import annotations

from datetime import datetime
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict


class EvidenceItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    evidence_id: str
    evidence_type: Literal["action", "action_event", "email"]
    source_id: str
    record: dict[str, Any]


class GroundedEvidencePacket(BaseModel):
    model_config = ConfigDict(extra="forbid")
    user_question: str
    current_utc_date: str
    evidence: list[EvidenceItem]
    retrieval_complete: bool
    limitations: list[str]


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str
    evidence_ids: list[str]


class ProposedAnswer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[Claim]
    answer_text: str
    uncertainty: str | None


class ClaimDecision(BaseModel):
    claim: Claim
    accepted: bool
    reasons: list[str]


class ValidatedAnswer(BaseModel):
    answer: str
    decisions: list[ClaimDecision]


def build_packet(question: str, today: str, payloads: list[dict], *, complete: bool) -> GroundedEvidencePacket:
    """Adapt materialized tool records, never evidence pointers or planner prose.

    Existing per-tool result/text limits remain authoritative. The maximum
    loop can materialize at most 5 * 4 * 100 records. No additional truncation
    is introduced here, and duplicate records are merged by typed source ID.
    """
    records: dict[str, EvidenceItem] = {}
    limitations = {"Search and histories are bounded; absence is not proof of nonexistence."}

    def visit(value):
        if isinstance(value, list):
            for item in value:
                visit(item)
        elif isinstance(value, dict):
            identity = None
            if "message_id" in value and "excerpt" in value:
                identity = ("email", value["message_id"])
            elif "event_id" in value and "event_type" in value:
                identity = ("action_event", value["event_id"])
            elif "action_id" in value and "goal" in value:
                identity = ("action", value["action_id"])
            if identity:
                kind, source_id = identity
                key = f"{kind}:{source_id}"
                records[key] = EvidenceItem(evidence_id=key, evidence_type=kind,
                                           source_id=source_id, record=value)
                return
            for key, child in value.items():
                if key.endswith("may_be_incomplete") and child:
                    limitations.add(key)
                if key not in {"provenance", "supporting_evidence"}:
                    visit(child)

    for payload in payloads:
        if payload.get("ok"):
            visit(payload.get("result", {}))
        else:
            limitations.add("At least one retrieval operation failed.")
    return GroundedEvidencePacket(user_question=question, current_utc_date=today,
                                  evidence=list(records.values()), retrieval_complete=complete,
                                  limitations=sorted(limitations))


_MONTH = r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|Aug(?:ust)?|Sept?(?:ember)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
_DATE = re.compile(rf"\b(?:\d{{4}}-\d{{2}}-\d{{2}}|{_MONTH}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?|yesterday|today|last\s+\w+)\b", re.I)


def _date_matches(text: str, timestamp: str | None) -> bool:
    """Recognize explicit ISO/month-day dates only; relative dates fail closed."""
    if not timestamp:
        return False
    try:
        value = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return False
    dates = _DATE.findall(text)
    if not dates:
        return False
    accepted = {value.strftime("%Y-%m-%d"), value.strftime("%B %d").lower(),
                value.strftime("%b %d").lower()}
    def normalize(date):
        date = re.sub(r"(\d)(?:st|nd|rd|th)\b", r"\1", date.lower().replace(".", ""))
        date = date.replace("sept ", "sep ")
        return re.sub(r" (?=\d\b)", " 0", date)
    return all(normalize(date) in accepted for date in dates)


def validate_claim(claim: Claim, packet: GroundedEvidencePacket) -> ClaimDecision:
    """Check source integrity and a small set of known dangerous assertion forms.

    Checks are conservative English heuristics, not full meaning/identity/date
    validation. Unrecognized claims still need independent semantic evaluation.
    """
    indexed = {item.evidence_id: item for item in packet.evidence}
    reasons = []
    if not claim.text.strip() or len(claim.text) > 1600 or len(claim.evidence_ids) > 40:
        reasons.append("invalid_claim_size")
    if not claim.evidence_ids:
        reasons.append("missing_evidence")
    if any(key not in indexed for key in claim.evidence_ids):
        reasons.append("unknown_evidence")
    items = [indexed[key] for key in claim.evidence_ids if key in indexed]
    text = claim.text.lower()
    actions = [item.record for item in items if item.evidence_type == "action"]
    events = [item.record for item in items if item.evidence_type == "action_event"]
    messages = [item.record for item in items if item.evidence_type == "email"]
    explicit = " ".join(str(m.get("excerpt", "")) for m in messages).lower()
    # These normalized records have no authoritative personal-attribute fields.
    if re.search(r"\b(he|she|his|her|him|husband|wife|boyfriend|girlfriend)\b", text):
        reasons.append("unsupported_personal_attribute")
    if re.search(r"\b(never|nobody|no one)\b", text):
        reasons.append("absolute_negative_not_established")
    # A qualified lack-of-evidence statement is not a positive completion claim.
    positive_completion = bool(re.search(r"\b(completed|finished|resolved)\b", text)) and not re.search(
        r"\b(not|isn't|wasn't|no|unknown|does not|doesn't|couldn't)\b", text)
    if positive_completion:
        completion_events = [e for e in events if e.get("resulting_state") == "completed"
                             and e.get("previous_state") in {"needs_user_action", "waiting_for_other_party"}
                             and e.get("event_type") == "state_transitioned"]
        explicit_completion = bool(re.search(r"\b(completed|finished|resolved)\b", explicit))
        if not any(a.get("state") == "completed" for a in actions) and not completion_events and not explicit_completion:
            reasons.append("completion_state_not_established")
        if _DATE.search(text) or re.search(r"\b(completed|finished|resolved)\s+(on|at|by)\b", text):
            event_support = any(_date_matches(text, e.get("timestamp")) for e in completion_events)
            # An email timestamp alone is not a completion date either.
            explicit_support = explicit_completion and all(d.lower() in explicit for d in _DATE.findall(text)) and bool(_DATE.findall(text))
            if not event_support and not explicit_support:
                reasons.append("completion_date_not_established")
    if re.search(r"\b(you|user|your)\b.*\b(replied|responded|sent|submitted|emailed)\b", text) and not re.search(
        r"\b(not|no|couldn't|cannot|can't|haven't|hasn't|didn't|doesn't)\b", text):
        if not any(m.get("direction") == "outbound" for m in messages):
            reasons.append("outbound_evidence_required")
    if re.search(r"\b(due|deadline)\b", text) and not re.search(r"\b(no|unknown|not|missing)\b", text):
        if not any(a.get("due_at") for a in actions) and not re.search(r"\b(due|deadline|by)\b", explicit):
            reasons.append("deadline_not_established")
    return ClaimDecision(claim=claim, accepted=not reasons, reasons=reasons)


def validate_answer(proposed: ProposedAnswer, packet: GroundedEvidencePacket) -> ValidatedAnswer:
    """Discard unsafe claims; never display unchecked answer_text/uncertainty.

    No retry or feedback to the Finder. Keep valid claim prose in its original
    order. Use fixed uncertainty rather than a second unvalidated prose channel.
    """
    if len(proposed.claims) > 40:
        raise ValueError("At most 40 claims are supported.")
    decisions = [validate_claim(claim, packet) for claim in proposed.claims]
    answer = "\n\n".join(d.claim.text.strip() for d in decisions if d.accepted)
    if not answer:
        answer = "I couldn't establish the requested facts from the retrieved evidence. This does not mean they never happened."
    elif any(not d.accepted for d in decisions) or proposed.uncertainty:
        answer += "\n\nThe retrieved evidence does not establish every requested detail."
    return ValidatedAnswer(answer=answer[:4000], decisions=decisions)
