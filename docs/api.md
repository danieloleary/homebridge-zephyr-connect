# Local API and command outcomes

The Python worker listens on `hood.sock` inside `~/.zephyr-connect` by default.
Use `zephyr --runtime-dir ABSOLUTE_DIRECTORY serve` to choose another private
runtime. Give Homebridge the corresponding absolute `hood.sock` path. Use the
same `--runtime-dir` argument or `ZEPHYR_RUNTIME_DIR` environment variable for the
CLI, MCP server, and status panel.

The runtime directory must have mode 0700 and the socket mode 0600, both owned by
the worker's OS user. The socket is a same-user trust boundary. There is no
network command listener. The optional dashboard listens only on `127.0.0.1`
and exposes sanitized status through `GET /api/status` while running.

## Requests

Open one Unix socket connection per request. Send one UTF-8 JSON object followed
by a newline (maximum 4 KiB). Read a single newline-terminated JSON response
(maximum 16 KiB). Both stock clients use a bounded response wait and never
retransmit a request. A missing or invalid write response is uncertain if the
request may have been sent.

| Request                                     | Effect                                                                                                |
| ------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| `{"op":"status"}`                           | Return the worker's last observation and command readiness. It performs no cloud read.                |
| `{"op":"read"}`                             | Fetch state over HTTPS. A successful fresh online read clears an earlier-command barrier.             |
| `{"op":"fan","value":3,"confirm":true}`     | Request one discrete fan speed. Zero turns it off. Maximum comes from capability discovery.           |
| `{"op":"light","value":1,"confirm":true}`   | Request one discrete cooktop light level. Zero turns it off. Maximum comes from capability discovery. |
| `{"op":"delay","value":300,"confirm":true}` | Request delay-off in seconds, from 0 to 600 in increments of 60. Zero cancels.                        |

Additional keys, unsupported operations, non-integer values, negative levels,
missing confirmation, and duplicate JSON keys are rejected. A write must be an
explicit request. The worker must be running with `--allow-control`, must have a
fresh online read and supported setting, and must have a connected MQTT control
channel for a changed value. A worker with an operation in progress refuses
additional writes. An already-reported level or matching active timer returns
`unchanged` without dispatch.

This example reads a private local socket on a commissioned macOS or Linux host.

```sh
printf '%s\n' '{"op":"status"}' | nc -U "$HOME/.zephyr-connect/hood.sock"
```

The supported `zephyr status` client validates permissions and the response
schema in addition to making the request.

## Response schema (version 1)

The top-level JSON object always contains these fields.

| Field             | Meaning                                                                                                           |
| ----------------- | ----------------------------------------------------------------------------------------------------------------- |
| `schema_version`  | `1`.                                                                                                              |
| `ok`              | Whether the operation succeeded. A successful status request can report unavailable state.                        |
| `outcome`         | `status`, `read`, `confirmed`, `unchanged`, `refused`, or `uncertain`.                                            |
| `available`       | Latest cloud observation reports online, was received within 150 seconds, and the worker reports no state error.  |
| `control_enabled` | Worker started with `--allow-control`.                                                                            |
| `needs_read`      | A pending-command barrier requires an explicit fresh online read.                                                 |
| `written`         | `true` means the vendor setter returned, `false` means it was not called, and `null` means delivery is uncertain. |
| `confirmed`       | `true` if a readback matched the requested value or the value was already reported.                               |
| `snapshot`        | Last sanitized observation or `null`. Its presence alone is insufficient evidence of availability.                |
| `error`           | Safe explanatory string or `null`.                                                                                |

A snapshot contains `schema_version`, model name, `observed_at` (UTC receipt time),
`cloud_online` (`true`, `false`, or `null`), `mqtt_connected`, `capabilities`, and
`state`. Nullable numeric or boolean fields represent unavailable observations.
`capabilities` contains `max_fan_speed`, `max_light_level`,
`max_grease_filter_hours`, and `max_charcoal_filter_hours`.

The state keys are listed below.

| Field                                  | Unit / type                                 |
| -------------------------------------- | ------------------------------------------- |
| `power_on`, `recirculating`            | Boolean or null                             |
| `fan_speed`, `light_level`             | Discrete integer or null                    |
| `delay_remaining_s`, `delay_set_s`     | Seconds or null                             |
| `grease_used_min`, `charcoal_used_min` | Minutes or null                             |
| `grease_life_pct`, `charcoal_life_pct` | Estimated percent remaining (0–100) or null |

For illustration, an unconfigured client can return this sanitized response.

```json
{
  "schema_version": 1,
  "ok": false,
  "outcome": "refused",
  "available": false,
  "control_enabled": false,
  "needs_read": false,
  "written": false,
  "confirmed": false,
  "snapshot": null,
  "error": "The private Zephyr worker is unavailable."
}
```

## Failure and recovery

The worker records an on-disk pending marker before invoking a vendor setter.
It calls the setter once, then fetches fresh HTTPS state up to three times. It
clears the marker only when the reported state matches or a separate explicit
online `read` succeeds. Periodic and push-triggered reconciliation leave the
marker in place. The worker retires the current MQTT session on uncertainty and starts a fresh
control channel after an explicit fresh online read. The next worker process
inherits the marker after an interrupted or unconfirmed write. Timer confirmation checks the preset and remaining time.

The response is uncertain if the setter throws, the cloud readback fails, or
observations do not confirm the requested setting. A physical command may have
taken effect. Read the hood, report the observation, and wait for a new explicit
request before making another write. The same-user caller is responsible for
request authorization. MCP tools also require a true `confirm` argument and
include these instructions in their descriptions.

State snapshots are exported atomically to `state.json` in the private runtime
for local collectors. Use the status API to check current availability. The
file contains no account, token, serial number, Wi-Fi MAC, or cloud thing name.
A snapshot's timestamp represents when the worker received a vendor response.
