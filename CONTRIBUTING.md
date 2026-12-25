# Contributing

Thanks for helping. The tool has been tested against the example responses in OnCall's API documentation, not against a
live OnCall instance, so the most valuable contributions are reports from real instances: what came out wrong, missing
or incomplete.

## Reporting a problem

Open an issue with the tool's version (`oncall-export --version`), your OnCall version if you know it, the command you
ran (without the token), and the **warning or error text**. Never attach the export file or your token: the file holds
personal data. If a response shape surprised the tool, describe it, or paste the JSON with names, e-mails, phone numbers,
URLs and ids replaced. Security issues go through [SECURITY.md](SECURITY.md), not issues.

## Changing the code

```sh
PYTHONPATH=src:tests python3 -m unittest discover -s tests -t tests
```

- No new runtime dependencies beyond PyYAML; tests use only the standard library.
- The tool stays **read-only**: GET requests only, only to the host the user gave.
- Exported objects stay exactly as the API returns them. Add data as a new key, never rename or reshape existing
  fields; bump `export.version` if the file's structure changes incompatibly.
- Every behaviour change comes with a test. Fixtures live in `tests/fixtures/`; say where a new one comes from
  (documentation page, or an anonymised real response) in `tests/fixtures/SOURCES.md`.
- Keep the README's "What is exported / not exported" tables true.

By contributing you agree that your contribution is licensed under the MIT License of this project.
