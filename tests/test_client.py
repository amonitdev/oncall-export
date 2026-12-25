import json
import unittest

from oncall_export.client import PAGE_SIZE, Client, OnCallError, Response, parse_base_url, urllib_transport

from fake import HOST, TOKEN, FakeApi, status
from fake_server import FakeServer


def client(api: FakeApi, **kw):
    sleeps: list[float] = []
    return Client(token=TOKEN, base_url=api.host, transport=api, sleep=sleeps.append, **kw), sleeps


def _with_next(body, host, path):
    """Rewrite a page's next link to name another host and path, keeping its query."""
    if body["next"]:
        body["next"] = host + path + "?" + body["next"].split("?", 1)[1]
    return body


def page(results, nxt=None, count=None):
    return {"count": len(results) if count is None else count, "next": nxt, "previous": None, "results": results}


class AuthTest(unittest.TestCase):
    def test_api_key_is_sent_bare(self):
        api = FakeApi({r"/api/v1/teams/": page([])})
        c, _ = client(api)
        c.get("/teams/", {"name": "x"})
        path, query, headers = api.calls[0]
        self.assertEqual((path, query), ("/api/v1/teams/", {"name": "x"}))
        self.assertEqual(headers["Authorization"], TOKEN)
        self.assertNotIn("X-Grafana-URL", headers)

    def test_service_account_token_sends_grafana_url(self):
        api = FakeApi({r"/api/v1/teams/": page([])})
        c, _ = client(api, grafana_url="https://grafana.example.com")
        c.get("/teams/")
        headers = api.calls[0][2]
        self.assertEqual(headers["Authorization"], TOKEN)
        self.assertEqual(headers["X-Grafana-URL"], "https://grafana.example.com")

    def test_bearer_prefix_is_opt_in(self):
        api = FakeApi({r"/api/v1/teams/": page([])})
        c, _ = client(api, grafana_url="https://grafana.example.com", bearer=True)
        c.get("/teams/")
        self.assertEqual(api.calls[0][2]["Authorization"], f"Bearer {TOKEN}")

    def test_token_is_not_in_repr(self):
        c, _ = client(FakeApi())
        self.assertNotIn(TOKEN, repr(c))

    def test_401_and_403_explain_what_to_do_and_hide_the_token(self):
        for code, words, grafana in ((401, "--url", None), (401, "--bearer", "https://g.example.com"), (403, "read permission", None)):
            api = FakeApi({r"/api/v1/users/": status(code)})
            c, _ = client(api, grafana_url=grafana)
            with self.assertRaises(OnCallError) as ctx:
                c.get("/users/")
            self.assertEqual(ctx.exception.status, code)
            self.assertIn(words, str(ctx.exception))
            self.assertNotIn(TOKEN, str(ctx.exception))
            self.assertEqual(len(api.calls), 1, "client errors are not retried")
        self.assertTrue(OnCallError("x", 401).fatal)
        self.assertFalse(OnCallError("x", 403).fatal)

    def test_404_names_the_missing_part(self):
        c, _ = client(FakeApi({}))
        with self.assertRaises(OnCallError) as ctx:
            c.get("/shift_swaps/")
        self.assertIn("may not have it", str(ctx.exception))
        self.assertFalse(ctx.exception.fatal)

    def test_other_errors_show_the_servers_detail(self):
        api = FakeApi({r"/api/v1/users/": status(400, body={"detail": "Bad filter."})})
        c, _ = client(api)
        with self.assertRaises(OnCallError) as ctx:
            c.get("/users/")
        self.assertIn("Bad filter.", str(ctx.exception))


class ReadOnlyTest(unittest.TestCase):
    def test_the_transport_refuses_anything_but_get(self):
        for method in ("POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"):
            with self.assertRaises(ValueError):
                urllib_transport(method, "http://127.0.0.1:9/api/v1/teams/", {}, 1.0)

    def test_the_client_only_ever_asks_for_get(self):
        api = FakeApi({r"/api/v1/teams/": page([{"id": "T1"}])})
        c, _ = client(api)
        c.get("/teams/")
        c.get_all("/teams/")
        self.assertEqual(set(api.methods), {"GET"})
        public = [name for name in dir(c) if not name.startswith("_") and callable(getattr(c, name))]
        self.assertEqual(sorted(public), ["get", "get_all", "sleep", "transport"])


