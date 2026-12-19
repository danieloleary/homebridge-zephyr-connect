# Zephyr Connect for Homebridge

This is an O'Leary Good open-source project. Keep Homebridge, the Python worker,
and agent clients aligned around the versioned local socket contract.

## Work locally

- Install development dependencies with `uv sync --locked` and
  `npm ci --ignore-scripts` using Node 22.12+, 24, or 26.
- Python checks: `uv run --locked ruff check zephyr_bridge tests scripts`,
  `uv run --locked ruff format --check zephyr_bridge tests scripts`,
  `uv run --locked mypy`, and `uv run --locked pytest -q`.
- TypeScript checks: `npm run typecheck`, `npm run lint`,
  `npm run format:check`, `npm test`.
- Run the cross-process fixture with `npm run test:integration` after both
  environments are installed and `npm run build` has completed.
- UI checks: `npx playwright install chromium --only-shell` and `npm run test:ui`.
  The fixture panel captures each supported viewport in online, uncertain, and
  unavailable states. Inspect affected screenshots and keep README images
  representative. The harness uses the offline demo and an isolated browser.
- Build artifacts with `npm pack` and `uv build` in the checkout or a temporary
  output directory. Never install into a running Homebridge or commission a hood
  during development or CI.

## Boundaries

- `zephyr_bridge/vendor.py` owns the pinned unofficial cloud client's identity,
  auth, and report mapping. Preserve raw-field absence, sanitized output, and
  refresh-only authentication. No account auth or vendor calls in fixtures.
- `zephyr_bridge/service.py` owns admission, serialization, persistent uncertain
  command state, and post-write cloud readback. Only a requested allowlisted
  operation may call a hardware setter. Never retry a write automatically.
- `zephyr_bridge/protocol.py` and `src/protocol.ts` own the local wire contract.
  Change both sides, the API reference, and contract tests together.
- `src/platform.ts` maps observed capabilities to real Homebridge HAP services.
  Its refresh path performs status reads only. Stale, offline, null, and
  unconfirmed values fail closed. Preserve cached accessory identity.
- `zephyr_bridge/mcp_server.py` offers stdio tools with explicit confirmation.
  Authorization and hardware admission remain with the single worker.
- The dashboard is local and read-only. Keep browser assets independent of account
  state, and use the demo for all screenshots.

Keep account email, password, tokens, MAC, serial, thing name, local addresses,
raw vendor payloads, and private runtime files out of source, logs, screenshots,
issues, and commits. Tests must use synthetic data and isolated directories.
Do not publish, release, install live services, or send device commands without
specific maintainer authorization. Report offline fixture proof separately from
hardware commissioning.
