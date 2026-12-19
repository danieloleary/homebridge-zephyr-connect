# Contributing

Thank you for improving Zephyr Connect for Homebridge. Report model compatibility
and reproduction steps using the issue forms. Keep account email, passwords,
tokens, vendor device identifiers, local addresses, and raw cloud responses out
of issues and patches. Synthetic or redacted examples are ideal.

## Local development

Use Python 3.12–3.14 with uv, Node 22.12+/24/26, and macOS or Linux. Clone the
repository and install dependencies in the checkout.

```sh
uv sync --locked
npm ci --ignore-scripts
uv run --locked ruff check zephyr_bridge tests scripts
uv run --locked ruff format --check zephyr_bridge tests scripts
uv run --locked mypy
uv run --locked pytest -q
npm run lint
npm run format:check
npm run typecheck
npm test
npm run test:integration
```

The Python fixtures use the pinned client's real capabilities and state models.
The Node tests use the Homebridge development dependency's actual HAP accessory
and characteristic classes. The integration fixture connects the adapter to the
Python worker over a disposable Unix socket. No test needs your actual account.

To check the read-only panel and Homebridge settings, install the headless Chromium build for the pinned
Playwright version and run the screenshot harness.

```sh
npx playwright install chromium --only-shell
npm run test:ui
```

The harness exercises fresh, uncertain, and unavailable readings with refresh
and recovery across phone, tablet, desktop, wide, landscape, and responsive
breakpoint viewports, plus the settings sign-in, error, confirmation and sign-out journeys. All screenshots land in `test-results/`. CI uploads them
as an artifact. README images contain only synthetic readings.

## Pull requests

- Write the smallest complete change and cover any new boundary or failure case.
- Preserve the versioned socket contract or document coordinated changes.
- For cloud-client changes, check the pinned upstream implementation and test
  readback and stale/unknown data behavior without touching a real hood.
- Include the local checks and observed results in the PR. If you have separately
  performed attended hardware testing, describe the model and confirmed behavior
  without sharing identifiable data.
- Use the formatter with `uv run --locked ruff format zephyr_bridge tests scripts` and
  `npm run format` before opening a PR.

Contributions are distributed under this project's GPL-3.0-or-later license.
