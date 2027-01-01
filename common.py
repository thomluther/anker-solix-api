#!/usr/bin/env python
"""A collection of helper functions for pyscripts."""

from ast import literal_eval
import contextlib
import datetime as dt
import getpass
import json
import logging
import os
from pathlib import Path
import select
import sys
from typing import Any

from anker_solix_api.apitypes import (
    Color,
    SolarbankRatePlan,
    SolarbankSchedulePresetType,
    SolarbankUsageMode,
    SolixCircuitPriority,
    SolixEmsUsageMode,
    SolixPpsLoadMode,
    SolixSwitchMode,
    SolixTariffTypes,
)
from anker_solix_api.helpers import (
    convert_isotimestamp,
    convert_pps_custom_schedule,
    convert_pps_output_schedule,
    convert_pps_tou_schedule,
    get_enum_name,
    round_by_factor,
)
from anker_solix_api.mqtt_device import SolixMqttDevice
from anker_solix_api.mqttcmdmap import (
    LENGTH,
    STATE_CONVERTER,
    STATE_NAME,
    VALUE_DEFAULT,
    VALUE_FOLLOWS,
    VALUE_MAX,
    VALUE_MIN,
    VALUE_OPTIONS,
    VALUE_STATE,
    VALUE_STEP,
)

# platform dependent imports for key press handling
if sys.platform.startswith("win"):
    import msvcrt
elif sys.platform.startswith("linux") or sys.platform.startswith("darwin"):
    # darwin = macOS
    import termios
    import tty
else:
    raise NotImplementedError(f"Unsupported platform: {sys.platform}")


class InlineStreamHandler(logging.StreamHandler):
    """Stream Handler that removes the newline."""

    def emit(self, record):
        """Log without newline."""
        msg = self.format(record)
        self.stream.write(msg)  # No newline
        self.flush()


class SamelineStreamHandler(logging.StreamHandler):
    """Stream Handler that does line feed to overwrite same line."""

    def emit(self, record):
        """Log with carriage return."""
        msg = self.format(record)
        self.stream.write(msg + "\r")  # log with carriage return
        self.flush()


# create CONSOLE logger for screen output
CONSOLE: logging.Logger = logging.getLogger(__name__)
# Set parent to lowest level to allow messages passed to all handlers using their own level
CONSOLE.setLevel(logging.DEBUG)
# create console handler and set level to info
ch = logging.StreamHandler()
# This can be changed to DEBUG if more messages should be printed to console
ch.setLevel(logging.INFO)
CONSOLE.addHandler(ch)

# create INLINE logger for screen output without newline
INLINE: logging.Logger = logging.getLogger("Inline_logger")
# Set parent to lowest level to allow messages passed to all handlers using their own level
INLINE.setLevel(logging.DEBUG)
# create console handler and set level to info and formatting without newline
handler = InlineStreamHandler()
handler.setLevel(logging.INFO)
# No newline in format
handler.setFormatter(logging.Formatter("%(message)s"))
INLINE.addHandler(handler)

# create SAMELINE logger for screen output within same line
SAMELINE: logging.Logger = logging.getLogger("Sameline_logger")
# Set parent to lowest level to allow messages passed to all handlers using their own level
SAMELINE.setLevel(logging.DEBUG)
# create console handler and set level to info and formatting without newline but line feed
handler = SamelineStreamHandler()
handler.setLevel(logging.INFO)
# Linefeed in format
handler.setFormatter(logging.Formatter("%(message)s"))
SAMELINE.addHandler(handler)

# Optional default Anker Account credentials to be used
# load environment variables from .env file at runtime if file exists
if (Path(__file__).parent / ".env").is_file():
    from dotenv import load_dotenv

    load_dotenv()
_CREDENTIALS = {
    "USER": os.getenv("ANKERUSER"),
    "PASSWORD": os.getenv("ANKERPASSWORD"),
    "COUNTRY": os.getenv("ANKERCOUNTRY"),
}


def user() -> str:
    """Get anker account user."""
    if _CREDENTIALS.get("USER"):
        return _CREDENTIALS["USER"]
    CONSOLE.info("Enter Anker Account credentials:")
    username = input("Username (email): ")
    while not username:
        username = input("Username (email): ")
    return username


def password() -> str:
    """Get anker account password."""
    if _CREDENTIALS.get("PASSWORD"):
        return _CREDENTIALS["PASSWORD"]
    pwd = getpass.getpass("Password: ")
    while not pwd:
        pwd = getpass.getpass("Password: ")
    return pwd


def country() -> str:
    """Get anker account country."""
    if _CREDENTIALS.get("COUNTRY"):
        return _CREDENTIALS["COUNTRY"]
    countrycode = input("Country ID (e.g. DE): ")
    while not countrycode:
        countrycode = input("Country ID (e.g. DE): ")
    return countrycode


