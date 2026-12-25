"""A small read-only client for the Grafana OnCall HTTP API (``/api/v1``).

Only GET requests, only to the host the user named, never following redirects.
Lists are paged: the ``next`` link of a page is followed only when it points at the
same host name the user gave, and the request always goes to the user's own origin
(scheme, host, port), so a ``next`` that says ``http://`` or an internal name can
never send the token somewhere else or downgrade it to plain HTTP.

Retries: on HTTP 429, HTTP 5xx and connection errors the client waits (``Retry-After``
if the server sends one, else 1, 2, 4 ... up to 60 seconds) and tries again. OnCall
documents 300 requests per API key in a 1 to 5 minute window, so about five minutes of
patience are built in.
"""

from __future__ import annotations

import ipaddress
import json
import random
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from . import __version__

API_PREFIX = "/api/v1"
PAGE_SIZE = 100  # ``perpage`` is documented as capped at 100; older versions ignore it
MAX_PAGES = 10_000
MAX_BODY_BYTES = 50_000_000
MAX_WAIT = 60.0
MAX_RETRY_AFTER = 300.0
MAX_NETWORK_RETRIES = 3  # no connection at all is far more often a wrong URL than a blip
USER_AGENT = f"oncall-export/{__version__}"


@dataclass
class Response:
    status: int
    headers: Mapping[str, str]
    body: bytes


# (method, url, headers, timeout) -> Response; raises OSError on connection failure.
Transport = Callable[[str, str, Mapping[str, str], float], Response]


class OnCallError(Exception):
    """A request failed. The message never contains the token.

    ``exhausted`` means every retry was used up (rate limiting, server errors or no
    connection): then the instance is not usable right now and the export stops.
    """

    def __init__(self, message: str, status: int | None = None, path: str | None = None, exhausted: bool = False):
        super().__init__(message)
        self.status = status
        self.path = path
        self.exhausted = exhausted

    @property
    def fatal(self) -> bool:
        """Errors that make every further request pointless."""
        return self.exhausted or self.status == 401


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: D401
        return None  # a 3xx comes back as an HTTPError and is reported, never followed


def urllib_transport(method: str, url: str, headers: Mapping[str, str], timeout: float) -> Response:
    if method != "GET":  # the tool reads, it never writes
        raise ValueError(f"only GET requests are allowed, not {method}")
    opener = urllib.request.build_opener(_NoRedirect())
    request = urllib.request.Request(url, headers=dict(headers), method="GET")
    try:
        with opener.open(request, timeout=timeout) as resp:
            body = resp.read(MAX_BODY_BYTES + 1)
            return Response(resp.status, {k.lower(): v for k, v in resp.headers.items()}, body)
    except urllib.error.HTTPError as err:
        with err:
            body = err.read(MAX_BODY_BYTES + 1) if err.fp else b""
            return Response(err.code, {k.lower(): v for k, v in (err.headers or {}).items()}, body)


def _is_loopback(hostname: str) -> bool:
    if hostname == "localhost":
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def parse_base_url(url: str, allow_http: bool = False) -> str:
    """Check and normalise the OnCall API URL the user gave. Raises ValueError."""
    url = url.strip()
    if any(ord(c) < 0x21 or ord(c) > 0x7E for c in url):
        raise ValueError("the URL must be plain ASCII without spaces (write internationalised host names as xn--...)")
    try:
        parts = urllib.parse.urlsplit(url)
        hostname, _port = parts.hostname, parts.port
    except ValueError:
        raise ValueError("this is not a valid URL") from None
    if parts.scheme not in ("http", "https") or not hostname:
        raise ValueError("the URL must start with https:// and name the OnCall host, e.g. https://oncall.example.com")
    if parts.username is not None or parts.password is not None:
        raise ValueError("the URL must not contain a user name or password")
    if parts.query or parts.fragment:
        raise ValueError("the URL must not contain a query or a fragment")
    if parts.scheme == "http" and not allow_http and not _is_loopback(hostname):
        raise ValueError("plain http:// would send the token unencrypted; use https://, or --allow-http if you know the network is trusted")
    path = parts.path.rstrip("/")
    if path.endswith(API_PREFIX):
        path = path[: -len(API_PREFIX)]
    return f"{parts.scheme}://{parts.netloc}{path}"


