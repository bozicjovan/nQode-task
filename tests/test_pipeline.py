"""Offline tests: policy rules, answer validation and API error recovery."""
import json
import threading
import unittest
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from expense_pipeline.document_check import find_document_problems
from expense_pipeline.extraction import find_problem
from expense_pipeline.gemini import FatalModelError, GeminiClient, ModelError
from expense_pipeline.loader import Claim, load_policy
from expense_pipeline.rules import decide

POLICY = load_policy(Path(__file__).resolve().parent.parent / "policy.json")


RECEIPT = """Shop Ltd
Tax ID 123456789
RECEIPT   No. 123/2026
Date: 01 Dec 2026   Time: 12:00
Item   Qty   Price   Amount
Soup   2   5.00   10.00
TOTAL   10.00 EUR"""


def item(amount, category, **extra):
    return {"description": "thing", "amount": amount, "category": category, "is_alcohol": False,
            "is_personal": False, "nights": 0, **extra}


def run(*items, claimed=None, duplicates=(), description="Business trip", text=RECEIPT, **facts):
    total = sum(i["amount"] for i in items)
    data = {"document_type": "receipt", "vendor": "V", "document_number": "1", "currency": "EUR",
            "total": total, "items": list(items), "transport_kind": "none", "client_meal": False,
            "client_name": "", "purpose_note": "note", "business_purpose": "clear", **facts}
    claim = Claim("1", "E", "2026-12-01", Decimal(str(total if claimed is None else claimed)), description, "d.pdf")
    return decide(claim, text, data, list(duplicates), POLICY)


class RulesTest(unittest.TestCase):
    def check(self, decision, *args, **kwargs):
        self.assertEqual(run(*args, **kwargs).decision, decision)

    def test_meal_limits(self):
        client = dict(client_meal=True, client_name="Acme", description="Lunch with client, Acme")
        self.check("APPROVED", item(30, "meal"))
        self.check("REJECTED", item(30.01, "meal"))
        self.check("APPROVED", item(80, "meal"), **client)
        self.check("REJECTED", item(80.01, "meal"), **client)
        self.check("REJECTED", item(60, "meal"), client_meal=True)
        self.check("REJECTED", item(60, "meal"), client_meal=True, client_name="Invented Ltd")

    def test_accommodation_is_per_night(self):
        self.check("APPROVED", item(240, "accommodation", nights=2))
        self.check("REJECTED", item(121, "accommodation", nights=1))
        self.check("MANUAL_REVIEW", item(100, "accommodation"))

    def test_purchase_limit_is_inclusive_and_combined(self):
        self.check("APPROVED", item(200, "equipment"))
        self.check("MANUAL_REVIEW", item(200.01, "software"))
        self.check("MANUAL_REVIEW", item(150, "equipment"), item(60, "services"))

    def test_transport(self):
        self.check("APPROVED", item(30, "transport"), transport_kind="public", business_purpose="missing")
        self.check("REJECTED", item(30, "transport"), transport_kind="taxi", business_purpose="missing")
        self.check("MANUAL_REVIEW", item(30, "transport"), transport_kind="taxi", business_purpose="doubtful")

    def test_alcohol_and_personal(self):
        self.check("REJECTED", item(5, "meal", is_alcohol=True))
        self.check("MANUAL_REVIEW", item(5, "meal", is_alcohol=True), item(10, "meal"))
        self.check("REJECTED", item(50, "equipment", is_personal=True))

    def test_amount_mismatch_uses_document_amount(self):
        result = run(item(10, "transport"), claimed=30, transport_kind="public")
        self.assertEqual((result.decision, result.amount), ("REJECTED", Decimal("10.00")))

    def test_duplicate_and_credit_note_always_go_to_review(self):
        self.check("MANUAL_REVIEW", item(500, "meal"), duplicates=["7"])
        self.check("MANUAL_REVIEW", item(-20, "equipment"))

    def test_category_with_largest_total_wins(self):
        self.assertEqual(run(item(40, "software"), item(30, "equipment"), item(30, "equipment")).category, "equipment")


class DocumentCheckTest(unittest.TestCase):
    def test_complete_receipt_passes(self):
        self.assertEqual(find_document_problems(RECEIPT), [])

    def test_each_defect_is_reported(self):
        defects = {
            ("Tax ID 123456789", ""): "tax ID",
            ("RECEIPT ", ""): "not titled",
            ("No. 123/2026", ""): "number is missing",
            ("No. 123/2026", "No. 123/2025"): "year",
            ("Date: 01 Dec 2026", ""): "date is missing",
            ("Soup   2   5.00   10.00", ""): "no line items",
            ("5.00   10.00", "4.00   10.00"): "quantity times price",
            ("TOTAL   10.00 EUR", ""): "total is missing",
            ("TOTAL   10.00", "TOTAL   90.00"): "add up",
        }
        for (old, new), expected in defects.items():
            with self.subTest(expected):
                self.assertIn(expected, " ".join(find_document_problems(RECEIPT.replace(old, new))))

    def test_other_document_is_never_approved(self):
        result = run(item(10, "meal"), text="Curriculum vitae")
        self.assertEqual(result.decision, "MANUAL_REVIEW")


class ValidationTest(unittest.TestCase):
    def test_wrong_total_is_detected(self):
        facts = {k: "" for k in ("document_type", "vendor", "document_number", "currency", "transport_kind",
                                 "client_meal", "client_name", "purpose_note", "business_purpose")}
        facts.update(total=10, items=[item(10, "meal")])
        self.assertEqual(find_problem(facts, "TOTAL   10.00 EUR"), "")
        self.assertIn("printed total", find_problem(facts, "TOTAL   12.00 EUR"))
        self.assertIn("add up", find_problem({**facts, "items": [item(9, "meal")]}, "TOTAL   10.00 EUR"))


class ClientTest(unittest.TestCase):
    def ask(self, *responses):
        """Serve the given (status, body) responses in order and make one request."""
        queue, self.waits = list(responses), []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                status, body = queue.pop(0)
                self.send_response(status)
                self.end_headers()
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            client = GeminiClient("k", "m", rpm=60, base_url=f"http://127.0.0.1:{server.server_port}",
                                  max_attempts=3, sleep=self.waits.append, log=lambda *_: None)
            return client.generate_json("s", "p", {})
        finally:
            server.shutdown()
            server.server_close()

    OK = (200, {"candidates": [{"content": {"parts": [{"text": '{"a": 1}'}]}}]})

    def test_recovers_from_429_and_503(self):
        limited = (429, {"error": {"details": [{"retryDelay": "17s"}]}})
        self.assertEqual(self.ask(limited, (503, {}), self.OK), {"a": 1})
        self.assertIn(18.0, self.waits)

    def test_gives_up_without_crashing(self):
        with self.assertRaises(ModelError):
            self.ask((503, {}), (503, {}), (503, {}))

    def test_daily_quota_and_bad_key_stop_immediately(self):
        for response in ((429, {"quotaId": "GenerateRequestsPerDay"}), (403, {})):
            with self.assertRaises(FatalModelError):
                self.ask(response)


if __name__ == "__main__":
    unittest.main()
