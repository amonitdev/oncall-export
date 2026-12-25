"""Keep secrets out of the export file.

"Secret" here means anything that lets a reader of the file send alerts into OnCall or
make OnCall call out, plus phone numbers:

- integration ``link`` (the URL alerts are posted to, with its token) and ``inbound_email``
- webhook ``url``, ``headers``, ``authorization_header``, ``username``, ``password``
- schedule iCal URLs (``ical_url_primary``, ``ical_url_overrides``), which often carry a calendar token
- user ``phone_number``
- anything else whose field name says token, secret, password, api key ... (also in fields
  the documentation does not list)

Empty values (null, "", [], {}) are left alone, so the file still shows that, say, a webhook
has no password. Everything else is replaced with ``[redacted]``.
"""

from __future__ import annotations

import re
from typing import Any

REDACTED = "[redacted]"

# Field names that are secret in a given section, whatever they hold.
KNOWN: dict[str, frozenset[str]] = {
    "integrations": frozenset({"link", "inbound_email", "security"}),
    "schedules": frozenset({"ical_url_primary", "ical_url_overrides"}),
    "webhooks": frozenset({"url", "headers", "authorization_header", "username", "password"}),
    "users": frozenset({"phone_number"}),
}

# Field names that look like a credential anywhere in the file (scalar values only).
SECRET_KEY = re.compile(
    r"(api_?key|token|secret|passw(or)?d|private_?key|credential|authorization|bearer|ical_?url|webhook_?url|inbound_?email|signing_?key)",
    re.IGNORECASE,
)
PHONE_KEY = re.compile(r"(phone|phone_?number|mobile|mobile_?number|telephone)", re.IGNORECASE)


def _empty(value: Any) -> bool:
    return value is None or value == "" or value == [] or value == {} or isinstance(value, bool)


def redact_secrets(section: str, value: Any, _known: frozenset[str] | None = None) -> int:
    """Replace secrets in ``value`` (an object, or a list of them) in place; return how many."""
    known = KNOWN.get(section, frozenset()) if _known is None else _known
    count = 0
    if isinstance(value, dict):
        for key in list(value):
            item = value[key]
            if _empty(item):
                continue
            if isinstance(key, str) and (key in known or _looks_secret(key, item)):
                value[key] = REDACTED
                count += 1
            else:
                count += redact_secrets(section, item, known)
    elif isinstance(value, list):
        for item in value:
            count += redact_secrets(section, item, known)
    return count


def _looks_secret(key: str, item: Any) -> bool:
    if not isinstance(item, (str, int)):  # dicts and lists are searched, not replaced
        return False
    return bool(SECRET_KEY.search(key) or PHONE_KEY.fullmatch(key))


def scrub(value: Any, secret: str) -> Any:
    """Return ``value`` with every occurrence of ``secret`` in strings replaced.

    A string shorter than 16 characters is not a token OnCall or Grafana would issue, and
    replacing it everywhere would only mangle the export.
    """
    if len(secret) < 16:
        return value
    if isinstance(value, str):
        return value.replace(secret, REDACTED)
    if isinstance(value, dict):
        return {k: scrub(v, secret) for k, v in value.items()}
    if isinstance(value, list):
        return [scrub(v, secret) for v in value]
    return value
