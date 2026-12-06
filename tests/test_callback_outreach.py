from service.domain import callback
from tests._callback import CallbackCase


class CandidateSelectionTests(CallbackCase):
    def test_only_open_tickets_with_possible_disposition_change_are_candidates(self):
        self.ticket("certain", "E42")
        self.ticket("steady", "E77")
        self.call("close_callback_ticket", ticket="steady")
        before = self.call("revisit_candidates")
        self.assertEqual(before["candidates"], [])  # no new revision yet
        self.publish_two()
        after = self.call("revisit_candidates")
        tickets = [item["ticket"] for item in after["candidates"]]
        self.assertEqual(tickets, ["certain"])

    def test_candidate_scope_matches_model_and_fault_code(self):
        self.ticket("certain", "E42")
        self.publish_two()
        scoped = self.call("revisit_candidates", model="45-BA")
        self.assertEqual([item["ticket"] for item in scoped["candidates"]], ["certain"])
        other = self.call("register_model", model="47-BA", category="washer", label="Other", aliases=[])
        empty = self.call("revisit_candidates", model="47-BA")
        self.assertEqual(empty["candidates"], [])
        self.assertTrue(other["model"])

    def test_identical_manual_tree_is_not_a_callback_candidate(self):
        self.ticket("steady", "E77")
        self.publish_two()
        self.assertEqual(self.call("revisit_candidates")["candidates"], [])


class AnswerReuseTests(CallbackCase):
    def test_recorded_observations_are_reused_and_remaining_questions_share_answers(self):
        self.session("partial", "E19")
        self.call("record_observation", session="partial", step=1,
                  question="large-load", choice=True)
        self.ticket("partial-ticket", "E19", session="partial")
        self.publish_two()
        candidate, = self.call("revisit_candidates")["candidates"]
        self.assertFalse(candidate["certain_change"])
        self.assertEqual(candidate["completions"], 2)
        self.assertEqual(candidate["different_completions"], 1)
        # The readback shows one answer set that makes the difference visible.
        self.assertEqual(candidate["sample"]["answers"], {"vent-covered": True})
        self.assertEqual(candidate["sample"]["old_disposition"], "ordinary-check")
        self.assertEqual(candidate["sample"]["new_disposition"], "support")

    def test_certain_change_means_every_completion_differs(self):
        self.ticket("flipped", "E42")
        self.publish_two()
        candidate, = self.call("revisit_candidates")["candidates"]
        self.assertTrue(candidate["certain_change"])
        self.assertEqual(candidate["completions"], candidate["different_completions"])


class PriorityTests(CallbackCase):
    def setUp(self):
        super().setUp()
        # E42 flips under every answer; E19 only reaches support on one completion.
        self.ticket("foreman-pick", "E42")
        self.session("partial", "E19")
        self.call("record_observation", session="partial", step=1,
                  question="large-load", choice=True)
        self.ticket("technician-pick", "E19", session="partial")
        self.publish_two()
        self.call("open_callback_slot", slot="last-slot")

    def test_foreman_prefers_ticket_that_must_change_disposition(self):
        result = self.call("reserve_callback_slot", slot="last-slot", policy="foreman")
        self.assertTrue(result["booked"])
        self.assertEqual(result["ticket"], "foreman-pick")

    def test_technician_prefers_ticket_that_may_turn_into_support(self):
        result = self.call("reserve_callback_slot", slot="last-slot", policy="technician")
        self.assertTrue(result["booked"])
        self.assertEqual(result["ticket"], "technician-pick")


