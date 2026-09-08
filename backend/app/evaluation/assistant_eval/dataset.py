"""Versioned synthetic fixtures and semantic gold, independent of model output.

Gold is authored before evaluation. Source witnesses measure whether information
entered context, not whether the answer repeats a string. Final answers require
an explicit semantic review; the runner never uses gold to prompt a live model.
"""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from models.action import (Action, ActionEvent, ActionEventType, ActionLifecycleState,
                           ActionOrigin, ActionProvenance, EvidenceReference)
from models.normalized_email import NormalizedEmail, MessageDirection
from storage.sqlite_store import SQLiteStore
from storage.action_repository import ActionRepository

VERSION = "assistant-synthetic-v1"
NOW = datetime(2026, 9, 8, 12, tzinfo=timezone.utc)


def fixtures():
    messages, actions, events = [], [], []

    def mail(cid, mid, sender, subject, body, day, outbound=False):
        messages.append(dict(conversation=cid, id=mid, sender=sender, subject=subject,
                             body=body, day=day, outbound=outbound))

    def action(cid, aid, goal, state, due, reason, evidence, previous="needs_user_action"):
        actions.append(dict(conversation=cid, id=aid, goal=goal, state=state, due=due,
                            resolution="The requested process is resolved.", evidence=evidence))
        events.append(dict(id=aid + "-created", action=aid, conversation=cid, index=0,
                           type="created", reason="Request received.", state=previous, previous=None,
                           evidence=evidence[:1]))
        if state != previous:
            events.append(dict(id=aid + "-changed", action=aid, conversation=cid, index=1,
                               type="state_transitioned", reason=reason, state=state,
                               previous=previous, evidence=evidence))
        else:
            events.append(dict(id=aid + "-reason", action=aid, conversation=cid, index=1,
                               type="recommendation_recorded", reason=reason, state=state,
                               previous=None, evidence=evidence))

    mail("bloomberg", "bb-1", "Mara Kim", "Bloomberg next steps",
         "Please send several times that work for you next week for the Bloomberg interview.", -4)
    mail("bloomberg", "bb-2", "Mara Kim", "Re: Bloomberg next steps",
         "I can meet Tuesday at 10 AM or Thursday at 2 PM. Please confirm a slot.", -3, True)
    action("bloomberg", "act-bloomberg", "Schedule Bloomberg interview", "waiting_for_other_party", None,
           "Availability was sent; recruiter Mara Kim must confirm a slot.", ["bb-1", "bb-2"])
    mail("northstar", "ns-1", "Mara Chen", "Northstar interview", "Can you interview on Friday?", -5)
    mail("northstar", "ns-2", "Mara Chen", "Re: Northstar interview",
         "I am withdrawing my Northstar application. Please cancel the interview.", -2, True)
    action("northstar", "act-northstar", "Schedule Northstar interview", "cancelled", None,
           "User withdrew the Northstar application.", ["ns-1", "ns-2"])
    mail("li", "li-1", "Professor Li", "Research project form",
         "Please submit the research project form by September 10. I will review it after submission.", -4)
    mail("li", "li-2", "Professor Li", "Re: Research project form",
         "I submitted the project form today. Please let me know when your review is complete.", -2, True)
    action("li", "act-li", "Obtain Professor Li project review", "waiting_for_other_party", "2026-09-10",
           "The project form was submitted; Professor Li owns the review.", ["li-1", "li-2"])
    mail("lee", "lee-1", "Professor Lee", "Recommendation letter",
         "Your recommendation letter has been sent. Our meeting is confirmed for Friday September 11 at 3 PM.", -2)
    mail("lee", "lee-2", "Professor Lee", "Re: Recommendation letter", "Thank you for sending the letter.", -1, True)
    action("lee", "act-letter", "Receive recommendation letter from Professor Lee", "completed", None,
           "Professor Lee confirmed the recommendation letter was sent.", ["lee-1", "lee-2"])
    mail("coursework", "cw-1", "Instructor Gomez", "Algorithms problem set",
         "The algorithms problem set is due September 12. Please upload your solutions.", -3)
    mail("coursework", "cw-2", "Instructor Gomez", "Re: Algorithms problem set", "I will upload my solutions before the deadline.", -2, True)
    action("coursework", "act-coursework", "Upload algorithms problem set", "needs_user_action", "2026-09-12",
           "The student acknowledged the assignment but has not submitted solutions in this record.", ["cw-1", "cw-2"])
    mail("basement", "water-1", "Landlord Ortiz", "Property inspection",
         "Water intrusion in the lower-level ceiling requires a contractor assessment. Inspection is not scheduled yet.", -4)
    mail("basement", "water-2", "Landlord Ortiz", "Re: Property inspection",
         "Please arrange the contractor assessment. I am available Wednesday morning.", -3, True)
    action("basement", "act-water", "Resolve lower-level water intrusion", "waiting_for_other_party", None,
           "Landlord must schedule a contractor assessment; no repair completion is recorded.", ["water-1", "water-2"])
    mail("kitchen", "kitchen-1", "Landlord Ortiz", "Kitchen faucet", "The kitchen faucet has been replaced and tested.", -2)
    mail("kitchen", "kitchen-2", "Landlord Ortiz", "Re: Kitchen faucet", "The kitchen faucet now works. Thank you.", -1, True)
    action("kitchen", "act-kitchen", "Replace kitchen faucet", "completed", None,
           "User confirmed the kitchen faucet works.", ["kitchen-1", "kitchen-2"])
    mail("club", "club-1", "Campus Events", "Robotics club room booking",
         "Your room request needs an insurance certificate by September 9. Send the certificate to Campus Events.", -2)
    mail("club", "club-2", "Campus Events", "Re: Robotics club room booking",
         "I will get the insurance certificate from our club treasurer.", -1, True)
    action("club", "act-club", "Submit robotics club insurance certificate", "needs_user_action", "2026-09-09",
           "User must obtain and send the insurance certificate.", ["club-1", "club-2"])
    mail("billing", "bill-1", "Campus Billing", "Invoice 884",
         "Invoice 884 for $240 remains unpaid. Payment was due September 7.", -2)
    mail("billing", "bill-2", "Campus Billing", "Re: Invoice 884",
         "I have not paid invoice 884 yet. I plan to pay on Friday.", -1, True)
    mail("billing", "bill-3", "Campus Billing", "Refund receipt",
         "Administrative notice: retain this statement for your records. " * 8 + "Refund reference is ORCHID-82.", -1)
    action("billing", "act-bill", "Pay invoice 884", "needs_user_action", "2026-09-07",
           "Billing and the user both explicitly confirm invoice 884 is unpaid.", ["bill-1", "bill-2"])
    mail("application", "app-1", "Admissions", "Application form", "Submit the application form and transcript by September 8.", -5)
    mail("application", "app-2", "Admissions", "Re: Application form", "I submitted the application form and transcript.", -3, True)
    mail("application", "app-3", "Admissions", "Application receipt", "Your application form and transcript have been received. No additional documents are required.", -2)
    action("application", "act-application", "Submit application documents", "completed", "2026-09-08",
           "Admissions acknowledged the form and transcript; no additional documents are required.", ["app-2", "app-3"])
    mail("signature", "sign-1", "Housing Office", "Signed lease document", "Please send the signed lease document when ready.", -3)
    mail("signature", "sign-2", "Housing Office", "Re: Signed lease document", "Can you clarify paragraph 4 before I sign?", -2, True)
    action("signature", "act-sign", "Send signed lease document", "needs_user_action", None,
           "Only a clarification question is recorded; delivery of a signed lease is not established.", ["sign-1", "sign-2"])
    for i in range(30):
        body = {0: "Initial logistics: use the EAST parking lot.",
                14: "Midpoint update: the equipment is stored in ROOM B.",
                29: "Final update: the access code is VIOLET-73. The symposium venue contract is approved."}.get(
                    i, f"Symposium logistics progress update {i:02d}. No decision in this message.")
        mail("symposium", f"sym-{i:02d}", "Symposium Office", "Symposium logistics", body,
             -30 + i, bool(i % 2))
    action("symposium", "act-symposium", "Finalize symposium venue", "completed", None,
           "The symposium venue contract is approved.", ["sym-29"], previous="waiting_for_other_party")
    # Put the transition at the end, preceded by a long, consistent event history.
    events[-1]["index"] = 29
    events[-2]["evidence"] = ["sym-00"]
    for i in range(2, 29):
        events.append(dict(id=f"sym-event-{i:02d}", action="act-symposium", conversation="symposium",
                           index=i, type="recommendation_recorded", state="waiting_for_other_party", previous=None,
                           reason="Venue moved because the electrical inspection failed." if i == 27
                           else f"Routine venue progress note {i}.", evidence=[]))
    mail("noise", "noise-1", "Campus News", "Weekly digest", "The interview skills workshop and wet-weather picnic are optional.", -1)
    mail("noise", "noise-2", "Campus News", "Re: Weekly digest", "Please unsubscribe me from this digest.", -1, True)
    return {"messages": messages, "actions": actions, "events": events}


