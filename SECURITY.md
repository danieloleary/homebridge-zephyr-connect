# Security

Version 0.2.x is the maintained commissioning series.

For a suspected vulnerability, use this repository's private vulnerability
reporting feature under the **Security** tab. Include the affected version,
reproduction using fixtures, and impact. If private reporting is unavailable,
open an issue requesting a private reporting channel, without including the
vulnerability details or account information.

Homebridge plugin Settings owns account authorization. A private runtime directory contains renewable account credentials and hood identity.
It belongs to the worker's OS user. The Unix socket trusts that same OS user,
and the dashboard is a read-only loopback service. The control flag, explicit
confirmation, and pending-command barrier are required regardless of client.
Keep runtime files, tokens, raw vendor payloads, account and device identifiers,
and local addresses out of logs and issue reports.
