# _infrastructure/howdy-acceptance/fixture/app.py
"""Disposable HTTP fixture staged by the restricted broker (v1).

The broker runs it as `python3 -I /app/app.py` with HOWDY_SLOT, HOWDY_DATA=/data
and PORT=8000, as uid 10001 on a read-only root filesystem and an internal
network. Each start adds one to a counter on the slot's volume, so the client can
tell the volume survived stop/start and down/up. GET / returns exactly
"howdy <slot> <marker> boots=<n>". Standard library only.
"""
import os
import signal
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

SLOT = os.environ.get("HOWDY_SLOT", "unknown")
DATA = os.environ.get("HOWDY_DATA", "/data")
PORT = int(os.environ.get("PORT", "8000"))
with open("/app/marker", encoding="utf-8") as fh:
    MARKER = fh.read().strip()


def boot_count():
    path = os.path.join(DATA, "boots")
    try:
        with open(path, encoding="utf-8") as fh:
            count = int(fh.read().strip())
    except (OSError, ValueError):
        count = 0
    count += 1
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:  # fails loudly if /data is not writable
        fh.write(str(count))
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    return count


BODY = f"howdy {SLOT} {MARKER} boots={boot_count()}".encode("utf-8")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path != "/":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(BODY)))
        self.end_headers()
        self.wfile.write(BODY)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    HTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
