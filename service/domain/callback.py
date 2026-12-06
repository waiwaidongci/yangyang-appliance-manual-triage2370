"""Revisit outreach after manual revisions: compare dispositions and book callback slots."""
import json

from . import registry, tree

POLICIES = {"foreman", "technician"}
# New-revision outcomes that the repair desk treats as "turned into an assistance request".
SUPPORT_FAMILY = {"support", "safety-escalation", "unknown-code"}


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS callback_tickets(
            ticket TEXT PRIMARY KEY, model TEXT NOT NULL, fault_code TEXT NOT NULL,
            session TEXT, revision INTEGER NOT NULL, open INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS callback_slots(
            slot TEXT PRIMARY KEY, created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS callback_bookings(
            slot TEXT PRIMARY KEY REFERENCES callback_slots(slot),
            ticket TEXT NOT NULL UNIQUE REFERENCES callback_tickets(ticket),
            policy TEXT NOT NULL, joined_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS callback_waitlist(
            slot TEXT NOT NULL REFERENCES callback_slots(slot),
            ticket TEXT NOT NULL REFERENCES callback_tickets(ticket),
            policy TEXT NOT NULL, sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            UNIQUE(slot,ticket)
        )
    """)


# --------------------------------------------------------------------------- #
# Disposition evaluation over a compiled manual
# --------------------------------------------------------------------------- #

def route_for(manual, fault_code):
    if manual is None:
        return None
    for route in manual["routes"].values():
        if fault_code in route["codes"]:
            return route
    return None


def reachable_questions(route):
    if route is None:
        return set()
    return {node["question"] for node in route["nodes"].values() if node["kind"] == "observe"}


def session_answers(db, session):
    answers = {}
    if not session:
        return answers
    rows = db.execute(
        "SELECT node, answer FROM diagnostic_observations WHERE session=? ORDER BY position", (session,),
    )
    for row in rows:
        answers[row["node"]] = json.loads(row["answer"])
    return answers


def fixed_answers(db, ticket):
    """Answers already given, keyed by the stable observation question vocabulary."""
    if not ticket["session"]:
        return {}
    bound = registry.at_revision(db, ticket["model"], ticket["revision"])
    bound_route = route_for(bound, ticket["fault_code"]) if bound else None
    if bound_route is None:
        return {}
    question_by_node = {
        node_id: node["question"]
        for node_id, node in bound_route["nodes"].items() if node["kind"] == "observe"
    }
    fixed = {}
    for node_id, choice in session_answers(db, ticket["session"]).items():
        question = question_by_node.get(node_id)
        if question is not None:
            fixed[question] = choice
    return fixed


def advance(route, node_id, fixed, answers):
    """Follow one manual through fixed/shared answers until a terminal or an open question."""
    if route is None:
        return "unknown-code", None
    seen = set()
    while node_id is not None:
        if node_id in seen:
            raise ValueError("Decision tree contains a cycle")
        seen.add(node_id)
        node = route["nodes"][node_id]
        if node["kind"] != "observe":
            return node["kind"], None
        choice = fixed.get(node["question"], answers.get(node["question"]))
        if choice is None:
            return None, node
        if choice == "hazard":
            return "safety-escalation", None
        if choice == "unsure":
            return "support", None
        node_id = node["yes"] if choice else node["no"]
    return None, None


def compare(db, ticket, old_manual, new_manual):
    """Walk both revisions together; unanswered yes/no questions share one bool answer."""
    old_route = route_for(old_manual, ticket["fault_code"])
    new_route = route_for(new_manual, ticket["fault_code"])
    recorded = fixed_answers(db, ticket)
    # Bool observations are reused on both revisions; non-bool endings (hazard/unsure)
    # were terminal under the bound manual and only constrain that old tree.
    old_fixed = dict(recorded)
    new_fixed = {question: choice for question, choice in recorded.items() if type(choice) is bool}
    questions = sorted(reachable_questions(old_route) | reachable_questions(new_route))
    # A question stays open as long as the live manual has no fixed bool answer;
    # old-only terminal endings (hazard/unsure) must not block the new walk.
    unknown = [q for q in questions if new_fixed.get(q) is None]

    summary = {
        "completions": 0, "different": 0, "new_support": 0,
        "sample": None, "support_sample": None,
    }

    def record(old_disp, new_disp, answers):
        summary["completions"] += 1
        if old_disp != new_disp:
            summary["different"] += 1
            if summary["sample"] is None:
                summary["sample"] = {
                    "answers": dict(answers),
                    "old_disposition": old_disp, "new_disposition": new_disp,
                }
        if new_disp in SUPPORT_FAMILY:
            summary["new_support"] += 1
            if summary["support_sample"] is None:
                summary["support_sample"] = {
                    "answers": dict(answers),
                    "old_disposition": old_disp, "new_disposition": new_disp,
                }

    def walk(old_node, new_node, answers):
        old_disp, old_open = advance(old_route, old_node, old_fixed, answers)
        new_disp, new_open = advance(new_route, new_node, new_fixed, answers)
        if old_disp is not None and new_disp is not None:
            record(old_disp, new_disp, answers)
            return
        # Only questions neither revision has fixed can still be answered; the shared
        # yes/no answer is applied identically to both manuals.
        open_questions = {item["question"] for item in (old_open, new_open) if item is not None}
        choices_left = [q for q in unknown if q in open_questions]
        if not choices_left:
            return
        question = choices_left[0]
        for choice in (True, False):
            answers[question] = choice
            walk(old_node, new_node, answers)
        answers.pop(question, None)

    walk(old_route["start"] if old_route else None,
         new_route["start"] if new_route else None, {})
    return {
        "possible_change": summary["different"] > 0,
        "certain_change": summary["different"] == summary["completions"] and summary["completions"] > 0,
        "possible_support_escalation": summary["new_support"] > 0,
        "completions": summary["completions"],
        "different_completions": summary["different"],
        "sample": summary["sample"],
        "support_sample": summary["support_sample"],
        "questions": questions,
        "old_revision": old_manual["revision"] if old_manual else None,
        "new_revision": new_manual["revision"] if new_manual else None,
    }


def candidate_record(db, ticket):
    old_manual = registry.at_revision(db, ticket["model"], ticket["revision"])
    new_manual = registry.current(db, ticket["model"])
    if new_manual is None or old_manual is None or new_manual["revision"] == ticket["revision"]:
        return None
    result = compare(db, ticket, old_manual, new_manual)
    if not result["possible_change"]:
        return None
    return {
        "ticket": ticket["ticket"], "model": ticket["model"], "fault_code": ticket["fault_code"],
        "bound_revision": ticket["revision"], "current_revision": new_manual["revision"],
        **{key: value for key, value in result.items() if key != "questions"},
    }


def load_candidates(db, model=None):
    clause = "AND model=?" if model else ""
    params = (model,) if model else ()
    rows = db.execute(
        f"SELECT * FROM callback_tickets WHERE open=1 {clause} ORDER BY ticket", params,
    )
    candidates = [record for record in (candidate_record(db, row) for row in rows) if record]
    return sorted(candidates, key=lambda item: item["ticket"])


# --------------------------------------------------------------------------- #
# Business actions
# --------------------------------------------------------------------------- #

def open_ticket(db, data):
    ticket = registry.key(data.get("ticket"), "ticket")
    model = registry.code(data.get("model"), "model")
    fault_code = tree.clean_display(data.get("fault_code"))
    session_name = data.get("session")
    session = None
    revision = data.get("revision")
    if session_name is not None:
        session = registry.key(session_name, "session")
        bound = db.execute(
            "SELECT model,revision,route FROM diagnostic_sessions WHERE session=?", (session,),
        ).fetchone()
        if bound is None:
            raise ValueError("Unknown diagnosis session")
        if bound["model"] != model:
            raise ValueError("Session belongs to a different model")
        manual = registry.at_revision(db, model, bound["revision"])
        if manual is None or route_for(manual, fault_code) is None:
            raise ValueError("Session has no matching fault-code route")
        revision = bound["revision"]
    if type(revision) is not int or revision < 1:
        raise ValueError("revision must be a positive integer")
    if not registry.at_revision(db, model, revision):
        raise ValueError("Unknown manual edition")
    existing = db.execute("SELECT * FROM callback_tickets WHERE ticket=?", (ticket,)).fetchone()
    if existing:
        if (existing["model"], existing["fault_code"], existing["revision"]) != (model, fault_code, revision):
            raise ValueError("Ticket identity is immutable")
        return {"ticket": ticket, "created": False, "open": bool(existing["open"])}
    db.execute(
        "INSERT INTO callback_tickets(ticket,model,fault_code,session,revision,open) VALUES(?,?,?,?,?,1)",
        (ticket, model, fault_code, session, revision),
    )
    return {"ticket": ticket, "created": True, "open": True,
            "model": model, "fault_code": fault_code, "revision": revision}


def close_ticket(db, data):
    ticket = registry.key(data.get("ticket"), "ticket")
    result = db.execute("UPDATE callback_tickets SET open=0 WHERE ticket=? AND open=1", (ticket,))
    if result.rowcount != 1:
        raise ValueError("Only an open ticket can be closed")
    return {"ticket": ticket, "open": False}


def revisit_candidates(db, data):
    model = data.get("model")
    identifier = registry.code(model, "model") if model is not None else None
    return {"candidates": load_candidates(db, identifier)}


def open_slot(db, data):
    slot = registry.key(data.get("slot"), "slot")
    db.execute("INSERT OR IGNORE INTO callback_slots(slot) VALUES(?)", (slot,))
    return slot_status(db, slot)


def choose_ticket(candidates, policy):
    if policy == "foreman":
        pool = [item for item in candidates if item["certain_change"]]
    else:
        pool = [item for item in candidates if item["possible_support_escalation"]]
    return sorted(pool, key=lambda item: item["ticket"])[0]["ticket"] if pool else None


def slot_status(db, slot):
    booking = db.execute("SELECT * FROM callback_bookings WHERE slot=?", (slot,)).fetchone()
    waiting = [dict(row) for row in db.execute(
        "SELECT ticket,policy,sequence FROM callback_waitlist WHERE slot=? ORDER BY sequence", (slot,))]
    return {"slot": slot, "occupied": booking is not None,
            "ticket": booking["ticket"] if booking else None,
            "policy": booking["policy"] if booking else None, "waitlist": waiting}


def reserve(db, data):
    slot = registry.key(data.get("slot"), "slot")
    if not db.execute("SELECT 1 FROM callback_slots WHERE slot=?", (slot,)).fetchone():
        raise ValueError("Unknown callback slot")
    policy = data.get("policy", "foreman")
    if policy not in POLICIES:
        raise ValueError("policy must be foreman or technician")

    prior = db.execute("SELECT * FROM callback_bookings WHERE slot=?", (slot,)).fetchone()
    if prior:
        return {**slot_status(db, slot), "booked": False, "reason": "slot-occupied"}

    ticket = data.get("ticket")
    if ticket is not None:
        ticket = registry.key(ticket, "ticket")
        row = db.execute("SELECT * FROM callback_tickets WHERE ticket=?", (ticket,)).fetchone()
        if row is None or not row["open"]:
            raise ValueError("Unknown or closed ticket")
        record = candidate_record(db, row)
        if record is None:
            return {**slot_status(db, slot), "booked": False, "reason": "no-disposition-change"}
    else:
        held = {row["ticket"] for row in db.execute("SELECT ticket FROM callback_bookings")}
        candidates = [item for item in load_candidates(db) if item["ticket"] not in held]
        ticket = choose_ticket(candidates, policy)
        if ticket is None:
            return {**slot_status(db, slot), "booked": False, "reason": "no-eligible-ticket"}

    owned = db.execute("SELECT slot FROM callback_bookings WHERE ticket=?", (ticket,)).fetchone()
    if owned:
        return {**slot_status(db, slot), "booked": False,
                "reason": "ticket-already-booked", "held_slot": owned["slot"]}

    db.execute("INSERT INTO callback_bookings(slot,ticket,policy) VALUES(?,?,?)", (slot, ticket, policy))
    db.execute("DELETE FROM callback_waitlist WHERE slot=? AND ticket=?", (slot, ticket))
    return {**slot_status(db, slot), "booked": True}


def join_waitlist(db, data):
    slot = registry.key(data.get("slot"), "slot")
    if not db.execute("SELECT 1 FROM callback_slots WHERE slot=?", (slot,)).fetchone():
        raise ValueError("Unknown callback slot")
    ticket = registry.key(data.get("ticket"), "ticket")
    row = db.execute("SELECT * FROM callback_tickets WHERE ticket=?", (ticket,)).fetchone()
    if row is None or not row["open"]:
        raise ValueError("Unknown or closed ticket")
    policy = data.get("policy", "foreman")
    if policy not in POLICIES:
        raise ValueError("policy must be foreman or technician")
    if db.execute("SELECT 1 FROM callback_bookings WHERE slot=? AND ticket=?", (slot, ticket)).fetchone():
        return {**slot_status(db, slot), "joined": False, "reason": "already-booked"}
    db.execute(
        "INSERT OR IGNORE INTO callback_waitlist(slot,ticket,policy) VALUES(?,?,?)", (slot, ticket, policy),
    )
    return {**slot_status(db, slot), "joined": True}


def promote_waitlist(db, slot):
    rows = db.execute(
        "SELECT * FROM callback_waitlist WHERE slot=? ORDER BY sequence", (slot,),
    ).fetchall()
    for row in rows:
        ticket_row = db.execute(
            "SELECT * FROM callback_tickets WHERE ticket=?", (row["ticket"],),
        ).fetchone()
        if ticket_row is None or not ticket_row["open"]:
            db.execute("DELETE FROM callback_waitlist WHERE slot=? AND ticket=?", (slot, row["ticket"]))
            continue
        record = candidate_record(db, ticket_row)
        eligible = record is not None and (
            record["certain_change"] if row["policy"] == "foreman"
            else record["possible_support_escalation"]
        )
        if not eligible:
            db.execute("DELETE FROM callback_waitlist WHERE slot=? AND ticket=?", (slot, row["ticket"]))
            continue
        db.execute("INSERT INTO callback_bookings(slot,ticket,policy) VALUES(?,?,?)",
                   (slot, row["ticket"], row["policy"]))
        db.execute("DELETE FROM callback_waitlist WHERE slot=? AND ticket=?", (slot, row["ticket"]))
        return row["ticket"]
    return None


def cancel_booking(db, data):
    slot = registry.key(data.get("slot"), "slot")
    result = db.execute("DELETE FROM callback_bookings WHERE slot=?", (slot,))
    if result.rowcount != 1:
        raise ValueError("Slot has no active booking")
    promoted = promote_waitlist(db, slot)
    return {**slot_status(db, slot), "cancelled": True, "promoted_ticket": promoted}


def slot_overview(db, data):
    slot = registry.key(data.get("slot"), "slot")
    if not db.execute("SELECT 1 FROM callback_slots WHERE slot=?", (slot,)).fetchone():
        raise ValueError("Unknown callback slot")
    return slot_status(db, slot)
