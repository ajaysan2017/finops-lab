"""A stand-in for API Gateway + the app Lambda, for local tests: turns HTTP requests into the event
the Lambda would receive and calls lambda/app.py. Run as a script: fake_api_server.py <port>."""
import os
import sys
from urllib.parse import parse_qs, urlsplit
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "lambda"))
import app  # noqa: E402


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _serve(self, method):
        n = int(self.headers.get("content-length") or 0)
        body = self.rfile.read(n).decode() if n else None
        parts = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        event = {"requestContext": {"http": {"method": method}}, "rawPath": parts.path, "body": body,
                 "queryStringParameters": query or None, "rawQueryString": parts.query}
        try:
            out = app.handler(event, None)
        except Exception as e:  # what API Gateway would turn into a 502
            out = {"statusCode": 502, "body": str(e)}
        data = out["body"].encode()
        self.send_response(out["statusCode"])
        self.send_header("content-type", "application/json")
        for k, v in (out.get("headers") or {}).items():
            if k.lower() not in ("content-type", "content-length"):
                self.send_header(k, str(v))
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_POST(self):
        self._serve("POST")

    def do_GET(self):
        self._serve("GET")

    def log_message(self, *a):
        pass


class Server(ThreadingHTTPServer):
    request_queue_size = 256  # a crowd arriving at once must not overflow the listen queue


if __name__ == "__main__":
    Server(("127.0.0.1", int(sys.argv[1])), Handler).serve_forever()
