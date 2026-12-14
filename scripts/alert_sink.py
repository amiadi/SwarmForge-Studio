"""A tiny webhook receiver for testing that Grafana's alerts reach someone.

Prints one line per notification it receives (the alert names and their
state) and answers 200. Used by .github/workflows/deploy.yml together with
scripts/check_alerts.sh; not part of a real install.

    python scripts/alert_sink.py [port]
"""

import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer


class Sink(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802 (http.server's naming)
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        try:
            payload = json.loads(body)
            alerts = [
                f"{a.get('labels', {}).get('alertname')}={a.get('status')}"
                for a in payload.get("alerts", [])
            ]
            print("received", payload.get("status"), " ".join(alerts), flush=True)
        except ValueError:
            print("received a body that isn't JSON", flush=True)
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8080
    HTTPServer(("0.0.0.0", port), Sink).serve_forever()
