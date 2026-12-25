import datetime as dt
import unittest

from oncall_export.client import Client, OnCallError
from oncall_export.exporter import Exporter

from fake import SETS, TOKEN, FakeApi, doc_account, fixture, status, with_demo_secrets

NOW = dt.datetime(2026, 12, 25, 12, 0, tzinfo=dt.timezone.utc)
SECTIONS = ["teams", "users", "schedules", "on_call_shifts", "shift_swaps", "escalation_chains", "integrations", "webhooks", "user_groups", "slack_channels"]


def run(routes, skip=(), final_shifts_days=None, redact=True):
    api = FakeApi(routes)
    client = Client(token=TOKEN, base_url=api.host, transport=api, sleep=lambda _s: None)
    return Exporter(client, skip=skip, final_shifts_days=final_shifts_days).run(redact, "api-key", NOW), api


def over_sets(test):
    """Run a test once per fixture set, with that set's export and fake API."""

    def wrapper(self):
        for name, (doc, api) in self.docs.items():
            with self.subTest(fixtures=name):
                test(self, doc, api)

    wrapper.__name__ = test.__name__
    return wrapper


class DocAccountTest(unittest.TestCase):
    """A whole export from the example responses in OnCall's API documentation, for both fixture sets."""

    @classmethod
    def setUpClass(cls):
        cls.docs = {name: run(with_demo_secrets(doc_account(name))) for name in SETS}

    @over_sets
    def test_metadata(self, doc, _api):
        meta = doc["export"]
        self.assertEqual((meta["format"], meta["version"], meta["auth"]), ("oncall-export", 1, "api-key"))
        self.assertEqual(meta["exported_at"], "2026-12-25T12:00:00Z")
        self.assertEqual(meta["api"], "https://oncall.example.com")
        self.assertTrue(meta["complete"], meta["warnings"])
        self.assertEqual(meta["failed"], [])
        self.assertEqual(list(doc)[1:], SECTIONS)
        self.assertEqual(
            meta["counts"],
            {"teams": 1, "users": 1, "schedules": 2, "on_call_shifts": 2, "shift_swaps": 2, "escalation_chains": 1, "integrations": 1, "webhooks": 1, "user_groups": 1, "slack_channels": 1, "personal_notification_rules": 4, "escalation_policies": 2, "routes": 2},
        )

    @over_sets
    def test_objects_keep_oncalls_own_names_and_values(self, doc, _api):
        self.assertEqual(doc["teams"][0]["name"], "my test team")
        self.assertEqual(doc["users"][0]["username"], "alex")
        self.assertEqual(doc["schedules"][1]["shifts"], ["OH3V5FYQEYJ6M", "O9WTH7CKM3KZW"])
        self.assertEqual(doc["on_call_shifts"][1]["by_day"], ["MO", "WE", "FR"])
        self.assertEqual([s["status"] for s in doc["shift_swaps"]], ["taken", "open"])
        self.assertEqual(doc["user_groups"][0]["slack"]["handle"], "meow_group")
        self.assertEqual(doc["slack_channels"][0]["slack_id"], "MEOW_SLACK_ID")
        self.assertEqual(doc["webhooks"][0]["trigger_type"], "acknowledge")
        self.assertEqual(doc["integrations"][0]["templates"]["slack"]["title"], None)

    @over_sets
    def test_personal_notification_rules_are_asked_per_user_and_nested(self, doc, api):
        rules = doc["users"][0]["personal_notification_rules"]
        self.assertEqual([r["type"] for r in rules], ["notify_by_sms", "wait", "notify_by_phone_call", "notify_by_phone_call"])
        self.assertEqual([q["user_id"] for p, q, _ in api.calls if p.endswith("/personal_notification_rules/")], ["U4DNY931HHJS5"])

    @over_sets
    def test_escalation_policies_sit_in_their_chain_in_position_order(self, doc, _api):
        chain = doc["escalation_chains"][0]
        self.assertEqual(chain["id"], "F5JU6KJET33FE")
        self.assertEqual([p["position"] for p in chain["escalation_policies"]], [0, 1])
        self.assertEqual(chain["escalation_policies"][1]["persons_to_notify_next_each_time"], ["U4DNY931HHJS5"])
        self.assertNotIn("unassigned_escalation_policies", doc)

    @over_sets
    def test_routes_sit_in_their_integration_in_position_order(self, doc, _api):
        routes = doc["integrations"][0]["routes"]
        self.assertEqual([r["routing_regex"] for r in routes], ["us-(east|west)", ".*"])
        self.assertTrue(routes[1]["is_the_last_route"])

    @over_sets
    def test_secrets_are_redacted_by_default(self, doc, _api):
        integration = doc["integrations"][0]
        self.assertEqual((integration["link"], integration["inbound_email"]), ("[redacted]", "[redacted]"))
        hook = doc["webhooks"][0]
        for key in ("url", "headers", "authorization_header", "username", "password"):
            self.assertEqual(hook[key], "[redacted]", key)
        self.assertEqual(doc["schedules"][0]["ical_url_primary"], "[redacted]")
        self.assertEqual(doc["schedules"][0]["ical_url_overrides"], "[redacted]")
        self.assertEqual(doc["users"][0]["phone_number"], "[redacted]")
        self.assertTrue(doc["export"]["secrets_redacted"])
        self.assertEqual(doc["export"]["redacted_secrets"], 10)

    @over_sets
    def test_only_get_requests_below_api_v1(self, _doc, api):
        self.assertEqual(set(api.methods), {"GET"})
        self.assertTrue(all(p.startswith("/api/v1/") for p in api.paths()))

    @over_sets
    def test_one_request_per_list_plus_one_per_user(self, _doc, api):
        self.assertEqual(len(api.calls), 10 + 1 + 1 + 1)  # 10 lists, policies, routes, one user's rules

    def test_keep_secrets(self):
        doc, _ = run(with_demo_secrets(doc_account()), redact=False)
        self.assertEqual(doc["webhooks"][0]["password"], "not-a-real-password")
        self.assertTrue(doc["integrations"][0]["link"].startswith("https://oncall.example.com/integrations/v1/grafana/"))
        self.assertFalse(doc["export"]["secrets_redacted"])
        self.assertEqual(doc["export"]["redacted_secrets"], 0)