def print_field_values(
    fieldmap: dict, print_topics: bool = False, print_values: bool = True
) -> str:
    """Print the field values as table with color highlighting."""
    col1 = 25
    col2 = 35
    col3 = 25
    fields = []
    topics = None
    output = ""
    embedded = fieldmap.get("embedded") or []
    for dev in embedded or [fieldmap]:
        if embedded:
            output += f"{Color.YELLOW}Embedded Message data:   {'-' * 55}{Color.OFF}\n"
        e_dev = dev.get("embedded", {})
        e_idx = 0
        e_tab = False
        for key, value in ((k, v) for d in [dev, e_dev] for k, v in d.items()):
            if key == "embedded":
                e_idx = len(e_dev)
                if e_idx == 0:
                    # print the empty field and no embedded values
                    fields.append((key, value))
                elif not (e_tab := len(fields) == 0):
                    # fill up fields to print row before printing embedded values
                    fields.append(("", ""))
            elif key != "topics":
                # convert timestamps to readable data and time for printout
                if key.endswith("timestamp") and isinstance(value, int | float):
                    value = f"{value!s} ({convert_isotimestamp(value)})"
                elif key.endswith("_settings"):
                    # print integer as bitmask
                    value = f"{value!s} ({value:08b})"
                fields.append((key, value))
            else:
                topics = value
            if e_idx == 1 and len(fields) == 1:
                fields.append(("", ""))
            if len(fields) >= 2:
                # print row
                c1 = (
                    Color.RED
                    if (
                        (fields[0][0]).endswith("?")
                        or (fields[0][0]).startswith(("unknown_", "tbd_"))
                    )
                    else Color.CYAN
                    if (fields[0][0]).endswith("_settings")
                    else ""
                )
                c2 = (
                    Color.RED
                    if (
                        (fields[1][0]).endswith("?")
                        or (fields[1][0]).startswith(("unknown_", "tbd_"))
                    )
                    else Color.CYAN
                    if (fields[1][0]).endswith("_settings")
                    else ""
                )
                output += (
                    f"{'':<{2 if e_tab else 0}}{c1}{fields[0][0]:<{col1}}{': ' if fields[0][0] else ''}{fields[0][1]!s:<{col2 - max(0, len(fields[0][0]) - col1)}}{Color.OFF} "
                    f"{c2}{fields[1][0]:<{col3}}{': ' if fields[1][0] else ''}{fields[1][1]!s}{Color.OFF}\n"
                )
                fields.clear()
                if e_idx > 0 and e_tab:
                    e_idx -= 2
            if embedded and len(fields) == 0:
                if e_idx and e_idx == len(e_dev):
                    output += f"  {Color.CYAN}Embedded Device data:  {dev.get('sn', ''):-^55}{Color.OFF}\n"
                    e_tab = True
                elif e_idx <= 0:
                    e_tab = False
        if fields:
            c1 = (
                Color.RED
                if (
                    (fields[0][0]).endswith("?")
                    or (fields[0][0]).startswith(("unknown_", "tbd_"))
                )
                else Color.CYAN
                if (fields[0][0]).endswith("_settings")
                else ""
            )
            output += f"{'':<{2 if e_tab else 0}}{c1}{fields[0][0]:<{col1}}{': ' if fields[0][0] else ''}{fields[0][1]!s:<{col2}}{Color.OFF}\n"
            e_tab = False
            e_idx = 0
    if topics and print_topics:
        output += f"{'Received Topics':<{col1}}: {topics!s}\n"
    output = output.rstrip("\n")
    if print_values:
        CONSOLE.info(output)
    return output


