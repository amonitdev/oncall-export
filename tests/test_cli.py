import contextlib
import io
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

import yaml

from oncall_export.cli import main

from fake import HOST, TOKEN, FakeApi, doc_account, status, with_demo_secrets
from fake_server import FakeServer


class Tty(io.StringIO):
    def isatty(self):
        return False


def cli(args, routes=None, env=None, host=HOST):
    api = FakeApi(routes or with_demo_secrets(doc_account()), host=host)
    out, err = io.StringIO(), io.StringIO()
    env = {"ONCALL_API_TOKEN": TOKEN} if env is None else env
    code = main(["--url", host, *args], env=env, transport=api, stdin=Tty(), stdout=out, stderr=err)
    return code, out.getvalue(), err.getvalue(), api


class CliTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "oncall-export.yaml"

    def test_writes_private_yaml_with_secrets_redacted(self):
        code, _, err, _ = cli(["-o", str(self.path)])
        self.assertEqual(code, 0, err)
        self.assertEqual(stat.S_IMODE(os.stat(self.path).st_mode), 0o600)
        text = self.path.read_text()
        self.assertTrue(text.startswith("# Grafana OnCall configuration exported by oncall-export."))
        self.assertIn("replaced with [redacted]", text)
        doc = yaml.safe_load(text)
        self.assertEqual(list(doc)[:3], ["export", "teams", "users"])
        self.assertEqual(doc["users"][0]["username"], "alex")
        self.assertEqual(doc["export"]["redacted_secrets"], 10)
        for leaked in (TOKEN, "mReAoNwDm0eMwKo1mTeTwYo", "not-a-real-secret", "not-a-real-password", "not-a-real-key", "+12345678901", "meow_calendar"):
            self.assertNotIn(leaked, text)
        self.assertNotIn("&id", text)  # no YAML anchors
        self.assertIn("Exported 1 teams, 1 users", err)
        self.assertIn("Redacted 10 secret value(s)", err)

    def test_keep_secrets_keeps_them_and_says_so(self):
        code, _, err, _ = cli(["-o", str(self.path), "--keep-secrets"])
        self.assertEqual(code, 0)
        text = self.path.read_text()
        self.assertIn("contains SECRETS", text)
        self.assertIn("not-a-real-password", text)
        self.assertIn("+12345678901", text)
        self.assertIn("mReAoNwDm0eMwKo1mTeTwYo", text)
        self.assertNotIn(TOKEN, text)
        self.assertFalse(yaml.safe_load(text)["export"]["secrets_redacted"])
        self.assertIn("Treat it like a password", err)

    def test_json_by_extension(self):
        path = Path(self.dir.name) / "out.json"
        code, _, _, _ = cli(["-o", str(path), "-q"])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(path.read_text())["export"]["counts"]["teams"], 1)

    def test_stdout(self):
        code, out, err, _ = cli(["-o", "-", "--format", "json", "-q"])
        self.assertEqual(code, 0)
        self.assertEqual(err, "")
        self.assertEqual(json.loads(out)["export"]["format"], "oncall-export")

    def test_refuses_to_overwrite(self):
        self.path.write_text("keep me")
        code, _, err, api = cli(["-o", str(self.path)])
        self.assertEqual(code, 1)
        self.assertIn("--force", err)
        self.assertEqual(self.path.read_text(), "keep me")
        self.assertEqual(api.calls, [], "nothing is read before the output is known to be writable")
        code, _, _, _ = cli(["-o", str(self.path), "--force", "-q"])
        self.assertEqual(code, 0)

    def test_token_from_file(self):
        keyfile = Path(self.dir.name) / "token"
        keyfile.write_text(TOKEN + "\n")
        code, _, _, api = cli(["-o", str(self.path), "--token-file", str(keyfile), "-q"], env={})
        self.assertEqual(code, 0)
        self.assertEqual(api.calls[0][2]["Authorization"], TOKEN)

    def test_the_token_cannot_be_given_on_the_command_line(self):
        for flag in ("--token", "--api-key", "--api-token", "--password"):
            err = io.StringIO()
            with self.assertRaises(SystemExit) as ctx, contextlib.redirect_stderr(err):
                main(["--url", HOST, flag, TOKEN], env={}, stdin=Tty())
            self.assertEqual(ctx.exception.code, 2, flag)
            self.assertNotIn(TOKEN, err.getvalue())
            self.assertIn("ONCALL_API_TOKEN", err.getvalue())

    def test_service_account_token(self):
        code, _, _, api = cli(["-o", str(self.path), "--grafana-url", "https://grafana.example.com", "-q"])
        self.assertEqual(code, 0)
        headers = api.calls[0][2]
        self.assertEqual((headers["Authorization"], headers["X-Grafana-URL"]), (TOKEN, "https://grafana.example.com"))
        self.assertEqual(yaml.safe_load(self.path.read_text())["export"]["auth"], "service-account-token")
        code, _, _, api = cli(["-o", str(self.path), "--force", "--grafana-url", "https://grafana.example.com", "--bearer", "-q"])
        self.assertEqual(api.calls[0][2]["Authorization"], f"Bearer {TOKEN}")

    def test_bearer_needs_grafana_url(self):
        code, _, err, api = cli(["-o", str(self.path), "--bearer"])
        self.assertEqual(code, 1)
        self.assertIn("--grafana-url", err)
        self.assertEqual(api.calls, [])

    def test_url_and_grafana_url_from_the_environment(self):
        api = FakeApi(doc_account())
        out, err = io.StringIO(), io.StringIO()
        env = {"ONCALL_API_TOKEN": TOKEN, "ONCALL_URL": HOST + "/", "ONCALL_GRAFANA_URL": "https://grafana.example.com"}
        code = main(["-o", str(self.path), "-q"], env=env, transport=api, stdin=Tty(), stdout=out, stderr=err)
        self.assertEqual(code, 0, err.getvalue())
        self.assertEqual(api.calls[0][2]["X-Grafana-URL"], "https://grafana.example.com")

    def test_no_url_no_token(self):
        err = io.StringIO()
        self.assertEqual(main([], env={}, stdin=Tty(), stderr=err), 1)
        self.assertIn("no OnCall URL", err.getvalue())
        code, _, err, api = cli(["-o", str(self.path)], env={})
        self.assertEqual(code, 1)
        self.assertIn("no token", err)
        self.assertEqual(api.calls, [])

    def test_bad_urls_are_refused_before_any_request(self):
        for bad in ("http://oncall.example.com", "https://u:p@oncall.example.com", "oncall.example.com", "https://oncall.example.com/?a=b"):
            api = FakeApi(doc_account())
            err = io.StringIO()
            code = main(["--url", bad, "-o", str(self.path)], env={"ONCALL_API_TOKEN": TOKEN}, transport=api, stdin=Tty(), stderr=err)
            self.assertEqual(code, 1, bad)
            self.assertEqual(api.calls, [])
            self.assertNotIn(TOKEN, err.getvalue())
        err = io.StringIO()
        self.assertEqual(main(["--url", HOST, "--grafana-url", "grafana", "-o", str(self.path)], env={"ONCALL_API_TOKEN": TOKEN}, stdin=Tty(), stderr=err), 1)
        self.assertIn("--grafana-url", err.getvalue())

    def test_allow_http_for_a_trusted_network(self):
        code, _, err, _ = cli(["-o", str(self.path), "-q", "--allow-http"], host="http://oncall.internal:8080")
        self.assertEqual(code, 0, err)
        code, _, err, _ = cli(["-o", str(self.path), "-q", "--force"], host="http://oncall.internal:8080")
        self.assertEqual(code, 1)
        self.assertIn("--allow-http", err)

    def test_malformed_token_is_refused_before_any_request(self):
        for bad in ("x", TOKEN + "\r\nX-Injected: 1", "has space inside token", "tökén-with-non-ascii"):
            code, _, err, api = cli(["-o", str(self.path)], env={"ONCALL_API_TOKEN": bad})
            self.assertEqual(code, 1, bad)
            self.assertIn("does not look like", err)
            self.assertEqual(api.calls, [])
            self.assertNotIn(bad, err)

    def test_fatal_error_writes_nothing(self):
        routes = doc_account()
        routes[r"/api/v1/teams/"] = status(401)
        code, _, err, _ = cli(["-o", str(self.path)], routes=routes)
        self.assertEqual(code, 1)
        self.assertIn("did not accept the token", err)
        self.assertIn("Nothing was written", err)
        self.assertFalse(self.path.exists())

    def test_nothing_readable_writes_nothing(self):
        code, _, err, _ = cli(["-o", str(self.path)], routes={r"/nothing": {}})
        self.assertEqual(code, 1)
        self.assertIn("No resource could be read", err)
        self.assertFalse(self.path.exists())

    def test_incomplete_export_exits_2(self):
        routes = doc_account()
        routes[r"/api/v1/shift_swaps/"] = status(404)
        code, _, err, _ = cli(["-o", str(self.path)], routes=routes)
        self.assertEqual(code, 2)
        self.assertIn("Incomplete", err)
        meta = yaml.safe_load(self.path.read_text())["export"]
        self.assertFalse(meta["complete"])
        self.assertEqual(meta["failed"], ["shift_swaps"])

    def test_final_shifts_and_skip(self):
        code, _, _, api = cli(["-o", str(self.path), "-q", "--final-shifts", "14", "--skip", "webhooks", "--skip", "shift-swaps"])
        self.assertEqual(code, 0)
        doc = yaml.safe_load(self.path.read_text())
        self.assertIn("final_shifts", doc["schedules"][0])
        self.assertNotIn("webhooks", doc)
        self.assertEqual(doc["export"]["skipped"], ["shift-swaps", "webhooks"])
        for bad in ("0", "366", "x"):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                main(["--url", HOST, "--final-shifts", bad], env={}, stdin=Tty())

    def test_names_from_the_api_cannot_drive_the_terminal(self):
        routes = doc_account()
        teams = {"count": 1, "next": None, "previous": None, "results": [{"id": "t1", "name": "evil\x1b]0;pwned\x07\x1b[2J"}]}
        routes[r"/api/v1/teams/"] = teams
        routes[r"/api/v1/personal_notification_rules/"] = status(403)
        code, _, err, _ = cli(["-o", str(self.path)], routes=routes)
        self.assertEqual(code, 2)
        self.assertNotIn("\x1b", err)

    def test_token_echoed_by_the_server_is_scrubbed(self):
        routes = doc_account()
        teams = {"count": 1, "next": None, "previous": None, "results": [{"id": "t1", "name": "ops", "email": f"uses {TOKEN}"}]}
        routes[r"/api/v1/teams/"] = teams
        code, _, _, _ = cli(["-o", str(self.path), "-q"], routes=routes)
        self.assertEqual(code, 0)
        self.assertNotIn(TOKEN, self.path.read_text())

    def test_the_sample_in_examples_matches_the_current_shape(self):
        sample = Path(__file__).parent.parent / "examples" / "oncall-export.sample.yaml"
        if not sample.exists():
            self.skipTest("no sample yet")
        code, _, _, _ = cli(["-o", str(self.path), "-q"])
        mine, theirs = yaml.safe_load(self.path.read_text()), yaml.safe_load(sample.read_text())
        self.assertEqual(list(mine), list(theirs))
        self.assertEqual(list(mine["export"]), list(theirs["export"]))
        for section in mine:
            if section != "export":
                self.assertEqual(sorted(mine[section][0]), sorted(theirs[section][0]), section)


