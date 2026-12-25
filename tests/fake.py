"""A fake OnCall API serving the example responses from OnCall's documentation.

Two sets of fixtures: ``appwrite`` (docs/sources/oncall-api-reference of the archived
open-source repo) and ``grafana`` (grafana.com, newer: phone numbers, labels, ...).
See fixtures/SOURCES.md.
"""

from __future__ import annotations

import copy
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any, Callable, Mapping

from oncall_export.client import Response

FIXTURES = Path(__file__).parent / "fixtures"
SETS = ("grafana", "appwrite")
HOST = "https://oncall.example.com"
TOKEN = "11111111-2222-3333-4444-555555555555"


def fixture(name: str, fixture_set: str = "grafana", api_url: str = HOST) -> dict[str, Any]:
    """An example response, with the docs' ``{{API_URL}}`` placeholder filled in."""
    text = (FIXTURES / fixture_set / f"{name}.json").read_text(encoding="utf-8")
    return json.loads(text.replace("{{API_URL}}", api_url))


Handler = Callable[[str, dict[str, str]], Any]  # (path, query) -> body | Response


class FakeApi:
    """A transport. Records every request; refuses anything but GET and a wrong token."""

    def __init__(self, routes: Mapping[str, Any] | None = None, host: str = HOST, token: str | None = None):
        self.host = host
        self.token = token
        self.routes: dict[str, Any] = dict(routes or {})
        self.calls: list[tuple[str, dict[str, str], dict[str, str]]] = []  # (path, query, headers)
        self.methods: list[str] = []

    def __call__(self, method: str, url: str, headers: Mapping[str, str], timeout: float) -> Response:
        self.methods.append(method)
        parsed = urllib.parse.urlsplit(url)
        assert f"{parsed.scheme}://{parsed.netloc}" == self.host, f"request to unexpected host: {url}"
        query = dict(urllib.parse.parse_qsl(parsed.query))
        path = urllib.parse.unquote(parsed.path)
        self.calls.append((path, query, dict(headers)))
        if method != "GET":
            return status(405, body={"detail": f'Method "{method}" not allowed.'})
        if self.token is not None and headers.get("Authorization") not in (self.token, f"Bearer {self.token}"):
            return status(401, body={"detail": "Invalid token."})
        for pattern, answer in self.routes.items():
            if re.fullmatch(pattern, path):
                if callable(answer):
                    answer = answer(path, query)
                if isinstance(answer, list):  # a sequence of answers, one per call
                    answer = answer.pop(0) if len(answer) > 1 else answer[0]
                if isinstance(answer, Response):
                    return answer
                return Response(200, {"content-type": "application/json"}, json.dumps(answer).encode())
        return status(404, body={"detail": "Not found."})

    def paths(self) -> list[str]:
        return [p for p, _q, _h in self.calls]


def doc_account(fixture_set: str = "grafana", api_url: str = HOST) -> dict[str, Any]:
    """Routes for a whole instance built from the documentation's examples."""

    def body(name: str) -> Handler:
        def handler(_p: str, _q: dict[str, str]) -> dict[str, Any]:
            data = fixture(name, fixture_set, api_url)
            # The docs' examples are not always consistent (the escalation chains list says
            # "count": 2 and shows one chain). A real server counts right, so the fake does.
            data["count"] = len(data["results"])
            return data

        return handler

    def personal_rules(_p: str, query: dict[str, str]) -> dict[str, Any]:
        data = fixture("personal-notification-rules-list", fixture_set, api_url)
        data["results"] = [r for r in data["results"] if r["user_id"] == query.get("user_id")]
        data["count"] = len(data["results"])
        return data

    def final_shifts(_p: str, query: dict[str, str]) -> dict[str, Any]:
        assert "start_date" in query and "end_date" in query, "the docs say both are required"
        return fixture("schedule-final-shifts", fixture_set, api_url)

    p = "/api/v1"
    return {
        rf"{p}/teams/": body("teams-list"),
        rf"{p}/users/": body("users-list"),
        rf"{p}/personal_notification_rules/": personal_rules,
        rf"{p}/schedules/": body("schedules-list"),
        rf"{p}/schedules/[^/]+/final_shifts": final_shifts,
        rf"{p}/on_call_shifts/": body("on-call-shifts-list"),
        rf"{p}/shift_swaps/": body("shift-swaps-list"),
        rf"{p}/escalation_chains/": body("escalation-chains-list"),
        rf"{p}/escalation_policies/": body("escalation-policies-list"),
        rf"{p}/integrations/": body("integrations-list"),
        rf"{p}/routes/": body("routes-list"),
        rf"{p}/webhooks/": body("webhooks-list"),
        rf"{p}/user_groups/": body("user-groups-list"),
        rf"{p}/slack_channels/": body("slack-channels-list"),
    }


def with_demo_secrets(routes: dict[str, Any]) -> dict[str, Any]:
    """Fill in the credentials the documentation's examples leave empty, so that redaction has something to do."""
    p = "/api/v1"
    original_webhooks, original_integrations, original_users = routes[rf"{p}/webhooks/"], routes[rf"{p}/integrations/"], routes[rf"{p}/users/"]

    def webhooks(path: str, query: dict[str, str]) -> dict[str, Any]:
        data = copy.deepcopy(original_webhooks(path, query))
        hook = data["results"][0]
        hook.update(
            url="https://hooks.example.net/services/T000/B000/not-a-real-secret",
            username="svc-oncall",
            password="not-a-real-password",
            headers='{"X-Api-Key": "not-a-real-key"}',
        )
        return data

    def integrations(path: str, query: dict[str, str]) -> dict[str, Any]:
        data = copy.deepcopy(original_integrations(path, query))
        data["results"][0]["inbound_email"] = "mReAoNwDm0eMwKo1mTeTwYo@inbound.oncall.example.com"
        return data

    def users(path: str, query: dict[str, str]) -> dict[str, Any]:
        data = copy.deepcopy(original_users(path, query))
        data["results"][0].setdefault("phone_number", "+12345678901")
        return data

    routes[rf"{p}/webhooks/"], routes[rf"{p}/integrations/"], routes[rf"{p}/users/"] = webhooks, integrations, users
    return routes


def status(code: int, headers: Mapping[str, str] | None = None, body: Any = None) -> Response:
    return Response(code, dict(headers or {}), json.dumps(body if body is not None else {"detail": "error"}).encode())