def print_schedule(schedule: dict) -> None:
    """Print the schedule ranges as table."""
    t2 = 2
    t3 = 3
    t5 = 5
    t6 = 6
    t9 = 9
    t10 = 10
    plan = schedule or {}
    if usage_mode := plan.get("mode_type") or 0:
        # SB2 schedule or EMS schedule
        ems = bool(plan.get("schedule_mode"))
        CONSOLE.info(
            f"{'Usage Mode':<{t2}}: {get_enum_name(SolixEmsUsageMode if ems else SolarbankUsageMode, usage_mode, 'Unknown').capitalize() + ' (' + str(usage_mode) + ')':<{t5 + t5 + t6}} "
            f"{'Def. Preset':<{t5}}: {plan.get('default_home_load', '----'):>4} W   (Range: {plan.get('min_load', '?')} - {plan.get('max_load', '???')} W)"
        )
        week = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]
        for rate_plan_name in [SolarbankRatePlan.manual, SolarbankRatePlan.smartplugs]:
            for idx in plan.get(rate_plan_name) or [{}]:
                index = idx.get("index", "--")
                weekdays = [week[day] for day in idx.get("week") or []]
                if ranges := idx.get("ranges") or []:
                    CONSOLE.info(
                        f"{'ID':<{t2}} {'Start':<{t5}} {'End':<{t5}}  {'Load':<{t6}}  {'Type':<{t9}}  {'Weekdays':<{t6}}             "
                        f"<== {rate_plan_name}{' (Smart plugs)' if rate_plan_name == SolarbankRatePlan.smartplugs else ''}"
                    )
                for slot in ranges:
                    CONSOLE.info(
                        f"{index!s:>{t2}} {slot.get('start_time', '')!s:<{t5}} {slot.get('end_time', '')!s:<{t5}}  {str(slot.get('power', '')) + ' W':>{t6}}  "
                        f"{str(get_enum_name(SolarbankSchedulePresetType, slot.get('charging_type', 0), f'({slot.get("charging_type", "----")})')).replace('_', ' ').title():<{t9}}  "
                        f"{','.join(weekdays):<{t6}}"
                    )
        # TODO: Add custom rate plan for EMS once structure known

        # AC specific plans
        if (rate_plan := plan.get(SolarbankRatePlan.backup) or {}) and (
            ranges := rate_plan.get("ranges") or []
        ):
            CONSOLE.info(
                f"{'Backup Start':<{t10 + t10}} {'Backup End':<{t10 + t10}} Switch: {'ON' if rate_plan.get('switch') else 'OFF':<{t3}}   <== manual_backup"
            )
            for slot in ranges:
                CONSOLE.info(
                    f"{convert_isotimestamp(slot.get('start_time', 0), '%Y-%m-%d %H:%M'):<{t10 + t10}} "
                    f"{convert_isotimestamp(slot.get('end_time', 0), '%Y-%m-%d %H:%M'):<{t10 + t10}}"
                )
        if rate_plan := plan.get(SolarbankRatePlan.use_time) or []:
            tariffs = ["High", "Medium", "Low", "Valley"]
            for sea in rate_plan:
                unit = sea.get("unit") or "-"
                m_start = (
                    dt.datetime.now()
                    .date()
                    .replace(
                        day=1, month=(sea.get("sea") or {}).get("start_month") or 1
                    )
                )
                m_end = (
                    dt.datetime.now()
                    .date()
                    .replace(day=1, month=(sea.get("sea") or {}).get("end_month") or 1)
                )
                is_same = sea.get("is_same")
                weekday = sea.get("weekday") or []
                weekend = sea.get("weekend") or []
                today = (
                    dt.datetime.now()
                    .astimezone()
                    .replace(hour=0, minute=0, second=0, microsecond=0)
                )
                CONSOLE.info(
                    f"Season: {m_start.strftime('%b')} - {m_end.strftime('%b')},           Weekends: {'SAME' if is_same else 'DIFF'}             <== use_time"
                )
                CONSOLE.info(
                    f"{'Start':<{t5}} {'End':<{t5}} {'Type':<{t6}} {'Price':<{t6}}    {'Start':<{t5}} {'End':<{t5}} {'Type':<{t6}} {'Price':<{t6}}"
                )
                for idx in range(max(len(weekday), len(weekend))):
                    if len(weekday) > idx:
                        tariff = weekday[idx].get("type")
                        price = next(
                            iter(
                                [
                                    item.get("price")
                                    for item in (sea.get("weekday_price") or [])
                                    if item.get("type") == tariff
                                ]
                            ),
                            0,
                        )
                        tariff = (
                            tariffs[tariff - 1]
                            if isinstance(tariff, int) and 0 < tariff <= len(tariffs)
                            else "------"
                        )
                        start = today + dt.timedelta(
                            hours=weekday[idx].get("start_time") or 0
                        )
                        end = weekday[idx].get("end_time") or 24
                        end = today + (
                            dt.timedelta(hours=end)
                            if end < 24
                            else dt.timedelta(days=1)
                        )
                        row = f"{start.strftime('%H:%M'):<{t5}} {end.strftime('%H:%M'):<{t5}} {tariff:<{t6}} {float(price):<.02f} {unit:<{t2}}"
                    else:
                        row = " " * 26
                    if len(weekend) > idx:
                        tariff = weekend[idx].get("type")
                        price = next(
                            iter(
                                [
                                    item.get("price")
                                    for item in (sea.get("weekend_price") or [])
                                    if item.get("type") == tariff
                                ]
                            ),
                            0,
                        )
                        tariff = (
                            tariffs[tariff - 1]
                            if isinstance(tariff, int) and 0 < tariff <= len(tariffs)
                            else "------"
                        )
                        start = today + dt.timedelta(
                            hours=weekend[idx].get("start_time") or 0
                        )
                        end = weekend[idx].get("end_time") or 24
                        end = today + (
                            dt.timedelta(hours=end)
                            if end < 24
                            else dt.timedelta(days=1)
                        )
                        row = (
                            row
                            + f"   {start.strftime('%H:%M'):<{t5}} {end.strftime('%H:%M'):<{t5}} {tariff:<{t6}} {float(price):<.02f} {unit:<{t2}}"
                        )
                    CONSOLE.info(row)

    else:
        # SB1 schedule
        if ranges := plan.get("ranges") or []:
            CONSOLE.info(
                f"{'ID':<{t2}} {'Start':<{t5}} {'End':<{t5}} {'Export':<{t6}} {'Output':<{t6}} {'ChargePrio':<{t10}} {'DisChPrio':<{t9}} {'SB1':>{t6}} {'SB2':>{t6}} {'Mode':>{t5}} Name"
            )
        for slot in ranges:
            enabled = slot.get("turn_on")
            discharge = (
                slot.get("priority_discharge_switch")
                if plan.get("is_show_priority_discharge")
                else None
            )
            load = slot.get("appliance_loads", [])
            load = load[0] if len(load) > 0 else {}
            solarbanks = slot.get("device_power_loads") or []
            sb1 = str(solarbanks[0].get("power") if len(solarbanks) > 0 else "---")
            sb2 = str(solarbanks[1].get("power") if len(solarbanks) > 1 else "---")
            CONSOLE.info(
                f"{slot.get('id', '')!s:>{t2}} {slot.get('start_time', '')!s:<{t5}} {slot.get('end_time', '')!s:<{t5}} "
                f"{('---' if enabled is None else 'YES' if enabled else 'NO'):^{t6}} {str(load.get('power', '')) + ' W':>{t6}} "
                f"{str(slot.get('charge_priority', '')) + ' %':>{t10}} {('---' if discharge is None else 'YES' if discharge else 'NO'):>{t9}} "
                f"{sb1 + ' W':>{t6}} {sb2 + ' W':>{t6}} {slot.get('power_setting_mode', '-')!s:^{t5}} {load.get('name', '')!s}"
            )


