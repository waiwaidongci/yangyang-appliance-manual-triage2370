from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, configure
from tests._callback import edition


class CallbackConcurrencyTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "callback.sqlite3"
        self.app = Application(self.path, configure, ACTIONS)
        self.app.dispatch("register_model", {"model": "45-BA", "category": "washer",
                                             "label": "Kiri washer", "aliases": []})
        self.app.dispatch("stage_manual", edition(1))
        self.app.dispatch("publish_manual", {"model": "45-BA", "revision": 1})
        for name in ("alpha", "beta"):
            self.app.dispatch("open_callback_ticket",
                              {"ticket": name, "model": "45-BA", "fault_code": "E42", "revision": 1})
        self.app.dispatch("stage_manual", edition(2))
        self.app.dispatch("publish_manual", {"model": "45-BA", "revision": 2})
        self.app.dispatch("open_callback_slot", {"slot": "only-slot"})

    def test_parallel_reservations_occupy_the_slot_once(self):
        with ThreadPoolExecutor(max_workers=8) as pool:
            outcomes = list(pool.map(
                lambda item: self.app.dispatch(
                    "reserve_callback_slot",
                    {"slot": "only-slot", "ticket": item, "policy": "foreman"},
                ),
                ["alpha", "beta", "alpha", "beta"],
            ))
        bookings = [result[0] for result in outcomes]
        self.assertEqual(sum(1 for item in bookings if item["booked"]), 1)
        self.assertEqual(sum(1 for item in bookings if item.get("reason") == "slot-occupied"), 3)
        status = self.app.dispatch("callback_slot_status", {"slot": "only-slot"})[0]
        self.assertTrue(status["occupied"])
        self.assertIn(status["ticket"], {"alpha", "beta"})

    def test_same_ticket_retry_never_takes_a_second_slot(self):
        payload = {"slot": "only-slot", "ticket": "alpha", "policy": "foreman"}
        first = self.app.dispatch("reserve_callback_slot", payload)[0]
        second = self.app.dispatch("reserve_callback_slot", payload)[0]
        self.assertTrue(first["booked"])
        self.assertFalse(second["booked"])
        self.assertEqual(second["reason"], "slot-occupied")
        self.assertEqual(second["ticket"], "alpha")
        # Retrying through a different slot with the same ticket still cannot double-book
        # the ticket once it already owns an active reservation.
        self.app.dispatch("open_callback_slot", {"slot": "other-slot"})
        other = self.app.dispatch(
            "reserve_callback_slot",
            {"slot": "other-slot", "ticket": "alpha", "policy": "foreman"},
        )[0]
        self.assertFalse(other["booked"])
        self.assertEqual(other["reason"], "ticket-already-booked")
        self.assertEqual(other["held_slot"], "only-slot")
        self.assertIsNone(other["ticket"])

    def test_booking_rechecks_current_manual_against_concurrent_republish(self):
        # Take the slot while revision 2 still differs.
        booked = self.app.dispatch(
            "reserve_callback_slot", {"slot": "only-slot", "ticket": "alpha", "policy": "foreman"},
        )[0]
        self.assertTrue(booked["booked"])
        # A fresh revision restores revision-1 semantics; the kept booking is not undone.
        restored = {**edition(1), "revision": 3, "edition": "Callback leaflet revision 3"}
        self.app.dispatch("stage_manual", restored)
        self.app.dispatch("publish_manual", {"model": "45-BA", "revision": 3})
        # A new ticket can no longer be reserved because the difference vanished.
        self.app.dispatch("open_callback_slot", {"slot": "second-slot"})
        attempt = self.app.dispatch(
            "reserve_callback_slot", {"slot": "second-slot", "ticket": "beta", "policy": "foreman"},
        )[0]
        self.assertFalse(attempt["booked"])
        self.assertEqual(attempt["reason"], "no-disposition-change")
        # The earlier booking survives the republish.
        status = self.app.dispatch("callback_slot_status", {"slot": "only-slot"})[0]
        self.assertEqual(status["ticket"], "alpha")