@dataclass
class Listing:
    items: list[Any]
    problems: list[str] = field(default_factory=list)  # why the list may be incomplete


@dataclass
class Client:
    token: str = field(repr=False)
    base_url: str = ""
    grafana_url: str | None = None  # set: the token is a Grafana service account token
    bearer: bool = False  # send "Authorization: Bearer <token>" (Grafana Cloud IRM) instead of the bare token
    allow_http: bool = False
    transport: Transport = urllib_transport
    sleep: Callable[[float], None] = time.sleep
    max_retries: int = 10
    timeout: float = 30.0
    requests: int = 0

    def __post_init__(self) -> None:
        self.base_url = parse_base_url(self.base_url, self.allow_http)
        parts = urllib.parse.urlsplit(self.base_url)
        self._origin = f"{parts.scheme}://{parts.netloc}"
        self._hostname = parts.hostname or ""
        self._base_path = parts.path
        self._api_root = self._base_path + API_PREFIX + "/"

    # -- requests ----------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self.token}" if self.bearer else self.token,
            "Accept": "application/json",
            "User-Agent": USER_AGENT,
        }
        if self.grafana_url:
            headers["X-Grafana-URL"] = self.grafana_url
        return headers

    def _url(self, path: str, params: Mapping[str, Any] | None) -> str:
        url = self._origin + self._base_path + API_PREFIX + path
        return url + ("?" + urllib.parse.urlencode(params) if params else "")

    def get(self, path: str, params: Mapping[str, Any] | None = None) -> Any:
        """GET ``path`` (e.g. ``/teams/``, below ``/api/v1``) and return the decoded JSON."""
        return self._get_url(self._url(path, params), path)

    def _get_url(self, url: str, path: str) -> Any:
        headers = self._headers()
        attempt = 0
        while True:
            self.requests += 1
            retry_after: float | None = None
            try:
                response = self.transport("GET", url, headers, self.timeout)
            except OSError as err:
                failure = f"Could not reach OnCall for {path}: {type(err).__name__}"
                response = None
            else:
                failure = ""
                if response.status == 429 or response.status >= 500:
                    retry_after = _retry_after(response.headers.get("retry-after"))
                    what = "rate limiting requests (HTTP 429)" if response.status == 429 else f"answering HTTP {response.status}"
                    failure = f"OnCall kept {what} for {path} after {self.max_retries} retries. Try again later."
            if failure:
                limit = min(self.max_retries, MAX_NETWORK_RETRIES) if response is None else self.max_retries
                if attempt >= limit:
                    status = response.status if response is not None else None
                    raise OnCallError(failure, status, path, exhausted=True)
                attempt += 1
                self.sleep(retry_after if retry_after is not None else min(MAX_WAIT, 2.0 ** (attempt - 1)) * random.uniform(1.0, 1.25))
                continue

            assert response is not None
            if response.status != 200:
                raise OnCallError(self._explain(response, path), response.status, path)
            if len(response.body) > MAX_BODY_BYTES:
                raise OnCallError(f"OnCall sent more than {MAX_BODY_BYTES} bytes for {path}.", 200, path)
            try:
                body = json.loads(response.body)
            except (ValueError, RecursionError):
                raise OnCallError(
                    f"OnCall answered {path} with something that is not JSON. Is --url the OnCall API URL, not the Grafana or web UI address?",
                    200,
                    path,
                ) from None
            if not isinstance(body, (dict, list)):
                raise OnCallError(f"OnCall answered {path} with unexpected JSON.", 200, path)
            return body

    # -- paged lists -------------------------------------------------------------------

    def get_all(self, path: str, params: Mapping[str, Any] | None = None) -> Listing:
        """Every object of a paged list, following ``next`` on the user's host only."""
        url = self._url(path, {**(params or {}), "perpage": PAGE_SIZE})
        listing = Listing([])
        seen_urls: set[str] = set()
        seen_ids: set[str] = set()
        total: int | None = None
        for _ in range(MAX_PAGES):
            if url in seen_urls:
                listing.problems.append("the pages of this list link back to one already read; stopped there.")
                break
            seen_urls.add(url)
            body = self._get_url(url, path)
            if isinstance(body, list):  # tolerated: a plain, unpaged array
                page, nxt = body, None
            else:
                page, nxt = body.get("results"), body.get("next")
                if not isinstance(page, list):
                    raise OnCallError(f"OnCall answered {path} without a results list.", 200, path)
                if total is None and isinstance(body.get("count"), int) and not isinstance(body.get("count"), bool):
                    total = body["count"]
            for item in page:
                ident = item.get("id") if isinstance(item, dict) else None
                if isinstance(ident, str):
                    if ident in seen_ids:
                        continue  # a page boundary moved while we were reading
                    seen_ids.add(ident)
                listing.items.append(item)
            if not nxt:
                break
            url_or_none = self._follow(nxt, listing.problems)
            if url_or_none is None:
                break
            url = url_or_none
        else:
            listing.problems.append(f"stopped after {MAX_PAGES} pages.")
        if total is not None and total != len(listing.items) and not listing.problems:
            listing.problems.append(f"OnCall reported {total} objects but {len(listing.items)} were read (changed during the export?).")
        return listing

    def _follow(self, nxt: Any, problems: list[str]) -> str | None:
        """The URL to request for a ``next`` link, or None (with the reason in ``problems``)."""
        if not isinstance(nxt, str):
            problems.append("the next-page link is not a string; the list may be incomplete.")
            return None
        try:
            parts = urllib.parse.urlsplit(nxt)
            hostname = parts.hostname
        except ValueError:
            problems.append("the next-page link is not a valid URL; the list may be incomplete.")
            return None
        if hostname is not None and hostname != self._hostname:
            problems.append(
                f"the next-page link points to a different host ({_safe(hostname)}), which is not followed; the list is incomplete. "
                "Use the address OnCall gives out its links under as --url."
            )
            return None
        if not parts.path.startswith(self._api_root):
            problems.append("the next-page link does not point into the OnCall API of --url; the list may be incomplete.")
            return None
        return self._origin + parts.path + ("?" + parts.query if parts.query else "")

    # -- errors ------------------------------------------------------------------------

    def _explain(self, response: Response, path: str) -> str:
        status = response.status
        if status == 401:
            hint = "Check the token and that --url is the OnCall API URL (OnCall > Settings)."
            if self.grafana_url:
                hint += " For a service account token the Grafana URL (--grafana-url) must be the Grafana address; Grafana Cloud IRM also wants --bearer."
            return f"OnCall did not accept the token (HTTP 401). {hint}"
        if status == 403:
            return f"The token may not read {path} (HTTP 403): its user or service account lacks the read permission for it."
        if status == 404:
            return f"OnCall has no {path} (HTTP 404); this version of OnCall may not have it."
        if 300 <= status < 400:
            return f"OnCall redirected {path} (HTTP {status}); redirects are not followed. Use the final address as --url."
        detail = ""
        try:
            parsed = json.loads(response.body)
            message = parsed.get("detail") or parsed.get("message") if isinstance(parsed, dict) else None
            if isinstance(message, str):
                detail = f": {message[:200]}"
        except (ValueError, RecursionError):
            pass
        return f"OnCall refused {path} (HTTP {status}){detail}."


def _retry_after(value: str | None) -> float | None:
    if value is None:
        return None
    try:
        seconds = float(value.strip())
    except ValueError:
        return None  # an HTTP date: fall back to the exponential wait
    return min(MAX_RETRY_AFTER, max(0.0, seconds)) if seconds == seconds else None


def _safe(text: str) -> str:
    return "".join(c if " " < c < "\x7f" else "?" for c in text)[:100]
