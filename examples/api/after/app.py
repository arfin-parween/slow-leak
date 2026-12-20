"""Storefront API (standard library only).

  python app.py [--port 8000]

  GET  /report?user=U&days=30     sales report for a seller dashboard
  POST /events  {"user", "type", "sku"}   analytics event (shown on /debug/events)
  POST /cart    {"cart", "items": [...]}  price a cart; the total updates live when a price changes
  POST /prices  {"sku", "price"}          change a price
"""
import argparse
import collections
import json
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PRODUCTS = {
    "SKU-%04d" % n: {"sku": "SKU-%04d" % n, "name": "Product %d" % n, "price": 10 + n % 90}
    for n in range(200)
}


# --- reports: slow to build, so keep the rendered JSON (the 256 most recent)
_report_cache = collections.OrderedDict()
REPORT_CACHE_SIZE = 256


def sales_report(user, days):
    key = (user, days)
    if key in _report_cache:
        _report_cache.move_to_end(key)
    else:
        rows = []
        for sku, p in list(PRODUCTS.items())[:60]:
            units = zlib.crc32(("%s|%s|%d" % (user, sku, days)).encode()) % 40
            rows.append({"sku": sku, "name": p["name"], "units": units, "revenue": units * p["price"]})
        _report_cache[key] = json.dumps({"user": user, "days": days, "rows": rows})
        if len(_report_cache) > REPORT_CACHE_SIZE:
            _report_cache.popitem(last=False)
    return _report_cache[key]


# --- analytics: keep the last 500 events for the debug page
RECENT_EVENTS = collections.deque(maxlen=500)


def track(event):
    RECENT_EVENTS.append(dict(event, at=time.time()))
    return {"ok": True}


# --- live prices: carts subscribe to price changes
class PriceBus:
    def __init__(self):
        self._subscribers = []

    def subscribe(self, fn):
        self._subscribers.append(fn)

    def publish(self, sku, price):
        for fn in self._subscribers:
            fn(sku, price)


bus = PriceBus()
CART_TOTALS = {}
# one entry per active cart (replaced when the cart changes), the 10,000 most recent
_cart_items = collections.OrderedDict()
MAX_CARTS = 10_000


def _cart_total(items):
    return sum(PRODUCTS[s]["price"] for s in items if s in PRODUCTS)


def price_cart(cart_id, items):
    _cart_items[cart_id] = list(items)
    _cart_items.move_to_end(cart_id)
    if len(_cart_items) > MAX_CARTS:
        old, _ = _cart_items.popitem(last=False)
        CART_TOTALS.pop(old, None)
    CART_TOTALS[cart_id] = _cart_total(items)
    return {"cart": cart_id, "total": CART_TOTALS[cart_id]}


def _reprice_carts(sku, price):
    """One subscriber for all carts, registered once, instead of one per request."""
    for cart_id, items in _cart_items.items():
        if sku in items:
            CART_TOTALS[cart_id] = _cart_total(items)


bus.subscribe(_reprice_carts)


def set_price(sku, price):
    if sku not in PRODUCTS:
        return None
    PRODUCTS[sku]["price"] = price
    bus.publish(sku, price)
    return {"sku": sku, "price": price}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/report":
            q = parse_qs(u.query)
            body = sales_report(q.get("user", ["?"])[0], int(q.get("days", ["30"])[0]))
            return self.send(200, body)
        if u.path == "/debug/events":
            return self.send(200, json.dumps(list(RECENT_EVENTS)[-50:]))
        self.send(404, '{"error": "not found"}')

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        if self.path == "/events":
            return self.send(200, json.dumps(track(body)))
        if self.path == "/cart":
            return self.send(200, json.dumps(price_cart(body["cart"], body["items"])))
        if self.path == "/prices":
            out = set_price(body["sku"], body["price"])
            return self.send(200 if out else 404, json.dumps(out or {"error": "unknown sku"}))
        self.send(404, '{"error": "not found"}')

    def send(self, status, text):
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8000)
    ThreadingHTTPServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