def print_pps_schedule(schedule: dict, color: str = "") -> None:
    """Print the schedule ranges as table."""
    t2 = 2
    t5 = 5
    t6 = 6
    t9 = 9
    t10 = 10
    if not isinstance(schedule, dict):
        schedule = {}
    for name, plan in schedule.items():
        if name == "custom_mode_schedule":
            for group in plan.get("groups") or [{}]:
                index = group.get("index", "--")
                weekdays = list(map(str.title, group.get("weekdays", [])))
                if ranges := group.get("ranges", []):
                    CONSOLE.info(
                        f"{'ID':>{t2}} {'Start':<{t5}} {'End':<{t6}} {'Load Type':<{t9 + t9}} {'Weekdays':<{t6}}             <== {name}"
                    )
                for slot in ranges:
                    mode = str(slot.get("load_type", ""))
                    CONSOLE.info(
                        f"{color}{index!s:>{t2}} {slot.get('start_time', '')!s:<{t5}} {slot.get('end_time', '')!s:<{t6}} "
                        f"{str(get_enum_name(SolixPpsLoadMode, mode, '')).replace('_', ' ').title() + ' (' + (mode or '-') + ')':<{t9 + t9}} "
                        f"{','.join(weekdays):<{t6}}{Color.OFF}"
                    )
        if name == "ac_output_schedule":
            if slots := plan.get("slots") or []:
                CONSOLE.info(
                    f"{'Sl':>{t2}} {'Activ':<{t5}} {'Time':<{t6}} {'Switch':<{t9 + t9}} {'Weekdays':<{t6}}             <== {name}"
                )
            row = ""
            for idx, slot in enumerate(slots, 1):
                weekdays = list(map(str.title, slot.get("weekdays", [])))
                CONSOLE.info(
                    f"{color}{idx!s:>{t2}} {slot.get('active')!s:<{t5}} {slot.get('time', '')!s:<{t6}} "
                    f"{str(get_enum_name(SolixSwitchMode, slot.get('switch'), '')).upper() + ' (' + str(slot.get('switch')) + ')':<{t9 + t9}} {','.join(weekdays):<{t6}}{Color.OFF}"
                )
        if name == "tou_mode_schedule":
            if ranges := plan.get("ranges") or []:
                CONSOLE.info(
                    f"{'Sl':<{t2}} {'Start':<{t5}} {'End':<{t6}} {'Price':<{t6}} {'Unit':<{t5}}{'Tariff':<{t10 + t6}}"
                    f"{'Sl':<{t2}} {'Start':<{t5}} {'End':<{t6}} {'Price':<{t6}} {'Unit':<{t5}}{'Tariff'}  <== {name}"
                )
            row = ""
            prices = {
                p.get("type", 0): p.get("price", 0) for p in plan.get("prices", [])
            }
            unit = plan.get("unit", "")
            for idx, slot in enumerate(ranges):
                tariff = slot.get("type", 0)
                start = slot.get("start_time", "")
                end = slot.get("end_time", "")
                price = prices.get(tariff, "")
                if idx % 2:
                    row += (
                        f"{idx + 1:>{t2}} {start:<{t5}} {end:<{t6}} {price:>{t6}} {unit:<{t5}}"
                        f"{(str(get_enum_name(SolixTariffTypes, tariff, '')) + ' (' + str(tariff or '-') + ')').replace('_', ' ').title()}"
                    )
                    CONSOLE.info(f"{row}{Color.OFF}")
                    row = ""
                else:
                    row = (
                        f"{color}{idx + 1:>{t2}} {start:<{t5}} {end:<{t6}} {price:>{t6}} {unit:<{t5}}"
                        f"{(str(get_enum_name(SolixTariffTypes, tariff, '')) + ' (' + str(tariff or '-') + ')').replace('_', ' ').title():<{t10 + t6}}"
                    )
            if row:
                CONSOLE.info(f"{row}{Color.OFF}")


