# Zephyr Connect for Homebridge

<img src="docs/icon.png" width="104" height="104" alt="A smiling range hood with warm lights and teal airflow" align="right" />

[![CI](https://github.com/danieloleary/homebridge-zephyr-connect/actions/workflows/ci.yml/badge.svg)](https://github.com/danieloleary/homebridge-zephyr-connect/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-green)](LICENSE)

Bring a Zephyr Connect Wi-Fi range hood into Apple Home through Homebridge. See
its state from a local status panel, a terminal, or an MCP-capable assistant.

An [O’Leary Good](https://olearygood.com/) project. We build community software
for our own needs first, then make it genuinely useful for others.

![Desktop local status panel using synthetic hood readings](docs/screenshots/desktop.png)

The screenshot shows the included offline demo, with a synthetic hood and control
disabled. The same status panel can read the local worker when you commission a
hood. [Mobile example](docs/screenshots/mobile.png) · [Uncertain command example](docs/screenshots/uncertain.png) · [Unavailable mobile example](docs/screenshots/unavailable-mobile.png)

## What you get

- A Homebridge fan, dimmable cooktop light, five-minute delay-off switch, and
  read-only filter maintenance services when the hood reports those capabilities.
- A private worker that owns the Zephyr account session and reconciles reported
  cloud state. Homebridge uses a local Unix socket to communicate with it.
- A terminal client, documented local JSON API, and stdio Model Context Protocol
  (MCP) server for agents, including Claude.
- A read-only status panel showing availability, timestamp, levels, timer, and
  estimated filter life.

**Release 0.1.0 is a commissioning build.** Offline integration and UI tests use
synthetic hood state and actual Homebridge HAP classes. Authenticated operation,
physical actuation, and Apple Home pairing still need an attended hardware test.

## Five-minute offline tryout

You need Git, [uv](https://docs.astral.sh/uv/getting-started/installation/), and
Python 3.12–3.14 on macOS or Linux. Run these commands from a terminal. The demo
uses no Zephyr account or hardware.

```sh
git clone https://github.com/danieloleary/homebridge-zephyr-connect.git
cd homebridge-zephyr-connect
uv sync --locked --no-dev
.venv/bin/zephyr dashboard --demo
```

Open `http://127.0.0.1:8765/` in your browser. Click **Refresh status** to see the
local response. Press Ctrl+C in the terminal to stop the panel.

## Install and commission a hood

The [one-page commissioning guide](docs/commissioning.md) walks through account
authorization, a fresh first read, the Homebridge tarball and child bridge, and an
attended first light command. You need a hood already paired to the Zephyr
Connect app, Homebridge 2.5.1 or later in the 2.x line, and a supported Node.js
22.12+, 24, or 26 runtime. Keep the worker and Homebridge under the same OS user.

Start the worker in read-only mode. Its `--allow-control` flag is required for
explicit commands through any client. A fresh online read, capability-range
validation, and cloud readback gate every admitted write. A lost or unconfirmed
write requires a new explicit read before further writes. The worker saves that
barrier across restarts and retires the MQTT session on uncertainty. Filter resets, pairing, installer configuration, and
unmapped settings are outside the command surface.

The Homebridge plugin installs from the tarball built in this repository. The
Python worker is installed in its own project virtual environment. The plugin
configuration contains an absolute Unix socket path and an enabled flag. Account
credentials and renewable session data stay in the private runtime directory.
See the [configuration example](examples/homebridge-platform.json).

## Claude and other MCP agents

Start the worker first. Run the MCP server with the project virtual environment's
`zephyr-mcp` executable. For Claude Desktop, add an MCP server entry using the
absolute path to that executable. For Claude Code or another MCP client, use the
same stdio command and arguments. The [configuration example](examples/claude-mcp.json)
contains path placeholders. Use your own local absolute paths.

| Tool              | Action                                                                             |
| ----------------- | ---------------------------------------------------------------------------------- |
| `get_hood_status` | See the last observation and whether commands are ready.                           |
| `read_hood`       | Fetch fresh cloud state and clear an earlier-command barrier after an online read. |
| `set_fan_speed`   | Set a discrete fan level. Zero turns the fan off.                                  |
| `set_light_level` | Set a discrete light level. Zero turns the light off.                              |
| `set_delay_off`   | Set delay off in whole minutes (0–10). Zero cancels it.                            |

The three setting tools require `confirm: true` in addition to the exact level
or minutes. Give the assistant a specific request and require it to report the
result. For example:

- “Read the hood and tell me the fan speed, light level, and observation time.”
- “Ask me to confirm before setting the cooktop light to level 1. Report the
  cloud readback after the command.”
- “If a command is uncertain, read the hood, tell me what you observed, and wait
  for another explicit request.”

A tool response reports availability, outcome, and the sanitized snapshot. A
host that can invoke MCP tools is a trusted same-user client. Limit its tool
permissions to the actions you authorize. Use the [local API contract](docs/api.md)
for additional integrations.

## Cloud dependency and compatibility

The worker uses the community [pyzephyrconnect 0.3.0](https://github.com/RyanMorash/pyzephyrconnect/tree/v0.3.0)
client for the unofficial Gemtek/Zephyr Connect AWS-backed protocol. It uses
authenticated HTTPS and AWS IoT MQTT. Zephyr or Gemtek backend behavior, account
policy, cloud connectivity, certificate changes, and model capabilities may
affect operation. This project is independent of Zephyr, Gemtek, AWS, Apple, and
Homebridge.

A cloud readback confirms the reported shadow value. Verify actual fan, light,
and timer behavior in person on your hood before relying on it. Observation time
records receipt of the cloud response. Absent fields, an unknown online flag,
stale data, and unconfirmed commands have explicit unavailable or uncertain
states. A QoS 1 MQTT transport can deliver duplicates, and physical exactly-once
actuation cannot be guaranteed. The worker issues one setter call per admitted
command and performs read-only reconciliation afterward.

The worker binds one account-reported hood per runtime. Model support is
capability-driven. Filter counters are estimates in minutes against reported
service intervals. The HomeKit filter change indication uses a 15% life threshold.
When the cloud session expires and refresh fails, authorize again in a private
terminal.

## Matter roadmap

Homebridge 2 has an opt-in [Matter bridge implementation](https://github.com/homebridge-plugins/homebridge-matter/wiki).
This release registers HAP accessories for Apple Home. Planned work includes
mapping the reported fan levels and light state to appropriate Matter device
clusters, checking timer and maintenance support, exercising the same command
barrier, and completing pairing and physical readback with Matter controllers.
Matter support and certification have no release commitment at this stage.

## Develop and contribute

[CONTRIBUTING.md](CONTRIBUTING.md) explains the local checks, the screenshot
harness, and safe fixture work. [AGENTS.md](AGENTS.md) gives coding agents the
repository boundaries. [CHANGELOG.md](CHANGELOG.md) records changes. Please use
the issue forms and remove account details, device identifiers, local addresses,
and raw cloud responses from reports.

Licensed under [GPL-3.0-or-later](LICENSE), consistent with the underlying
pyzephyrconnect library.
