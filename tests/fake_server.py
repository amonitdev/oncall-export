"""A local fake OnCall API built from the documentation's example responses.

Used by the tests (real HTTP, real urllib transport) and for trying the tool by hand:

    PYTHONPATH=src python3 tests/fake_server.py --port 8099 &
    ONCALL_API_TOKEN=demo-token-0123456789 python3 -m oncall_export --url http://127.0.0.1:8099 -o /tmp/demo.yaml

It answers GET only (anything else gets 405 and is counted), checks the token, and
serves ``{{API_URL}}`` in the examples as its own address.
"""

from __future__ import annotations

import argparse
import http.server
import json
import threading
from typing import Any, Mapping

from fake import SETS, TOKEN, FakeApi, doc_account, with_demo_secrets


class FakeServer(http.server.ThreadingHTTPServer):
    def __init__(self, token: str = TOKEN, fixture_set: str = "grafana", demo_secrets: bool = False, routes: Mapping[str, Any] | None = None, port: int = 0):
        super().__init__(("127.0.0.1", port), _Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        built = dict(routes) if routes is not None else doc_account(fixture_set, self.url)
        self.api = FakeApi(with_demo_secrets(built) if demo_secrets else built, host=self.url, token=token)
        self.requests: list[tuple[str, str]] = []  # (method, path and query)

    def start(self) -> "FakeServer":
        threading.Thread(target=self.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.shutdown()
        self.server_close()


class _Handler(http.server.BaseHTTPRequestHandler):
    server: FakeServer

    def _answer(self) -> None:
        self.server.requests.append((self.command, self.path))
        headers = {k: v for k, v in self.headers.items()}
        response = self.server.api(self.command, self.server.url + self.path, headers, 5.0)
        self.send_response(response.status)
        for name, value in response.headers.items():
            self.send_header(name, value)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(response.body)))
        self.end_headers()
        self.wfile.write(response.body)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_HEAD = _answer  # noqa: N815

    def log_message(self, *args: Any) -> None:
        pass


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8099)
    p.add_argument("--token", default="demo-token-0123456789")
    p.add_argument("--set", choices=SETS, default="grafana", dest="fixture_set")
    p.add_argument("--demo-secrets", action="store_true", help="add made-up credentials where the docs' examples have none")
    args = p.parse_args()
    server = FakeServer(args.token, args.fixture_set, args.demo_secrets, port=args.port)
    print(f"fake OnCall API at {server.url} (token {args.token}); Ctrl-C to stop", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
