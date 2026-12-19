# Connect Zephyr to Homebridge

Pair your hood in the Zephyr Connect app before opening Homebridge. Use a
supported Homebridge 2.5.1+ host and a dedicated child bridge.

1. Open **Plugins**, find Zephyr Connect, and open **Settings**.
2. Click **Prepare connection** to install the private connection files.
3. Enter your Zephyr Connect app email and password and click **Find my hood**.
4. Match the model and Wi-Fi address ending and click **Connect this hood**.
5. Click **Save settings**. Restart the Zephyr child bridge when Homebridge
   prompts you. Check that Settings reports a fresh, online hood reading.
6. In Apple Home, check the fan, light, and available filter readings.

See the [illustrated settings walkthrough](../README.md#set-up-your-hood).

## Verify manual controls

Manual controls are optional and start off. For an attended first command,
stand where you can observe the hood.

1. In Zephyr Connect Settings, turn on **Allow manual controls**, click **Save
   settings**, and restart the Zephyr bridge if prompted.
2. Check the current light level and choose another supported level in Apple Home.
3. Compare the physical light with the reported reading.
4. If desired, restore the original level with a separate manual request.

When the result is uncertain, check the hood in person or in its Connect app.
Open plugin Settings, review the pending change, select **I checked the hood's
actual state**, and click **Get fresh reading and resume**. The worker requires
fresh online evidence for the affected setting and the pending command's ID.

To return to read-only use, turn off **Allow manual controls**, save the
settings, and restart the Zephyr bridge. To reconnect an expired session, open
Settings and sign in again. Reconnecting starts the session in read-only mode.
