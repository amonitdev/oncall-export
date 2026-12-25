import unittest

from oncall_export.redact import REDACTED, redact_secrets, scrub


class RedactTest(unittest.TestCase):
    def test_integration_link_and_inbound_email(self):
        objs = [{"id": "I1", "link": "https://oncall.example.com/integrations/v1/grafana/SECRETTOKEN/", "inbound_email": "tok@in.example.com", "type": "grafana", "default_route": {"id": "R", "slack": {"channel_id": "C1"}}}]
        self.assertEqual(redact_secrets("integrations", objs), 2)
        self.assertEqual((objs[0]["link"], objs[0]["inbound_email"]), (REDACTED, REDACTED))
        self.assertEqual(objs[0]["type"], "grafana")
        self.assertEqual(objs[0]["default_route"]["slack"], {"channel_id": "C1"})

    def test_webhook_credentials(self):
        hook = {"id": "W", "url": "https://x.example/hook?key=1", "headers": '{"X-Key": "v"}', "authorization_header": "****************", "username": "u", "password": "p", "data": "{{ x }}", "http_method": "POST"}
        self.assertEqual(redact_secrets("webhooks", [hook]), 5)
        self.assertEqual({k: hook[k] for k in ("url", "headers", "authorization_header", "username", "password")}, {k: REDACTED for k in ("url", "headers", "authorization_header", "username", "password")})
        self.assertEqual((hook["data"], hook["http_method"]), ("{{ x }}", "POST"))

    def test_ical_urls_and_phone_numbers(self):
        schedules = [{"id": "S", "ical_url_primary": "https://cal.example/a.ics?token=1", "ical_url_overrides": "https://cal.example/b.ics", "time_zone": "UTC"}]
        users = [{"id": "U", "phone_number": "+12345678901", "phone_number_status": "available", "is_phone_number_verified": True, "email": "a@example.com"}]
        self.assertEqual(redact_secrets("schedules", schedules), 2)
        self.assertEqual(redact_secrets("users", users), 1)
        self.assertEqual(users[0], {"id": "U", "phone_number": REDACTED, "phone_number_status": "available", "is_phone_number_verified": True, "email": "a@example.com"})
        self.assertEqual(schedules[0]["time_zone"], "UTC")

    def test_empty_values_stay_so_you_can_see_nothing_is_configured(self):
        hook = {"url": None, "headers": None, "password": None, "username": "", "authorization_header": None}
        self.assertEqual(redact_secrets("webhooks", [hook]), 0)
        self.assertEqual(hook, {"url": None, "headers": None, "password": None, "username": "", "authorization_header": None})
        integration = {"link": "https://x/", "security": []}
        redact_secrets("integrations", [integration])
        self.assertEqual(integration, {"link": REDACTED, "security": []})

    def test_a_filled_security_field_is_redacted(self):
        integration = {"security": [{"anything": "goes"}]}
        redact_secrets("integrations", [integration])
        self.assertEqual(integration["security"], REDACTED)

    def test_unlisted_fields_that_look_like_credentials(self):
        obj = {"settings": {"authToken": "t0ken", "api_key": "k", "client_secret": "s", "url": "https://example.com", "tokenEnabled": True, "phone": "+420123456789", "phone_call": {"title": "x"}}}
        self.assertEqual(redact_secrets("integrations", [obj]), 4)
        self.assertEqual(obj["settings"]["url"], "https://example.com")
        self.assertIs(obj["settings"]["tokenEnabled"], True)
        self.assertEqual(obj["settings"]["phone_call"], {"title": "x"})

    def test_sections_only_redact_their_own_known_fields(self):
        team = {"id": "T", "url": "https://example.com", "link": "https://example.com", "name": "ops"}
        self.assertEqual(redact_secrets("teams", [team]), 0)

    def test_scrub_replaces_the_token_everywhere(self):
        token = "a" * 20
        doc = {"a": f"x {token} y", "b": [{"c": token}], "d": 5}
        self.assertEqual(scrub(doc, token), {"a": f"x {REDACTED} y", "b": [{"c": REDACTED}], "d": 5})

    def test_scrub_ignores_short_strings(self):
        self.assertEqual(scrub({"a": "short"}, "short"), {"a": "short"})


if __name__ == "__main__":
    unittest.main()