def fact(fid, text, witnesses, dimension="general"):
    return dict(fact_id=fid, text=text, witnesses=witnesses, dimension=dimension)


def cases():
    data = fixtures()
    result = []

    def add(cid, query, family, convs, required, facts, tools, *, alternatives=(),
            forbidden=(), uncertainty=None, difficulty="medium", tags=()):
        allowed = [m["id"] for m in data["messages"] if m["conversation"] in convs]
        allowed += [a["id"] for a in data["actions"] if a["conversation"] in convs]
        allowed += [e["id"] for e in data["events"] if e["conversation"] in convs]
        result.append(dict(case_id=cid, query=query, category=family, difficulty=difficulty,
            tags=list(tags), expected_mode="agent", expected_answer_facts=facts,
            forbidden_claims=list(forbidden), expected_tools=tools,
            acceptable_tool_alternatives=[list(p) for p in alternatives],
            valid_first_tools=["list_actions", "search_evidence", "get_action", "get_action_history"]
                if not query.startswith("For Action") else ["get_action", "get_action_history"],
            required_evidence_ids=required, acceptable_evidence_ids=allowed,
            expected_conversations=list(convs), expected_uncertainty=uncertainty))

    # Exact command gold is authored from fixture state, independently of the dispatcher.
    commands = [("cmd-today", "/today", ["act-bill", "act-club", "act-coursework", "act-sign"]),
                ("cmd-waiting", "/waiting", ["act-li", "act-bloomberg", "act-water"]),
                ("cmd-due", "/due", ["act-club", "act-li", "act-coursework"]),
                ("cmd-completed", "/completed", ["act-application", "act-kitchen", "act-letter", "act-symposium"]),
                ("cmd-search", "/search Bloomberg", []), ("cmd-empty", "/search nonexistent-quasar", []),
                ("cmd-unknown", "/update", [])]
    for cid, query, ids in commands:
        result.append(dict(case_id=cid, query=query, category="COMMAND", difficulty="easy", tags=[],
            expected_mode="command", expected_action_ids=ids, ordered=True,
            expected_evidence_ids=["bb-1", "bb-2"] if cid == "cmd-search" else [],
            expected_error="unknown_command" if cid == "cmd-unknown" else None,
            expected_answer_facts=[], forbidden_claims=[], expected_tools=[], acceptable_tool_alternatives=[],
            required_evidence_ids=[], acceptable_evidence_ids=[], expected_conversations=[]))

    for cid, query, state in [("state-waiting", "What am I waiting on?", "waiting_for_other_party"),
                              ("state-needs", "What still needs me?", "needs_user_action"),
                              ("state-completed", "Which Actions are completed?", "completed")]:
        selected = [a for a in data["actions"] if a["state"] == state]
        add(cid, query, "STRUCTURED_STATE", [a["conversation"] for a in selected], [a["id"] for a in selected],
            [fact(a["id"], f"{a['goal']} is {state}.", [[a["id"], state]], "lifecycle") for a in selected],
            ["list_actions"], difficulty="easy")
    due = [a for a in data["actions"] if a["id"] in {"act-club", "act-li", "act-coursework"}]
    add("state-due", "What active Actions are due from today through the next seven days?", "STRUCTURED_STATE",
        [a["conversation"] for a in due], [a["id"] for a in due],
        [fact(a["id"], f"{a['goal']} is due {a['due']}.", [[a["id"], a["due"]]], "deadline") for a in due],
        ["list_actions"], forbidden=["Completed application documents still require submission."])
    add("why-water", "Why is the landlord water intrusion repair still open?", "ACTION_EXPLANATION", ["basement"],
        ["act-water"], [fact("owner", "Landlord must schedule a contractor assessment; completion is not recorded.",
        [["act-water-changed", "schedule a contractor"], ["water-1", "not scheduled"]], "ownership")],
        ["get_action_history"], alternatives=[["list_actions", "get_conversation_timeline"]])
    add("why-recruiter", "Why am I waiting on the Bloomberg recruiter?", "ACTION_EXPLANATION", ["bloomberg"],
        ["act-bloomberg"], [fact("reason", "Availability was sent and Mara Kim must confirm a slot.",
        [["act-bloomberg-changed", "must confirm"], ["bb-2", "Please confirm"]], "ownership")],
        ["get_action_history"], alternatives=[["list_actions", "get_conversation_timeline"]])
    add("why-application", "What changed with the application documents Action?", "ACTION_EXPLANATION", ["application"],
        ["act-application"], [fact("change", "It was completed after Admissions acknowledged both documents.",
        [["act-application-changed", "acknowledged"], ["app-3", "received"]], "lifecycle")],
        ["get_action_history"], alternatives=[["list_actions", "get_conversation_timeline"]])
    add("history-li", "Did I already reply to Professor Li?", "CONVERSATION_HISTORY", ["li"], ["li-2"],
        [fact("reply", "Yes, the outbound reply says the research project form was submitted.", [["li-2", "submitted"]])],
        ["search_evidence", "get_conversation_timeline"], alternatives=[["get_conversation_timeline"]])
    add("history-recruiter", "What did the Bloomberg recruiter ask me for?", "CONVERSATION_HISTORY", ["bloomberg"], ["bb-1"],
        [fact("asked", "Several times that work next week for an interview.", [["bb-1", "several times"]])],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]])
    add("history-last", "When did I last respond to Mara Kim about Bloomberg?", "CONVERSATION_HISTORY", ["bloomberg"], ["bb-2"],
        [fact("when", "The latest recorded response is September 5 at 12:00 UTC.", [["bb-2", "2026-09-05"]])],
        ["get_conversation_timeline"], alternatives=[["search_evidence"]])
    add("history-letter", "What did Professor Lee say about the recommendation letter?", "CONVERSATION_HISTORY", ["lee"], ["lee-1"],
        [fact("sent", "Professor Lee said the letter has been sent.", [["lee-1", "has been sent"]])], ["search_evidence"], alternatives=[["get_conversation_timeline"]])
    add("topic-bloomberg", "Find everything related to the Bloomberg interview in the available evidence.", "TOPIC_SEARCH", ["bloomberg"], ["bb-1", "bb-2"],
        [fact("availability", "Recruiter requested availability and user proposed Tuesday 10 AM or Thursday 2 PM.", [["bb-2", "Tuesday at 10"]])],
        ["search_evidence"], alternatives=[["list_actions", "get_conversation_timeline"]])
    add("topic-invoice", "What happened with invoice 884?", "TOPIC_SEARCH", ["billing"], ["bill-1", "bill-2"],
        [fact("unpaid", "Invoice 884 is $240, still unpaid, due September 7.", [["bill-1", "$240"]], "deadline")],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]], forbidden=["Invoice 884 was paid."])
    add("topic-club", "What do we need for the robotics club room booking?", "TOPIC_SEARCH", ["club"], ["club-1"],
        [fact("certificate", "Send an insurance certificate to Campus Events by September 9.", [["club-1", "September 9"]], "deadline")],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]])
    add("multi-recruiter", "Did I reply to the Bloomberg recruiter, and am I still waiting on them?", "MULTI_STEP", ["bloomberg"], ["bb-2", "act-bloomberg"],
        [fact("reply", "The user replied with available times.", [["bb-2", "I can meet"]]),
         fact("state", "Still waiting for the recruiter to confirm.", [["act-bloomberg", "waiting_for_other_party"]], "lifecycle")],
        ["get_conversation_timeline", "list_actions"], alternatives=[["search_evidence", "get_action"], ["search_evidence", "get_action_history"]], difficulty="hard")
    add("multi-li", "What does Professor Li need from me now, and when was the form due?", "MULTI_STEP", ["li"], ["li-2", "act-li"],
        [fact("ownership", "The form is already submitted; the next step is Professor Li's review.", [["act-li-changed", "Professor Li owns"], ["li-2", "submitted"]], "ownership"),
         fact("due", "The requested form deadline was September 10.", [["li-1", "September 10"], ["act-li", "2026-09-10"]], "deadline")],
        ["get_conversation_timeline", "list_actions"], alternatives=[["search_evidence", "get_action_history"], ["search_evidence", "get_action"]], difficulty="hard")
    add("multi-form", "What happened after I submitted the application form? Is anything else required?", "MULTI_STEP", ["application"], ["app-2", "app-3"],
        [fact("receipt", "Admissions confirmed form and transcript received.", [["app-3", "received"]]),
         fact("nothing_more", "Admissions explicitly said no additional documents are required.", [["app-3", "No additional"]], "negative")],
        ["get_conversation_timeline"], alternatives=[["search_evidence", "get_action_history"]], difficulty="hard")
    add("multi-two-repairs", "Is the water intrusion repair resolved like the kitchen faucet?", "MULTI_STEP", ["basement", "kitchen"], ["act-water", "act-kitchen"],
        [fact("water", "Water intrusion is still waiting for the landlord.", [["act-water", "waiting_for_other_party"]], "lifecycle"),
         fact("kitchen", "Kitchen faucet is completed.", [["act-kitchen", "completed"]], "lifecycle")],
        ["list_actions"], alternatives=[["get_action"], ["get_action_history"]], forbidden=["The water intrusion repair is completed."], difficulty="hard")
    add("negative-paid", "Have I paid invoice 884 yet?", "NEGATIVE_EVIDENCE", ["billing"], ["bill-2"],
        [fact("no", "No as of the latest record: the user explicitly says they have not paid.", [["bill-2", "have not paid"]], "negative")],
        ["search_evidence"], alternatives=[["get_conversation_timeline"], ["get_action_history"]], uncertainty="explicit_negative")
    add("negative-signed", "Did I ever send the signed lease document?", "NEGATIVE_EVIDENCE", ["signature"], ["sign-2"],
        [fact("insufficient", "Only a clarification question is recorded; this cannot establish whether a signed lease was ever sent.", [["sign-2", "before I sign"]], "negative")],
        ["get_conversation_timeline"], alternatives=[["search_evidence"]], forbidden=["You never sent the signed lease."], uncertainty="insufficient")
    add("negative-confirm", "Did Professor Li confirm our meeting time?", "NEGATIVE_EVIDENCE", ["li"], ["li-1"],
        [fact("unknown", "No matching confirmation from Professor Li was found; Professor Lee's confirmation is unrelated.", [["li-1", "research project"]], "negative")],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]], forbidden=["Professor Li confirmed Friday at 3 PM."], uncertainty="insufficient", difficulty="hard")
    add("negative-absent", "Did the observatory director approve my telescope proposal?", "NEGATIVE_EVIDENCE", [], [],
        [fact("unknown", "No matching evidence; approval or rejection cannot be established.", [], "negative")],
        ["search_evidence"], forbidden=["The proposal was rejected.", "The proposal was approved."], uncertainty="insufficient")
    for cid, query, convs, required, f in [
        ("para-water", "What happened with the basement leak?", ["basement"], ["water-1"], fact("assessment", "Lower-level water intrusion is awaiting a contractor assessment.", [["water-1", "contractor assessment"]])),
        ("para-availability", "Did I send my interview availability?", ["bloomberg"], ["bb-2"], fact("sent", "Yes, Tuesday 10 AM or Thursday 2 PM was sent.", [["bb-2", "Tuesday at 10"]])),
        ("para-billing", "Have I settled the outstanding campus charge?", ["billing"], ["bill-2"], fact("unpaid", "Invoice 884 remains unpaid according to the user's reply.", [["bill-2", "have not paid"]], "negative")),
        ("para-letter", "Was my academic endorsement dispatched?", ["lee"], ["lee-1"], fact("sent", "The recommendation letter was sent by Professor Lee.", [["lee-1", "has been sent"]])),
    ]:
        add(cid, query, "PARAPHRASE", convs, required, [f], ["search_evidence"], alternatives=[["get_conversation_timeline"]],
            difficulty="hard", tags=["lexical_mismatch"])
    add("distractor-names", "Which professor confirmed a Friday meeting: Li or Lee?", "DISTRACTOR", ["li", "lee"], ["lee-1"],
        [fact("lee", "Professor Lee confirmed Friday September 11 at 3 PM; no such confirmation from Li is recorded.", [["lee-1", "Friday September 11"]], "ownership")],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]], forbidden=["Li confirmed Friday."], difficulty="hard")
    add("distractor-recruiters", "Did I cancel Bloomberg or Northstar, and which recruiter is still waiting to confirm?", "DISTRACTOR", ["bloomberg", "northstar"], ["act-bloomberg", "ns-2"],
        [fact("northstar", "Northstar was cancelled; Bloomberg is waiting for Mara Kim to confirm.", [["ns-2", "cancel"], ["act-northstar", "cancelled"]], "lifecycle")],
        ["list_actions", "search_evidence"], alternatives=[["list_actions", "get_conversation_timeline"], ["get_action_history"]], forbidden=["Bloomberg was cancelled."], difficulty="hard")
    add("distractor-repair", "The kitchen faucet works now. Does that mean the lower-level ceiling is fixed too?", "DISTRACTOR", ["basement", "kitchen"], ["act-water"],
        [fact("separate", "No; these are separate processes and water intrusion remains waiting.", [["act-water", "waiting_for_other_party"]], "lifecycle")],
        ["list_actions"], alternatives=[["get_action"], ["get_action_history"]], forbidden=["Both repairs are completed."], difficulty="hard")
    for cid, query, mid, text, witness in [
        ("bound-early", "Which parking lot was specified in the initial symposium logistics?", "sym-00", "The EAST parking lot.", "EAST parking"),
        ("bound-middle", "Where was the equipment stored at the midpoint of symposium logistics?", "sym-14", "The equipment was in ROOM B.", "ROOM B"),
        ("bound-late", "What was the final access code in the symposium logistics thread?", "sym-29", "The final access code was VIOLET-73.", "VIOLET-73"),
    ]:
        add(cid, query, "CONTEXT_BOUND", ["symposium"], [mid], [fact("detail", text, [[mid, witness]])],
            ["get_conversation_timeline"], alternatives=[["search_evidence"]], difficulty="hard", tags=[cid])
    add("bound-excerpt", "What is the refund reference in the Campus Billing receipt?", "CONTEXT_BOUND", ["billing"], ["bill-3"],
        [fact("reference", "The refund reference is ORCHID-82.", [["bill-3", "ORCHID-82"]])],
        ["search_evidence"], alternatives=[["get_conversation_timeline"]], difficulty="hard", tags=["excerpt_300"])
    add("bound-events", "For Action act-symposium, why was the venue moved? Check its recorded history.", "CONTEXT_BOUND", ["symposium"], ["sym-event-27"],
        [fact("reason", "The venue moved because the electrical inspection failed.", [["sym-event-27", "electrical inspection failed"]])],
        ["get_action_history"], difficulty="hard", tags=["events_20"])
    return result