def print_products(products: dict) -> None:
    """Print the products as table."""
    col1 = 6
    col2 = 40
    CONSOLE.info(f"{'Model':<{col1}} {'Name':<{col2}} Platform")
    CONSOLE.info(f"{'-' * 100}")
    models = list(products.keys())
    models.sort()
    counts = {}
    for model, product in [(model, products.get(model)) for model in models]:
        # for model, product in products.items():
        platform = product.get("platform") or ""
        CONSOLE.info(f"{model:<{col1}} {product.get('name') or '':<{col2}} {platform}")
        counts["Models"] = (counts.get("Models") or 0) + 1
        counts[platform] = (counts.get(platform) or 0) + 1
    CONSOLE.info(f"{'-' * 100}")
    m = counts.pop("Models", None)
    CONSOLE.info(f"Summary: {(m or 0)!s} Models")
    for key, value in counts.items():
        CONSOLE.info(f"{value!s:>2} {key}")


def clearscreen():
    """Clear the terminal screen."""
    if sys.stdin is sys.__stdin__:  # check if not in IDLE shell
        if os.name == "nt":
            os.system("cls")
        else:
            os.system("clear")
        # CONSOLE.info("\033[H\033[2J", end="")  # ESC characters to clear terminal screen, system independent?


KEY_MAPPING = {
    127: "backspace",
    10: "return",
    32: "space",
    9: "tab",
    27: "esc",
    65: "up",
    66: "down",
    67: "right",
    68: "left",
}


def getkey() -> str | None:
    """Blocking function to read a single keypress."""
    fd = sys.stdin.fileno()
    try:
        if sys.platform.startswith("win"):
            if msvcrt.kbhit():
                k = msvcrt.getch()
                # Handle special keys (arrows, function keys)
                if k in [b"\x00", b"\xe0"]:
                    # special key mapping for windows, read next byte
                    k = msvcrt.getch()
                    match k:
                        case b"H":
                            k = 65
                        case b"P":
                            k = 66
                        case b"M":
                            k = 67
                        case b"K":
                            k = 68
                        case _:
                            k = ord(k)
                elif k in [b"\r", b"\n"]:
                    k = 10
                elif k == b"\x08":
                    k = 127
                else:
                    k = ord(k)
                return KEY_MAPPING.get(k, chr(k))
        else:
            old_settings = None
            with contextlib.suppress(termios.error):
                old_settings = termios.tcgetattr(fd)
                # Enable C-Break mode for terminal
                tty.setcbreak(fd, when=1)
                # check if input ready, 2-seconds timeout
                ready, _, _ = select.select([fd], [], [], 2)
                if ready:
                    b = os.read(fd, 3).decode()
                    if len(b) == 3:
                        k = ord(b[2])
                    else:
                        k = ord(b[0])
                    return KEY_MAPPING.get(k, chr(k))
    finally:
        # This will always be run before returning
        if not sys.platform.startswith("win") and old_settings:
            with contextlib.suppress(termios.error):
                termios.tcsetattr(fd, termios.TCSADRAIN, old_settings)