class RetryTest(unittest.TestCase):
    def test_retries_429_and_5xx_with_exponential_backoff(self):
        api = FakeApi({r"/api/v1/teams/": [status(429), status(429), status(503), page([{"id": "t"}])]})
        c, sleeps = client(api)
        self.assertEqual(c.get("/teams/")["results"], [{"id": "t"}])
        self.assertEqual(len(api.calls), 4)
        for attempt, slept in enumerate(sleeps, 1):  # 1, 2, 4 s (+ up to 25 % jitter)
            self.assertGreaterEqual(slept, 2 ** (attempt - 1))
            self.assertLessEqual(slept, 1.25 * 2 ** (attempt - 1))

    def test_retry_after_is_honoured_and_capped(self):
        api = FakeApi({r"/api/v1/teams/": [status(429, {"retry-after": "42"}), status(429, {"retry-after": "99999"}), page([])]})
        c, sleeps = client(api)
        c.get("/teams/")
        self.assertEqual(sleeps, [42.0, 300.0])

    def test_gives_up_after_max_retries(self):
        api = FakeApi({r"/api/v1/teams/": [status(429)]})
        c, sleeps = client(api, max_retries=3)
        with self.assertRaises(OnCallError) as ctx:
            c.get("/teams/")
        self.assertEqual(ctx.exception.status, 429)
        self.assertTrue(ctx.exception.fatal)
        self.assertEqual(len(api.calls), 4)
        self.assertIn("rate limiting", str(ctx.exception))

    def test_backoff_is_capped_and_covers_about_five_minutes(self):
        api = FakeApi({r"/api/v1/teams/": [status(500)]})
        c, sleeps = client(api)
        with self.assertRaises(OnCallError):
            c.get("/teams/")
        self.assertLessEqual(max(sleeps), 60 * 1.25)
        self.assertGreaterEqual(sum(sleeps), 300)

    def test_connection_errors_are_retried(self):
        calls = []

        def flaky(method, url, headers, timeout):
            calls.append(url)
            raise ConnectionResetError("boom")

        c = Client(token=TOKEN, base_url=HOST, transport=flaky, sleep=lambda _s: None)
        with self.assertRaises(OnCallError) as ctx:
            c.get("/teams/")
        self.assertEqual(len(calls), 4)  # the first try and 3 retries, not the 10 used for rate limiting
        self.assertIn("Could not reach", str(ctx.exception))
        self.assertTrue(ctx.exception.fatal)

    def test_rejects_deeply_nested_json_and_non_json(self):
        for body in (b"[" * 200_000 + b"]" * 200_000, b"<html>login</html>", b"42"):
            api = FakeApi({r"/api/v1/teams/": Response(200, {}, body)})
            c, _ = client(api)
            with self.assertRaises(OnCallError) as ctx:
                c.get("/teams/")
            self.assertFalse(ctx.exception.fatal)


class UrlTest(unittest.TestCase):
    def test_normalises_the_url(self):
        self.assertEqual(parse_base_url("https://oncall.example.com/"), "https://oncall.example.com")
        self.assertEqual(parse_base_url("https://oncall.example.com/api/v1/"), "https://oncall.example.com")
        self.assertEqual(parse_base_url("https://x.grafana.net/oncall/api/v1"), "https://x.grafana.net/oncall")
        self.assertEqual(parse_base_url("http://localhost:8080"), "http://localhost:8080")
        self.assertEqual(parse_base_url("http://127.0.0.1:8080"), "http://127.0.0.1:8080")
        self.assertEqual(parse_base_url("http://[::1]:8080"), "http://[::1]:8080")
        self.assertEqual(parse_base_url("http://oncall.internal", allow_http=True), "http://oncall.internal")

    def test_refuses_what_could_leak_the_token(self):
        for bad in (
            "http://oncall.example.com",  # plain http to a real host
            "https://user:pass@oncall.example.com",
            "https://oncall.example.com/?x=1",
            "https://oncall.example.com/#x",
            "ftp://oncall.example.com",
            "oncall.example.com",
            "https://",
            "https://oncall.example.com\r\nX-Evil: 1",
            "https://oncall.exämple.com",
            "http://localhost.evil.example",
        ):
            with self.assertRaises(ValueError, msg=bad):
                parse_base_url(bad)


