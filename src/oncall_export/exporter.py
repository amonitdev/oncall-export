"""Read an OnCall instance's configuration into one plain document.

Every exported object is exactly what the OnCall API returns for it (field names and
values untouched, apart from secrets, see ``redact``). The exporter adds only these keys:

- ``users[].personal_notification_rules``      - the user's notification rules
- ``escalation_chains[].escalation_policies``  - the chain's steps, in ``position`` order
- ``integrations[].routes``                    - the integration's routes, in ``position`` order
- ``schedules[].final_shifts``                 - only with ``final_shifts_days``: who is on call, overrides applied

and a top-level ``export`` block with metadata, counts and warnings. A nested key that
could not be read is left out (with a warning), never replaced by an empty list.
"""

from __future__ import annotations

import datetime as _dt
import urllib.parse
from typing import Any, Callable, Iterable

from . import __version__
from .client import Client, OnCallError
from .redact import redact_secrets

FORMAT = "oncall-export"
FORMAT_VERSION = 1

# --skip PART -> what it leaves out
SKIPPABLE = (
    "teams",
    "users",
    "schedules",
    "on-call-shifts",
    "shift-swaps",
    "escalation-chains",
    "integrations",
    "webhooks",
    "user-groups",
    "slack-channels",
    "personal-notification-rules",
    "escalation-policies",
    "routes",
)

# Several requests in a row failing the same way (e.g. 403 for every user) means the
# next ones will too; stop asking and say so once.
GIVE_UP_AFTER = 3

Progress = Callable[[str], None]


def _q(identifier: Any) -> str:
    return urllib.parse.quote(str(identifier), safe="")


def _position(item: dict[str, Any]) -> int:
    pos = item.get("position")
    return pos if isinstance(pos, int) and not isinstance(pos, bool) else 0


