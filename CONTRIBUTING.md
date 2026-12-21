# Contributing

Thanks for helping out! First-time contributors are welcome.

## Pick something to work on

- Look for issues labelled [`good first issue`](https://github.com/arfin-parween/slow-leak/issues?q=is%3Aopen+label%3A%22good+first+issue%22) or [`help wanted`](https://github.com/arfin-parween/slow-leak/issues?q=is%3Aopen+label%3A%22help+wanted%22). If there are none, open one with your idea or the bug you found.
- Comment on the issue before you start, so two people don't do the same work.
- For anything bigger than a small fix, wait for an answer before you write the code.

## Set up

You need Python 3.8 or newer. On Windows, use Git Bash for the commands below. If `python3` isn't found, use `python`, or the other way round. There's nothing to install. Fork the repo on GitHub, then:

```bash
git clone https://github.com/<your-username>/slow-leak
cd slow-leak
git switch -c my-change
```

## Check your change

The example has a broken version and a fixed one. Run the check on both, each time from the top folder of the repo.

The broken version:

```bash
cd examples/api/before
python3 ../../../scripts/leakcheck.py --serve "python3 app.py --port {port}" \
  --request "GET /report?user=u{i}&days=30" \
  --request 'POST /events {"user": "u{i}", "type": "view", "sku": "SKU-0042"}' \
  --request 'POST /cart {"cart": "c{i%200}", "items": ["SKU-0001", "SKU-0042", "SKU-0107"]}' \
  -n 6000 --trace
```

You should see `LEAKING`, at about 2.8 KB per request.

The fixed version:

```bash
cd examples/api/after
python3 ../../../scripts/leakcheck.py --serve "python3 app.py --port {port}" \
  --request "GET /report?user=u{i}&days=30" \
  --request 'POST /events {"user": "u{i}", "type": "view", "sku": "SKU-0042"}' \
  --request 'POST /cart {"cart": "c{i%200}", "items": ["SKU-0001", "SKU-0042", "SKU-0107"]}' \
  -n 6000 --trace
```

You should see `FLAT: memory stayed within 5.0 MB of where it started`.

Then run `git status` to confirm that only the files you meant to change have changed.

## Open a pull request

- Keep each PR to one fix or feature.
- Write `Fixes #<issue number>` in the description if it closes an issue.
- Say what you changed and paste the last lines of both checks.
- If you change an option or the output, update `SKILL.md` and `README.md` too.

## Guidelines

- Judge growth between rounds, not one number: memory differs between computers.
- The scripts use only what comes with Python. Please don't add dependencies.
- Keep it working on Windows, macOS and Linux.

## Where things are

| Path | What it is |
|---|---|
| `SKILL.md` | The instructions Claude follows |
| `scripts/leakcheck.py` | Sends thousands of requests and watches the memory |
| `scripts/_leaktrace.py` | Runs inside the server and finds what keeps growing |
| `references/` | Details Claude reads when it needs them |
| `examples/api` | The demo from the README |
| `evals/` | Test cases for the skill itself |
