"""Exercise the project CLI and exported single file against the same loopback site."""
import getpass
import json
import socket
import unittest
import warnings
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from functools import partial
from io import StringIO
from pathlib import Path
from types import ModuleType
from unittest.mock import patch

import check_order
from polestar_bot import api, auth
from tests import test_integration as site
from tools.build_checker import standalone

NUMBER = "98765432"
EMAIL = "driver@example.invalid"
PASSWORD = "synthetic+&=pass"
ANSWERS = (site.ORDER, NUMBER, EMAIL)


def payload(**fields):
    return {"data": {"order": {"id": site.ORDER, "orderNumber": NUMBER, **fields}}}


class CheckerCases:
    def setUp(self):
        site.IntegrationTests.setUp(self)
        stack = ExitStack()
        self.addCleanup(stack.close)
        connect = socket.create_connection

        def local_only(address, *args, **kwargs):
            self.assertEqual(address, self.host.server_address)
            return connect(address, *args, **kwargs)

        stack.enter_context(patch("socket.create_connection", local_only))
        stack.enter_context(patch("urllib.request.getproxies", return_value={}))
        stack.enter_context(patch.object(self.auth, "REDIRECT_URI", self.host.base + "/sign-in-callback"))
        base = self.host.base
        endpoints = self.auth.Endpoints(base, base, base, base + "/order")
        client = partial(self.checker.OrderClient, endpoints=endpoints)
        stack.enter_context(patch.object(self.checker, "OrderClient", client))

    def invoke(self, *args, answers=ANSWERS, password=PASSWORD, password_error=None, status=0):
        out, err = StringIO(), StringIO()
        with ExitStack() as stack:
            stack.enter_context(redirect_stdout(out))
            stack.enter_context(redirect_stderr(err))
            prompts = stack.enter_context(patch("builtins.input", side_effect=answers))
            masked = stack.enter_context(patch("getpass.getpass", return_value=password, side_effect=password_error))
            # Fail even if the CLI catches a cache error and continues.
            access = [stack.enter_context(patch.object(Path, name)) for name in ("exists", "open", "read_text")]
            for module in {self.auth, self.api}:
                access.append(stack.enter_context(patch.object(module, "atomic_write")))
            code = self.checker.main(list(args))
            for call in access:
                call.assert_not_called()
            if "--demo" in args:
                prompts.assert_not_called()
                masked.assert_not_called()
        output = out.getvalue() + err.getvalue()
        for secret in (EMAIL, password or PASSWORD, site.ORDER, NUMBER, "private-", "access-", "refresh-", "Traceback"):
            self.assertNotIn(secret, output)
        self.assertEqual(code, status, output)
        if status:
            self.assertEqual(out.getvalue(), "")
            return err.getvalue()
        return json.loads(out.getvalue()) if "--json" in args else out.getvalue()

    def test_offline_demo(self):
        data = self.invoke("--demo", "--json")
        self.assertTrue(data["demo"])
        self.assertEqual(data["estimated_date"], "2030-03-25")
        self.assertFalse(data["arrived_at_dealer"])
        self.assertEqual(data["warnings"], [])
        self.assertIn("DEMO", self.invoke("--demo"))
        self.assertFalse(self.host.paths)

    def test_reject_invalid_inputs_before_network_access(self):
        for answers in [(NUMBER,), (site.ORDER, "123/4"), (site.ORDER, NUMBER, "invalid")]:
            with self.subTest(answers=answers):
                self.invoke(answers=answers, status=1)
        self.invoke(password="", status=1)

        def unmasked(*args):
            warnings.warn("cannot hide password", getpass.GetPassWarning)
            return PASSWORD

        self.assertIn("masking", self.invoke(password_error=unmasked, status=1))
        self.assertEqual(self.host.paths, [])

    def test_verified_order_and_allowlisted_output(self):
        self.host.results = [payload(
            state={"hasAcceptedHandover": True, "hasCarDelivered": False, "hasCarArrivedAtDealer": True},
            acceptedHandover={"startTime": "2037-12-21T14:00:00", "timeZone": "America/Toronto"},
            delivery={"vehicleDepartedToFinalDeliveryPoint": True},
            customer={"email": EMAIL, "password": PASSWORD, "token": "access-1"},
            manufacturing={"vin": "private-vin"},
        )]
        self.host.finance_response = {
            "handoverInformation": {"handoverDate": "2037-12-21T23:59:59Z"}, "account": "private-account"
        }
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": "Late in December"}
        result = self.invoke("--json")
        self.assertEqual(result, {
            "demo": False, "estimated_date": "2037-12-21", "delivery_window": "Late in December",
            "departed_for_final_delivery": True, "arrived_at_dealer": True, "delivered": False,
            "earliest_handover": None, "appointment_accepted": True,
            "appointment_start": "2037-12-21T14:00:00", "appointment_zone": "America/Toronto", "warnings": [],
        })
        self.assertEqual(self.host.requests[0][1]["variables"], {"request": {"id": site.ORDER}})
        self.assertEqual(self.host.forms[0][1]["password"], [PASSWORD])
        self.assertEqual(self.host.delivery_request[1], f"/eu-north-1/order-back/v1/delivery-date/{NUMBER}/en_CA")

    def test_missing_stages_and_number_are_unknown(self):
        self.host.results = [payload(orderNumber=None, state={"hasCarDelivered": "false"},
                                     acceptedHandover={"startTime": "private-unconfirmed"})]
        result = self.invoke("--json", answers=(site.ORDER, "", EMAIL))
        for field in ("estimated_date", "delivery_window", "delivered", "departed_for_final_delivery",
                      "arrived_at_dealer", "appointment_accepted", "appointment_start"):
            self.assertIsNone(result[field])
        self.assertTrue(result["warnings"])
        self.assertFalse(hasattr(self.host, "delivery_request"))

    def test_failed_supplements_preserve_known_progress(self):
        self.host.results = [payload(state={"hasCarArrivedAtDealer": True})]
        self.host.finance_response, self.host.delivery_response = 403, 503
        result = self.invoke("--json")
        self.assertTrue(result["arrived_at_dealer"])
        self.assertIsNone(result["estimated_date"])
        self.assertIsNone(result["delivery_window"])
        self.assertEqual(len(result["warnings"]), 2)
        self.assertEqual(len(self.host.forms), 1)

    def test_malformed_sections_do_not_discard_a_valid_estimate(self):
        self.host.results = [
            payload(state=["unknown"], delivery="unknown"),
            payload(state={"hasAcceptedHandover": True}, acceptedHandover=42),
        ]
        self.host.finance_response = {"handoverInformation": {"handoverDate": "2037-12-21"}}
        for _ in range(2):
            result = self.invoke("--json")
            self.assertEqual(result["estimated_date"], "2037-12-21")
            self.assertIsNone(result["appointment_start"])
            self.assertIsNone(result["arrived_at_dealer"])

    def test_credentials_in_delivery_fields_are_never_printed(self):
        self.host.results = [payload(
            state={"hasAcceptedHandover": True},
            acceptedHandover={"startTime": "Bearer access-1", "timeZone": "refresh-1"},
            delivery={"customerEarliestPossibleHandoverDate": PASSWORD},
        )]
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": EMAIL}
        result = self.invoke("--json")
        for field in ("earliest_handover", "delivery_window", "appointment_start", "appointment_zone"):
            self.assertIsNone(result[field])
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": "March Bearer access-2"}
        self.assertIsNone(self.invoke("--json")["delivery_window"])
        # A password can itself look like a legitimate delivery window.
        self.host.delivery_response = {"currentCommunicatedDeliveryTime": "Late in December"}
        self.assertIsNone(self.invoke("--json", password="Late in December")["delivery_window"])

    def test_identity_requires_matching_id_or_user_supplied_number(self):
        for order, number in [(payload(id="wrong"), NUMBER), (payload(orderNumber="123"), NUMBER),
                              (payload(id=None), ""), (payload(id=None, orderNumber=None), NUMBER)]:
            with self.subTest(order=order, number=number):
                self.host.results = [order]
                self.invoke("--json", answers=(site.ORDER, number, EMAIL), status=1)
        self.host.results = [payload(id=None)]
        self.assertFalse(self.invoke("--json")["demo"])

    def test_rejected_order_never_repeats_sign_in(self):
        for rejection in (401, 403, {"errors": [{"extensions": {"code": "UNAUTHENTICATED"},
                                                 "message": "private-data"}]}):
            with self.subTest(rejection=rejection):
                before = len(self.host.forms)
                self.host.results = [rejection]
                self.invoke("--json", status=1)
                self.assertEqual(len(self.host.forms), before + 1)
                self.assertEqual(len(self.host.requests), before + 1)

    def test_no_query_fallback_or_token_reuse(self):
        self.invoke("--json")
        self.host.bundle = "invalid"
        self.invoke("--json", status=1)
        self.assertEqual(len(self.host.forms), 1)
        self.host.bundle = site.BUNDLE
        self.invoke("--json")
        self.assertEqual(len(self.host.forms), 2)


class ProjectCheckerTests(CheckerCases, unittest.TestCase):
    checker, auth, api = check_order, auth, api


class StandaloneCheckerTests(CheckerCases, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        module = ModuleType("polestar_check")
        exec(compile(standalone(), "polestar-check.py", "exec"), module.__dict__)
        cls.checker = cls.auth = cls.api = module