def query_mqtt_command(  # noqa: C901
    mdev: SolixMqttDevice, toFile: bool = False
) -> tuple[str, dict] | None:
    """Query, validate and return MQTT command and parameters for provided MQTT device."""
    if not isinstance(mdev, SolixMqttDevice):
        CONSOLE.error(f"{Color.YELLOW}No MQTT device provided for control.{Color.OFF}")
        return None
    if mdev.is_passive():
        CONSOLE.error(
            f"{Color.RED}MQTT device {mdev.sn} ({mdev.pn}) does not support any controls while running in local mode.{Color.OFF}"
        )
        return None
    # get supported commands, catch keyboard interrupt to allow user to cancel command selection
    try:
        if len(commands := list(mdev.controls.keys())) > 1:
            # select command to be used
            CONSOLE.info(
                f"Select a supported command for device '{Color.CYAN}{mdev.sn} ({mdev.pn}){Color.OFF}':"
            )
            for idx, item in enumerate(itemlist := commands, start=1):
                CONSOLE.info(f"({Color.YELLOW}{idx}{Color.OFF}) {item}")
            while True:
                sel = input(
                    f"Select {Color.YELLOW}ID{Color.OFF} or [{Color.RED}C{Color.OFF}]ancel: "
                )
                if sel.upper() in ["C", "CANCEL", ""]:
                    return None
                if sel.isdigit() and 1 <= (sel := int(sel)) <= len(itemlist):
                    cmd = itemlist[sel - 1]
                    break
        elif not commands:
            CONSOLE.error(
                f"{Color.YELLOW}MQTT device {mdev.sn} ({mdev.pn}) does not support any controls.{Color.OFF}"
            )
            return None
        else:
            cmd = commands[0]
        parameters = {}
        CONSOLE.info(
            f"Enter parameter values for device command '{Color.CYAN}{cmd}{Color.OFF}':"
        )
        # get required parameters
        for parm, desc in mdev.get_cmd_parms(cmd=cmd, defaults=True).items():
            value_info = None
            step = 1
            state = None
            state_name = str(desc.get(STATE_NAME, ""))
            if v := desc.get(VALUE_OPTIONS):
                value_info = f"{Color.YELLOW}{v}"
            elif state_name.endswith("_time"):
                # special case for fields indicating (seconds), minutes, hours per byte
                value_info = f"{Color.YELLOW}({'00:00-23:59' if 0 <= desc.get(VALUE_MAX, 0) <= 5947 else '00:00:00-23:59:59'})"
            elif state_name.endswith("_timestamp"):
                # special case for fields indicating a timestamp value
                value_info = f"{Color.YELLOW}({'YYYY-MM-DD HH:MM:SS'})"
            elif (converter := desc.get(STATE_CONVERTER)) and desc.get(LENGTH, 0) == 1:
                # special case for fields indicating bitmask for a list
                value_info = f"{Color.YELLOW}({['all', *converter(None, b'\xff', None)]})".replace(
                    ", ", "|"
                )
            elif (v := desc.get(VALUE_MIN)) is not None:
                value_info = f"{Color.YELLOW}({v}-{desc.get(VALUE_MAX) or v})"
                if (v := desc.get(VALUE_STEP)) is not None:
                    step = v
                    value_info += f", step {v}"
            elif desc.get("is_text"):
                value_info = f"{Color.YELLOW}(<Text:{abs(desc.get(LENGTH, 0))}>)"
            elif converter:
                # special case for complex prompts and value structures
                value_info = ""
            # query default parameters only if value has validation descriptors
            if value_info is not None:
                prompt = not value_info
                if (v := desc.get(VALUE_DEFAULT)) is not None or (
                    callable(v := desc.get(STATE_CONVERTER))
                    and (v := v(None, None, mdev.get_status(fromFile=toFile)))
                    is not None
                ):
                    if state_name.endswith("_timestamp"):
                        # special case for fields indicating a timestamp value
                        v = convert_isotimestamp(v)
                    value_info += f"{Color.OFF}, [{Color.GREEN}ENTER{Color.OFF}] for default ({Color.GREEN}{v}{Color.OFF})"
                while True:
                    sel = None
                    if prompt:
                        if (
                            sel := _query_mqtt_command_parameter(
                                mdev=mdev,
                                parm=parm,
                                state=mdev.get_status(fromFile=toFile).get(state_name),
                            )
                        ) is None:
                            sel = ""
                    else:
                        sel = input(
                            f"Provide {Color.YELLOW}value{Color.OFF} for parameter {Color.CYAN}{parm} {value_info}{Color.OFF} or [{Color.RED}C{Color.OFF}] to Cancel: "
                        )
                    if sel.upper() in ["C", "CANCEL"]:
                        return None
                    if not sel and (VALUE_DEFAULT in desc or VALUE_FOLLOWS in desc):
                        sel = None
                        break
                    # convert string to number
                    if sel.replace("-", "", 1).replace(".", "", 1).isdigit():
                        sel = round_by_factor(float(sel), step)
                    elif sel.startswith(("[", "{")):
                        with contextlib.suppress(json.decoder.JSONDecodeError):
                            sel = json.loads(sel)
                    elif state_name.endswith("_timestamp"):
                        # convert string into timestamp value
                        sel = convert_isotimestamp(sel)
                    else:
                        sel = sel.strip("'\"")
                    if (
                        val := mdev.validate_cmd_value(cmd=cmd, value=sel, parm=parm)
                    ) is not None:
                        sel = val
                        break
                    # exit loop if input was cancelled
                    if not sel:
                        return None
                if sel is not None:
                    parameters[parm] = sel
        # get optional states and follow parameters
        for parm, desc in mdev.get_cmd_parms(
            cmd=cmd, state_parms=True, follow_parms=True
        ).items():
            value_info = None
            step = 1
            state = None
            state_name = str(desc.get(STATE_NAME, ""))
            if v := desc.get(VALUE_OPTIONS):
                value_info = f"{Color.YELLOW}{v}"
            elif state_name.endswith("_time"):
                # special case for fields indicating (seconds), minutes, hours per byte
                value_info = f"{Color.YELLOW}({'00:00-23:59' if 0 <= desc.get(VALUE_MAX, 0) <= 5947 else '00:00:00-23:59:59'})"
            elif state_name.endswith("_timestamp"):
                # special case for fields indicating a timestamp value
                value_info = f"{Color.YELLOW}({'YYYY-MM-DD HH:MM:SS'})"
            elif (converter := desc.get(STATE_CONVERTER)) and desc.get(LENGTH, 0) == 1:
                # special case for fields indicating bitmask for a list
                value_info = f"{Color.YELLOW}({['all', *converter(None, b'\xff', None)]})".replace(
                    ", ", "|"
                )
            elif (v := desc.get(VALUE_MIN)) is not None:
                value_info = f"{Color.YELLOW}({v}-{desc.get(VALUE_MAX) or v})"
                if (v := desc.get(VALUE_STEP)) is not None:
                    step = v
                    value_info += f", step {v}"
            elif desc.get("is_text"):
                value_info = f"{Color.YELLOW}(<Text:{abs(desc.get(LENGTH, 0))}>)"
            elif converter and not desc.get(VALUE_FOLLOWS):
                # special case for complex prompts and value structures
                value_info = ""
            # query default parameters only if value has validation descriptors
            if value_info is not None:
                prompt = not value_info
                if (v := desc.get(VALUE_STATE)) is not None and (
                    state := mdev.get_status(fromFile=toFile).get(v)
                ) is not None:
                    if state_name.endswith("_timestamp"):
                        # special case for fields indicating a timestamp value
                        state = convert_isotimestamp(state)
                    value_info += f"{Color.OFF}, [{Color.GREEN}ENTER{Color.OFF}] to use last state ({Color.GREEN}{state}{Color.OFF})"
                elif (v := desc.get(VALUE_FOLLOWS)) is not None:
                    state = (mdev.get_status(fromFile=toFile) | parameters).get(v)
                    # convert state as required
                    if isinstance(options := desc.get(VALUE_OPTIONS), dict):
                        # get follow state from option map
                        state = options.get(state)
                    elif callable(converter := desc.get(STATE_CONVERTER)):
                        state = converter(None, state, mdev.get_status(fromFile=toFile))
                    if state is not None:
                        if state_name.endswith("_timestamp"):
                            # special case for fields indicating a timestamp value
                            state = convert_isotimestamp(state)
                        value_info += f"{Color.OFF}, [{Color.GREEN}ENTER{Color.OFF}] to use follow state ({Color.GREEN}{state}{Color.OFF})"
                elif (v := desc.get(VALUE_DEFAULT)) is not None:
                    if state_name.endswith("_timestamp"):
                        # special case for fields indicating a timestamp value
                        v = convert_isotimestamp(v)
                    value_info += f"{Color.OFF}, [{Color.GREEN}ENTER{Color.OFF}] for default ({Color.GREEN}{v}{Color.OFF})"
                while True:
                    sel = None
                    if prompt:
                        if (
                            sel := _query_mqtt_command_parameter(
                                mdev=mdev,
                                parm=parm,
                                state=mdev.get_status(fromFile=toFile).get(state_name),
                            )
                        ) is None:
                            sel = ""
                    else:
                        sel = input(
                            f"Provide {Color.YELLOW}value{Color.OFF} for parameter {Color.CYAN}{parm} {value_info}{Color.OFF} or [{Color.RED}C{Color.OFF}] to Cancel: "
                        )
                    if sel.upper() in ["C", "CANCEL"]:
                        return None
                    if not sel and (state is not None or VALUE_DEFAULT in desc):
                        sel = None
                        break
                    # convert string to number
                    if sel.replace("-", "", 1).replace(".", "", 1).isdigit():
                        sel = round_by_factor(float(sel), step)
                    elif sel.startswith(("[", "{")):
                        with contextlib.suppress(json.decoder.JSONDecodeError):
                            sel = json.loads(sel)
                    elif state_name.endswith("_timestamp"):
                        # convert string into timestamp value
                        sel = convert_isotimestamp(sel)
                    else:
                        sel = sel.strip("'\"")
                    if (
                        val := mdev.validate_cmd_value(cmd=cmd, value=sel, parm=parm)
                    ) is not None:
                        sel = val
                        break
                    # exit loop if input was cancelled
                    if not sel:
                        return None
                if sel is not None:
                    parameters[parm] = sel
    except KeyboardInterrupt:
        CONSOLE.info(f"\n{Color.RED}[Input cancelled]{Color.OFF}")
        return None
    else:
        return (cmd, parameters)


