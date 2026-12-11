#!/usr/bin/env python
"""Live MQTT payload probe for the Anker SOLIX S5000 (AS510).

Subscribes to the device data and command topics, records every message with a
full field breakdown to /tmp/mqtt_capture.jsonl, logs merged-status value changes
to /tmp/mqtt_changes.log, and executes library commands read from an inbox file
(/tmp/mqtt_inbox.json) so app-generated payloads can be replayed from the library.

Inbox format: JSON list of steps, each
  {"id": "any", "method": "set_display", "args": [...], "kwargs": {...}}
Steps are executed in order; the inbox file is removed after processing and the
per-step results are appended to /tmp/mqtt_inbox_result.jsonl. Output paths can be
overridden with MQTT_PROBE_CAPTURE, MQTT_PROBE_CHANGES, MQTT_PROBE_INBOX,
MQTT_PROBE_INBOX_RESULT and MQTT_PROBE_NOTES. Unit serials are masked in every written
line (plain and hex-encoded inside frames) unless MQTT_PROBE_MASK_SN=0 is set.
"""

import asyncio
import json
import logging
import os
from datetime import datetime
from pathlib import Path

from aiohttp import ClientSession

import common
from anker_solix_api import api
from anker_solix_api.mqtt_factory import SolixMqttDeviceFactory
from anker_solix_api.mqtttypes import DeviceHexData

CAP = os.environ.get("MQTT_PROBE_CAPTURE", "/tmp/mqtt_capture.jsonl")
CHG = os.environ.get("MQTT_PROBE_CHANGES", "/tmp/mqtt_changes.log")
INBOX = os.environ.get("MQTT_PROBE_INBOX", "/tmp/mqtt_inbox.json")
INBOX_OUT = os.environ.get("MQTT_PROBE_INBOX_RESULT", "/tmp/mqtt_inbox_result.jsonl")
NOTE = os.environ.get("MQTT_PROBE_NOTES", "/tmp/mqtt_notes.log")
MASK_SN = os.environ.get("MQTT_PROBE_MASK_SN", "1") != "0"

SESSION: logging.Logger = logging.getLogger("Probe")
SESSION.addHandler(logging.StreamHandler())
SESSION.setLevel(logging.WARNING)


def _append(path: str, text: str) -> None:
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(text)


def _now() -> str:
    return datetime.now().strftime("%H:%M:%S")


# Serials seen this run; every line the probe writes is masked against them.
SNS: set[str] = set()


def mask_line(line: str, sns) -> str:
    """Strip unit serials from an output line, plain and inside frame hex."""
    if not MASK_SN:
        return line
    for sn in sns:
        if not isinstance(sn, str) or len(sn) <= 8:
            continue
        tail = sn[8:]
        line = line.replace(tail, "X" * len(tail)).replace(
            tail.encode().hex(), "58" * len(tail)
        )
    return line


def log(msg: str, path: str = CHG) -> None:
    """Print and append one timestamped line to the given log file."""
    line = f"{_now()} {mask_line(msg, SNS)}"
    print(line, flush=True)
    _append(path, line + "\n")


def field_dump(hd: DeviceHexData) -> dict:
    """Per-field breakdown: raw field hex, tag, length, value type and value bytes."""
    out: dict[str, list[dict]] = {}
    for name, fld in (hd.msg_fields or {}).items():
        entries = []
        for f in fld if isinstance(fld, list) else [fld]:
            # tag and length come from the parsed field: DeviceHexDataField switches to a
            # 2-byte little-endian length as soon as a payload exceeds 255 bytes
            entries.append(
                {
                    "raw": f.hex(),
                    "tag": bytes(f.f_name).hex(),
                    "len": f.f_length,
                    "type": bytes(f.f_type).hex(),
                    "value": bytes(f.f_value).hex(),
                }
            )
        out[name] = entries
    return out


