"""A stand-in for the Nativ API, so the whole action can run without a key or credits.

It answers "Save" with "[French] Save", and loses %{name} from any text that says so.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        texts = json.loads(body["text"])
        with open(sys.argv[2], "a", encoding="utf-8") as log:
            log.write(json.dumps({"path": self.path, "language": body["language"], "texts": texts}) + "\n")
        answers = [f"[{body['language']}] " + (text.replace("%{name}", "") if "forgets" in text else text) for text in texts]
        answer = json.dumps({"translated_text": json.dumps(answers), "metadata": {"cost": 1}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(answer)))
        self.end_headers()
        self.wfile.write(answer)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(sys.argv[1])), Handler).serve_forever()