def _query_mqtt_command_parameter(  # noqa: C901
    mdev: SolixMqttDevice, parm: str, state: Any | None = None
) -> str | None:
    """Query special command parameters with complex structures, return None if parameter unknown."""
    prompt = {}
    if parm == "set_circuit_priority" and isinstance(state, dict):
        prompt["circuit"] = {VALUE_MIN: 1, VALUE_MAX: len(state)}
        prompt["priority"] = {
            VALUE_OPTIONS: {
                e.name: int(e.value)
                for e in SolixCircuitPriority
                if e.name != "unknown"
            }
        }
    elif parm in [
        "set_custom_mode_schedule",
        "set_ac_output_schedule",
        "set_tou_mode_schedule",
    ]:
        prompt["schedule"] = {VALUE_DEFAULT: state, "dict": True}
    # Fast quit if parm not supported for prompt
    if not prompt:
        return None
    for p, desc in prompt.items():
        # update prompt info from definition
        value_info = ""
        value_default = desc.get(VALUE_DEFAULT)
        if v := desc.get(VALUE_OPTIONS):
            value_info = f"{Color.YELLOW}{v}"
        elif p.endswith("_time"):
            # special case for fields indicating (seconds), minutes, hours per byte
            value_info = f"{Color.YELLOW}({'00:00-23:59' if 0 <= desc.get(VALUE_MAX, 0) <= 5947 else '00:00:00-23:59:59'})"
        elif (v := desc.get(VALUE_MIN)) is not None:
            value_info = f"{Color.YELLOW}({v}-{desc.get(VALUE_MAX) or v})"
            if (v := desc.get(VALUE_STEP)) is not None:
                value_info += f", step {v}"
        elif desc.get("is_text"):
            value_info = f"{Color.YELLOW}(<Text:{abs(desc.get(LENGTH, 0))}>)"
        elif value_default is not None:
            value_info = f"{Color.OFF}, [{Color.GREEN}ENTER{Color.OFF}] to use last state ({Color.GREEN}{value_default!s}{Color.OFF})"
        sel = None
        while sel is None:
            sel = input(
                f"Provide {Color.YELLOW}{p}{Color.OFF} for parameter {Color.CYAN}{parm} {value_info}{Color.OFF} or [{Color.RED}C{Color.OFF}] to Cancel: "
            )
            if sel.upper() in ["C", "CANCEL"]:
                return sel
            if not sel and value_default is None:
                return sel
            if VALUE_MIN in desc:
                sel = (
                    sel
                    if sel.isdigit()
                    and desc.get(VALUE_MIN) <= int(sel) <= desc.get(VALUE_MAX)
                    else None
                )
            elif (v := desc.get(VALUE_OPTIONS)) is not None:
                sel = (
                    sel
                    if sel.isdigit() and sel in list(map(str, v.values()))
                    else v.get(sel)
                )
            elif desc.get("dict"):
                # try string conversion to dict
                try:
                    sel = literal_eval(sel)
                except ValueError as e:
                    CONSOLE.error(f"{Color.RED}Invalid dict format:{Color.OFF} {e!s}")
                    sel = None
        desc["value"] = sel or value_default
    if parm == "set_circuit_priority":
        if d := mdev.update_circuit_priority(
            circuit=prompt["circuit"].get("value"),
            priority=prompt["priority"].get("value"),
        ):
            return json.dumps(d)
    elif parm in [
        "set_custom_mode_schedule",
        "set_ac_output_schedule",
        "set_tou_mode_schedule",
    ]:
        try:
            if not isinstance(d := prompt["schedule"].get("value"), dict):
                d = literal_eval(d)
            if (
                parm == "set_custom_mode_schedule"
                and convert_pps_custom_schedule(d) is not None
            ):
                return json.dumps(d)
            if (
                parm == "set_ac_output_schedule"
                and convert_pps_output_schedule(d) is not None
            ):
                return json.dumps(d)
            if (
                parm == "set_tou_mode_schedule"
                and convert_pps_tou_schedule(d) is not None
            ):
                return json.dumps(d)
            CONSOLE.error(
                f"{Color.RED}Invalid dict structure for parameter {Color.CYAN}{parm}{Color.OFF}"
            )
        except ValueError as e:
            CONSOLE.error(f"{Color.RED}Invalid dict format:{Color.OFF} {e!s}")
    return None
