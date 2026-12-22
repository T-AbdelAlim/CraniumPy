"""serves build/web/ on this computer only (127.0.0.1).

    python web/serve.py [port]

it only hands out the app's own files: scans are opened and processed in
the browser tab and never sent here. the security policy below also stops
the page from connecting to any other address.
"""

from __future__ import annotations

import sys
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "build" / "web"
POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; "
    "worker-src 'self'; "
    "connect-src 'self'; "
    "img-src 'self' blob: data:; "
    "media-src 'self' blob:; "
    "style-src 'self' 'unsafe-inline'; "
    "frame-ancestors 'none'"
)


class Handler(SimpleHTTPRequestHandler):
    extensions_map = {
        **SimpleHTTPRequestHandler.extensions_map,
        ".js": "text/javascript",
        ".mjs": "text/javascript",
        ".wasm": "application/wasm",
        ".whl": "application/zip",
        ".zip": "application/zip",
        ".json": "application/json",
    }

    def end_headers(self) -> None:
        self.send_header("Content-Security-Policy", POLICY)
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-cache")
        super().end_headers()

    def log_message(self, format, *args) -> None:
        pass


def main() -> None:
    if not ROOT.is_dir():
        sys.exit("build/web doesn't exist yet - run python web/build_web.py first")
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(Handler, directory=str(ROOT)))
    print(f"CraniumPy at http://127.0.0.1:{port}")
    server.serve_forever()


if __name__ == "__main__":
    main()
