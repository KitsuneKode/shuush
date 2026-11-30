"""Stand-in for the Cider API in the e2e world's network namespace."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

log = Path(sys.argv[1])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, data):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(json.dumps({"data": data}).encode())

    def do_GET(self):
        url = urlsplit(self.path)
        if url.path == "/api/v2/amapi/search" and parse_qs(url.query)["term"] == ["river"]:
            self.reply({"results": {"songs": {"data": [{"type": "songs", "id": "42", "attributes": {"name": "River"}}]}}})
        else:
            self.send_error(404)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        with log.open("a") as f:
            f.write(json.dumps([self.path, body]) + "\n")
        self.reply({})


HTTPServer(("127.0.0.1", 10767), Handler).serve_forever()