class LiveServerTest(unittest.TestCase):
    """The real urllib transport, a real local HTTP server serving the documentation's examples."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.path = Path(self.dir.name) / "out.yaml"

    def run_cli(self, server, *extra, token=TOKEN):
        err = io.StringIO()
        code = main(["--url", server.url, "-o", str(self.path), *extra], env={"ONCALL_API_TOKEN": token}, stdin=Tty(), stderr=err)
        return code, err.getvalue()

    def test_a_whole_export_sends_nothing_but_get(self):
        for fixture_set in ("grafana", "appwrite"):
            server = FakeServer(TOKEN, fixture_set, demo_secrets=True).start()
            self.addCleanup(server.stop)
            code, err = self.run_cli(server, "--final-shifts", "7", "--force")
            self.assertEqual(code, 0, err)
            self.assertGreater(len(server.requests), 14)
            self.assertEqual({method for method, _ in server.requests}, {"GET"})
            self.assertTrue(all(path.startswith("/api/v1/") for _, path in server.requests))
            doc = yaml.safe_load(self.path.read_text())
            self.assertEqual(doc["export"]["api"], server.url)
            self.assertEqual(doc["integrations"][0]["link"], "[redacted]")

    def test_wrong_token_stops_with_a_helpful_message(self):
        server = FakeServer(TOKEN).start()
        self.addCleanup(server.stop)
        code, err = self.run_cli(server, token="wrong-token-wrong-token")
        self.assertEqual(code, 1)
        self.assertIn("did not accept the token", err)
        self.assertEqual(len(server.requests), 1)
        self.assertFalse(self.path.exists())


if __name__ == "__main__":
    unittest.main()
