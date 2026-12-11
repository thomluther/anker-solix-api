# Anker SOLIX S5000 (AS510) MQTT Payload Specification

Raw, byte-level specification of every MQTT message exchanged with an Anker SOLIX
S5000 portable power station, model **AS510**. Every payload, field decode and
device reaction in this document was captured on a live device; nothing here is
inferred from other models.

## Table of Contents

- [Device under test](#device-under-test)
- [Transport and topics](#transport-and-topics)
- [Frame anatomy](#frame-anatomy)
- [Acknowledgement model](#acknowledgement-model)
- [Command support matrix](#command-support-matrix)
- [Command payloads](#command-payloads)
  - [0x0057 realtime_trigger](#0x0057--realtime_trigger)
  - [0x0100 status_request](#0x0100--status_request--push_status_request)
  - [0x0101 AC output group](#0x0101--ac-output-group)
  - [0x0103 Display / device settings group](#0x0103--display--device-settings-group)
  - [0x0093 Schedule group](#0x0093--schedule-group)
  - [0x0090 Usage mode / backup SOC (ignored)](#0x0090--usage-mode--backup-soc-ignored)
  - [0x005e Backup charge plan (rejected)](#0x005e--backup-charge-plan-rejected)
  - [0x0113 / 0x0115 Smart Generator settings](#0x0113--0x0115--smart-generator-settings)
- [Schedule blob layouts](#schedule-blob-layouts)
- [Telemetry frames](#telemetry-frames)
  - [0x0502 5-minute energy statistics](#0x0502--5-minute-energy-statistics)
- [Device behaviour notes](#device-behaviour-notes)
- [App control inventory](#app-control-inventory)
- [Reproduction harness](#reproduction-harness)
- [Appendix A — published frame log](#appendix-a--published-frame-log)
- [Appendix B — unmapped wire tags](#appendix-b--unmapped-wire-tags)

## Device under test

| Property                    | Value                                                                                                                           |
| --------------------------- | ------------------------------------------------------------------------------------------------------------------------------- |
| Product name / part number  | Anker SOLIX S5000 / `AS510`                                                                                                     |
| Serial number               | masked — the unit's serial is deliberately not published here                                                                   |
| Firmware / hardware version | `1.0.3.6` / `0.3.4.5`                                                                                                           |
| Topology                    | Standalone device in the Anker cloud account — no power site, no gateway                                                        |
| Control path                | Cloud MQTT only. The library has no LAN transport; the station's LAN IP is not reachable and never appears in any cloud payload |

## Transport and topics

Broker and credentials are obtained from the cloud API (`ankerpower-api.anker.com`);
see `AnkerSolixApi.startMqttSession()`.

| Direction              | Topic pattern                    |
| ---------------------- | -------------------------------- |
| App / library → device | `cmd/anker_power/AS510/<SN>/req` |
| Device → app / library | `dt/anker_power/AS510/<SN>/…`    |

The `cmd/…` prefix also carries non-hex traffic: empty payloads on `req` and a
`cmd/anker_power/AS510/<SN>/app/res` channel (cloud response topic). The probe records
those as raw `None` records; they contain no device command.

`app_name` is `anker_power`. Subscribe manually to both prefixes (`get_topic_prefix()`
with `publish=False` and `publish=True`); `startMqttSession()` alone receives nothing.
Published commands are echoed back by the broker on the `cmd/…` topic, which is how
self-published payloads are captured.

## Frame anatomy

Every frame — request, telemetry, ack — uses the same envelope
(`DeviceHexData`, `src/anker_solix_api/mqtttypes.py`):

```text
ff 09          2 B  frame marker
21 00          2 B  total length, little endian (includes this header and the checksum byte)
03 00 0f       3 B  fixed pattern for app/library → device requests
03 01 0f       3 B  fixed pattern for device → app replies, telemetry and acks
01 01          2 B  message type
[00]           1 B  status byte, present only in device replies/acks (00 = success, 04 = payload wrong)
…              TLV fields, see below
xx             1 B  XOR checksum over every preceding byte
```

Checksum verification on a captured frame:

```text
ff09210003000f0101a10122a2020102fd0e0031373936393439383535353234 3f
└─ XOR of all preceding bytes = 0x3f = trailing byte                       ✔
```

TLV fields are `tag`, `length`, then either a value-type byte plus payload
(length > 1) or a single raw byte:

| Type byte | Meaning                                                  | Example                                   |
| --------- | -------------------------------------------------------- | ----------------------------------------- |
| `01`      | unsigned 8 bit                                           | `a2 02 01 02` → `a2 = 2`                  |
| `02`      | signed 16 bit little endian                              | `a4 03 02 3c 00` → `60`                   |
| `03`      | unsigned 32 bit little endian (also used for u16 values) | `a3 05 03 58 02 00 00` → `600`            |
| `04`      | opaque blob (schedules, device identity, statistics)     | `a3 07 04 01 01 00 01 ab 04`              |
| `00`      | ASCII string                                             | `fd 0e 00 31 37 39 …` → `"1796949855524"` |

Recurring fields:

| Tag  | Content                                                                                                                                                                        |
| ---- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------ |
| `a1` | constant `0x22` in every request; device→host sends `0x34` (`0421`/`0900`/`0857`), `0x32` in command acks (`0901`/`0903`/`0893`/`085e`/`0913`/`0915`), `0x12` in `0502`/`0402` |
| `fd` | ASCII millisecond timestamp (requests) / transaction id                                                                                                                        |
| `fe` | u32 little-endian unix timestamp                                                                                                                                               |

## Acknowledgement model

The device answers a command with the same message type ORed with `0x0800`, a
14-byte frame carrying only the status byte and `a1`:

```text
ff 09 0e 00 03 01 0f 09 01 00 a1 01 32 6f
│           │        │    │  └ field a1 = 0x32
│           │        │    └ status 0x00 = accepted
│           │        └ ack type = request type 0x0101 | 0x0800
│           └ device pattern
└ len 14
```

Acks observed for AS510 firmware `1.0.3.6`:

| Request                        | Ack    | Status | Meaning                                       |
| ------------------------------ | ------ | ------ | --------------------------------------------- |
| `0057` realtime_trigger        | `0857` | `0x00` | accepted                                      |
| `0100` status_request          | `0900` | `0x00` | accepted, followed by full 438 B status frame |
| `0101` AC group                | `0901` | `0x00` | accepted, telemetry reflects the change       |
| `0103` settings group          | `0903` | `0x00` | accepted, telemetry reflects the change       |
| `0093` schedule group          | `0893` | `0x00` | accepted, telemetry reflects the change       |
| `005e` backup charge plan      | `085e` | `0x04` | **rejected — payload wrong**                  |
| `0090` usage mode / backup SOC | _none_ | —      | **silently ignored**                          |

## Command support matrix

Message types defined for `AS510` in `SOLIXMQTTMAP` and their commands:

| Msgtype | Commands                                                                                                                                                                                      |
| ------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `0057`  | `realtime_trigger`                                                                                                                                                                            |
| `0093`  | `pps_custom_schedule`, `pps_output_schedule`, `silent_schedule`                                                                                                                               |
| `0100`  | `status_request`                                                                                                                                                                              |
| `0101`  | `ac_output_switch`, `ac_output_timer`, `ac_charge_limit`, `ac_fast_charge_switch`, `ac_output_timeout_minutes`                                                                                |
| `0103`  | `display_switch`, `display_mode_select`, `display_timeout_seconds`, `temp_unit_switch`, `device_timeout_minutes`, `port_memory_switch`, `soc_limits`, `backup_reserve`, `outage_alert_switch` |

Commands that the PPS device class exposes through `FEATURES` but that are **absent from
the AS510 map**, so the library refuses them before publishing (`Command not supported: …`):
`light_switch`, `light_mode_select`, `dc_output_switch`, `dc_12v_output_mode_select`,
`dc_output_timeout_seconds`, `energy_saving_switch`, `ac_adapter_profile`,
`ac_adapter_switch`, `device_max_load`, `ac_output_mode_select`,
`ac_output_timeout_seconds`, `battery_only_switch`, `clock_mode_select`,
`clock_display_schedule`, `display_brightness_select`, `night_brightness_select`,
`display_language_select`, `display_theme`, `theme_request`. The S5000 app exposes the
USB/PV tiles as read-only, consistent with this; `set_display_theme` is reachable as a
method but is refused for this model for the same reason.

The `005e` group (`backup_charge_storm_guard`, `backup_charge_plan`,
`backup_charge_timestamps`) and the `0090` group (`pps_usage_mode`, `backup_soc`) are
deliberately **not mapped** for `AS510` either: the firmware answers `005e` with ack
status `0x04` (payload wrong) and never answers `0090` at all, so the library refuses
these commands locally instead of publishing a frame the device discards —
`run_command("pps_usage_mode", …)`, `run_command("backup_soc", …)` and
`set_backup_charge_plan(…)` publish nothing and return `None`. `set_backup_charge` is not
one of them: upstream aliases it to `ac_fast_charge_switch`
(`SolixMqttCommands.ac_fast_charge_switch`, `mqtt_pps.py`), so on this model it publishes
the `0101 a7` fast-charge frame. The frames documented for the refused groups below were
composed with the `AS220` payload shapes.

Live status of every mapped command (all values restored afterwards):

| Command                     | Field          | Published          | Ack       | Telemetry reflection                                                           |
| --------------------------- | -------------- | ------------------ | --------- | ------------------------------------------------------------------------------ |
| `realtime_trigger`          | `a2`, `a3`     | app + library      | `0857 00` | 3 s telemetry stream for the requested window                                  |
| `status_request`            | `a2`           | app + library      | `0900 00` | full status frame                                                              |
| `ac_output_switch`          | `a2`           | app + library      | `0901 00` | `ac_output_power_switch 0 → 2 → 0`                                             |
| `ac_output_timer`           | `a3`           | app + library      | `0901 00` | `ac_output_timer_seconds 0 → 600`, `…_remaining_seconds → 599`                 |
| `ac_charge_limit`           | `a4`           | library            | `0901 00` | `ac_input_limit 1200 → 1800 → 1200`                                            |
| `ac_fast_charge_switch`     | `a7`           | library            | `0901 00` | `ac_fast_charge_switch 0 → 1 → 0`                                              |
| `ac_output_timeout_minutes` | `aa`           | library            | `0901 00` | `ac_output_timeout_minutes 720 → 60 → 720`                                     |
| `display_switch`            | `a2`           | app + library      | `0903 00` | `display_switch 0 → 1 → 0`                                                     |
| `display_mode_select`       | `a3`           | library            | `0903 00` | `display_mode 3 → 2 → 3`                                                       |
| `display_timeout_seconds`   | `a4`           | library            | `0903 00` | `display_timeout_seconds 30 → 60 → 30`                                         |
| `temp_unit_switch`          | `a5`           | library            | `0903 00` | `temp_unit_fahrenheit 0 → 1 → 0`                                               |
| `device_timeout_minutes`    | `a6`           | library            | `0903 00` | `device_timeout_minutes 60 → 120 → 60`                                         |
| `port_memory_switch`        | `a8`           | library            | `0903 00` | `port_memory_switch 1 → 0 → 1`                                                 |
| `soc_limits`                | `aa`, `ab`     | library            | `0903 00` | `max_soc 80 → 85 → 80`, `min_soc 1 → 5 → 1` (`power_cutoff` mirrors `min_soc`) |
| `backup_reserve`            | `ad`, `ae`     | app + library      | `0903 00` | `backup_reserve_percent 20 → 30 → 20`, `backup_reserve_switch 0 → 1 → 0`       |
| `outage_alert_switch`       | `b0`           | app + library      | `0903 00` | `outage_alert_switch 0 → 1 → 0`                                                |
| `pps_output_schedule`       | `a3`           | app + library      | `0893 00` | `ac_output_schedule {} → slots → {}`                                           |
| `silent_schedule`           | `a4`           | app + library      | `0893 00` | `silent_mode_switch 0 → 1 → 0`, weekdays/times unchanged                       |
| `pps_custom_schedule`       | `a2`           | library            | `0893 00` | `custom_mode_schedule {}` (empty payload accepted)                             |
| `backup_soc`                | `a5`           | library → unmapped | _no ack_  | unchanged                                                                      |
| `pps_usage_mode`            | `a2`           | not exercised      | —         | —                                                                              |
| `backup_charge_plan`        | `a3`/`a4`/`a5` | library → unmapped | `085e 04` | unchanged                                                                      |
| `backup_charge_storm_guard` | `a3`/`a4`/`a5` | library → unmapped | `085e 04` | unchanged                                                                      |
| `backup_charge_timestamps`  | `a6`/`a7`      | library → unmapped | `085e 04` | unchanged                                                                      |

### Verification sweep

Every mapped command was published by the library in one batch (20:36:28–20:36:36, one
retry at 20:36:57), then each value was read back in the Anker app after the device had
reported upstream, then everything was restored in a second batch (20:40:14–20:40:21) and
re-read. 34 write frames: 33 acked `0x00`, one answered `0x01` and still applied.

| Command                     | Value sent → restored        | Ack                   | App readout that confirmed it                                                   |
| --------------------------- | ---------------------------- | --------------------- | ------------------------------------------------------------------------------- |
| `ac_output_switch`          | `ac_120v` → off              | `0901 00`             | 120 V Control tile lit, 240 V dark; both dark after restore                     |
| `ac_output_timer`           | 1200 s → 0                   | `0901 00`             | telemetry only; the Countdown AC Off row shows no remaining time                |
| `ac_charge_limit`           | 600 W → 1200 W               | `0901 00`             | AC Input Setting "Maximum charging power 600 W"/"1200 W"; input held at 588 W   |
| `ac_fast_charge_switch`     | 1 → 0                        | `0901 00` / `0901 01` | telemetry only; the page's "120V AC Input" row is read-only                     |
| `ac_output_timeout_minutes` | 30 → 720                     | `0901 00`             | Smart AC Output Mode row "30mins"/"12Hr"                                        |
| `display_switch`            | on → off                     | `0903 00`             | no readout; the switch reverts itself after `display_timeout_seconds`           |
| `display_mode_select`       | low → high                   | `0903 00`             | Screen Brightness row "LOW"/"High"                                              |
| `display_timeout_seconds`   | 10 → 30                      | `0903 00`             | Screen Timeout row "10s"/"30s"                                                  |
| `temp_unit_switch`          | fahrenheit → celsius         | `0903 00`             | telemetry only; the device page has no temperature field                        |
| `device_timeout_minutes`    | 30 → 60                      | `0903 00`             | Device Timeout row "30mins"/"1Hr"                                               |
| `port_memory_switch`        | 0 → 1                        | `0903 00`             | row switch gray (off) / cyan (on)                                               |
| `soc_limits`                | 90 % / 5 % → 80 % / 1 %      | `0903 00`             | Settings row "5%-90%"/"1%-80%"; page "Charge Limit 90 %", "Discharge Limit 5 %" |
| `backup_reserve`            | on 30 % → off 20 %           | `0903 00`             | SOC page "Backup Reserve 30 %" with a cyan switch                               |
| `outage_alert_switch`       | on → off                     | `0903 00`             | Settings row "On"/"Off"; page switch cyan when on                               |
| `silent_schedule`           | on Mon–Fri 22:00–07:00 → off | `0893 00`             | Settings row "On"/"Off"; page switch cyan with weekday chips                    |
| `pps_output_schedule`       | 08:00 120 V on → `{}`        | `0893 00`             | Control list row "08:00 \| 120V On", absent after delete                        |
| `pps_custom_schedule`       | `{}`                         | `0893 00`             | accepted, no state and no readout                                               |
| `status_request`            | —                            | `0900 00`             | full status frame                                                               |

## Command payloads

Each section shows the app-generated frame, the byte-identical frame produced by
this library, and the state the device reported afterwards.

### 0x0057 — realtime_trigger

Opens a telemetry window; the device then pushes `0421` frames every ~3 s.

App frame (u16 timeout):

```text
ff091d0003000f0057 a10122 a2020101 a303022c01 fe0503c5441b6b 14
a2 len=2 type=01 value=01      set_realtime_trigger = 1
a3 len=3 type=02 value=2c01    trigger_timeout_sec  = 300 (u16 LE)
```

Library frame (u32 timeout):

```text
ff091f0003000f0057 a10122 a2020101 a305032c010000 fe050349471b6b 9e
a3 len=5 type=03 value=2c010000 trigger_timeout_sec = 300 (u32 LE)
```

Both are accepted (`0857` status `0x00`); the field is decoded as `var`, so either
width works.

```python
await device.realtime_trigger(timeout=300)
```

### 0x0100 — status_request / push_status_request

```text
ff09170003000f0100 a10122 a2020401 fe04c5441b6b c0
a2 len=2 type=04 value=01    push_status_request = 1
```

Device answers `0900` (status `0x00`) with a 438-byte status frame carrying the same
tags as `0421`.

```python
await device.status_request()      # or run_command(cmd="status_request")
```

### 0x0101 — AC output group

One message type, one field per command. `a1 01 22` is always present.

| Command                     | Field | Encoding         | Valid values                         |
| --------------------------- | ----- | ---------------- | ------------------------------------ |
| `ac_output_switch`          | `a2`  | `02 01 <u8>`     | `0` off, `1` 120 V, `2` 240 V        |
| `ac_output_timer`           | `a3`  | `05 03 <u32 LE>` | seconds, `0`–`86400`, step 300       |
| `ac_charge_limit`           | `a4`  | `03 02 <u16 LE>` | watts, ≤ `ac_input_limit_max` (1800) |
| `ac_fast_charge_switch`     | `a7`  | `02 01 <u8>`     | 0 / 1                                |
| `ac_output_timeout_minutes` | `aa`  | `03 02 <u16 LE>` | minutes                              |

AC output (app, 240 V) — the S5000 uses a 3-state switch where sibling models use a
boolean:

```text
ff09210003000f0101 a10122 a2020102 fd0e003137…3234 3f
a2 = 2 → ac_240v
```

Library equivalent, byte-identical apart from the transaction id:

```python
await device.run_command(cmd="ac_output_switch", value="ac_240v")   # → a2020102
await device.run_command(cmd="ac_output_switch", value="off")       # → a2020100
```

Reflection: `ac_output_power_switch 0 → 2 → 0`.

Countdown timer ("Countdown AC Off" in the app, 20 min):

```text
app : ff09240003000f0101 a10122 a30503b0040000 …   0x04b0 = 1200 s
lib : ff09240003000f0101 a10122 a3050358020000 …   0x0258 =  600 s
```

```python
await device.run_command(cmd="ac_output_timer", value=600)
```

Reflection: `ac_output_timer_seconds 0 → 600`,
`ac_output_timer_remaining_seconds → 599`,
`ac_output_timer_remaining_timestamp → 1796949857`. Setting the countdown while AC
output is off produces no visible device action; start AC output first.

AC charge limit / fast charge / smart output-off:

```text
ac_charge_limit 1800 W         a403020807      0x0708 = 1800
ac_fast_charge_switch on       a7020101
ac_output_timeout_minutes 60   aa03023c00
restore:                       a40302b004 (1200 W), a7020100, aa0302d002 (720 min)
```

```python
await device.set_charge_limit(max_watts=1800)
await device.set_fast_charging(enabled=True)
await device.run_command(cmd="ac_output_timeout_minutes", value=60)
```

### 0x0103 — Display / device settings group

| Command                   | Field      | Encoding          | Valid values                                                    |
| ------------------------- | ---------- | ----------------- | --------------------------------------------------------------- |
| `display_switch`          | `a2`       | `02 01 <u8>`      | 0 / 1                                                           |
| `display_mode_select`     | `a3`       | `02 01 <u8>`      | 1 low, 2 medium, 3 high (no off state in this map)              |
| `display_timeout_seconds` | `a4`       | `03 02 <u16 LE>`  | seconds                                                         |
| `temp_unit_switch`        | `a5`       | `02 01 <u8>`      | 0 °C, 1 °F                                                      |
| `device_timeout_minutes`  | `a6`       | `03 02 <u16 LE>`  | minutes                                                         |
| `port_memory_switch`      | `a8`       | `02 01 <u8>`      | 0 / 1                                                           |
| `soc_limits`              | `aa`, `ab` | `02 01 <u8>` each | `aa` max SOC ∈ {80,85,90,95,100}; `ab` min SOC ∈ {1,5,10,15,20} |
| `backup_reserve`          | `ad`, `ae` | `02 01 <u8>` each | `ad` level % (device default 20); `ae` 0 off / 1 on             |
| `outage_alert_switch`     | `b0`       | `02 01 <u8>`      | 0 / 1                                                           |

Captured frames (library; the app produces the same shapes for `a2`):

```text
display_switch on   ff09210003000f0103 a10122 a2020101 …     app: 0103 a10122 a2020101 ✔
display_mode 2                        a3020102
display_timeout 60                    a403023c00
temp_unit °F                          a5020101
device_timeout 120 min                a603027800
port_memory off                       a8020100
soc_limits max 85 / min 1             aa020155 ab020101
soc_limits max 80 / min 5             aa020150 ab020105
backup_reserve 30 % on                ad02011e ae020101        app: 0103 a10122 aa020150 ab020101 ad020114 ae020101
backup_reserve off (level kept 20)    ad020114 ae020100
outage alert on (no fd/fe in app frame)               app: 0103 a10122 b0020101     lib: a10122 b0020101 fd0e…
```

```python
await device.set_display(enabled=True)                 # display_switch
await device.set_display(mode=2)                       # display_mode_select
await device.set_display(timeout_seconds=60)           # display_timeout_seconds
await device.set_temp_unit(unit="fahrenheit")          # temp_unit_switch
await device.set_device_timeout(timeout_minutes=120)   # device_timeout_minutes
await device.set_port_memory(enabled=False)            # port_memory_switch
await device.run_command(cmd="soc_limits", value=85, parm="set_max_soc")
await device.run_command(cmd="soc_limits", value=5,  parm="set_min_soc")
await device.set_backup_reserve(enabled=True, percent=30)   # backup_reserve
await device.set_backup_reserve(enabled=False)              # keeps level from state
await device.run_command(cmd="outage_alert_switch", value=1)

```

`soc_limits` always publishes **both** `aa` and `ab`, filling the untouched limit from
cached state, so two back-to-back single-limit writes race: at 20:36:33 the library sent
`aa 02 01 5a` (90) `ab 02 01 01` (1, stale), then one second later `aa 02 01 50` (80,
stale) `ab 02 01 05` (5), silently reverting max SOC to 80. Set both limits in one call —
`parm_map={"set_max_soc": 80, "set_min_soc": 1}` → `aa020150 ab020101` in a single frame
(verified 20:40:19).

### 0x0093 — Schedule group

| Command               | Field | Payload                                                   |
| --------------------- | ----- | --------------------------------------------------------- |
| `pps_custom_schedule` | `a2`  | blob, see [Schedule blob layouts](#schedule-blob-layouts) |
| `pps_output_schedule` | `a3`  | blob, 6 B per slot                                        |
| `silent_schedule`     | `a4`  | blob, fixed 6 B                                           |

AC output schedule — app created a one-shot entry for 19:55:

```text
ff092a0003000f0093 a10122 a3070401010001ab04 a5020400 fd0e… a8
a3 len=7 type=04 value=01 01 00 01 ab 04   slot 1, active, no repeat, AC on, 1195 min = 19:55
a5 len=2 type=04 value=00                  companion field, always 04 00 in app frames (unmapped)
```

Same entry deactivated (app row toggle):

```text
a3 value=01 00 00 01 ab 04                 slot 1, inactive
```

Schedule deleted (app trash button):

```text
ff09250003000f0093 a10122 a3020400 a5020400 …
a3 len=2 type=04 value=00                  empty schedule
```

Library replication, byte-equivalent to the app frames above:

```python
await device.run_command(cmd="pps_output_schedule", value={
    "slots": [{"active": False, "switch": 1, "time": "23:30", "weekdays": []}]})
# → a3 07 04 01 00 00 01 82 05      0x0582 = 1410 min = 23:30

await device.run_command(cmd="pps_output_schedule", value={})
# → a3 02 04 00                     clear, identical to the app delete frame
```

Reflection: `ac_output_schedule {} → {"slots":[…]} → {}`, plus
`ac_output_next_toggle_time`, `ac_output_next_toggle_switch`,
`ac_output_next_toggle_active`.

Silent (quiet charging) schedule — republished with the values the device already
reported, which proves the byte layout without changing anything:

```text
ff09260003000f0093 a10122 a40704001f2805a401 fd0e… 3e
a4 len=7 type=04 value=00 1f 2805 a401
  00        silent_mode_switch = 0 (disabled)
  1f        weekday bitmask bit0=Mon…bit6=Sun → mon–fri
  28 05     0x0528 = 1320 min = 22:00 start
  a4 01     0x01a4 =  420 min = 07:00 end
```

The app publishes the same blob when the Silent Charging switch is flipped (immediately,
no Save press needed), with switch = 1 and no `fd`/`fe` field:

```text
ff09160003000f0093 a10122 a40704011f2805a401 cc    ack 0893 status 0x00
```

The library emits exactly the same bytes the device reports in telemetry tag `df`:

```python
await device.run_command(cmd="silent_schedule", parm_map={
    "set_silent_mode_switch": 0,
    "set_silent_mode_weekdays": ["mon", "tue", "wed", "thu", "fri"],
    "set_silent_mode_start_minutes": 1320,
    "set_silent_mode_end_minutes": 420,
})
# → a4 07 04 00 1f 2805 a401 — byte-identical to the captured frame above
```

Custom-mode schedule (empty payload accepted, `0893 00`):

```text
ff09210003000f0093 a10122 a2020400 fd0e… aa
```

### 0x0090 — usage mode / backup SOC (ignored)

```text
backup_soc 20 — published      ff09210003000f0090 a10122 a5020114 …
usage_mode "standard" — composed by the library with the AS220 payload shape, never
published by the app: ff09210003000f0090 a10122 a2020100 …
```

Neither frame produces an ack, and `backup_soc` stays `0` in telemetry. The whole
`0090` group appears to be unimplemented on AS510 firmware `1.0.3.6`. The app never
published `0090` in any capture, and the "Standard Mode(UPS)" label on the device page
is not tappable. `usage_mode` telemetry reports `12`, which is **not** in the
`{standard:0, time_of_use:1, self_consumption:2, custom:3}` option set of the shared
command map. The whole group is **not mapped** for `AS510`, so the library
refuses `backup_soc` and `pps_usage_mode` with `Command not supported` before publishing.

### 0x005e — backup charge plan (rejected)

```text
ff09290003000f005e a10122 a3020103 a4020100 a5020101 fd0e… 64
a3 len=2 type=01 value=03   set_plan_id = 3
a4 len=2 type=01 value=00   set_backup_option_select = 0 (backup_switch)
a5 len=2 type=01 value=01   set_backup_option_switch = 1 (on)

ff09290003000f005e a10122 a3020103 a4020101 a5020100 …     storm_guard_select = 1, off

ff093a0003000f005e a10122 a3020103 a4020100 a5020100 a6020101 a70b046400ac5a1b6bbc681b6b …
a6 len=2  type=01 value=01                    set_backup_timestamps = 1 (enabled)
a7 len=11 type=04 value=64 00 ac5a1b6b bc681b6b
      64        set_backup_charge_soc    = 100
      00        set_backup_discharge_soc = 0
      ac5a1b6b  set_backup_start_timestamp   = 0x6a1b5aac (u32 LE)
      bc681b6b  set_backup_end_timestamp     = 0x6a1b68bc (u32 LE)
```

All three are answered by `085e` with status byte `0x04` (payload wrong) and no state
change: the AS220-inherited `005e` layout is not valid for AS510, so treat
`backup_charge_plan`, `backup_charge_storm_guard` and `backup_charge_timestamps` as
unsupported on this firmware. No app control exists for any of them.

The frames above were composed with the `AS220` payload shapes. The `005e` group is not
in the `AS510` map, so all three commands are refused locally and no frame reaches the
device.

### 0x0113 / 0x0115 — Smart Generator settings

Neither message type is in the AS510 map. Both appear only when the Smart Generator page
is used: `0115` is a query the app publishes when the page opens (20:03:52, 20:27:49),
`0113` the write published by Save (20:28:47, after switching the mode segment to
`Manually Start`).

```text
20:03:52 app 0115 ff090d0003000f0115a1012261
20:28:47 app 0113 ff09280003000f0113a10122a2020101a3020100a4020114a5020150a6020101a705040200000007
```

Replies arrive on the state topic as `0915` (settings) and `0913` (write ack):

```text
ff09290003010f091500a10132a2020100a3020100a4020114a5020150a6020101a705040200000018
ff09120003010f091300a10132a2020101c1
```

| Field | Query reply      | Write            | Decode                                          |
| ----- | ---------------- | ---------------- | ----------------------------------------------- |
| `a2`  | `01 00`          | `01 01`          | mode: `0` = Automatically, `1` = Manually Start |
| `a3`  | `01 00`          | `01 00`          | always `0` in these captures                    |
| `a4`  | `01 14`          | `01 14`          | Start SOC 20 %                                  |
| `a5`  | `01 50`          | `01 50`          | Stop SOC 80 %                                   |
| `a6`  | `01 01`          | `01 01`          | always `1` in these captures                    |
| `a7`  | `04 02 00 00 00` | `04 02 00 00 00` | u32 = 2, unidentified                           |

`0915` answers status `00` with the whole setting set, `0913` echoes only `a2`. The
`a4`/`a5` pair is the same 20 % / 80 % pair seen as `14 50` in telemetry tag `c7`, which is
where the map's unconfirmed `generator_start_soc?` / `generator_stop_soc?` entries come from —
the values were never varied, so the tag stays unconfirmed. The write types stay unmapped
because `a3`, `a6` and `a7` never varied and no generator is attached to exercise them.

## Schedule blob layouts

AC output schedule (`0093 a3`, telemetry `0421 de`), repeated 6-byte slots:

```text
byte 0  slot index (1-based)
byte 1  active   0 = disabled, 1 = enabled
byte 2  weekdays bitmask, bit0 = Mon … bit6 = Sun, 0 = once
byte 3  action   1 = AC on (app label "120V | On")
byte 4-5 minutes of day, u16 little endian
```

Silent schedule (`0093 a4`, telemetry `0421 df`), single 6-byte record:

```text
byte 0  switch            0 = disabled, 1 = enabled
byte 1  weekdays bitmask  bit0 = Mon … bit6 = Sun
byte 2-3 start minutes     u16 LE
byte 4-5 end minutes       u16 LE
```

Custom-mode schedule (`0093 a2`) follows the AS220 grouping documented in `mqttmap.py`
(groups → weekdays mask → slots of `load_type`/`start`/`end`); only the empty payload was
exercised on AS510, because custom mode is not selectable on this device. The write is
acked but never mirrored back: tag `dd` appears in no captured `0421`/`0900` frame, so
`pps_custom_schedule` has no telemetry state at all.

## Telemetry frames

| Msgtype                              | Cadence                                                | Content                                         |
| ------------------------------------ | ------------------------------------------------------ | ----------------------------------------------- |
| `0421`                               | ~3 s while a realtime window is open, otherwise slower | live status (see tag table)                     |
| `0900`                               | reply to `0100`                                        | full status, same tags as `0421`, 438 B         |
| `0502`                               | exactly every 300 s, unprompted                        | energy statistics (section below), **unmapped** |
| `0857 0893 0901 0903 085e 0913 0915` | after a command                                        | acks, status byte                               |

Tags seen on the wire in `0421` / `0900`:

| Tag  | Len   | Decodes to                                                                                                                                                                                                                                                                                                                                                                                                 |
| ---- | ----- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `a2` | 33    | `device_sn`, `device_pn`, `sw_version`                                                                                                                                                                                                                                                                                                                                                                     |
| `a3` | 14    | `working_status`, `ac_input_limit_max`, `wifi_signal`, `mtu_size`, `silent_charge_power`                                                                                                                                                                                                                                                                                                                   |
| `a4` | 34    | `ac_output_timer_seconds`, `ac_input_limit`, `ac_frequency`, `device_timeout_minutes`, `display_timeout_seconds`, `display_mode`, `temp_unit_fahrenheit`, `ac_fast_charge_switch`, `display_switch`, `port_memory_switch`, `max_soc`, `min_soc`, `country_code`, `ac_output_timeout_minutes`, `backup_reserve_percent`; byte 31 as two masks: `backup_reserve_switch` (0x01), `outage_alert_switch` (0x02) |
| `a5` | 8     | `temperature`, `battery_status`, `battery_soc`, `battery_soh`                                                                                                                                                                                                                                                                                                                                              |
| `a6` | 14    | `output_power_total`, `ac_input_power_total`, `dc_input_power_total?`, `remaining_time_hours`, `main_battery_soc`, `ac_input_status`, `input_power_total`                                                                                                                                                                                                                                                  |
| `a7` | 12    | `ac_output_power_switch`, `ac_output_power`, `ac_input_plug_status`, `ac_input_power`, `ac_output_timer_remaining_seconds`; byte 6 is `1` only while AC output is on; u16 @1 and @4 mirror `ac_output_power` / `ac_input_power` (r = 1.000)                                                                                                                                                                |
| `a8` | 4     | `dc_input_plug_status?`, `dc_input_power?` — inherited from the Solarix maps, never non-zero here                                                                                                                                                                                                                                                                                                          |
| `aa` | 4     | `usb_status`, `usb_power` — status `0` idle / `1` delivering, power `0` or 3-68 W from the USB tiles at 0 W (separate 5 W phantom draw)                                                                                                                                                                                                                                                                    |
| `c7` | 17    | `generator_start_soc?`, `generator_stop_soc?` — Smart Generator limits (note below)                                                                                                                                                                                                                                                                                                                        |
| `d9` | 44    | `active_tariff?`, `usage_mode?` (both `0x0c`), `backup_soc?`, `backup_charge_soc?`, `backup_discharge_soc?`, `tou_mode_schedule?` (slot-count byte only, always 0), `backup_status?` @6, `backup_start_timestamp?` @7 / `backup_end_timestamp?` @11, `active_backup_start_timestamp?` @15 / `active_backup_end_timestamp?` @19 — every entry at an explicit byte position (note below)                     |
| `dc` | 6     | `port_memory_switch_error?`, `port_memory_switch_error_timestamp?` — inherited from A1783/A1785                                                                                                                                                                                                                                                                                                            |
| `de` | 2 / 7 | `ac_output_schedule` (empty, or the 6-byte slot form)                                                                                                                                                                                                                                                                                                                                                      |
| `df` | 7     | `silent_mode_switch`, `silent_mode_weekdays`, `silent_mode_start_minutes`, `silent_mode_end_minutes`                                                                                                                                                                                                                                                                                                       |
| `f0` | 19    | `unknown_f0.00?` — `0x10` in 1888 of the 1910 frames where `a7` byte 0 reports the AC output enabled and in all 1689 frames where it reports the output disabled at `0`; 15 enabled-at-120 V and 7 enabled-at-240 V frames read `0`, so it tracks neither the switch nor the load                                                                                                                          |
| `f9` | 29    | `sw_version` @0 (`1.0.3.6`), `hw_version` @24 (`0.3.4.5`) — the `AS510` map decodes nothing else in this tag, and `expansion_packs` is not published for this model                                                                                                                                                                                                                                        |
| `fd` | 15    | `transaction_id` (ASCII ms timestamp)                                                                                                                                                                                                                                                                                                                                                                      |
| `fe` | 5     | `msg_timestamp` (u32 LE)                                                                                                                                                                                                                                                                                                                                                                                   |
| `a1` | 1     | constant, source byte: `0x22` on published commands (`0057`/`0093`/`0100`/`0101`/`0103`/`0113`/`0115`), `0x34` on telemetry (`0421`/`0900`/`0857`), `0x12` on `0402`/`0502`, `0x32` on command acks (`0893`/`0901`/`0903`/`0913`/`0915`/`085e`)                                                                                                                                                            |

Still unmapped in `0421`/`0900` (Appendix B): `a1` (constant), `a9`, `b7`, `c6`, `d8`, `e0`,
`f8`, `fa`, and message type `0502` (section below). Tag ids are msgtype-scoped: `c6`, `e0`,
`f8` and `fa` are used by other Anker models only in `0405`/`0840` payloads, so their names do
not carry over to `0421` and naming them here would invent state keys. `a9` has two
conflicting precedents (`pv_2_status`/`pv_2_power` in A1782, `pv_limit_total?` in
A17C5/AE100/AE103) and reads `00 00 00` on this unit, so it stays unnamed.

`d9` needs pinned offsets: the `AS220` list layout strides through the field and lands its
three switch bytes and four epoch slots one to three bytes off on this unit, which publishes
`backup_switch 237` and `active_backup_end_timestamp 4294901760`. Pinned to the payload the
coherent u32 LE epoch pair sits at 7/11 (`1796946413 → 1796950013`, exactly 1 h) in the 332
frames up to 19:46:52 and is gone from 19:46:53 on, i.e. it expired; nothing else in the frame
records a plan, and this firmware refuses the `005e`/`0090` writes that would create one, hence
the `?` suffix on every `d9` name. Byte 23 (`0xff` while idle, `50`/`52`/`53`/`114` in frames
after app activity) and the `0xff` runs from byte 31 on stay undecoded.

The entry also inherits two family info decoders, `0503` (`_AS220_0503`, `?`-suffixed energy
totals only) and `0830` (`_PPS_VERSIONS_0830`, `hw_version`/`sw_version` — the same two names
`0421` already reports with the same values). Neither appeared in either capture (observed
device→host types: `0402`, `0421`, `0502`, `0900` plus the `0857`/`0893`/`0901`/`0903`/`0913`/
`0915`/`085e` acks), so both are untested here.
The `AS220` `0425` and `0504` blocks are deliberately **not** mapped for `AS510`: this
firmware never sent them, and their names (`battery_soc`, `ac_input_power`,
`backup_start_timestamp`, `backup_end_timestamp`) would feed interval samples into live `0421`
state.

`b7` mirrors the AC input limit: `04 01 b004 0000 00` → `0x04b0 = 1200 W`, equal to `a4`'s
`ac_input_limit` (the `a3` field of that name is `ac_input_limit_max` = 1800 W).

The `?` suffix marks fields the map publishes **without on-device confirmation**. `a8` and
`dc` are taken byte for byte from the Solarix `0421` maps (A1763/A1765/A1783/A1785), where
those offsets hold the DC input plug state and the output-port-memory fault code plus its
restore time; the S5000 has no DC input and never raised that fault, so the bytes read `00`
in every captured frame and cannot be checked against the app — the same reasoning puts `?`
on `dc_input_power_total?` (a6 @4, always 0 on a unit with no DC input) and on
`tou_mode_schedule?` (d9 @5, empty in every frame because no control can write a TOU plan
here). `c7` comes from the Smart Generator page: bytes 1-2 (`14 50` = 20 % / 80 %) equal the
`0113` payload recorded on Save, but the values were never varied, so both soc fields stay
unconfirmed (byte 0 = `20` has no observed meaning). Command tags are a separate namespace:
the `0103` `a8` write sets `port_memory_switch` and is unrelated to telemetry `a8`.

### 0x0502 — 5-minute energy statistics

472 B, pushed unprompted on the state topic exactly every 300 s (`19:48:47`, `19:53:47`,
`19:58:47`, …). 24 TLV fields; every payload carries type byte `04` except `a1` (one raw
byte, no type byte) and `fd`/`fe` (`03`, u32 LE epoch). No ack frame is ever sent (`0d02`
does not appear). Field dump of an idle frame (20:53:47); offsets below are counted after the type byte:

```text
a1 01 12                       constant
a2 21 04201141504344515a513058585858585858585800054153353130000300010006
                               same layout as the `0421` `a2` identity block, but its leading version byte reads `00`
                               (`APCDQZQ0XXXXXXXXX`: the captured serial masked in place)
a3 04 040c0001                 constant
a4 0c 0400521500000000bc130000 byte 1 = SOC (0x52 = 82); byte 2 = 21;
                               u16 @5 = AC charge/total sample (0 idle, 0x04be = 1214 charging);
                               u16 @7 fluctuates between 0x13b6 and 0x1440, not monotonic, unidentified
a5 17 all zero
a6 23 04000021160100…          u16 @0 = AC discharge sample (53 loaded, 0 while charging);
                               u16 @2 = cumulative counter (below); `64 00` at @6 while charging
a7 14 045200…                  byte 0 = SOC
a8 20 045200…                  byte 0 = SOC; `64 00` pairs appear at @6 and @18 in
                               some frames
a9 13 040000…                  u16 @0 = AC charge/total sample; `c8 00`/`64 00` (200/100) at
                               @6/@12/@18 while charging
aa 17 040000…                  same layout as `a9`
ab ac ad ae af 0b 040000…            all zero; the same ids are the USB-C2/C3 and USB-A1/A2
                               status+power slots in Solarix `0421` maps, but the interval
                               slot width differs, so they stay unnamed here
b0 0b 040000445b000000000000   u16 @2 = 23364, constant all session
b1 0b 040000343a000000000000   u16 @0 = AC discharge sample; u16 @2 = cumulative counter
                               (below); `64 00` at @6 while charging
b2 0b 04000080d4000000000000   u16 @2 = 54400, constant (same id is `dc_output_power_*` in
                               five Solarix `0421` maps, which a constant does not fit)
b3 0b 0400006c07000000000000   u16 @2 = 1900 in this frame; it steps +100 in single jumps (below)
c0 1f 040000…                  two identical 6-byte groups of (power, energy); this idle frame
                               carries all-zero groups, while the loaded and charging frames
                               carry (17,14) (38,32) (39,32) (39,33) (111,93) (132,110)
                               (192,160) (211,176) (308,257) (587,489) (1214,1012): the second
                               number is the first × 300/3600 × 10 (exact within rounding for
                               every pair), i.e. window power in W and window energy in 0.1 Wh
c1 13 040000…                  same group form, tracking the battery-side share: equal to `c0`
                               while idling on the grid (39,33), far below it while AC charging
                               (21,18 against 1214,1012)
c2 35 040000…                  group slots of the same (power, energy) shape; the value at
                               @0 is the `c1` window energy in all 46 frames, the slot at @24
                               carries a window energy of either group (the `c1` figure while
                               charging, the `c0` figure from 22:03:48 on); all other slots zero
fd 05 035c111b6b               u32 LE epoch, +300 s per frame
fe 05 03ac571b6b               u32 LE epoch, `fe = fd + 18000`
```

The power fields split by direction, which only shows once charging and discharging are
separated: `a6 @0` and `b1 @0` carry the **discharge** sample (53 with the 120 V load on,
`00 00` while the unit was charging), while `a4 @5`, `a9 @0` and `aa @0` carry the **charge**
sample (0 unloaded, 1213–1214 against a measured `ac_input_power` of 1214). With no charge
current both read the same number, which is why load-only captures look like one duplicated
field. Each pair tracks its own decoded state with r = 1.000 across the aligned frames. These
are window samples, not instantaneous values: at 21:28:48 every one of them read 56 while
`ac_output_power` was 39, because the window still held the tail of the charge episode.

`a6 @2` and `b1 @2` are u16 counters that move in steps of 100, and nothing in the window data
predicts when. Across the 46 recorded frames (19:33:47 → 23:23:47) `a6 @2` ran 5565 → 7365 and
`b1 @2` 14800 → 16300, stepping together in the frames at 20:43:47, 21:18:47, 21:23:47,
21:28:48, 21:38:47, 21:48:47, 22:03:48, 22:08:47, 22:18:48, 22:23:47, 22:33:47, 22:38:47,
22:43:47, 22:53:47, 23:08:48 and 23:18:47 — tick gaps of 2100, 300, 301, 599, 600, 901, 299,
601, 301, 900, 300, 301, 600, 900 and 600 s, with one frame carrying two steps. They do not
always move together, and neither one is cumulative: at 22:13:47 `a6 @2` stepped alone while
`b1 @2` held, and at 22:28:47 and 22:48:47 `b1 @2` stepped **down** by 100 with `a6 @2` flat,
each of those two frames also carrying a +100 step of `b3 @2` (1900 → 2000 → 2100 → 2200).
Energy does not explain them: the 19:48:47 window carried 48.9 Wh of AC charging and the
21:13:47 window 25.7 Wh, both with no tick, while the 21:38:47 and 21:48:47 ticks fall in
frames whose only measured flow is the 39 W load (3.3 Wh windows), and the 21:23:47 tick sits in
a 101.2 Wh window. A fixed period does not either: under a steady 39 W discharge they tick every
600 s (a +100 per 0.1 min run-time quantum), yet during the 21:18–21:28 charge episode they tick
every 300 s, and 21:53:47 and 21:58:47 stay flat in the middle of that same discharge. They
therefore accumulate some per-window quantity in steps of 100 whose rate differs between charge
and discharge, with at least one of them able to run down again; settling units needs a long
steady episode of each — roughly 30 min at a known constant load, then 30 min of constant
charging — read out in every frame. `b0 @2 = 23364` and `b2 @2 = 54400` never moved in any
frame, so they are the only constants in this group.

The message stays **unmapped**: no `0421`-scoped precedent matches these tags in width and type
byte, so every name would be invented, and the fields that do read as power and energy (the
`a4`/`a6`/`a9`/`aa`/`b1` samples, the `c0`–`c2` window groups) are interval samples that would
overwrite the live `0421` state names they decode into. The same reasoning is why the `AS220`
`0425`/`0504` blocks are not inherited for this model. Of the two family decoders the entry
does keep, `0503` publishes only `?`-suffixed energy totals and `0830` republishes
`hw_version`/`sw_version`, which `0421` reports with the same values.

## Device behaviour notes

- Any `0103` write lights the display: `display_switch` reported `1` right after a
  `soc_limits` command even though the command never touched `a2`. Restore with
  `display_switch=false` or wait out `display_timeout_seconds`.
- `soc_limits` always re-sends **both** SOC limits, filling an untouched limit from cached
  state: one call carrying both limits is safe, two back-to-back single-limit calls are not
  (race and byte evidence under 0x0103).
- The app's AC charge-limit picker is a ± stepper over 100–1800 W in **10 W** steps; one
  press plus Save publishes a single `0101 a4` frame (`a4 03 02 ba04` = 1210 W) and the
  library writes the identical shape (`b004` = 1200 W).
- `backup_reserve` sends level and switch together (`ad` + `ae`); the app includes the
  SOC limits (`aa`/`ab`) in the same frame because its page edits all four at once.
- Grid Outage Alert is a plain `0103 b0` write; the app sends the field alone
  (`ff09110003000f0103 a10122 b0020101`, 17 B, no `fd`/`fe`), the library appends its
  transaction id — both are acked `0903 00` and flip bit 1 of the `a4` switch bitmask.
- The countdown timer only runs while AC output is on: with the output on, telemetry
  reports `ac_output_timer_seconds` (1200 at 20:36:30); with the output off the device
  still acks `0101 a3`, but no timer state appears and the app's Countdown AC Off row
  never shows a remaining-time value.
- Deleting an AC output schedule sends `a3 02 04 00`, i.e. an empty blob rather than a
  delete flag.
- Realtime windows expire; re-arm with `realtime_trigger(timeout=300)` when telemetry
  goes quiet.
- Status byte `0x01` is not a failure: `0101 a7 → 0` (fast charge off) was answered
  `0901 01` at 20:40:15 and the device applied it anyway (`ac_fast_charge_switch 1 → 0`
  one second later). Statuses seen so far: `00` ok, `01` accepted with note, `04` payload
  wrong.
- Some settings have no app readout: the S5000 device page carries no temperature field,
  so `temp_unit_switch` only moves the unit on the unit's own display; the countdown has
  no remaining-time display; `pps_custom_schedule` has no state at all.
- The app adds `a5 02 04 00` to its AC output schedule frames (`0093 a3`) but not to the
  silent-schedule frame (`0093 a4`); the field is undefined in the AS510 map and not
  required — library frames without it are accepted identically.
- Pages batch their writes, and only some switches do not: the charge-limit stepper, the SOC
  page and the Silent Charging switch publish on **Save** (enable at 20:25:31 produced
  nothing, the `0093 a4` frame follows the Save at 20:25:43), while Grid Outage Alert
  publishes on the flip itself (20:14:07, 20:14:38, 20:14:49).
- The Silent Charging page has no power control; `silent_charge_power` (telemetry `a3`)
  is reported (`1000` W) but never written by the app.
- Smart Generator does use MQTT, but only from its own page: opening the page publishes
  the `0115` query and Save publishes the `0113` write (see 0x0113 / 0x0115). Switching
  the mode segment while the page is closed publishes nothing; the app keeps the state
  local until that page's Save runs.
- Smart AC Output Mode moves the device through MQTT: every `ac_output_timeout_minutes`
  change in the capture is tied to a published `0101 aa 03 02 <u16 minutes>` frame (60, 720,
  0, 720, 30, 720 at 19:45:14, 19:47:01, 20:29:32, 20:30:00, 20:36:30 and 20:40:16), each
  acked `0901 00`, and each library write shows up in the app once the device reports
  upstream. Opening the page and scrolling the wheel at 20:29:23 published nothing on its
  own. The wheel offers 6/8/12/24 Hr plus `Never`, matching
  `VALUE_OPTIONS [0,15,30,…,720,1440]`.
- Raising `max_soc` above the current SOC starts AC charging inside one telemetry frame:
  `soc_limits` max `80 → 100` at 21:08:51 (`aa 02 01 64 ab 02 01 01`) moved `ac_input_power`
  from 39 W (the attached 120 V load) to 1212–1270 W, i.e. the whole `ac_input_limit`.
  Restoring max `→ 80` at 21:10:03 stopped it and the input power fields decay through an 83 W
  sample one frame later. The library drove the identical pair again at 21:18:26 and restored
  it at 21:24:10 to hold a seven-minute charge window for the `0502` counter analysis, with the
  same input response. The same mechanism explains the 19:45 window: `ac_charge_limit 1800`
  plus `ac_fast_charge_switch 1` measured 1633–1694 W of input.
- `0421 d8` reports the power the AC stage moves rather than the load watts: two u16
  copies equal `ac_input_power` while charging (r = 0.997, up to 1694 W) and three u16
  copies sit at 23–31 with the output enabled and unloaded and at 48–57 with a 39 W load
  (r = 0.97 vs `ac_output_power`) — conversion overhead / apparent power. Unmapped: the
  first pair would clobber `ac_input_power`.

## App control inventory

Reachable controls on firmware `1.0.3.6` — the device page, plus the Settings page
opened by the header icon at window point `(366,123)` — mapped to the MQTT command
each one drives:

| App control                                            | Shown value                    | MQTT command                                        | Payload evidence                                                    |
| ------------------------------------------------------ | ------------------------------ | --------------------------------------------------- | ------------------------------------------------------------------- |
| 120V AC / 240V AC tiles (Control)                      | off                            | `0101 a2` ac_output_switch                          | app frame captured                                                  |
| AC Output Schedule → Add Timing, row toggle, trash     | no schedule                    | `0093 a3` pps_output_schedule                       | app frames: create, deactivate, delete                              |
| Countdown AC Off                                       | –                              | `0101 a3` ac_output_timer                           | app frame captured (1200 s)                                         |
| Screen Display                                         | off                            | `0103 a2` display_switch                            | app frame captured                                                  |
| Settings → AC Input Setting                            | 1200 W (± stepper, 100-1800 W) | `0101 a4` ac_charge_limit                           | app frame captured (1210 W); fast charge library-verified           |
| Settings → Silent Charging                             | Off                            | `0093 a4` silent_schedule                           | app frame captured (switch on), library no-op byte-identical        |
| Settings → SOC Settings                                | 1%-80%, Backup Reserve row     | `0103 aa`/`ab` soc_limits, `ad`/`ae` backup_reserve | app + library frames, both acked                                    |
| Settings → Smart AC Output Mode                        | 12Hr                           | `0101 aa` ac_output_timeout_minutes                 | `aa 03 02 d002` / `aa 03 02 0000` both acked `0901 00`              |
| Settings → Output Port Memory Switch                   | on                             | `0103 a8` port_memory_switch                        | library-verified                                                    |
| Settings → Device Timeout                              | 1Hr                            | `0103 a6` device_timeout_minutes                    | wheel 30min/1/2/4/6 Hr; map options include 0/12/24 Hr              |
| Settings → Screen Brightness                           | High                           | `0103 a3` display_mode_select                       | library-verified (3 = high)                                         |
| Settings → Screen Timeout                              | 30s                            | `0103 a4` display_timeout_seconds                   | wheel 10/20/30s, 1/5/30 min = `VALUE_OPTIONS` exactly               |
| Settings → Grid Outage Alert                           | Off                            | `0103 b0` outage_alert_switch                       | app + library frames; mirrors in `a4` bitmask bit1                  |
| Settings → Smart Generator                             | Automatically / Manually Start | `0115` query / `0113` write, not in the AS510 map   | page open `0115` 20:03:52, Save `0113` 20:28:47; SOC mirror in `c7` |
| Settings → Grid Code Setting → Region Selection → Area | –                              | none in the AS510 map                               | telemetry reports `ac_frequency 60` from tag `a3`                   |
| "Standard Mode(UPS)" label (device page)               | Standard Mode(UPS)             | `0090` group                                        | label is not tappable; device ignores `0090`                        |
| PV / USB tiles (Input / Output)                        | 0 W                            | none in the AS510 map                               | read-only tiles                                                     |

No app control exists anywhere for the backup charge plan or storm guard, matching
the device's rejection of the `005e` group.

The **Backup Reserve** picker inside SOC Settings is the only backup-related control the
S5000 exposes, and it is a different command (`0103 ad`/`ae`) from the `005e` backup
charge plan and `0090` backup SOC that this firmware refuses.

## Reproduction harness

`mqtt_payload_probe.py` (repo root) keeps one authenticated MQTT session, records
every message with a per-field breakdown, and executes library commands from a JSON
inbox so app traffic and library traffic can be compared in the same timeline:

```bash
.venv/bin/python mqtt_payload_probe.py            # service-friendly, prints "MQTT: connected"
```

Outputs: `/tmp/mqtt_capture.jsonl` (`ts`, `topic`, `msgtype`, `len`, `hex`,
per-field `tag/len/value`, decoded `values`), `/tmp/mqtt_changes.log` (merged-state
diffs), `/tmp/mqtt_notes.log` (step markers), `/tmp/mqtt_inbox.json` (command queue),
`/tmp/mqtt_inbox_result.jsonl` (results).

Inbox step shapes used throughout this specification:

```json
[
  {
    "method": "run_command",
    "kwargs": { "cmd": "ac_output_switch", "value": "ac_240v" }
  },
  {
    "method": "run_command",
    "kwargs": { "cmd": "soc_limits", "value": 85, "parm": "set_max_soc" }
  },
  {
    "method": "run_command",
    "kwargs": {
      "cmd": "silent_schedule",
      "parm_map": {
        "set_silent_mode_switch": 0,
        "set_silent_mode_weekdays": ["mon", "tue", "wed", "thu", "fri"],
        "set_silent_mode_start_minutes": 1320,
        "set_silent_mode_end_minutes": 420
      }
    }
  },
  { "method": "set_display", "kwargs": { "mode": 2 } },
  {
    "method": "run_command",
    "kwargs": { "cmd": "pps_output_schedule", "value": {} }
  }
]
```

`publish_hex` sends a hand-composed frame verbatim, used for encodings before they were
mapped (the checksum is the XOR of all preceding bytes, and the length field counts it):

```json
[
  {
    "method": "publish_hex",
    "kwargs": {
      "hex": "ff091c0003000f0103a10122ad02011eae020101fe05031c4e1b6ba0"
    }
  }
]
```

Method availability comes from `SolixMqttDevicePps`: `set_ac_output`, `set_display`,
`set_temp_unit`, `set_device_timeout`, `set_charge_limit`, `set_fast_charging`,
`set_port_memory`, `set_backup_charge`, `set_backup_charge_plan`, `set_backup_reserve`,
`set_max_load`,
`set_light`, `set_display_theme`, `set_dc_output`, plus the generic `run_command` and
`realtime_trigger`.

## Appendix A — published frame log

Selected evidence, in chronological order (the app and the library interleave from 19:47 on):
one row per control and per ack status, `fd`/`fe` fields differing per message by design. The
two capture sessions published 267 request frames — 260 distinct byte for byte, the 7 repeats
being frames with no transaction id. 91 of them are quoted below; the accounting after the log
names every remaining frame.

```text
19:36:21 app 0103 ff09210003000f0103a10122a2020101fd0e003137393639343933383038343436
19:36:29 app 0101 ff09210003000f0101a10122a2020102fd0e003137393639343933383933373634
19:37:11 app 0101 ff09210003000f0101a10122a2020101fd0e003137393639343934333133303537
19:37:19 app 0101 ff09210003000f0101a10122a2020100fd0e00313739363934393433393430363a
19:39:32 app 0101 ff09210003000f0101a10122a2020101fd0e003137393639343935373233343434
19:39:53 app 0101 ff09240003000f0101a10122a30503b0040000fd0e003137393639343935393339313387
19:40:43 app 0101 ff09210003000f0101a10122a2020100fd0e00313739363934393634333233393f
19:41:19 app 0103 ff09210003000f0103a10122a2020101fd0e003137393639343936373934373937
19:41:31 app 0103 ff09210003000f0103a10122a2020100fd0e00313739363934393639303939363d
19:44:15 lib 0101 ff09210003000f0101a10122a2020102fd0e00313739363934393835353532343f
19:44:16 lib 0101 ff09240003000f0101a10122a3050358020000fd0e00313739363934393835363032396d
19:44:16 lib 0101 ff09210003000f0101a10122a2020100fd0e00313739363934393835363533343f
19:44:17 lib 0103 ff09210003000f0103a10122a2020101fd0e003137393639343938353730333935
19:44:17 lib 0103 ff09210003000f0103a10122a2020100fd0e00313739363934393835373534333c
19:45:10 lib 0103 ff09210003000f0103a10122a5020101fd0e003137393639343939313031323138
19:45:10 lib 0103 ff09210003000f0103a10122a3020102fd0e00313739363934393931303632353e
19:45:11 lib 0103 ff09220003000f0103a10122a403023c00fd0e003137393639343939313131333004
19:45:11 lib 0103 ff09220003000f0103a10122a603027800fd0e003137393639343939313136333346
19:45:12 lib 0103 ff09210003000f0103a10122a8020100fd0e003137393639343939313231333731
19:45:12 lib 0101 ff09220003000f0101a10122a403020807fd0e003137393639343939313236343234
19:45:13 lib 0101 ff09210003000f0101a10122a7020101fd0e00313739363934393931333134363a
19:45:13 lib 0103 ff09250003000f0103a10122aa020155ab020101fd0e0031373936393439393133363531cd
19:45:14 lib 0101 ff09220003000f0101a10122aa03023c00fd0e00313739363934393931343135360d
19:46:57 lib 0103 ff09210003000f0103a10122a5020100fd0e003137393639353030313733313639
19:46:57 lib 0103 ff09210003000f0103a10122a3020103fd0e003137393639353030313738323230
19:46:58 lib 0103 ff09220003000f0103a10122a403021e00fd0e00313739363935303031383332372a
19:46:58 lib 0103 ff09220003000f0103a10122a603023c00fd0e003137393639353030313838333106
19:46:59 lib 0103 ff09210003000f0103a10122a8020101fd0e003137393639353030313933333738
19:46:59 lib 0101 ff09220003000f0101a10122a40302b004fd0e00313739363935303031393834328b
19:47:00 lib 0101 ff09210003000f0101a10122a7020100fd0e003137393639353030323033343739
19:47:00 lib 0103 ff09250003000f0103a10122aa020150ab020101fd0e0031373936393530303230383532c4
19:47:01 lib 0101 ff09220003000f0101a10122aa0302d002fd0e0031373936393530303231333537e7
19:47:58 lib 0090 ff09210003000f0090a10122a5020114fd0e0031373936393530303738393437b8
19:47:59 lib 005e ff09290003000f005ea10122a3020103a4020100a5020101fd0e003137393639353030373934353164
19:51:18 app 0093 ff092a0003000f0093a10122a3070401010001ab04a5020400fd0e0031373936393530323738393335a8
19:51:45 app 0093 ff092a0003000f0093a10122a3070401000001ab04a5020400fd0e0031373936393530333034393338ae
19:52:48 app 0093 ff09250003000f0093a10122a3020400a5020400fd0e00313739363935303336373932390e
19:53:02 lib 0093 ff09260003000f0093a10122a30704010000018205fd0e00313739363935303338323339312e
19:53:12 lib 0093 ff09210003000f0093a10122a3020400fd0e0031373936393530333932393133aa
19:53:46 lib 0093 ff09210003000f0093a10122a3020400fd0e0031373936393530343236343637ac
19:54:34 lib 0093 ff09260003000f0093a10122a40704001f2805a401fd0e00313739363935303437343034363e
19:54:34 lib 0093 ff09210003000f0093a10122a2020400fd0e0031373936393530343734353535aa
19:54:35 lib 005e ff09290003000f005ea10122a3020103a4020101a5020100fd0e003137393639353034373530353960
19:55:13 lib 0103 ff09250003000f0103a10122aa020150ab020105fd0e0031373936393530353133363233cd
19:55:14 lib 0103 ff09250003000f0103a10122aa020150ab020101fd0e0031373936393530353134313239c3
19:55:35 lib 0103 ff09250003000f0103a10122aa020150ab020105fd0e0031373936393530353335363635cb
19:56:01 lib 0103 ff09250003000f0103a10122aa020150ab020101fd0e0031373936393530353631323038c1
19:56:16 lib 0103 ff09210003000f0103a10122a2020100fd0e00313739363935303537363733373b
20:03:52 app 0115 ff090d0003000f0115a1012261
20:06:37 lib 005e ff093a0003000f005ea10122a3020103a4020100a5020100a6020101a70b046400ac5a1b6bbc681b6bfd0e00313739363935313139373130363b
20:10:43 app 0101 ff09220003000f0101a10122a40302ba04fd0e00313739363935313434333434398c
20:10:53 lib 0101 ff09220003000f0101a10122a40302b004fd0e003137393639353134353239363888
20:11:47 app 0103 ff09240003000f0103a10122aa020150ab020101ad020114ae020101fe0503d34d1b6b0e
20:13:09 lib 0103 ff091c0003000f0103a10122ad02011eae020101fe05031c4e1b6ba0
20:13:33 lib 0103 ff091c0003000f0103a10122ad020114ae020100fe05033d4e1b6b8a
20:14:07 app 0103 ff09110003000f0103a10122b0020101d9
20:14:38 app 0103 ff09110003000f0103a10122b0020100d8
20:20:03 lib 0103 ff09250003000f0103a10122ad02011eae020101fd0e003137393639353230303331373486
20:20:17 lib 0103 ff09250003000f0103a10122ad020114ae020100fd0e003137393639353230313736393287
20:23:57 lib 0103 ff09210003000f0103a10122b0020101fd0e003137393639353232333730393527
20:24:08 lib 0103 ff09210003000f0103a10122b0020100fd0e003137393639353232343836313623
20:25:43 app 0093 ff09160003000f0093a10122a40704011f2805a401cc
20:26:15 lib 0093 ff09260003000f0093a10122a40704001f2805a401fd0e003137393639353233373532393536
20:27:49 app 0115 ff090d0003000f0115a1012261
20:28:47 app 0113 ff09280003000f0113a10122a2020101a3020100a4020114a5020150a6020101a705040200000007
20:29:59 lib 0101 ff09220003000f0101a10122aa03020000fd0e003137393639353235393936313136
20:30:00 lib 0101 ff09220003000f0101a10122aa0302d002fd0e0031373936393532363030313137e6
21:08:51 lib 0103 ff09250003000f0103a10122aa020164ab020101fd0e0031373936393534393331363637f5
21:10:03 lib 0103 ff09250003000f0103a10122aa020150ab020101fd0e0031373936393535303033323931c5
```

Ack frames:

```text
0857 ff090e0003010f085700a101343e
0893 ff090e0003010f089300a10132fc
0901 ff090e0003010f090100a101326f
0903 ff090e0003010f090300a101326d
085e ff090e0003010f085e04a1013235     status 0x04 = payload wrong
0901 ff090e0003010f090101a101326e     status 0x01 = accepted with note (fast charge off applied)
0915 ff09290003010f091500a10132a2020100a3020100a4020114a5020150a6020101a705040200000018
0913 ff09120003010f091300a10132a2020101c1
```

Not repeated above:

- 135 periodic request publishes that only re-arm the telemetry window: 75 × `0100` status
  request, 60 × `0057` realtime trigger, all of a shape tabulated above.
- 38 verification-sweep repeats (22 × `0103`, 11 × `0101`, 5 × `0093`) of the same shapes, from
  the two batches described under Verification sweep.
- 3 publishes byte-identical to a frame already quoted (the app sent the same `0103 b0` and
  `0115` payloads twice each, and `0100` twice in the same second).

Library re-test against the published map (22:41:28–22:43:13): every frame that session published,
each acked `0901 00` / `0903 00` / `0893 00` and each value restored in the following frame;
the reflections this session produced are the ones quoted for `backup_reserve_switch`,
`outage_alert_switch` and the 1210 W charge limit:

```text
22:41:28 0101 ff09220003000f0101a10122a40302ba04fd0e003137393639363034383832323787   ac_charge_limit 1210
22:41:28 0101 ff09220003000f0101a10122a40302b004fd0e00313739363936303438383733318f   restore 1200
22:41:44 0103 ff09210003000f0103a10122a8020100fd0e003137393639363035303432353734   port_memory_switch off
22:41:44 0103 ff09210003000f0103a10122a8020101fd0e003137393639363035303437363135   restore on
22:41:46 0103 ff09250003000f0103a10122ad020114ae020101fd0e003137393639363035303632363883   backup_reserve on, level 20
22:41:46 0103 ff09250003000f0103a10122ad02011eae020101fd0e003137393639363035303637373184   backup_reserve on, level 30
22:41:47 0103 ff09250003000f0103a10122ad020114ae020100fd0e00313739363936303530373237368c   restore off, level 20
22:41:49 0103 ff09210003000f0103a10122b0020101fd0e00313739363936303530393738342b   outage_alert_switch on
22:41:50 0103 ff09210003000f0103a10122b0020100fd0e00313739363936303531303238382b   restore off
22:42:11 0101 ff09210003000f0101a10122a7020101fd0e003137393639363035333138323337   ac_fast_charge_switch on
22:42:12 0101 ff09210003000f0101a10122a7020100fd0e00313739363936303533323332373a   ac_fast_charge_switch off
22:42:13 0103 ff09250003000f0103a10122aa020155ab020105fd0e0031373936393630353333383333c6   soc_limits 85 / 5
22:42:14 0103 ff09250003000f0103a10122aa020150ab020101fd0e0031373936393630353334333337cf   restore 80 / 1
22:42:16 0093 ff09260003000f0093a10122a40704011f2805a401fd0e003137393639363035333638343530   silent_schedule on
22:42:17 0093 ff09260003000f0093a10122a40704001f2805a401fd0e003137393639363035333733343937   silent_schedule off
22:42:26 0103 ff09210003000f0103a10122a2020101fd0e00313739363936303534363836393e   display_switch on
22:42:27 0103 ff09210003000f0103a10122a2020100fd0e003137393639363035343733373538   display_switch off
22:42:27 0101 ff09210003000f0101a10122a7020101fd0e00313739363936303534373838303f   a7 on via set_backup_charge (upstream alias)
22:42:41 0101 ff09210003000f0101a10122a7020100fd0e003137393639363035363139313331   ac_fast_charge_switch off
22:43:13 0093 ff09210003000f0093a10122a3020400fd0e0031373936393630353933343632a5   pps_output_schedule delete
```

## Appendix B — unmapped wire tags

Present on the wire in `0421`/`0900` frames, undecoded by the AS510 map:

| Tag    | Len         | Sample value (type-04 blob unless noted)                                                                                              |
| ------ | ----------- | ------------------------------------------------------------------------------------------------------------------------------------- |
| `a9`   | 4           | `000000`; conflicting precedent in A1782 vs A17C5/AE100/AE103 — see Telemetry frames                                                  |
| `b7`   | 7           | `01 b0040000 00` → mirrors `ac_input_limit` (1200 W)                                                                                  |
| `c6`   | 30          | all zero                                                                                                                              |
| `d8`   | 38          | `00 00 ff 00 05 …`; two u16 = AC charge power (r 0.997), three u16 = total AC power incl. overhead (23–31 idle, 48–57 at a 39 W load) |
| `e0`   | 2           | `00`                                                                                                                                  |
| `f8`   | 7           | `01 00 28 0a 14 00`                                                                                                                   |
| `fa`   | 21          | `01 01 01 01 00 df1f0000…`                                                                                                            |
| `0502` | 472 B frame | energy statistics — see [0x0502 5-minute energy statistics](#0x0502--5-minute-energy-statistics)                                      |

The `d8` total-power slots and the `0502` cumulative counters (`a6 @2`, `b1 @2`) are only
partly identified; `b0`/`b2`/`b3` and the `c0`–`c2` groups of `0502` carry the interval energy
in unnamed slots. All of them are recorded so that later captures can be diffed against them
rather than rediscovered.