class Exporter:
    def __init__(self, client: Client, skip: Iterable[str] = (), progress: Progress | None = None, final_shifts_days: int | None = None):
        self.client = client
        self.skip = set(skip)
        self.final_shifts_days = final_shifts_days
        self.progress = progress or (lambda _msg: None)
        self.warnings: list[str] = []
        self.failed: list[str] = []
        self.read: list[str] = []
        self.nested_counts: dict[str, int] = {}
        self._now = _dt.datetime.now(_dt.timezone.utc)
        self._orphans: dict[str, list[dict[str, Any]]] = {}

    # -- helpers -----------------------------------------------------------------------

    def _warn(self, message: str) -> None:
        self.warnings.append(message)
        self.progress(f"warning: {message}")

    def _objects(self, label: str, path: str, params: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """All objects of a list endpoint; anything odd about the paging becomes a warning."""
        listing = self.client.get_all(path, params)
        for problem in listing.problems:
            self._warn(f"{label}: {problem}")
        objects = [item for item in listing.items if isinstance(item, dict)]
        if len(objects) != len(listing.items):
            self._warn(f"{label}: {len(listing.items) - len(objects)} entries were not objects and were left out.")
        return objects

    def _section(self, name: str, fn: Callable[[], list[dict[str, Any]]]) -> list[dict[str, Any]] | None:
        """Run one resource; a refusal (403, 404 ...) is reported and the rest carries on."""
        self.progress(f"{name}: listing")
        try:
            result = fn()
        except OnCallError as err:
            if err.fatal:
                raise
            self._warn(f"{name}: {err}")
            self.failed.append(name)
            return None
        self.read.append(name)
        return result

    def _nested(self, label: str, fn: Callable[[], Any]) -> Any | None:
        """A part hanging off another object. None (and a warning) if it cannot be read."""
        try:
            return fn()
        except OnCallError as err:
            if err.fatal:
                raise
            self._warn(f"{label}: {err}")
            return None

    # -- sections ----------------------------------------------------------------------

    def teams(self) -> list[dict[str, Any]]:
        return self._objects("teams", "/teams/")

    def users(self) -> list[dict[str, Any]]:
        users = self._objects("users", "/users/")
        if "personal-notification-rules" in self.skip:
            return users
        failures: list[str] = []
        last_error: OnCallError | None = None
        consecutive = 0
        for i, user in enumerate(users, 1):
            name = user.get("username", user.get("id"))
            if consecutive >= GIVE_UP_AFTER:
                failures.append(str(name))
                continue
            self.progress(f"users: personal notification rules {i}/{len(users)} {name}")
            try:
                # The filter is documented; without it the list is not documented to cover other users.
                user["personal_notification_rules"] = self._objects(
                    f"personal notification rules of {name}", "/personal_notification_rules/", {"user_id": user.get("id")}
                )
                consecutive = 0
            except OnCallError as err:
                if err.fatal:
                    raise
                failures.append(str(name))
                last_error = err
                consecutive += 1
        if failures and last_error is not None:
            shown = ", ".join(failures[:5]) + (f" and {len(failures) - 5} more" if len(failures) > 5 else "")
            self._warn(
                f"personal notification rules of {len(failures)} of {len(users)} users could not be read ({shown}): {last_error} "
                "OnCall documents this endpoint as available to user authentication only."
            )
        self.nested_counts["personal_notification_rules"] = sum(len(u.get("personal_notification_rules", [])) for u in users)
        return users

    def schedules(self) -> list[dict[str, Any]]:
        schedules = self._objects("schedules", "/schedules/")
        days = self.final_shifts_days
        if days:
            self._final_shifts(schedules, days)
        return schedules

    def _final_shifts(self, schedules: list[dict[str, Any]], days: int) -> None:
        today = self._now.date()
        params = {"start_date": today.isoformat(), "end_date": (today + _dt.timedelta(days=days)).isoformat()}
        consecutive = 0
        skipped = 0
        last_error: OnCallError | None = None
        for i, schedule in enumerate(schedules, 1):
            if consecutive >= GIVE_UP_AFTER:
                skipped += 1
                continue
            self.progress(f"schedules: final shifts {i}/{len(schedules)} {schedule.get('name')}")
            try:
                schedule["final_shifts"] = self._objects(
                    f"final shifts of schedule {schedule.get('name')}", f"/schedules/{_q(schedule.get('id'))}/final_shifts", params
                )
                consecutive = 0
            except OnCallError as err:
                if err.fatal:
                    raise
                self._warn(f"final shifts of schedule {schedule.get('name')}: {err}")
                last_error = err
                consecutive += 1
        if skipped and last_error is not None:
            self._warn(f"final shifts: gave up after {GIVE_UP_AFTER} failures in a row ({last_error}); {skipped} schedules were not asked.")
        self.nested_counts["final_shifts"] = sum(len(s.get("final_shifts", [])) for s in schedules)

    def on_call_shifts(self) -> list[dict[str, Any]]:
        return self._objects("on-call shifts", "/on_call_shifts/")

    def shift_swaps(self) -> list[dict[str, Any]]:
        return self._objects("shift swaps", "/shift_swaps/")

    def escalation_chains(self) -> list[dict[str, Any]]:
        chains = self._objects("escalation chains", "/escalation_chains/")
        if "escalation-policies" in self.skip:
            return chains
        policies = self._nested("escalation policies", lambda: self._objects("escalation policies", "/escalation_policies/"))
        if policies is None:
            return chains
        by_chain: dict[Any, list[dict[str, Any]]] = {}
        for policy in policies:
            by_chain.setdefault(policy.get("escalation_chain_id"), []).append(policy)
        for chain in chains:
            chain["escalation_policies"] = sorted(by_chain.pop(chain.get("id"), []), key=_position)
        orphans = [p for group in by_chain.values() for p in group]
        if orphans:
            self._warn(f"escalation policies: {len(orphans)} belong to no listed escalation chain; kept under unassigned_escalation_policies.")
            self._orphans["unassigned_escalation_policies"] = orphans
        self.nested_counts["escalation_policies"] = len(policies)
        return chains

    def integrations(self) -> list[dict[str, Any]]:
        integrations = self._objects("integrations", "/integrations/")
        if "routes" in self.skip:
            return integrations
        routes = self._nested("routes", lambda: self._objects("routes", "/routes/"))
        if routes is None:
            return integrations
        by_integration: dict[Any, list[dict[str, Any]]] = {}
        for route in routes:
            by_integration.setdefault(route.get("integration_id"), []).append(route)
        for integration in integrations:
            integration["routes"] = sorted(by_integration.pop(integration.get("id"), []), key=_position)
        orphans = [r for group in by_integration.values() for r in group]
        if orphans:
            self._warn(f"routes: {len(orphans)} belong to no listed integration; kept under unassigned_routes.")
            self._orphans["unassigned_routes"] = orphans
        self.nested_counts["routes"] = len(routes)
        return integrations

    def webhooks(self) -> list[dict[str, Any]]:
        return self._objects("webhooks", "/webhooks/")

    def user_groups(self) -> list[dict[str, Any]]:
        return self._objects("user groups", "/user_groups/")

    def slack_channels(self) -> list[dict[str, Any]]:
        return self._objects("Slack channels", "/slack_channels/")

    # -- all ---------------------------------------------------------------------------

    def run(self, secrets_redacted: bool = True, auth: str = "api-key", now: _dt.datetime | None = None) -> dict[str, Any]:
        """Read everything and return the document. ``OnCallError`` if nothing could be read."""
        self._now = now or _dt.datetime.now(_dt.timezone.utc)
        plan: list[tuple[str, str, Callable[[], list[dict[str, Any]]]]] = [
            ("teams", "teams", self.teams),
            ("users", "users", self.users),
            ("schedules", "schedules", self.schedules),
            ("on_call_shifts", "on-call-shifts", self.on_call_shifts),
            ("shift_swaps", "shift-swaps", self.shift_swaps),
            ("escalation_chains", "escalation-chains", self.escalation_chains),
            ("integrations", "integrations", self.integrations),
            ("webhooks", "webhooks", self.webhooks),
            ("user_groups", "user-groups", self.user_groups),
            ("slack_channels", "slack-channels", self.slack_channels),
        ]
        sections: dict[str, Any] = {}
        wanted = 0
        for key, skip_name, fn in plan:
            if skip_name in self.skip:
                continue
            wanted += 1
            result = self._section(key, fn)
            if result is not None:
                sections[key] = result
        if wanted and not sections:
            raise OnCallError(f"No resource could be read; the first problem was: {self.warnings[0]}", None, None)
        sections.update(self._orphans)

        redacted = 0
        if secrets_redacted:
            for key, value in sections.items():
                redacted += redact_secrets(key, value)
            if redacted:
                self.progress(f"redacted {redacted} secret value(s)")

        counts = {name: len(value) for name, value in sections.items() if not name.startswith("unassigned_")}
        counts.update(self.nested_counts)
        return {
            "export": {
                "format": FORMAT,
                "version": FORMAT_VERSION,
                "tool": f"oncall-export {__version__}",
                "exported_at": self._now.isoformat(timespec="seconds").replace("+00:00", "Z"),
                "api": self.client.base_url,
                "auth": auth,
                "complete": not self.warnings,
                "skipped": sorted(self.skip),
                "failed": list(self.failed),
                "counts": counts,
                "secrets_redacted": secrets_redacted,
                "redacted_secrets": redacted,
                "warnings": list(self.warnings),
            },
            **sections,
        }
