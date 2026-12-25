"""Test handover dates exclusively against the loopback mock server."""

import socket
import unittest
from unittest.mock import patch

from polestar_bot.errors import BotError
from tests import test_integration as site


FINANCE_PATH = f"/eu-north-1/fm/orders/{site.ORDER}/financeinformation"
HANDOVER = {
    "initialDateText": "December",
    "handoverDate": "2037-12-21T23:59:59.9999999+00:00",
}
ORDER_DATA = {"id": site.ORDER, "state": {"isLocked": False}}


class HandoverTests(unittest.TestCase):
    def setUp(self):
        site.IntegrationTests.setUp(self)
        self.host.finance_requests = []
        connect = socket.create_connection

        def local_only(address, *args, **kwargs):
            self.assertEqual(address, self.host.server_address)
            return connect(address, *args, **kwargs)

        for stub in (patch("socket.create_connection", local_only),
                     patch("urllib.request.getproxies", return_value={})):
            stub.start()
            self.addCleanup(stub.stop)

    def test_only_handover_fields_are_added_from_plain_or_wrapped_response(self):
        finance = {
            "handoverInformation": {**HANDOVER, "notes": "private-finance-data"},
            "payments": [{"account": "private-finance-data"}],
        }
        for response in (finance, {"data": finance}):
            with self.subTest(wrapped="data" in response):
                self.host.finance_response = response
                result = self.client.fetch()
                self.assertEqual(result, {"data": {"order": {
                    **ORDER_DATA, "handoverInformation": HANDOVER,
                }}})
                self.assertIsNone(self.client.handover_error)
                self.assertEqual(self.host.paths[-2:], ["/order", FINANCE_PATH])
                method, path, headers = self.host.finance_requests.pop()
                self.assertEqual((method, path), ("GET", FINANCE_PATH))
                self.assertEqual(headers["Accept-Language"], "en-CA")
                self.assertEqual(headers["Accept"], "application/x.fsp.fm.v1+json")
                self.assertEqual(headers["X-Frontend-Version"], "21.6.0")
                self.assertEqual(headers["X-Consumer-Name"], "MO")
                self.assertEqual(headers["X-Component-Name"], "FSA")
                self.assertEqual(headers["Authorization"], "Bearer access-1")
                self.assertEqual(headers["Authorization"],
                                 self.host.requests[-1][0]["Authorization"])
                self.assertFalse(self.host.finance_requests)
        self.assertEqual(len(self.host.tokens), 1)

    def test_handover_uses_the_successful_order_token_after_relogin(self):
        self.host.results = [401]
        self.host.finance_response = {"handoverInformation": HANDOVER}
        self.client.fetch()
        self.assertEqual(len(self.host.finance_requests), 1)
        self.assertEqual(self.host.finance_requests[0][2]["Authorization"], "Bearer access-2")
        self.assertEqual(len(self.host.tokens), 2)

    def assert_order_without_handover(self, response):
        self.host.finance_response = response
        self.assertEqual(self.client.fetch(), {"data": {"order": ORDER_DATA}})
        self.assertIsInstance(self.client.handover_error, BotError)
        for secret in ("private-finance-data", "access-1", site.ORDER):
            self.assertNotIn(secret, str(self.client.handover_error))
        self.assertEqual(len(self.host.forms), 1)
        self.assertEqual(len(self.host.tokens), 1)
        self.assertEqual(len(self.host.finance_requests), 1)
        self.host.finance_requests.clear()

    def test_forbidden_or_dropped_connection_keeps_order_and_does_not_relogin(self):
        for response in (403, None):
            with self.subTest(response=response):
                self.assert_order_without_handover(response)
        self.host.finance_response = {"handoverInformation": HANDOVER}
        self.assertEqual(self.client.fetch()["data"]["order"]["handoverInformation"], HANDOVER)
        self.assertIsNone(self.client.handover_error)
        self.assertEqual(len(self.host.tokens), 1)

    def test_malformed_or_missing_handover_keeps_order(self):
        for response in ("invalid-json", {}, {"data": []}, {"handoverInformation": None},
                         {"handoverInformation": {"handoverDate": "2037-02-30"}},
                         {"handoverInformation": {"handoverDate": "private-finance-data"}},
                         {"handoverInformation": HANDOVER, "id": "wrong-uuid"},
                         {"data": {"handoverInformation": ["private-finance-data"]}},
                         {"handoverInformation": {"handoverDate": {"private-finance-data": 1}}}):
            with self.subTest(response=response):
                self.assert_order_without_handover(response)

    def test_wrong_order_id_skips_finance_request(self):
        self.host.results = [{"data": {"order": {"id": "wrong"}}}]
        with self.assertRaises(BotError) as failure:
            self.client.fetch()
        self.assertEqual(failure.exception.code, "wrong_order")
        self.assertFalse(self.host.finance_requests)
        self.assertEqual(self.host.paths[-1], "/order")
