# Zephyr Connect for Homebridge

<img src="docs/icon.png" width="104" height="104" alt="Zephyr range hood plugin icon" align="right" />

[![CI](https://github.com/danieloleary/homebridge-zephyr-connect/actions/workflows/ci.yml/badge.svg)](https://github.com/danieloleary/homebridge-zephyr-connect/actions/workflows/ci.yml)
[![License: GPL-3.0-or-later](https://img.shields.io/badge/license-GPL--3.0--or--later-green)](LICENSE)

Bring your Zephyr Connect Wi-Fi range hood into Apple Home. Connect your account
and select your hood in Homebridge plugin settings. Start with read-only status,
then choose whether to enable manual fan, light, and delay-off controls.

An [O’Leary Good](https://olearygood.com/) project.

## Set up your hood

Use a hood already paired in the Zephyr Connect app, Homebridge 2.5.1 or later
in the 2.x line, and Node.js 22.12+, 24, or 26 on macOS or Linux. Homebridge
prepares its private Python connection automatically. A supported Python
3.12–3.14 installation is reused when available. The plugin can download a
verified portable Python runtime on supported 64-bit macOS and Linux hosts.

1. In Homebridge **Plugins**, install `homebridge-zephyr-connect` and open
   **Settings**. Use a dedicated child bridge for the plugin.
2. Click **Prepare connection**. Keep Settings open while Homebridge checks
   and installs the connection files.
3. Enter the email and password you use in the **Zephyr Connect app**. The
   Zephyr Web Store uses a separate account. Click **Find my hood**.

<img src="docs/screenshots/settings-sign-in.png" width="650" alt="Zephyr Connect sign-in form inside plugin settings" />

4. Match the hood model and Wi-Fi address ending with your device in the app.
   Select your hood and click **Connect this hood**.
5. Click **Save settings**. Restart the Zephyr child bridge if Homebridge
   prompts you. Look for the connected hood and its readings in Settings and
   Apple Home.

<img src="docs/screenshots/settings-confirm.png" width="335" alt="Hood selection showing two synthetic models and masked Wi-Fi address endings" />
<img src="docs/screenshots/settings-connected.png" width="335" alt="Connected read-only account, latest hood reading, and Apple Home settings" />

These screenshots show the settings interface with synthetic fixture data.

The password is used during sign-in. A renewable account session is saved in a
mode-0600 file in the private Homebridge storage directory. Homebridge settings
store ordinary accessory preferences and a local control authorization revision.

If you want to make manual changes from Apple Home, open Settings, turn on
**Allow manual controls**, save, and restart the Zephyr bridge. See the
[commissioning guide](docs/commissioning.md) for the attended first-command check.

## Reconnect or sign out

| Settings message                              | What to do                                                                                                             |
| --------------------------------------------- | ---------------------------------------------------------------------------------------------------------------------- |
| Connect account not found or sign-in rejected | Verify your email and password in the Zephyr Connect app. A Web Store login belongs to a different account system.     |
| No hood found                                 | Check that your hood appears in the Connect app under the account you used.                                            |
| Account needs attention                       | Complete the required verification or password reset in the app, or sign out of a damaged local session and reconnect. |
| Connection interrupted or hood offline        | Check internet access, hood power, and Wi-Fi. Temporary cloud errors retry automatically.                              |
| Reconnect your account                        | Enter your Connect credentials again and confirm the hood.                                                             |

<img src="docs/screenshots/settings-rejected.png" width="335" alt="A clear sign-in rejection message with Connect account guidance" />

Open **Account connection** and click **Sign out** to remove the local session
and stop the connection. This leaves your Zephyr Connect app and hood pairing intact.

## What you get

- Fan, dimmable cooktop light, five-minute delay-off switch, and read-only filter
  maintenance services when the hood reports those capabilities.
- Confirmed cloud readings, a private local worker, refresh-only account renewal,
  and explicit recovery of uncertain commands.
- Optional local status panel and Model Context Protocol (MCP) tools for agents.
  Agents must have an explicitly confirmed command and manual controls must be enabled.

Release 0.2.1 is a commissioning candidate. Offline tests use synthetic cloud
responses and actual Homebridge HAP classes. Authenticated operation, physical
actuation, and Apple Home pairing require attended verification.

## Advanced integrations

The managed worker exposes a private Unix socket in the `zephyr-connect` folder
under Homebridge's storage directory. Use the [local API](docs/api.md) for
read-only integrations and explicit commands. The Python project also provides
optional CLI and MCP clients for developers and agents. The
[development guide](CONTRIBUTING.md) describes their isolated setup and
[Claude MCP example](examples/claude-mcp.json). Point clients at the existing
Homebridge-managed runtime to share its state and command interlock.

Existing installations using an external socket can choose **Use built-in
connection** in Settings. Save the change and restart the Zephyr bridge.

## Cloud protocol and limitations

The plugin uses the pinned [pyzephyrconnect](https://github.com/RyanMorash/pyzephyrconnect/tree/v0.3.0)
client for the unofficial Gemtek/Zephyr Connect AWS-backed protocol. It uses
HTTPS and AWS IoT MQTT. Zephyr or Gemtek backend behavior, account policy,
cloud connectivity, certificate changes, and model capabilities may affect
operation. This project is independent of Zephyr, Gemtek, AWS, Apple, and Homebridge.

A cloud readback confirms the reported shadow value. Verify physical fan,
light, and timer behavior in person before relying on it. Absent fields, an
unknown online flag, stale data, and unconfirmed commands have explicit
unavailable or uncertain states. A QoS 1 MQTT transport can deliver duplicates.
The worker issues one setter call per admitted command and checks fresh HTTPS
state. An uncertain command remains blocked until you check the hood and
acknowledge the specific pending command in Settings. Filter counters are
estimates based on reported service intervals.

Homebridge 2 supports [Matter bridge plugins](https://github.com/homebridge/homebridge/wiki/Matter-Plugins).
This release uses HAP for Apple Home. Matter controller acceptance is future work.

## Develop and contribute

[CONTRIBUTING.md](CONTRIBUTING.md) explains local tests and the screenshot harness.
[CHANGELOG.md](CHANGELOG.md) records changes. When reporting issues, remove
account details, device identifiers, local addresses, and raw cloud responses.

Licensed under [GPL-3.0-or-later](LICENSE), consistent with pyzephyrconnect.
