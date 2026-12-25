# Where these fixtures come from

Nobody here runs a Grafana OnCall instance, so the tests run against the example **responses** in OnCall's own API
documentation, downloaded on 2026-12-25. Two sets, because the two copies of the documentation differ:

- `appwrite/`: `docs/sources/oncall-api-reference/*.md` in https://github.com/appwrite/grafana-oncall (the open-source
  OnCall documentation; the folder was last changed in commit `576fecf6d30b21b6b5dc664b54d35103f8359004`, 2025-02-18).
- `grafana/`: the same pages as published today on grafana.com
  (https://grafana.com/docs/grafana-cloud/observe-and-act/respond-to-incidents/reference/oncall-api/<page>/).
  This copy is newer and has more fields: `phone_number`, `is_phone_number_verified` and `phone_number_status` and an
  object-shaped `slack` on users, `is_sharing_resources_to_all` on teams, `notify_oncall_shift_freq`, `enabled_reports`
  and friends on schedules, `labels`, `maintenance_*`, `security` and `acknowledge_timeout` on integrations, `schedule_filter` on
  webhooks. The tests run every whole-account check against both sets.

Each file is the example response under the heading "List ..." of the page, unchanged (re-serialised with two-space
indentation). `schedule-final-shifts.json` is the example under "Export a schedule's final shifts".

| File | Page | Heading |
|---|---|---|
| `teams-list.json` | teams | List Teams |
| `users-list.json` | users | List Users |
| `personal-notification-rules-list.json` | personal_notification_rules | List personal notification rules |
| `schedules-list.json` | schedules | List schedules |
| `schedule-final-shifts.json` | schedules | Export a schedule's final shifts |
| `on-call-shifts-list.json` | on_call_shifts | List OnCall shifts |
| `shift-swaps-list.json` | shift_swaps | List shift swap requests |
| `escalation-chains-list.json` | escalation_chains | List escalation chains |
| `escalation-policies-list.json` | escalation_policies | List escalation policies |
| `integrations-list.json` | integrations | List integrations |
| `routes-list.json` | routes | List routes |
| `webhooks-list.json` | outgoing_webhooks | List webhooks |
| `user-groups-list.json` | user_groups | List user groups |
| `slack-channels-list.json` | slack_channels | List Slack Channels |

The fake API in `tests/fake.py` serves these. It fills the documentation's `{{API_URL}}` placeholder with its own
address, filters the personal notification rules by `user_id` like the documented filter, and corrects `count` to the
number of results (see below). `tests/fake_server.py` serves the same over real HTTP.

Things the documentation leaves open or gets wrong, and how the exporter copes:

- **Paging:** every list is documented as paged with `count`, `next`, `previous`, `results`. The current documentation
  adds `page` and `perpage` (capped at 100); the older one does not mention them. The tool asks for `perpage=100`
  (older versions can ignore it) and follows `next`, using only its query and always on the URL it was given (a server behind a proxy often puts an internal host or path in the link).
- **Rate limit:** the older documentation says 300 requests per API key per 5 minutes, the current one per minute.
  The documentation names no `Retry-After`; the tool honours one if it is sent and otherwise backs off 1, 2, 4 ... 60 s.
- **Authentication:** the older documentation sends a service account token as the bare `Authorization` value plus
  `X-Grafana-URL`; the current one says `Authorization: Bearer ...`. Both are supported (`--bearer`).
- The **escalation chains** example says `"count": 2` and shows one chain. The tool reports such a mismatch as a warning;
  the fake corrects it, and a test checks the warning against the verbatim example.
- `personal_notification_rules` are documented as "user authentication only", and the list is documented with a
  `user_id` filter; the tool asks per user.
- **Overrides** have no endpoint in the documentation. `ical_url_overrides` and `enable_web_overrides` on schedules and
  the final shifts export are the only trace.
- The webhook example ids are the placeholder `{{WEBHOOK_UID}}`; kept as printed.
- Shift swaps in the list have no `shifts`; only Get does. The tool uses the list.
- `final_shifts` is documented without a trailing slash and with required `start_date` and `end_date` (at most 365 days
  apart); the tool requests it exactly like that.
