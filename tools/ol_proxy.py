#!/usr/bin/env python3
"""Tiny authenticated reverse proxy: 127.0.0.1:5250 -> OpenList 127.0.0.1:5244.

Every request must carry X-Hanser-Key matching ~/.config/hanser/ol_proxy_key.
Used only so a GitHub Actions runner can reach the local OpenList API.
"""
import http.client, os, pathlib, sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = os.environ.get("HANSER_PROXY_KEY") or (pathlib.Path.home() / ".config/hanser/ol_proxy_key").read_text().strip()
PORT = int(os.environ.get("OL_PROXY_PORT", "5250"))


class H(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _handle(self):
        if self.headers.get("X-Hanser-Key") != KEY:
            self.send_response(403); self.send_header("Content-Length", "0"); self.end_headers()
            return
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n) if n else b""
        hdrs = {k: v for k, v in self.headers.items()
                if k.lower() not in ("host", "connection", "content-length", "x-hanser-key")}
        hdrs["Host"] = "127.0.0.1:5244"
        if n or self.command in ("POST", "PUT"):
            hdrs["Content-Length"] = str(len(body))
        try:
            c = http.client.HTTPConnection("127.0.0.1", 5244, timeout=7200)
            c.request(self.command, self.path, body=body or None, headers=hdrs)
            r = c.getresponse()
            data = r.read()
            self.send_response(r.status)
            for k, v in r.getheaders():
                if k.lower() in ("transfer-encoding", "connection", "content-length", "content-encoding"):
                    continue
                self.send_header(k, v)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except Exception as e:
            msg = ("proxy error: " + repr(e)).encode()
            self.send_response(502)
            self.send_header("Content-Length", str(len(msg)))
            self.end_headers()
            self.wfile.write(msg)

    do_GET = do_POST = do_PUT = do_DELETE = do_HEAD = do_OPTIONS = do_PATCH = _handle


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", PORT), H).serve_forever()