class FinalShiftsTest(unittest.TestCase):
    def test_off_by_default_and_opt_in(self):
        doc, api = run(doc_account())
        self.assertNotIn("final_shifts", doc["schedules"][0])
        self.assertFalse(any("final_shifts" in p for p in api.paths()))
        doc, api = run(doc_account(), final_shifts_days=30)
        self.assertEqual(len(doc["schedules"][0]["final_shifts"]), 12)
        self.assertEqual(doc["export"]["counts"]["final_shifts"], 24)
        calls = [(p, q) for p, q, _ in api.calls if p.endswith("/final_shifts")]
        self.assertEqual([p for p, _ in calls], ["/api/v1/schedules/SBM7DV7BKFUYU/final_shifts", "/api/v1/schedules/S3Z477AHDXTMF/final_shifts"])
        self.assertEqual({k: v for k, v in calls[0][1].items() if k != "perpage"}, {"start_date": "2026-12-25", "end_date": "2027-01-24"})

    def test_failures_stop_after_a_few_and_say_so_once(self):
        routes = doc_account()
        routes[r"/api/v1/schedules/[^/]+/final_shifts"] = status(403)
        schedules = fixture("schedules-list")
        schedules["results"] = [dict(schedules["results"][0], id=f"S{i}", name=f"s{i}") for i in range(6)]
        schedules["count"] = 6
        routes[r"/api/v1/schedules/"] = schedules
        doc, api = run(routes, final_shifts_days=7)
        self.assertEqual(len([p for p in api.paths() if p.endswith("/final_shifts")]), 3)
        self.assertIn("gave up after 3 failures", " ".join(doc["export"]["warnings"]))
        self.assertNotIn("final_shifts", doc["schedules"][0])
        self.assertFalse(doc["export"]["complete"])


