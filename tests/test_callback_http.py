from http.client import HTTPConnection
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from service.application import Application
from service.domain.workflow import ACTIONS, configure
from service.http_api import ApiServer
from tests._callback import edition


class CallbackHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.app = Application(Path(directory.name) / "callback-api.sqlite", configure, ACTIONS)
        cls.api = ApiServer(("127.0.0.1", 0), cls.app)
        cls.addClassCleanup(cls.api.server_close)
        worker = Thread(target=cls.api.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.api.shutdown)

    def call(self, action, payload):
        conn = HTTPConnection(*self.api.server_address, timeout=3)
        self.addCleanup(conn.close)
        conn.request("POST", f"/v1/actions/{action}",
                     json.dumps(payload).encode(), {"Content-Type": "application/json"})
        response = conn.getresponse()
        return response.status, json.loads(response.read())

    def test_callback_booking_flow_over_http(self):
        self.call("register_model", {"model": "45-BA", "category": "washer",
                                     "label": "Kiri washer", "aliases": []})
        self.call("stage_manual", edition(1))
        self.call("publish_manual", {"model": "45-BA", "revision": 1})
        self.call("open_callback_ticket",
                  {"ticket": "http-ticket", "model": "45-BA", "fault_code": "E42", "revision": 1})
        self.call("stage_manual", edition(2))
        self.call("publish_manual", {"model": "45-BA", "revision": 2})
        self.call("open_callback_slot", {"slot": "http-slot"})

        status, body = self.call("reserve_callback_slot",
                                 {"slot": "http-slot", "ticket": "http-ticket", "policy": "foreman"})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["booked"])
        self.assertEqual(body["result"]["ticket"], "http-ticket")

        status, body = self.call("callback_slot_status", {"slot": "http-slot"})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["occupied"])

        status, body = self.call("cancel_callback_booking", {"slot": "http-slot"})
        self.assertEqual(status, 200)
        self.assertTrue(body["result"]["cancelled"])
