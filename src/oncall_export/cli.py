"""Command line: ``oncall-export --url URL [-o FILE] [--grafana-url URL] ...``.

Exit codes: 0 complete export written; 2 export written but incomplete (see its
``export.warnings``); 1 nothing written.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, Mapping, Sequence, TextIO

import yaml

from . import __version__
from .client import Client, OnCallError, Transport, parse_base_url, urllib_transport
from .exporter import SKIPPABLE, Exporter
from .redact import scrub

TOKEN_ENV = "ONCALL_API_TOKEN"
URL_ENV = "ONCALL_URL"
GRAFANA_URL_ENV = "ONCALL_GRAFANA_URL"

# Printable ASCII only: anything else cannot be a token and could break out of the HTTP header.
TOKEN_SHAPE = re.compile(r"[\x21-\x7e]{8,300}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def safe_text(message: str) -> str:
    """Names come from the API: strip control characters so they cannot drive the terminal."""
    return _CONTROL.sub("?", message)


class _Dumper(yaml.SafeDumper):
    def ignore_aliases(self, data: Any) -> bool:  # plain, alias-free YAML for humans
        return True


def _str_presenter(dumper: yaml.SafeDumper, data: str) -> yaml.ScalarNode:
    style = "|" if "\n" in data else None
    return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)


_Dumper.add_representer(str, _str_presenter)


def render(document: dict[str, Any], fmt: str) -> str:
    if fmt == "json":
        return json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    if document["export"]["secrets_redacted"]:
        secrets = "# Secrets (integration URLs, webhook credentials, iCal URLs, phone numbers) are replaced with [redacted].\n"
    else:
        secrets = "# This file contains SECRETS (made with --keep-secrets): integration URLs, webhook credentials, iCal URLs, phone numbers.\n"
    header = (
        "# Grafana OnCall configuration exported by oncall-export.\n"
        + secrets
        + "# Contains names, e-mail addresses and Slack ids: keep it private.\n"
    )
    return header + yaml.dump(document, Dumper=_Dumper, sort_keys=False, allow_unicode=True, default_flow_style=False, width=120)


def write_private(path: Path, text: str, force: bool) -> None:
    """Write atomically, readable only by the owner."""
    if path.exists() and not force:
        raise FileExistsError(f"{path} exists; use --force to overwrite it.")
    directory = path.parent if str(path.parent) else Path(".")
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=directory)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def read_token(args: argparse.Namespace, env: Mapping[str, str], stdin: TextIO) -> str:
    if args.token_file:
        return Path(args.token_file).read_text(encoding="utf-8").strip()
    if env.get(TOKEN_ENV, "").strip():
        return env[TOKEN_ENV].strip()
    if stdin.isatty():
        return getpass.getpass("OnCall API key or service account token: ").strip()
    return ""


def _days(text: str) -> int:
    try:
        days = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError("must be a whole number of days") from None
    if not 1 <= days <= 365:
        raise argparse.ArgumentTypeError("OnCall allows 1 to 365 days")
    return days


class _Parser(argparse.ArgumentParser):
    def parse_args(self, args=None, namespace=None):  # type: ignore[override]
        parsed, extra = self.parse_known_args(args, namespace)
        if extra:
            # argparse would print the leftovers, and one of them may be a token somebody tried to pass.
            self.error(f"unrecognized arguments (not shown). The token cannot be given on the command line: use ${TOKEN_ENV} or --token-file.")
        return parsed


def parser() -> argparse.ArgumentParser:
    p = _Parser(
        allow_abbrev=False,  # "--token SECRET" must not quietly mean "--token-file SECRET"
        prog="oncall-export",
        description="Export a Grafana OnCall OSS instance's teams, users, schedules, shifts, escalation chains, integrations, routes and webhooks to YAML or JSON. Read-only.",
        epilog=f"The token is read from --token-file, else ${TOKEN_ENV}, else asked for. It is never written to the export and cannot be given on the command line.",
    )
    p.add_argument("--url", default=None, metavar="URL", help=f"the OnCall API URL, as shown under OnCall > Settings (or ${URL_ENV}); the tool adds /api/v1/")
    p.add_argument("-o", "--output", default=None, help="output file (default: oncall-export.yaml, or .json with --format json; '-' for stdout)")
    p.add_argument("--format", choices=("yaml", "json"), default=None, help="default: from the output file's extension, else yaml")
    p.add_argument("--grafana-url", default=None, metavar="URL", help=f"the token is a Grafana service account token; send this Grafana address as X-Grafana-URL (or ${GRAFANA_URL_ENV})")
    p.add_argument("--bearer", action="store_true", help="send the service account token as 'Authorization: Bearer ...' (what the Grafana Cloud IRM documentation shows)")
    p.add_argument("--token-file", metavar="PATH", help="read the token from this file")
    p.add_argument("--skip", action="append", default=[], choices=SKIPPABLE, metavar="PART", help=f"leave out a part; repeatable: {', '.join(SKIPPABLE)}")
    p.add_argument("--final-shifts", type=_days, default=None, metavar="DAYS", help="also export who is on call for each schedule for the next DAYS days (1-365); this is where overrides show up")
    p.add_argument("--keep-secrets", action="store_true", help="do not redact integration URLs, webhook credentials, iCal URLs and phone numbers")
    p.add_argument("--allow-http", action="store_true", help="allow a plain http:// URL (the token would travel unencrypted); http://localhost needs no flag")
    p.add_argument("--force", action="store_true", help="overwrite the output file")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress on stderr")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def main(
    argv: Sequence[str] | None = None,
    *,
    env: Mapping[str, str] | None = None,
    transport: Transport = urllib_transport,
    stdin: TextIO | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    env = os.environ if env is None else env
    stdin, stdout, stderr = stdin or sys.stdin, stdout or sys.stdout, stderr or sys.stderr
    args = parser().parse_args(argv)

    fmt = args.format or ("json" if (args.output or "").endswith(".json") else "yaml")
    output = args.output or f"oncall-export.{fmt}"
    say = (lambda _m: None) if args.quiet else (lambda m: print(safe_text(m), file=stderr, flush=True))

    url = args.url or env.get(URL_ENV, "")
    if not url.strip():
        print(f"error: no OnCall URL. Use --url (the API URL from OnCall > Settings) or set {URL_ENV}.", file=stderr)
        return 1
    try:
        base_url = parse_base_url(url, args.allow_http)
    except ValueError as err:
        print(f"error: --url: {err}.", file=stderr)
        return 1

    grafana_url = args.grafana_url or env.get(GRAFANA_URL_ENV) or None
    if grafana_url:
        try:
            parse_base_url(grafana_url, allow_http=True)
        except ValueError as err:
            print(f"error: --grafana-url: {err}.", file=stderr)
            return 1
        grafana_url = grafana_url.strip()
    if args.bearer and not grafana_url:
        print("error: --bearer is for service account tokens; give the Grafana address with --grafana-url.", file=stderr)
        return 1

    try:
        token = read_token(args, env, stdin)
    except OSError as err:
        print(f"error: cannot read the token file: {err.strerror}", file=stderr)
        return 1
    if not token:
        print(f"error: no token. Set {TOKEN_ENV}, use --token-file, or run in a terminal to be asked.", file=stderr)
        return 1
    if not TOKEN_SHAPE.fullmatch(token):
        print("error: this does not look like an OnCall token (8-300 printable characters, no spaces).", file=stderr)
        return 1

    if output != "-" and Path(output).exists() and not args.force:
        print(f"error: {output} exists; use --force to overwrite it.", file=stderr)
        return 1

    client = Client(token=token, base_url=base_url, grafana_url=grafana_url, bearer=args.bearer, allow_http=args.allow_http, transport=transport)
    exporter = Exporter(client, skip=args.skip, progress=say, final_shifts_days=args.final_shifts)
    try:
        document = exporter.run(secrets_redacted=not args.keep_secrets, auth="service-account-token" if grafana_url else "api-key")
    except OnCallError as err:
        print(f"error: {safe_text(scrub(str(err), token))}", file=stderr)
        print("Nothing was written.", file=stderr)
        return 1

    # Defence in depth: the token must never end up in the file, whatever OnCall echoed.
    text = render(scrub(document, token), fmt)

    if output == "-":
        stdout.write(text)
    else:
        try:
            write_private(Path(output), text, args.force)
        except (OSError, FileExistsError) as err:
            print(f"error: cannot write {output}: {err}", file=stderr)
            return 1

    meta = document["export"]
    say("Exported " + ", ".join(f"{n} {name}" for name, n in meta["counts"].items()) + f" in {client.requests} requests to {output}.")
    if args.keep_secrets:
        say("--keep-secrets: the file contains integration URLs, webhook credentials, iCal URLs and phone numbers. Treat it like a password.")
    elif meta["redacted_secrets"]:
        say(f"Redacted {meta['redacted_secrets']} secret value(s); use --keep-secrets to keep them.")
    if meta["warnings"]:
        say(f"Incomplete: {len(meta['warnings'])} warning(s), listed under export.warnings in the file.")
        return 2
    return 0
