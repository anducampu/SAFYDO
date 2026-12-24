# USB Bluetooth dongle

The onboard chip is the default and needs nothing. A USB dongle can be used instead:
**Settings → Bluetooth → Adapter**. Tested with a Realtek RTL8761BU ("Bluetooth 6.0 Radio", 0bda:a760).

- Only the chosen adapter runs. A dongle you didn't choose stays off, and the onboard chip stays off
  while the dongle is used.
- Speakers must be paired once with each adapter.
- If the chosen dongle is pulled out or doesn't work, the onboard chip takes over by itself. Plug the
  dongle in again and it is used again.
- A dongle that stops answering is restarted; if that fails, the onboard chip takes over.
- The sound quality is the same: speakers use the same classic Bluetooth audio with either.

On the command line: `sudo scripts/bt_adapter.sh status | set onboard | set dongle`.
