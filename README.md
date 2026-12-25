# oncall-export

Grafana OnCall OSS is archived. `oncall-export` reads your instance's configuration through the OnCall HTTP API
and saves it to one readable YAML (or JSON) file: teams, users, schedules, on-call shifts, shift swaps, escalation
chains and their steps, integrations and their routes, each user's personal notification rules, outgoing
webhooks, user groups and Slack channels.

Use it as a backup, as a record of how on-call worked, or as the input for moving to another tool. The file keeps
OnCall's own field names and values, so anything that knows the OnCall API can read it.

It only reads. It sends GET requests and nothing else, and changes nothing in OnCall.

> **Self-hosted OnCall up to 1.16.11 has CVE-2026-63087.** What it means and what to do:
> [our write-up](https://www.amonit.dev/blog/grafana-oncall-oss-archived/#security-cve-2026-63087-and-what-to-do-about-it).
> Appwrite maintains [a fork](https://github.com/appwrite/grafana-oncall) whose release notes say
> [v1.24.4](https://github.com/appwrite/grafana-oncall/releases/tag/v1.24.4) fixed it. We haven't tested the fork.

Made by the [Amonit](https://www.amonit.dev) team, free under the MIT license. Not affiliated with Grafana Labs.
Grafana is a trademark of Grafana Labs.

**Status: tested against the example responses in OnCall's API documentation, not yet against a live OnCall
instance.** We have none. Reports from real instances are welcome, see [Reporting a problem](CONTRIBUTING.md).

## Install

Python 3.10 or newer.

```sh
pipx install git+https://github.com/amonitdev/oncall-export
```

or, from a checkout: `pip install .`, or without installing: `PYTHONPATH=src python3 -m oncall_export`.

## Get the API URL and a token

You need two things: the **API URL** of your OnCall and a **token** that may read it.

**API URL.** The address under which OnCall's API answers, as shown on the OnCall **Settings** page (the docs
call it the OnCall application endpoint). The tool adds `/api/v1/...` itself. Examples: `https://oncall.example.com`
for a self-hosted engine, or the endpoint under *IRM > Settings > Admin & API* on Grafana Cloud.

**Token**, either one:

- **OnCall API key** (self-hosted default): on the OnCall **Settings** page, create an API key. A key acts as the user
  who created it, so create it as an admin. A user with fewer rights gets "403" for some resources, which the tool
  reports and skips.
- **Grafana service account token**: also send `--grafana-url https://your-grafana.example.com` (it goes out as the
  `X-Grafana-URL` header). The account needs read access to OnCall: the permissions
  `grafana-oncall-app.user-settings:read`, `schedules:read`, `escalation-chains:read`, `integrations:read`,
  `outgoing-webhooks:read` and `chatops:read`. OnCall's documentation says personal notification rules are for
  user authentication only, so with a service account token they are probably reported as unreadable.
  The OnCall OSS documentation sends the bare token in `Authorization`; Grafana's current IRM documentation shows
  `Authorization: Bearer ...`. The default is the bare token; add `--bearer` if you get a 401 on Grafana Cloud.

When the export is done, delete the key or token.

## Run

```sh
oncall-export --url https://oncall.example.com     # asks for the token (not echoed), writes oncall-export.yaml
oncall-export --url https://oncall.example.com -o backup.json                        # JSON instead of YAML
oncall-export --url https://oncall.example.com --grafana-url https://grafana.example.com   # service account token
```

For scripts, pass the token in the environment without typing it into the command line (`read -rs` does not echo
it and keeps it out of shell history), or with `--token-file`:

```sh
read -rs ONCALL_API_TOKEN && export ONCALL_API_TOKEN
export ONCALL_URL=https://oncall.example.com
oncall-export -q
```

| Option | |
|---|---|
| `--url URL` | the OnCall API URL (or `$ONCALL_URL`) |
| `-o, --output FILE` | where to write; `-` for stdout. Default `oncall-export.yaml` |
| `--format yaml\|json` | default: from the file extension |
| `--grafana-url URL` | the token is a Grafana service account token; sent as `X-Grafana-URL` (or `$ONCALL_GRAFANA_URL`) |
| `--bearer` | send a service account token as `Authorization: Bearer ...` |
| `--token-file PATH` | read the token from a file |
| `--skip PART` | leave out a part; repeatable. Parts: `teams`, `users`, `schedules`, `on-call-shifts`, `shift-swaps`, `escalation-chains`, `integrations`, `webhooks`, `user-groups`, `slack-channels`, `personal-notification-rules`, `escalation-policies`, `routes` |
| `--final-shifts DAYS` | also save who is on call per schedule for the next 1 to 365 days, overrides applied (see below) |
| `--keep-secrets` | do not redact secrets (see below) |
| `--allow-http` | allow a plain `http://` URL. `http://localhost` needs no flag |
| `--force` | overwrite an existing output file |
| `-q, --quiet` | no progress messages |

There is deliberately no option that takes the token itself: it would end up in your shell history and in the
process list. If your instance uses an internal certificate authority, point `SSL_CERT_FILE` at its certificate;
there is no option to switch certificate checks off.

Exit codes: `0` a complete export was written, `2` an export was written but something could not be read (listed under
`export.warnings` in the file, and the resource names under `export.failed`), `1` nothing was written.

## What is exported

| Section | From | Notes |
|---|---|---|
| `teams` | `/teams/` | |
| `users` | `/users/` | e-mail, role, time zone, teams, Slack ids; phone number redacted |
| `users[].personal_notification_rules` | `/personal_notification_rules/?user_id=` | the user's own notification steps, normal and important |
| `schedules` | `/schedules/` | type, time zone, Slack settings, who is on call now; iCal URLs redacted |
| `schedules[].final_shifts` | `/schedules/<id>/final_shifts` | only with `--final-shifts` |
| `on_call_shifts` | `/on_call_shifts/` | the shifts that schedules of type `calendar` list by id |
| `shift_swaps` | `/shift_swaps/` | all requests, open and taken |
| `escalation_chains` | `/escalation_chains/` | |
| `escalation_chains[].escalation_policies` | `/escalation_policies/` | the steps of the chain, in `position` order |
| `integrations` | `/integrations/` | type, team, templates, default route; URL and inbound e-mail redacted |
| `integrations[].routes` | `/routes/` | routing regex or template, escalation chain, Slack channel, in `position` order |
| `webhooks` | `/webhooks/` | outgoing webhooks; URL and credentials redacted |
| `user_groups` | `/user_groups/` | |
| `slack_channels` | `/slack_channels/` | |

Every object is exactly what the API returns. The tool adds only the nested lists above, plus an `export` block at the
top. A sample made from the documentation's example responses is in
[`examples/oncall-export.sample.yaml`](examples/oncall-export.sample.yaml):

```yaml
export:
  format: oncall-export
  version: 1
  tool: oncall-export 0.1.0
  exported_at: '2026-12-25T22:59:40Z'
  api: https://oncall.example.com
  auth: api-key          # or service-account-token
  complete: true         # false if anything could not be read
  skipped: []
  failed: []
  counts: {teams: 3, users: 42, schedules: 7, ...}
  secrets_redacted: true
  redacted_secrets: 31
  warnings: []
teams:
- id: TI73TDU19W48J
  name: my test team
  ...
```

## What is not exported

- **Alert groups, alerts, resolution notes and webhook delivery logs.** That is a different and much larger job;
  save what you need from it separately.
- **Overrides as objects.** The documented API has no endpoint that lists them. Their effect shows in
  `--final-shifts` (who is actually on call, overrides applied, for up to a year ahead), and a schedule's iCal overrides
  calendar is the `ical_url_overrides` field, which is redacted by default.
- Organizations, the current, previous and next on-call lookups, and anything on the Grafana side (alert rules, contact
  points, dashboards, the Grafana users and teams themselves).
- Details that only a single-object request would add: the list responses are used, which the documentation shows
  with the same fields. Shift swaps from the list have no `shifts` details.

## Secrets

By default the file contains nothing that lets someone else send alerts into your OnCall or make it call out. These are
replaced with `[redacted]` (empty values stay empty, so you can still see that, say, a webhook has no password):

- integration `link` (the URL alerts are posted to, with its token) and `inbound_email`, and a non-empty `security`
- webhook `url`, `headers`, `authorization_header`, `username`, `password`
- schedule `ical_url_primary` and `ical_url_overrides`
- user `phone_number`
- any other field whose name says token, secret, password, API key and the like

Not redacted: webhook `data` and `trigger_template` and the integration templates. They are the point of a
backup, but if you put a credential into a template, remove it before sharing the file.

`--keep-secrets` keeps everything, for a backup you will store like a password. The file then says so in its first lines.
The token you used to run the export is never written to the file, either way.

## Rate limits, paging and safety

- Requests are sent one at a time. OnCall allows 300 API requests per key per minute (current documentation) or
  per five minutes (older documentation); on HTTP 429 and on server errors the tool waits (`Retry-After` if sent,
  else 1, 2, 4 ... 60 seconds) and tries again, for about five minutes, before giving up. A small instance needs
  about 15 requests plus one per user (for notification rules) and one per schedule with `--final-shifts`. If nothing
  answers at all, it gives up after three retries.
- Lists are read page by page, 100 objects per page, following the `next` link. Only the page number in the link is
  used; its host, scheme and path are ignored, because behind a reverse proxy or in Docker the engine often names
  itself wrongly. Every request goes to your own `--url`, so the token cannot be sent anywhere else. A link that is
  missing, has no page number or leads back to a page already read cuts the list short, and the export says so
  instead of dropping data quietly.
- The token is sent only to the host you gave, over HTTPS (plain HTTP only for localhost or with `--allow-http`).
  Redirects are never followed. The token is never written to the file or shown in error messages.
- The file holds names, e-mail addresses and Slack ids. It is created readable only by you (`0600`); keep it
  somewhere private.
- A resource the token may not read (403) or that your version of OnCall does not have (404) is reported and skipped;
  the rest is exported and the exit code is `2`.

## How to use the file

It is plain YAML (or JSON), so any tool will read it:

```sh
yq '.schedules[] | .name + "  " + .type' oncall-export.yaml                 # list the schedules
yq '.escalation_chains[] | .name, (.escalation_policies[] | "  " + .type)' oncall-export.yaml
yq '.integrations[] | .name + "  " + .type + "  " + (.routes | length | tostring) + " routes"' oncall-export.yaml
```

- **Backup / record:** keep it with your other infrastructure records (it is private, see above). The ids are
  OnCall's own, so the file also tells you what each `escalation_chain_id` or `persons_to_notify` refers to.
- **Moving to another tool:** the field names are those of OnCall's API, so a script or a migration helper that knows
  that API can work from the file instead of from a running instance. `export.complete` tells you whether the file
  is the whole picture.

## Development

```sh
PYTHONPATH=src:tests python3 -m unittest discover -s tests -t tests
```

No dependencies besides PyYAML; the tests use only the standard library. To try the tool by hand, `tests/fake_server.py`
serves the documentation's example responses on localhost (see its docstring).

## License

MIT
