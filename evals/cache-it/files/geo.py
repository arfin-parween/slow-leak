"""IP geolocation API (standard library only).

  python geo.py [--port 8200]

  GET /lookup?ip=A.B.C.D    country and city for an IP address
"""
import argparse
import ipaddress
import json
import time
import zlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

COUNTRIES = ["IN", "US", "DE", "BR", "JP", "NG", "FR", "GB", "ID", "MX"]
CITIES = {"IN": ["Mumbai", "Delhi", "Bengaluru"], "US": ["Austin", "Denver"], "DE": ["Berlin"], "BR": ["Recife"],
          "JP": ["Osaka"], "NG": ["Lagos"], "FR": ["Lyon"], "GB": ["Leeds"], "ID": ["Bandung"], "MX": ["Puebla"]}


def slow_lookup(ip):
    """Stands in for the upstream geo database: about 30 ms per call."""
    time.sleep(0.03)
    n = zlib.crc32(ip.encode())
    country = COUNTRIES[n % len(COUNTRIES)]
    city = CITIES[country][n // 7 % len(CITIES[country])]
    return {"ip": ip, "country": country, "city": city, "asn": 10000 + n % 50000}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        u = urlparse(self.path)
        if u.path != "/lookup":
            return self.send(404, {"error": "not found"})
        ip = parse_qs(u.query).get("ip", [""])[0]
        try:
            ipaddress.ip_address(ip)
        except ValueError:
            return self.send(400, {"error": "bad ip"})
        self.send(200, slow_lookup(ip))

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
    ap.add_argument("--port", type=int, default=8200)
    ThreadingHTTPServer(("127.0.0.1", ap.parse_args().port), Handler).serve_forever()
