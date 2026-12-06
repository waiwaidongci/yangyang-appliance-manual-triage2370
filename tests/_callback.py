from copy import deepcopy

from tests._appliance import ApplianceCase

SECTIONS = [
    {"section": "panel", "page": "4", "title": "User control panel"},
    {"section": "support", "page": "9", "title": "Service appointment"},
    {"section": "loads", "page": "11", "title": "Normal wash loads"},
]


def flipped_route(rev):
    # E42: revisions swap the yes/no terminal between resolved and ordinary-check,
    # so every completion changes disposition but neither revision reaches support.
    return {"route": "display-loop", "codes": ["E42"], "terms": ["repeating display code"],
            "start": "code-repeat", "nodes": [
                {"node": "code-repeat", "kind": "observe", "section": "panel",
                 "question": "display-repeats",
                 "yes": "recheck" if rev == 1 else "standby",
                 "no": "standby" if rev == 1 else "recheck"},
                {"node": "recheck", "kind": "ordinary-check", "section": "loads",
                 "action": "check-load"},
                {"node": "standby", "kind": "resolved", "section": "panel"},
            ]}


def hazard_route(rev):
    # E88: revision 1 ends after one observation; revision 2 adds a second one, so a
    # hazard recorded on revision 1 short-circuits there while revision 2 keeps walking.
    if rev == 1:
        nodes = [
            {"node": "h1", "kind": "observe", "section": "panel",
             "question": "display-repeats", "yes": "recheck", "no": "standby"},
            {"node": "recheck", "kind": "ordinary-check", "section": "loads",
             "action": "check-load"},
            {"node": "standby", "kind": "resolved", "section": "panel"},
        ]
    else:
        nodes = [
            {"node": "h1", "kind": "observe", "section": "panel",
             "question": "display-repeats", "yes": "vent", "no": "standby"},
            {"node": "vent", "kind": "observe", "section": "panel",
             "question": "vent-covered", "yes": "recheck", "no": "standby"},
            {"node": "recheck", "kind": "ordinary-check", "section": "loads",
             "action": "check-load"},
            {"node": "standby", "kind": "resolved", "section": "panel"},
        ]
    return {"route": "hazard-loop", "codes": ["E88"], "terms": ["hazard symptom"],
            "start": "h1", "nodes": nodes}


def load_route(rev):
    # E19: revision 2 inserts a second observation, so only one completion changes.
    if rev == 1:
        nodes = [
            {"node": "load-size", "kind": "observe", "section": "loads", "question": "large-load",
             "yes": "recheck", "no": "go-support"},
            {"node": "recheck", "kind": "ordinary-check", "section": "loads", "action": "check-load"},
            {"node": "go-support", "kind": "support", "section": "support",
             "action": "contact-support"},
        ]
    else:
        nodes = [
            {"node": "load-size", "kind": "observe", "section": "loads", "question": "large-load",
             "yes": "vent", "no": "go-support"},
            {"node": "vent", "kind": "observe", "section": "panel", "question": "vent-covered",
             "yes": "go-support", "no": "recheck"},
            {"node": "recheck", "kind": "ordinary-check", "section": "loads", "action": "check-load"},
            {"node": "go-support", "kind": "support", "section": "support",
             "action": "contact-support"},
        ]
    return {"route": "wash-load", "codes": ["E19"], "terms": ["oversized wet load"],
            "start": "load-size", "nodes": nodes}


def unchanged_route():
    # E77: identical tree in both revisions, so no disposition can change.
    return {"route": "steady", "codes": ["E77"], "terms": ["steady symptom"], "start": "symptom",
            "nodes": [
                {"node": "symptom", "kind": "observe", "section": "panel",
                 "question": "symptom-persists", "yes": "go-support", "no": "standby"},
                {"node": "go-support", "kind": "support", "section": "support",
                 "action": "contact-support"},
                {"node": "standby", "kind": "resolved", "section": "panel"},
            ]}


def edition(rev):
    return {"model": "45-BA", "revision": rev, "edition": f"Callback leaflet revision {rev}",
            "sections": deepcopy(SECTIONS),
            "routes": [flipped_route(rev), hazard_route(rev), load_route(rev), unchanged_route()]}


class CallbackCase(ApplianceCase):
    def setUp(self):
        super().setUp()
        self.call("register_model", model="45-BA", category="washer", label="Kiri washer", aliases=[])
        self.call("stage_manual", **edition(1))
        self.call("publish_manual", model="45-BA", revision=1)

    def publish_two(self):
        self.call("stage_manual", **edition(2))
        return self.call("publish_manual", model="45-BA", revision=2)

    def session(self, session, code):
        return self.call("start_diagnosis", model="45-BA", fault_code=code, session=session)

    def ticket(self, name, code, session=None, revision=1):
        payload = {"ticket": name, "model": "45-BA", "fault_code": code, "revision": revision}
        if session:
            payload["session"] = session
        return self.call("open_callback_ticket", **payload)
