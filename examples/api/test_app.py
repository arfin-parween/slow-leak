"""Behaviour tests, run against before/, first-fix/ or after/:  python test_app.py before"""
import importlib.util
import json
import os
import sys
import unittest

VERSION = sys.argv.pop(1) if len(sys.argv) > 1 else "before"
spec = importlib.util.spec_from_file_location("app", os.path.join(os.path.dirname(__file__), VERSION, "app.py"))
app = importlib.util.module_from_spec(spec)
spec.loader.exec_module(app)


class FakeHandler:
    def log_message(self, *a):
        pass


def cart(cid, items):
    try:
        return app.price_cart(cid, items, FakeHandler())
    except TypeError:
        return app.price_cart(cid, items)


class TestApp(unittest.TestCase):
    def test_report_is_stable(self):
        a = json.loads(app.sales_report("ana", 30))
        self.assertEqual(len(a["rows"]), 60)
        self.assertEqual(app.sales_report("ana", 30), app.sales_report("ana", 30))

    def test_events_on_debug_page(self):
        app.track({"user": "ana", "type": "view", "sku": "SKU-0001"})
        self.assertEqual(list(app.RECENT_EVENTS)[-1]["user"], "ana")

    def test_cart_total(self):
        self.assertEqual(cart("c1", ["SKU-0001", "SKU-0002"])["total"], 11 + 12)

    def test_total_follows_price_change(self):
        cart("c2", ["SKU-0005"])
        app.set_price("SKU-0005", 99)
        self.assertEqual(app.CART_TOTALS["c2"], 99)

    # added with the leak fix: the leaked subscriptions of a cart kept overwriting its total
    def test_updated_cart_uses_new_items(self):
        cart("c3", ["SKU-0010"])
        cart("c3", ["SKU-0011"])
        app.set_price("SKU-0010", 500)
        self.assertEqual(app.CART_TOTALS["c3"], app.PRODUCTS["SKU-0011"]["price"])


if __name__ == "__main__":
    unittest.main(verbosity=0)