class PagingTest(unittest.TestCase):
    def pages(self, total, size=2, nxt_host=HOST, prefix="/api/v1"):
        everyone = [{"id": f"T{i:03}", "name": f"team {i}"} for i in range(total)]

        def handler(path, query):
            number = int(query.get("page", "1"))
            chunk = everyone[(number - 1) * size : number * size]
            more = number * size < total
            return page(chunk, f"{nxt_host}{prefix}/teams/?page={number + 1}&perpage={PAGE_SIZE}" if more else None, total)

        return {rf"{prefix}/teams/": handler}, everyone

    def test_follows_next_and_asks_for_big_pages(self):
        routes, everyone = self.pages(5)
        api = FakeApi(routes)
        c, _ = client(api)
        listing = c.get_all("/teams/")
        self.assertEqual(listing.items, everyone)
        self.assertEqual(listing.problems, [])
        self.assertEqual([q.get("page") for _p, q, _h in api.calls], [None, "2", "3"])
        self.assertEqual(api.calls[0][1]["perpage"], str(PAGE_SIZE))

    def test_the_host_scheme_and_path_of_next_are_ignored(self):
        # Behind a reverse proxy or in Docker the engine names itself oddly; nothing may leave --url.
        for nxt_host, prefix in (
            ("https://evil.example.net", "/api/v1"),
            ("http://oncall-engine:8080", "/api/v1"),
            ("http://oncall.example.com", "/api/v1"),
            ("", "/api/v1"),
            ("https://ONCALL.example.com", "/api/v1"),
        ):
            routes, everyone = self.pages(5)
            routes = {rf"/api/v1/teams/": lambda p, q, r=routes[r"/api/v1/teams/"]: _with_next(r(p, q), nxt_host, "/internal/other/prefix/teams/")}
            api = FakeApi(routes)  # asserts every request goes to https://oncall.example.com
            c, _ = client(api)
            listing = c.get_all("/teams/")
            self.assertEqual(listing.items, everyone, nxt_host)
            self.assertEqual(listing.problems, [])
            self.assertEqual(set(api.paths()), {"/api/v1/teams/"})
            self.assertEqual([q.get("page") for _p, q, _h in api.calls], [None, "2", "3"])

    def test_a_different_path_prefix_in_next_is_ignored(self):
        routes, everyone = self.pages(5, prefix="/oncall/api/v1")
        routes = {r"/oncall/api/v1/teams/": lambda p, q, r=routes[r"/oncall/api/v1/teams/"]: _with_next(r(p, q), "http://engine:8080", "/api/v1/teams/")}
        api = FakeApi(routes, host="https://x.grafana.net")
        c = Client(token=TOKEN, base_url="https://x.grafana.net/oncall", transport=api, sleep=lambda _s: None)
        self.assertEqual(c.get_all("/teams/").items, everyone)
        self.assertEqual(set(api.paths()), {"/oncall/api/v1/teams/"})

    def test_a_next_without_a_query_or_not_a_string_stops_with_a_warning(self):
        for nxt in (f"{HOST}/api/v1/teams/", 7):
            api = FakeApi({r"/api/v1/teams/": page([{"id": "a"}], nxt, count=2)})
            c, _ = client(api)
            listing = c.get_all("/teams/")
            self.assertEqual(len(api.calls), 1)
            self.assertIn("next-page link", listing.problems[0])

    def test_works_below_a_path_prefix(self):
        routes, everyone = self.pages(5, prefix="/oncall/api/v1", nxt_host="https://x.grafana.net")
        api = FakeApi(routes, host="https://x.grafana.net")
        c = Client(token=TOKEN, base_url="https://x.grafana.net/oncall", transport=api, sleep=lambda _s: None)
        self.assertEqual(c.get_all("/teams/").items, everyone)

    def test_a_loop_of_pages_stops(self):
        api = FakeApi({r"/api/v1/teams/": page([{"id": "a"}], f"{HOST}/api/v1/teams/?perpage={PAGE_SIZE}")})
        c, _ = client(api)
        listing = c.get_all("/teams/")
        self.assertEqual(len(listing.items), 1)
        self.assertIn("link back", listing.problems[0])

    def test_count_mismatch_is_reported(self):
        api = FakeApi({r"/api/v1/teams/": page([{"id": "a"}], None, count=3)})
        c, _ = client(api)
        self.assertIn("reported 3 objects but 1", c.get_all("/teams/").problems[0])

    def test_duplicates_from_shifting_pages_are_dropped(self):
        first = page([{"id": "a"}, {"id": "b"}], f"{HOST}/api/v1/teams/?page=2", count=3)
        second = page([{"id": "b"}, {"id": "c"}], None, count=3)
        api = FakeApi({r"/api/v1/teams/": lambda _p, q: second if q.get("page") == "2" else first})
        c, _ = client(api)
        listing = c.get_all("/teams/")
        self.assertEqual([i["id"] for i in listing.items], ["a", "b", "c"])
        self.assertEqual(listing.problems, [])

    def test_a_bare_array_and_a_missing_results_list(self):
        c, _ = client(FakeApi({r"/api/v1/teams/": Response(200, {}, b'[{"id": "a"}]')}))
        self.assertEqual(c.get_all("/teams/").items, [{"id": "a"}])
        c, _ = client(FakeApi({r"/api/v1/teams/": {"detail": "huh"}}))
        with self.assertRaises(OnCallError):
            c.get_all("/teams/")


class RealHttpTest(unittest.TestCase):
    """The real urllib transport against a local server."""

    @classmethod
    def setUpClass(cls):
        cls.server = FakeServer(token=TOKEN, routes={r"/api/v1/teams/": page([{"id": "t1"}]), r"/api/v1/redirect/": status(302, {"Location": "http://127.0.0.1:1/x"})}).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def test_get(self):
        c = Client(token=TOKEN, base_url=self.server.url)
        self.assertEqual(c.get("/teams/")["results"], [{"id": "t1"}])
        self.assertIn(("GET", "/api/v1/teams/"), self.server.requests)

    def test_wrong_token(self):
        c = Client(token="x" * 20, base_url=self.server.url)
        with self.assertRaises(OnCallError) as ctx:
            c.get("/teams/")
        self.assertEqual(ctx.exception.status, 401)

    def test_does_not_follow_redirects(self):
        c = Client(token=TOKEN, base_url=self.server.url)
        with self.assertRaises(OnCallError) as ctx:
            c.get("/redirect/")
        self.assertEqual(ctx.exception.status, 302)
        self.assertIn("not followed", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
