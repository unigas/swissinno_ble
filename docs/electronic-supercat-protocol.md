# Electronic SuperCat advertisement research

These are reported BLE captures and app observations, not a protocol
specification. They cover ten-byte manufacturer payloads (company ID 3003)
with `0x02` at zero-based byte 6, not Connect SuperCat or legacy layouts.

## Battery and startup

In a [three-trap comparison](https://github.com/unigas/swissinno_ble/issues/29#issuecomment-5277175610),
byte 7 matched the ordering of the app's battery bars. The app did not show
numeric voltages. [Renaming traps](https://github.com/unigas/swissinno_ble/issues/29#issuecomment-5276963207)
changed byte 8 while byte 7 stayed fixed (`E1 01 → E1 02` and
`E3 02 → E3 03 → E3 04`). The integration uses byte 7 alone on an estimated
0–6 V scale [since v1.0.30](https://github.com/unigas/swissinno_ble/issues/29#issuecomment-5281733619);
that scale is not physically calibrated. The purpose of byte 8 is unknown.

On December 4, 2026, the app reported insufficient battery voltage for
operation for Covered Space (trap ID `21000700`) after a manual power cycle.
The [capture and app confirmation](https://github.com/unigas/swissinno_ble/issues/29#issuecomment-7418954919)
report these frames:

| Capture (local time) | Manufacturer data |
| --- | --- |
| Before power cycle | `40 00 21 00 07 00 02 C8 01 01` |
| Startup, 18:02:18 | `00 00 21 00 07 00 02 00 01 00` |
| Warning, from 18:02:22 | `60 00 21 00 07 00 02 C2 01 00` |

The warning frame was reported 146 times in about 20 minutes. Byte 7 was
`C2` (194), versus `CE` (206) and `C9` (201) for two traps reported ready
in the comparison. These are observations, not a cutoff. Byte 9 was `00`
at startup and during the confirmed warning, so it cannot certify readiness.

The warning coincided with the full byte 0 value `0x60`. Relative to the
pre-restart value `0x40`, this adds `0x20`, but startup intervened and
bytes 7 and 9 also changed. Whether `0x20` is a low-battery flag across
frames and devices, or even whether byte 0 is a bitmask, is unknown. Its
absence does not establish a healthy battery; warning clearance was not
captured here.

## Trigger and subsequent advertisements

In [one false alarm](https://github.com/unigas/swissinno_ble/issues/31#issuecomment-5338048933),
the trap advertised `10 00 68 07 07 00 02 E3 04 00` before the event. Byte 0
then changed to `0D` with byte 9 still `00`. Home Assistant showed Caught
when `00 00 68 07 07 00 02 E3 04 01` arrived. This is an example of a caught
frame with byte 0 = `00`, which is not exclusive to startup.

Later, the same incident produced persistent frames such as
`44 00 68 07 07 00 02 E3 04 02`. The app
[asked the user to check the device and power-cycle it](https://github.com/unigas/swissinno_ble/issues/31#issuecomment-5379439650).

A [separate trace](https://github.com/unigas/swissinno_ble/issues/31#issuecomment-5456164464)
for that trap included byte 9 progressing `02 → 03 → 04`, ending in
`44 00 68 07 07 00 02 DB 04 04`. The report associates this trace with a
later app message about four triggers and self-reactivation. This may
indicate a post-trigger state or a cycle count. It does not establish the
meaning of `02` in other frames, when the value resets, or how many animals
were caught.

## Current integration behavior

The Electronic alarm currently maps byte 9 values `00` to off (labeled
Ready), `01` to on (Caught), and others to unknown. This makes the startup
and warning above look Ready even though neither establishes readiness.
Bluetooth availability is tracked separately. The voltage filter does not
publish zero and can retain the previous displayed voltage.

[Trigger history](https://github.com/unigas/swissinno_ble/issues/28#issuecomment-5263427737)
counts observed off-to-on transitions, not individual advertisements.
Unknown values preserve the last known alarm state. Persisted totals and
timestamps do not restore that runtime state; advertisements from before
integration setup are rejected. Because startup and the warning currently
decode as off, a later Caught frame can be counted as a new transition;
these captures do not establish whether such a report would be a new event.
