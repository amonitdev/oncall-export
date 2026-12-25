# Security policy

`oncall-export` handles an OnCall API key or service account token and writes a file full of personal data (names,
e-mail addresses, Slack ids, and with `--keep-secrets` also integration URLs and phone numbers). We take reports about
either seriously.

## Reporting a vulnerability

Please **do not open a public issue**. Report it privately through GitHub:
**Security → Report a vulnerability** on this repository (private vulnerability reporting).

Include what you found, how to reproduce it, and what an attacker could gain. Please do not include a real token or a
real export file; a made-up one is enough.

We aim to acknowledge a report within 3 working days and to ship a fix, or explain why we won't, within 30 days.
We are happy to credit you in the release notes.

## Supported versions

Only the latest release gets fixes.

## What we consider in scope

- The token reaching anything other than the host given as `--url` (or the `X-Grafana-URL` header's value, which is
  only sent as a header to that host), a downgrade to plain HTTP without `--allow-http`, or the token ending up in the
  output file, in error messages, or in logs. This includes a `next` link in a response steering a request elsewhere;
  only its query is used.
- Anything but a GET request being sent.
- Secrets from OnCall (integration URLs, webhook credentials, iCal URLs, phone numbers) ending up in the output file
  although `--keep-secrets` was not given.
- The output file being created readable by other users.
- A malicious or compromised API response causing anything beyond a failed export (code execution, writing outside
  the chosen output file, terminal escape injection, a request made on the strength of a link in a response).

## Handling the export file

The file is created with mode `0600`. Store it like any other credential-adjacent backup, don't attach it to issues,
and delete the OnCall API key or service account token once the export is done.
