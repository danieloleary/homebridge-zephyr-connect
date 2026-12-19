# Commission Zephyr Connect on your Homebridge host

Allow about five minutes for setup once Git, uv, Python 3.12–3.14, Node 22.12+/24/26,
and Homebridge 2.5.1+ are available. Account access, package downloads, and
physical verification can take longer. Keep the hood paired to the vendor app,
stand where you can observe it, and use the same OS user as Homebridge.

1. **Prepare the software.** Open a private terminal on the Homebridge host.
   On an Apple silicon Mac with Homebrew Node 24, use the installed Node 24
   runtime for the plugin build.

   ```sh
   git clone https://github.com/danieloleary/homebridge-zephyr-connect.git
   cd homebridge-zephyr-connect
   # Optional on hosts with a broken default uv cache path:
   export UV_CACHE_DIR="$HOME/.cache/zephyr-connect-uv"
   uv sync --locked --no-dev --python 3.14
   # On an Apple silicon Mac with Homebrew node@24 installed:
   export PATH="/opt/homebrew/opt/node@24/bin:$PATH"
   npm ci --ignore-scripts
   npm pack
   ```

   The build produces `homebridge-zephyr-connect-0.1.0.tgz` in the checkout.

2. **Authorize privately.** Run the account binding command. Enter the hood's
   Wi-Fi MAC if you have it, followed by the existing Zephyr Connect account
   email and password at the hidden prompts. If multiple hoods match, rerun with
   `--model EXACT_MODEL` and enter the matching MAC. Compare the account-reported
   model and Wi-Fi MAC with your hood or app record. Type `yes` to save the
   binding only when they match.

   ```sh
   .venv/bin/zephyr authorize
   ```

   The worker creates a mode-0700 `~/.zephyr-connect` directory and a mode-0600
   `session.json` with the renewable session. Keep this directory private.

3. **Read before enabling control.** Start the worker and leave the terminal open.

   ```sh
   .venv/bin/zephyr serve
   ```

   Open a second terminal in the same checkout, then fetch fresh state.

   ```sh
   .venv/bin/zephyr read
   ```

   Require `ok: true`, `available: true`, and `snapshot.cloud_online: true`.
   Compare the model and observed levels to the hood. A null field is unknown.
   You can also run `.venv/bin/zephyr dashboard` in another terminal and open
   `http://127.0.0.1:8765/` for the read-only panel.

4. **Add Homebridge.** Back up your Homebridge configuration and pairing data
   using Homebridge's backup function. Check `npm prefix -g` resolves to the
   package prefix used by your Homebridge installation (on the Homebrew Mac it
   is normally `/opt/homebrew`). Install the tarball using that Node runtime and
   package prefix. Run this from the checkout.

   ```sh
   npm install -g "$PWD/homebridge-zephyr-connect-0.1.0.tgz"
   ```

   In Homebridge, add the platform using the
   [example configuration](../examples/homebridge-platform.json). Set `enabled` to `true` and replace the socket placeholder with the absolute
   path printed by the worker. For a first
   install, use a dedicated child bridge created by Homebridge's UI. Restart the
   affected bridge using your normal Homebridge controls. Confirm the fan,
   light, five-minute delay switch, and filter services exposed by your hood.
   Verify the existing bridges remain available. At this stage the worker still
   refuses control requests.

5. **Send the first attended command.** Stop the read-only worker with Ctrl+C.
   Restart it with control enabled.

   ```sh
   .venv/bin/zephyr serve --allow-control
   ```

   From the second terminal, read again. Note the original light level and the
   reported maximum. If level 1 is supported and differs from the present level,
   request it while observing the physical light. If the light is already at
   level 1, choose another supported level such as 0 for off.

   ```sh
   .venv/bin/zephyr read
   .venv/bin/zephyr light 1 --confirm
   ```

   Require `outcome: "confirmed"` and `confirmed: true` with the expected
   `snapshot.state.light_level`. Check the physical light. An `unchanged`
   result indicates that the requested value was already reported. Restore the
   original level with a separate explicit command if desired. If a command is
   uncertain, read the hood and observe it before deciding whether to make a
   new request. A fresh read clears the worker's pending-command barrier only
   when the hood reports online.

For continued use after physical acceptance, keep the worker running as the
Homebridge OS user. To stop control, stop the worker and restart without
`--allow-control`. If account refresh expires, stop the worker and repeat step 2.
See [the local API](api.md) for response details.
