# Desktop status clock bridge

Lights a small ESP8266 desk display (8×32 LED matrix) whenever DeepSeek Harness needs a human:

- **Approval request** → orange pixel, hard blinking (on/off, 2.5 Hz)
- **Question** → orange pixel, hard blinking
- Everything else (working / turn finished) comes from the session-log watcher, not this plugin.

## Wiring

The plugin POSTs JSON to the local relay:

```
POST http://127.0.0.1:7878/event
{ "kind": "approval" | "question", "text": "<tool name>", "session": "<session id>" }
```

With a `session`, the relay treats the event as *session state* and assigns the
pixel itself (one session → one pixel; priority orange > green > red). Without a
`session`, the event must carry an explicit `slot` and lands on that pixel.

The relay (`statusd.py`, part of the `agent-clock` workspace project) records the event and
returns immediately; a reconcile thread then drives the device with
`GET http://<clock-ip>/dot?color=FF8000&speed=4&blink=1&idx=0`, and re-checks every 2 s, so a
device reboot or a dropped push heals by itself.

The relay also locates the device on its own (mDNS name → configured fallback → LAN scan),
so a DHCP address change needs no manual edit.

## Limitations

- The plugin is a passive observer: it never answers or alters an approval.
- Approvals only appear when the profile's approval policy is `ask`; with `never`
  no approval is ever requested and the pixel stays dark.
- The clock IP is resolved by the relay, not by this plugin; if the device changes
  address, update `CLOCK_HOST` for `statusd.py`.