async def main() -> None:  # pylint: disable=too-many-statements
    """Connect, subscribe to every MQTT-capable device and record all traffic."""
    async with ClientSession() as websession:
        myapi = api.AnkerSolixApi(
            common.user(), common.password(), common.country(), websession, SESSION
        )
        await myapi.async_authenticate()
        await myapi.get_site_list()
        await myapi.get_user_devices()
        await myapi.get_bind_devices()

        mqtt_sns = [sn for sn, d in myapi.devices.items() if d.get("mqtt_supported")]
        SNS.update(myapi.devices)
        log(f"devices: {[(sn, d.get('name')) for sn, d in myapi.devices.items()]}")
        if not mqtt_sns:
            log("no mqtt devices")
            return

        prev: dict[str, dict] = {}
        devices: dict[str, object] = {}

        def cb(  # pylint: disable=too-many-arguments,too-many-locals
            session,
            topic,
            _message,
            data,
            model,
            device_sn,
            extracted,
            *_args,
            **_kwargs,
        ):
            myapi.mqtt_received(
                session, topic, _message, data, model, device_sn, extracted
            )
            ts = _now()
            try:
                if isinstance(data, bytes):
                    hd = DeviceHexData(model=model, hexbytes=data)
                    rec = {
                        "ts": ts,
                        "topic": topic,
                        "sn": device_sn,
                        "model": model,
                        "msgtype": hd.msg_header.msgtype.hex(),
                        "len": len(hd),
                        "hex": hd.hexbytes.hex(),
                        "fields": field_dump(hd),
                        "values": extracted,
                    }
                else:
                    rec = {
                        "ts": ts,
                        "topic": topic,
                        "sn": device_sn,
                        "model": model,
                        "raw": str(data)[:400],
                    }
                _append(
                    CAP,
                    mask_line(json.dumps(rec, default=str), SNS) + "\n",
                )
            except Exception as err:  # pylint: disable=broad-exception-caught
                log(f"capture error: {err!r}")
            try:
                cur = dict((myapi.devices.get(device_sn) or {}).get("mqtt_data") or {})
                old = prev.get(device_sn) or {}
                for key, val in cur.items():
                    if key in ("topics", "last_message"):
                        continue
                    if key not in old or old[key] != val:
                        log(
                            f"{device_sn} {key}: {old.get(key, '<unset>')!r} -> {val!r}"
                        )
                prev[device_sn] = cur
            except Exception as err:  # pylint: disable=broad-exception-caught
                log(f"state diff error: {err!r}")

        if not await myapi.startMqttSession(message_callback=cb):
            log("MQTT: connect FAILED")
            return
        print("MQTT: connected", flush=True)

        for sn in mqtt_sns:
            devdata = myapi.devices[sn]
            for topic in (
                f"{myapi.mqttsession.get_topic_prefix(deviceDict=devdata)}#",
                f"{myapi.mqttsession.get_topic_prefix(deviceDict=devdata, publish=True)}#",
            ):
                myapi.mqttsession.subscribe(topic)
                log(f"subscribed: {topic}")
                await asyncio.sleep(0.2)
            devices[sn] = SolixMqttDeviceFactory(
                api_instance=myapi, device_sn=sn
            ).create_device()

        async def inbox_loop() -> None:
            """Execute library commands requested through the inbox file."""
            while True:
                await asyncio.sleep(1.0)
                path = Path(INBOX)
                if not path.is_file():
                    continue
                try:
                    steps = json.loads(path.read_text(encoding="utf-8") or "{}")
                except (json.JSONDecodeError, OSError) as err:
                    # never retry the same broken inbox: record it and remove the file
                    log(f"inbox unreadable, removed: {err!r}", NOTE)
                    path.unlink(missing_ok=True)
                    continue
                path.unlink()
                if not steps:
                    log("inbox empty", NOTE)
                    continue
                if isinstance(steps, dict):
                    steps = [steps]
                for step in steps:
                    if not isinstance(step, dict):
                        log(f"inbox step skipped, not an object: {step!r}", NOTE)
                        continue
                    sn = step.get("sn") or mqtt_sns[0]
                    dev = devices.get(sn)
                    if dev is None:
                        log(f"inbox step skipped, unknown sn: {sn}", NOTE)
                        continue
                    method = step.get("method")
                    log(
                        f"NOTE LIBRARY {method}: {step.get('kwargs') or step.get('args')}",
                        NOTE,
                    )
                    try:
                        if method == "publish_hex":
                            # Publish a hand-composed frame verbatim (raw wire replication).
                            result = myapi.mqttsession.publish(
                                deviceDict=myapi.devices[sn],
                                hexbytes=step["kwargs"]["hex"],
                            )[0]
                        else:
                            result = await getattr(dev, method)(
                                *(step.get("args") or []), **(step.get("kwargs") or {})
                            )
                        out = {
                            "ok": True,
                            "method": method,
                            "step": step,
                            "result": result,
                        }
                    except Exception as err:  # pylint: disable=broad-exception-caught
                        out = {
                            "ok": False,
                            "method": method,
                            "step": step,
                            "error": repr(err),
                        }
                    _append(
                        INBOX_OUT,
                        mask_line(json.dumps(out, default=str, sort_keys=True), SNS)
                        + "\n",
                    )
                    log(f"inbox {method} -> {out['ok']}")
                    await asyncio.sleep(0.5)

        # one realtime window on start so telemetry flows immediately
        await devices[mqtt_sns[0]].realtime_trigger(timeout=300)
        await inbox_loop()


if __name__ == "__main__":
    asyncio.run(main())