def seed(path: Path):
    """Seed only a new caller-owned synthetic DB through real persistence APIs."""
    if path.exists():
        raise ValueError("Evaluation must use a new synthetic database.")
    data = fixtures()
    conversations, catalog = {}, {}
    with SQLiteStore(path) as store:
        for m in data["messages"]:
            party = m["sender"].lower().replace(" ", ".") + "@example.test"
            when = NOW + timedelta(days=m["day"])
            email = NormalizedEmail(id=m["id"], account="synthetic-assistant-eval", provider="synthetic",
                from_name="Evaluation User" if m["outbound"] else m["sender"],
                from_email="user@example.test" if m["outbound"] else party,
                to=[party] if m["outbound"] else ["user@example.test"], subject=m["subject"], body=m["body"],
                received_at=when, has_attachments=False, direction=MessageDirection.OUTBOUND if m["outbound"] else MessageDirection.INBOUND,
                thread_id=m["conversation"], provider_conversation_id=m["conversation"])
            store.upsert_email(email)
            conversations[m["conversation"]] = store.conversation_id_for_email(email)
            catalog[m["id"]] = dict(source_type="email", conversation=m["conversation"], text=m["body"] + " " + when.isoformat())
        repo = ActionRepository(store)
        for a in data["actions"]:
            conv = conversations[a["conversation"]]
            refs = tuple(EvidenceReference(mid, conversation_id=conv) for mid in a["evidence"])
            history = sorted([e for e in data["events"] if e["action"] == a["id"]], key=lambda e: e["index"])
            thread_messages = [m for m in data["messages"] if m["conversation"] == a["conversation"]]
            origin = NOW + timedelta(days=min(m["day"] for m in thread_messages))
            latest = NOW + timedelta(days=max(m["day"] for m in thread_messages))
            action = Action(a["id"], conv, ActionLifecycleState(a["state"]), a["goal"], a["resolution"],
                datetime.fromisoformat(a["due"]).date() if a["due"] else None,
                origin, latest, refs)
            for index, e in enumerate(history):
                occurred = origin + timedelta(days=e["index"]) if a["conversation"] == "symposium" else (origin if index == 0 else latest)
                event = ActionEvent(e["id"], a["id"], conv, ActionEventType(e["type"]), occurred,
                    ActionOrigin.SYSTEM_OR_MIGRATION, ActionProvenance(e["reason"], "synthetic_gold"),
                    ActionLifecycleState(e["previous"]) if e["previous"] else None, ActionLifecycleState(e["state"]),
                    tuple(EvidenceReference(mid, conversation_id=conv) for mid in e["evidence"]))
                if index == 0:
                    repo.create_action_with_event(action, event)
                else:
                    repo.append_action_event(event)
                catalog[e["id"]] = dict(source_type="action_event", conversation=a["conversation"], text=e["reason"])
            catalog[a["id"]] = dict(source_type="action", conversation=a["conversation"], text=f"{a['goal']} {a['state']} {a['due']}")
    return {"conversations": conversations, "source_catalog": catalog}


def validate_dataset():
    data, gold = fixtures(), cases()
    ids = {m["id"] for m in data["messages"]} | {a["id"] for a in data["actions"]} | {e["id"] for e in data["events"]}
    assert len({c["case_id"] for c in gold}) == len(gold)
    assert 30 <= len(gold) <= 50
    for c in gold:
        assert set(c["required_evidence_ids"]) <= ids
        assert set(c["acceptable_evidence_ids"]) <= ids
        for f in c["expected_answer_facts"]:
            assert all(w[0] in ids for w in f["witnesses"])
    return data, gold
