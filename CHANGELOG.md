# Changelog

## 0.2.1 (2026-12-19)

- Add guided Homebridge Config UI X account sign-in, hood discovery and
  confirmation, private renewable sessions, reconnect, and sign-out.
- Prepare the managed worker from Settings with hash-locked Python packages and
  verified portable Python fallback. Retire terminal account authorization.
- Keep manual controls disabled on a new session until explicitly enabled for
  that session. Keep setup and refresh mutually exclusive.
- Preserve the `ZephyrConnect` platform alias, accessory UUID, service subtypes,
  identifier-free snapshots, and MCP tools. Support existing private sockets for
  advanced integrations.
- Bound command admission within the HAP deadline, coordinate control ownership
  per hood, retain the command interlock until a correlated receipt, and require
  a specific pending command and fresh affected-field readback for recovery.
- Extend fixture, packaged-install, privacy, and responsive Settings checks.

Authenticated hardware and Apple Home acceptance remain pending commissioning.

## 0.1.0 (2026-12-18)

- Initial O'Leary Good commissioning build for Homebridge 2.5.1+.
- Private, renewable account binding through the pinned pyzephyrconnect client.
- Discrete fan and light controls, delay-off, and read-only filter maintenance.
- Versioned local socket and sanitized state export, with an on-disk barrier for
  uncertain commands and fresh readback after every admitted write.
- CLI, stdio MCP tools, Claude examples, and a loopback read-only status panel.
- Offline worker, wire, HAP, MCP, cross-process, and responsive UI fixtures.