class SlotLifecycleTests(CallbackCase):
    def setUp(self):
        super().setUp()
        self.ticket("flipped", "E42")
        self.publish_two()
        self.call("open_callback_slot", slot="only-slot")

    def test_retry_reserving_same_slot_does_not_double_book(self):
        first = self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        second = self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        self.assertTrue(first["booked"])
        self.assertFalse(second["booked"])
        self.assertEqual(second["reason"], "slot-occupied")
        self.assertEqual(second["ticket"], "flipped")

    def test_reservation_rechecks_manual_at_booking_time_when_difference_disappears(self):
        # A third revision restores the revision-1 tree, removing the difference.
        from tests._callback import edition
        self.call("stage_manual", **{**edition(1), "revision": 3, "edition": "Callback leaflet revision 3"})
        self.call("publish_manual", model="45-BA", revision=3)
        result = self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        self.assertFalse(result["booked"])
        self.assertEqual(result["reason"], "no-disposition-change")

    def test_existing_booking_survives_a_later_revision_even_if_difference_vanishes(self):
        booked = self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        self.assertTrue(booked["booked"])
        from tests._callback import edition
        self.call("stage_manual", **{**edition(1), "revision": 3, "edition": "Callback leaflet revision 3"})
        self.call("publish_manual", model="45-BA", revision=3)
        status = self.call("callback_slot_status", slot="only-slot")
        self.assertTrue(status["occupied"])
        self.assertEqual(status["ticket"], "flipped")

    def test_cancelled_slot_promotes_waitlist_and_rechecks_eligibility(self):
        self.ticket("flipped-too", "E42")
        self.call("join_callback_waitlist", slot="only-slot", ticket="flipped-too", policy="foreman")
        self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        cancelled = self.call("cancel_callback_booking", slot="only-slot")
        self.assertTrue(cancelled["cancelled"])
        self.assertEqual(cancelled["promoted_ticket"], "flipped-too")
        self.assertEqual(cancelled["ticket"], "flipped-too")

    def test_waitlist_entry_losing_eligibility_is_skipped_at_promotion(self):
        self.ticket("flipped-too", "E42")
        self.call("join_callback_waitlist", slot="only-slot", ticket="flipped-too", policy="foreman")
        self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        from tests._callback import edition
        self.call("stage_manual", **{**edition(1), "revision": 3, "edition": "Callback leaflet revision 3"})
        self.call("publish_manual", model="45-BA", revision=3)
        cancelled = self.call("cancel_callback_booking", slot="only-slot")
        self.assertIsNone(cancelled["promoted_ticket"])
        self.assertFalse(cancelled["occupied"])
        self.assertEqual(cancelled["waitlist"], [])

    def test_waitlist_keeps_place_until_counterparty_cancels(self):
        self.ticket("flipped-too", "E42")
        self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")
        joined = self.call("join_callback_waitlist", slot="only-slot",
                           ticket="flipped-too", policy="foreman")
        self.assertTrue(joined["joined"])
        self.assertEqual(joined["waitlist"][0]["ticket"], "flipped-too")
        # A second join for the same slot+ticket is idempotent, not a duplicate row.
        again = self.call("join_callback_waitlist", slot="only-slot",
                          ticket="flipped-too", policy="foreman")
        self.assertEqual(len(again["waitlist"]), 1)

    def test_auto_selection_skips_tickets_already_holding_another_slot(self):
        self.ticket("flipped-too", "E42")
        self.call("open_callback_slot", slot="first-slot")
        self.call("open_callback_slot", slot="second-slot")
        self.call("reserve_callback_slot", slot="first-slot", ticket="flipped")
        # The only other eligible ticket is free; booking by policy picks it directly.
        auto = self.call("reserve_callback_slot", slot="second-slot", policy="foreman")
        self.assertTrue(auto["booked"])
        self.assertEqual(auto["ticket"], "flipped-too")
        # Once every candidate holds a slot, a third slot finds nobody eligible.
        self.call("open_callback_slot", slot="third-slot")
        exhausted = self.call("reserve_callback_slot", slot="third-slot", policy="foreman")
        self.assertFalse(exhausted["booked"])
        self.assertEqual(exhausted["reason"], "no-eligible-ticket")


class TicketValidationTests(CallbackCase):
    def test_ticket_rejects_session_from_another_model(self):
        self.call("register_model", model="47-BA", category="washer", label="Other", aliases=[])
        # A manual is needed before the other model can open a diagnosis.
        from tests._callback import SECTIONS
        route = {"route": "rr", "codes": ["E42"], "terms": ["x"], "start": "nn", "nodes": [
            {"node": "nn", "kind": "observe", "section": "panel", "question": "display-repeats",
             "yes": "ss", "no": "dd"},
            {"node": "ss", "kind": "support", "section": "support", "action": "contact-support"},
            {"node": "dd", "kind": "resolved", "section": "panel"},
        ]}
        self.call("stage_manual", model="47-BA", revision=1, edition="other",
                  sections=SECTIONS, routes=[route])
        self.call("publish_manual", model="47-BA", revision=1)
        self.call("start_diagnosis", model="47-BA", fault_code="E42", session="foreign")
        with self.assertRaisesRegex(ValueError, "different model"):
            self.call("open_callback_ticket", ticket="bad", model="45-BA",
                      fault_code="E42", session="foreign")

    def test_ticket_identity_is_immutable(self):
        self.ticket("same", "E42")
        with self.assertRaisesRegex(ValueError, "immutable"):
            self.call("open_callback_ticket", ticket="same", model="45-BA",
                      fault_code="E19", revision=1)

    def test_closed_ticket_cannot_book(self):
        self.ticket("flipped", "E42")
        self.call("close_callback_ticket", ticket="flipped")
        self.publish_two()
        self.call("open_callback_slot", slot="only-slot")
        with self.assertRaisesRegex(ValueError, "closed ticket"):
            self.call("reserve_callback_slot", slot="only-slot", ticket="flipped")

    def test_hazard_recorded_on_old_manual_is_reused_as_safety_escalation(self):
        self.session("danger", "E88")
        self.call("record_observation", session="danger", step=1,
                  question="display-repeats", choice="hazard")
        self.ticket("danger-ticket", "E88", session="danger")
        self.publish_two()
        # Old disposition is safety-escalation; revision 2 keeps walking past that
        # observation, so the fixed hazard still yields a visible difference.
        candidates = self.call("revisit_candidates")["candidates"]
        self.assertEqual([item["ticket"] for item in candidates], ["danger-ticket"])
        record = candidates[0]
        self.assertEqual(record["sample"]["old_disposition"], "safety-escalation")
        self.assertNotEqual(record["sample"]["new_disposition"], "safety-escalation")
