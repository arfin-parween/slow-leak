"""Image service API (standard library only).

  python images_api.py [--port 8100]

  GET /img?id=ID&size=S      returns the CDN URL for a resized image (header X-Api-Key required)
  GET /plans                 the pricing plans
"""
import argparse
import functools
import hashlib
import json
import time
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

PLANS = {"free": {"rpm": 60}, "pro": {"rpm": 600}, "team": {"rpm": 3000}}
KEYS = {"k-free": "free", "k-pro": "pro", "k-team": "team"}


class Resizer:
    def __init__(self, cdn):
        self.cdn = cdn

    @functools.lru_cache(maxsize=None)
    def url(self, image_id, size):
        digest = hashlib.sha256(("%s:%s" % (image_id, size)).encode()).hexdigest()
        meta = {"id": image_id, "size": size, "sig": digest, "variants": [digest[i:i + 8] for i in range(0, 64, 8)]}
        return "%s/%s/%s.webp?sig=%s" % (self.cdn, size, image_id, digest), meta


resizer = Resizer("https://cdn.example.com")

_hits = defaultdict(list)


def allowed(api_key):
    plan = KEYS.get(api_key)
    if plan is None:
        return False
    now = time.time()
    _hits[api_key].append(now)
    recent = [t for t in _hits[api_key] if now - t < 60]
    return len(recent) <= PLANS[plan]["rpm"]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path == "/plans":
            return self.send(200, PLANS)
        if u.path == "/img":
            if not allowed(self.headers.get("X-Api-Key")):
                return self.send(429, {"error": "rate limited"})
            q = parse_qs(u.query)
            link, meta = resizer.url(q["id"][0], int(q.get("size", ["800"])[0]))
            return self.send(200, {"url": link, "sig": meta["sig"]})
        self.send(404, {"error": "not found"})

    def send(self, status, obj):
        data = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8100)
    ThreadingHTTPServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