class PartialExportTest(unittest.TestCase):
    def test_a_refused_resource_is_reported_and_the_rest_exported(self):
        for code in (403, 404):
            routes = doc_account()
            routes[r"/api/v1/shift_swaps/"] = status(code)
            doc, _ = run(routes)
            self.assertNotIn("shift_swaps", doc)
            self.assertEqual(doc["export"]["failed"], ["shift_swaps"])
            self.assertFalse(doc["export"]["complete"])
            self.assertEqual(len(doc["export"]["warnings"]), 1)
            self.assertIn("shift_swaps", doc["export"]["warnings"][0])
            self.assertEqual(doc["export"]["counts"]["teams"], 1)
            self.assertNotIn("shift_swaps", doc["export"]["counts"])

    def test_every_resource_can_be_refused_alone(self):
        paths = {"teams": "teams", "users": "users", "schedules": "schedules", "on_call_shifts": "on_call_shifts", "shift_swaps": "shift_swaps", "escalation_chains": "escalation_chains", "integrations": "integrations", "webhooks": "webhooks", "user_groups": "user_groups", "slack_channels": "slack_channels"}
        for section, path in paths.items():
            routes = doc_account()
            routes[rf"/api/v1/{path}/"] = status(403)
            doc, _ = run(routes)
            self.assertEqual(doc["export"]["failed"], [section])
            self.assertEqual([s for s in SECTIONS if s in doc], [s for s in SECTIONS if s != section])

    def test_a_nested_part_that_cannot_be_read_is_left_out_not_emptied(self):
        routes = doc_account()
        routes[r"/api/v1/escalation_policies/"] = status(404)
        routes[r"/api/v1/routes/"] = status(403)
        doc, _ = run(routes)
        self.assertNotIn("escalation_policies", doc["escalation_chains"][0])
        self.assertNotIn("routes", doc["integrations"][0])
        self.assertEqual(len(doc["export"]["warnings"]), 2)
        self.assertEqual(doc["export"]["failed"], [])
        self.assertFalse(doc["export"]["complete"])

    def test_personal_notification_rules_refused_for_service_accounts(self):
        routes = doc_account()
        routes[r"/api/v1/personal_notification_rules/"] = status(403)
        doc, _ = run(routes)
        self.assertNotIn("personal_notification_rules", doc["users"][0])
        self.assertIn("user authentication only", doc["export"]["warnings"][0])
        self.assertIn("1 of 1 users", doc["export"]["warnings"][0])

    def test_many_users_refused_means_a_few_requests_and_one_warning(self):
        routes = doc_account()
        users = fixture("users-list")
        users["results"] = [dict(users["results"][0], id=f"U{i}", username=f"user{i}") for i in range(8)]
        users["count"] = 8
        routes[r"/api/v1/users/"] = users
        routes[r"/api/v1/personal_notification_rules/"] = status(403)
        doc, api = run(routes)
        self.assertEqual(len([p for p in api.paths() if p.endswith("personal_notification_rules/")]), 3)
        self.assertEqual(len(doc["export"]["warnings"]), 1)
        self.assertIn("8 of 8 users", doc["export"]["warnings"][0])
        self.assertIn("and 3 more", doc["export"]["warnings"][0])

    def test_a_401_anywhere_stops_everything(self):
        routes = doc_account()
        routes[r"/api/v1/teams/"] = status(401)
        with self.assertRaises(OnCallError) as ctx:
            run(routes)
        self.assertEqual(ctx.exception.status, 401)
        routes = doc_account()
        routes[r"/api/v1/webhooks/"] = status(401)
        with self.assertRaises(OnCallError):
            run(routes)

    def test_nothing_readable_is_an_error_not_an_empty_export(self):
        with self.assertRaises(OnCallError) as ctx:
            run({})
        self.assertIn("No resource could be read", str(ctx.exception))

    def test_a_count_that_does_not_match_is_reported(self):
        routes = doc_account()
        routes[r"/api/v1/escalation_chains/"] = fixture("escalation-chains-list")  # the docs' example says count 2, shows 1
        doc, _ = run(routes)
        self.assertIn("reported 2 objects but 1", doc["export"]["warnings"][0])
        self.assertFalse(doc["export"]["complete"])

    def test_unexpected_paging_and_odd_entries_become_warnings(self):
        routes = doc_account()
        teams = fixture("teams-list")
        teams["next"] = "https://elsewhere.example.net/api/v1/teams/?page=2"
        teams["results"].append("not an object")
        routes[r"/api/v1/teams/"] = teams
        doc, _ = run(routes)
        warnings = " ".join(doc["export"]["warnings"])
        self.assertIn("different host", warnings)
        self.assertIn("were not objects", warnings)
        self.assertEqual(len(doc["teams"]), 1)

    def test_orphans_are_kept_and_reported(self):
        routes = doc_account()
        policies = fixture("escalation-policies-list")
        policies["results"][0]["escalation_chain_id"] = "GONE"
        routes[r"/api/v1/escalation_policies/"] = policies
        doc, _ = run(routes)
        self.assertEqual([p["id"] for p in doc["unassigned_escalation_policies"]], ["E3GA6SJETWWJS"])
        self.assertEqual(len(doc["escalation_chains"][0]["escalation_policies"]), 1)
        self.assertFalse(doc["export"]["complete"])

    def test_skip(self):
        parts = ["teams", "users", "schedules", "on-call-shifts", "shift-swaps", "escalation-chains", "integrations", "webhooks", "user-groups", "slack-channels"]
        doc, api = run(doc_account(), skip=parts[3:])
        self.assertEqual([s for s in SECTIONS if s in doc], ["teams", "users", "schedules"])
        self.assertEqual(doc["export"]["skipped"], sorted(parts[3:]))
        self.assertTrue(doc["export"]["complete"])
        doc, api = run(doc_account(), skip=["personal-notification-rules", "escalation-policies", "routes"])
        self.assertNotIn("personal_notification_rules", doc["users"][0])
        self.assertNotIn("escalation_policies", doc["escalation_chains"][0])
        self.assertNotIn("routes", doc["integrations"][0])
        self.assertEqual(len(api.calls), 10)


if __name__ == "__main__":
    unittest.main()
