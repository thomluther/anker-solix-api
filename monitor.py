#!/usr/bin/env python
"""Example exec module to use the Anker API for continuously querying and displaying important parameters of Anker Solix sites and devices.

This module will prompt for the Anker account details if not pre-set in the header. Upon successful authentication,
you will see system and device parameters and values displayed and refreshed at regular interval.

Optionally you can enable MQTT in Live and File mode to mix-in known/described binary MQTT message values.

Note: When the system owning account is used, more details for the systems and devices can be queried and displayed.
MQTT messages can only be subscribed for owned devices, which does not work for system member accounts.
"""

import argparse
import asyncio
import contextlib
from datetime import datetime, timedelta
import json
import logging
from pathlib import Path
import sys

from aiohttp import ClientSession
from aiohttp.client_exceptions import ClientError
from anker_solix_api.api import AnkerSolixApi
from anker_solix_api.apitypes import (
    Color,
    SolarbankAiemsStatus,
    SolarbankLightMode,
    SolarbankUsageMode,
    SolixBackupStatus,
    SolixBatteryStatus,
    SolixBatteryType,
    SolixBatteryVoltageType,
    SolixChargerMode,
    SolixChargerPortStatus,
    SolixChargerUsageMode,
    SolixClockMode,
    SolixConnectionStatus,
    SolixCoolingMode,
    SolixCpSignalStatus,
    SolixDeviceType,
    SolixDisasterStatus,
    SolixDisplayTimeoutMode,
    SolixDoorStatus,
    SolixEmsUsageMode,
    SolixEvChargerSolarMode,
    SolixEvChargerStatus,
    SolixEvChargerWipeMode,
    SolixKnobMode,
    SolixMode,
    SolixOcppConnectionStatus,
    SolixPhaseMode,
    SolixPlantStatus,
    SolixPlugTimerMode,
    SolixPpsAcAdapterStatus,
    SolixPpsAcOutputMode,
    SolixPpsBatteryStatus,
    SolixPpsChargingStatus,
    SolixPpsDcChargingStatus,
    SolixPpsDisplayMode,
    SolixPpsOutputMode,
    SolixPpsOutputModeV2,
    SolixPpsPortStatus,
    SolixPpsPresetLoadType,
    SolixPpsUsageMode,
    SolixPpsWorkStatus,
    SolixPriceProvider,
    SolixPriceTypes,
    SolixScheduleWeekendMode,
    SolixSiteType,
    SolixSmartTouchMode,
    SolixSwitchMode,
    SolixSwitchModeV2,
    SolixTariffTypes,
    SolixVehicle,
    SolixVoltageProtectionMode,
    SolixWorkingStatus,
)
from anker_solix_api.errors import AnkerSolixError
from anker_solix_api.helpers import (
    convert_isotimestamp,
    get_enum_name,
    get_solix_product_code,
)
from anker_solix_api.mqtt_device import SolixMqttDevice
from anker_solix_api.mqtt_factory import SolixMqttDeviceFactory
import common

# use Console logger from common module
CONSOLE: logging.Logger = common.CONSOLE
# enable debug mode for the console handler
# CONSOLE.handlers[0].setLevel(logging.DEBUG)

# use SAMELINE logger from common module
SAMELINE: logging.Logger = common.SAMELINE

# Interactive allows to select examples and exports as input for tests and debug
INTERACTIVE = True
# Enable to show Api calls and cache details for additional debugging
SHOWAPICALLS = False
# Realtime Trigger timeout for MQTT data
RTTIMEOUT = 60


def parse_arguments() -> argparse.Namespace:
    """Parse command line arguments."""
    parser = argparse.ArgumentParser(
        description="Anker Solix Monitor - Monitor your Anker Solix devices in real-time"
    )
    parser.add_argument(
        "--live-cloud",
        "-live",
        action="store_true",
        help="Use live cloud data (default: interactive mode asks for input source)",
    )
    parser.add_argument(
        "--enable-mqtt",
        "-mqtt",
        action="store_true",
        help="Enable MQTT session after startup for real-time device data",
    )
    parser.add_argument(
        "--realtime-trigger",
        "-rt",
        action="store_true",
        help="Enable real-time MQTT trigger after startup (requires --enable-mqtt)",
    )
    parser.add_argument(
        "--mqtt-display",
        "-md",
        action="store_true",
        help="Initially show pure MQTT data display instead of mixed API + MQTT display (requires --enable-mqtt)",
    )
    parser.add_argument(
        "--interval",
        "-i",
        type=int,
        default=30,
        choices=range(5, 601),
        metavar="[5-600]",
        help="Refresh interval in seconds (default: 30)",
    )
    parser.add_argument(
        "--energy-stats",
        "-energy",
        action="store_true",
        help="Include daily site energy statistics on API display",
    )
    parser.add_argument("--site-id", type=str, help="Monitor specific site ID only")
    parser.add_argument(
        "--device-id",
        "-dev",
        type=str,
        help="Filter output for specific device ID only",
    )
    parser.add_argument(
        "--no-vehicles",
        "-no-ev",
        action="store_true",
        help="Disable electric vehicles on API display",
    )
    parser.add_argument(
        "--api-calls", action="store_true", help="Show API call statistics and details"
    )
    parser.add_argument(
        "--debug-http",
        action="store_true",
        help="Show HTTP request/response debug messages (very verbose)",
    )
    parser.add_argument(
        "--endpoint-limit",
        type=int,
        default=10,
        choices=range(51),
        metavar="[0-50]",
        help="Set API endpoint limit for request throttling (0=disabled, default: 10)",
    )
    args = parser.parse_args()
    # Validate argument combinations
    if args.realtime_trigger and not args.enable_mqtt:
        parser.error("--realtime requires --enable-mqtt to be specified")
    if args.mqtt_display and not args.enable_mqtt:
        parser.error("--mqtt-display requires --enable-mqtt to be specified")
    return args


class AnkerSolixApiMonitor:
    """Define the class for the monitor."""

    def __init__(self, args: argparse.Namespace | None = None) -> None:
        """Initialize."""
        # Parse command line arguments if not provided
        if not isinstance(args, argparse.Namespace):
            args = parse_arguments()
        # Set configuration based on command line arguments
        self.interactive: bool = INTERACTIVE and not args.live_cloud
        self.showApiCalls: bool = args.api_calls or SHOWAPICALLS
        self.showMqttCommands: bool = False
        self.showVehicles: bool = not args.no_vehicles
        self.use_file: bool = not args.live_cloud and INTERACTIVE
        self.api: AnkerSolixApi | None = None
        self.site_selected: str | None = args.site_id
        self.device_names: list = []
        self.device_filter: str | None = args.device_id
        self.energy_stats: bool = args.energy_stats
        self.refresh_interval: int = args.interval
        self.enable_mqtt: bool = args.enable_mqtt
        self.enable_realtime: bool = args.realtime_trigger
        self.endpoint_limit: int = args.endpoint_limit
        self.debug_http: bool = args.debug_http
        # Set MQTT display mode from command line
        self.showMqttDevice: bool = args.mqtt_display and args.enable_mqtt
        self.mqtt_devices: dict[str, SolixMqttDevice] = {}
        self.next_refr: datetime
        self.next_dev_refr: int = 0
        self.triggered: datetime | None = None
        self.rt_timeout: int = RTTIMEOUT
        self.folderdict: dict = {}
        self.delayed_sn_refresh: set = set()
        self.loop: asyncio.AbstractEventLoop
        self.print_task = None
        self.input_task = None
        self.pause_output = False

    def get_subfolders(self, folder: str | Path) -> list:
        """Get the full pathname of all subfolder for given folder as list."""
        if isinstance(folder, str):
            folder: Path = Path(folder)
        if folder.is_dir():
            return [f.resolve() for f in folder.iterdir() if f.is_dir()]
        return []

    def generate_mqtt_devices(self) -> None:
        """Generate the MQTT devices for current Api devices."""
        self.mqtt_devices = {}
        if self.api.mqttsession:
            for dev in [
                dev for dev in self.api.devices.values() if dev.get("mqtt_supported")
            ]:
                # generate MQTT device and track it
                sn = dev.get("device_sn")
                if mdev := SolixMqttDeviceFactory(self.api, sn).create_device():
                    self.mqtt_devices[sn] = mdev

    def get_menu_options(self, details: bool = False) -> str:
        """Print the key menu and return the input."""
        if details:
            CONSOLE.info(
                f"\n%s\n{Color.YELLOW}{'File usage' if self.use_file else 'Live'} Monitor key menu:{Color.OFF}\n%s",
                100 * "-",
                100 * "-",
            )
            CONSOLE.info(f"[{Color.YELLOW}K{Color.OFF}]ey list to show this menu")
            CONSOLE.info(
                f"[{Color.YELLOW}E{Color.OFF}]lectric Vehicle display toggle ON (default) or OFF"
            )
            CONSOLE.info(f"[{Color.YELLOW}F{Color.OFF}]ilter toggle for device display")
            CONSOLE.info(f"[{Color.YELLOW}D{Color.OFF}]ebug actual Api cache")
            CONSOLE.info(f"Customi[{Color.YELLOW}Z{Color.OFF}]e an Api cache entry")
            CONSOLE.info(
                f"[{Color.YELLOW}V{Color.OFF}]iew actual MQTT data cache and extracted device data"
            )
            CONSOLE.info(
                f"[{Color.YELLOW}A{Color.OFF}]pi call display toggle OFF (default) or ON"
            )
            CONSOLE.info(
                f"Toggle MQTT [{Color.YELLOW}S{Color.OFF}]ession OFF (default) or ON"
            )
            if self.use_file:
                CONSOLE.info(
                    f"Change MQTT message mode Repla[{Color.YELLOW}Y{Color.OFF}] / Step [{Color.YELLOW}1-9{Color.OFF}] messages"
                )
                CONSOLE.info(
                    f"Change MQTT message replay speed [{Color.YELLOW}+{Color.OFF}] faster / [{Color.YELLOW}-{Color.OFF}] slower"
                )
                CONSOLE.info(f"Immediate s[{Color.YELLOW}I{Color.OFF}]te refresh")
                CONSOLE.info(f"Immediate refresh for a[{Color.YELLOW}L{Color.OFF}]l")
                CONSOLE.info(
                    f"Select [{Color.YELLOW}N{Color.OFF}]next folder for monitoring"
                )
                CONSOLE.info(
                    f"Select [{Color.YELLOW}P{Color.OFF}]previous folder for monitoring"
                )
                CONSOLE.info(
                    f"Select [{Color.YELLOW}O{Color.OFF}]ther folder for monitoring"
                )
            else:
                CONSOLE.info(
                    f"[{Color.YELLOW}R{Color.OFF}]eal time MQTT data trigger (Timeout 1 min). Only possible if MQTT session is ON"
                )
                CONSOLE.info(
                    f"[{Color.YELLOW}I{Color.OFF}]mmediate status request. Only possible if MQTT session is ON"
                )
                CONSOLE.info(
                    f"[MQT{Color.YELLOW}T{Color.OFF}] command display toggle OFF (default) or ON"
                )
            CONSOLE.info(
                f"[{Color.YELLOW}C{Color.OFF}]ontrol MQTT device. Only possible if MQTT session is ON"
            )
            CONSOLE.info(
                f"[{Color.YELLOW}M{Color.OFF}]qtt device or Api device (default) display toggle"
            )
            CONSOLE.info(
                f"[{Color.RED}Q{Color.OFF}]uit, [{Color.RED}ESC{Color.OFF}] or [{Color.RED}CTRL-C{Color.OFF}] to stop monitor"
            )
            return input(f"Hit [{Color.GREEN}Enter{Color.OFF}] to continue...")
        if self.use_file:
            CONSOLE.info(
                f"[{Color.YELLOW}K{Color.OFF}]ey menu, [{Color.YELLOW}D{Color.OFF}]ebug/Customi[{Color.YELLOW}Z{Color.OFF}]e cache, [{Color.YELLOW}E{Color.OFF}]V toggle, "
                f"[{Color.YELLOW}N{Color.OFF}]ext/[{Color.YELLOW}P{Color.OFF}]rev/[{Color.YELLOW}O{Color.OFF}]ther folder, "
                f"s[{Color.YELLOW}I{Color.OFF}]te/A[{Color.YELLOW}L{Color.OFF}]l refresh, "
                f"MQTT [{Color.YELLOW}S{Color.OFF}]ession ({Color.YELLOW}+{Color.OFF}/{Color.YELLOW}-{Color.OFF}/Repla{Color.YELLOW}Y{Color.OFF}/Step[{Color.YELLOW}1-9{Color.OFF}]), "
                f"[{Color.YELLOW}M{Color.OFF}]qtt display, [{Color.YELLOW}V{Color.OFF}]iew data, [{Color.YELLOW}A{Color.OFF}]pi calls, "
                f"[{Color.YELLOW}C{Color.OFF}]ontrol/[{Color.YELLOW}F{Color.OFF}]ilter device, [{Color.RED}ESC{Color.OFF}]/[{Color.RED}Q{Color.OFF}]uit"
            )
        else:
            CONSOLE.info(
                f"[{Color.YELLOW}K{Color.OFF}]ey menu, [{Color.YELLOW}D{Color.OFF}]ebug/Customi[{Color.YELLOW}Z{Color.OFF}]e cache, [{Color.YELLOW}E{Color.OFF}]V toggle, "
                f"MQTT [{Color.YELLOW}S{Color.OFF}]ession toggle, [{Color.YELLOW}R{Color.OFF}]eal time trigger, [{Color.YELLOW}I{Color.OFF}]mmediate status, "
                f"[{Color.YELLOW}M{Color.OFF}]qtt display toggle, [MQT{Color.YELLOW}T{Color.OFF}] Cmd display toggle, [{Color.YELLOW}V{Color.OFF}]iew data, [{Color.YELLOW}A{Color.OFF}]pi calls toggle, "
                f"[{Color.YELLOW}C{Color.OFF}]ontrol/[{Color.YELLOW}F{Color.OFF}]ilter device, [{Color.RED}ESC{Color.OFF}]/[{Color.RED}Q{Color.OFF}]uit"
            )
        return ""

    async def control_device(self) -> bool | None:
        """Query MQTT command and parameters and run the command against selected device."""
        # Query which device to use if not filtered and more than one device available
        if not self.device_filter and len(self.mqtt_devices) > 1:
            CONSOLE.info("Select device SN to be controlled:")
            for idx, item in enumerate(
                itemlist := list(self.mqtt_devices.keys()),
                start=1,
            ):
                devdata = self.mqtt_devices[item].device
                CONSOLE.info(
                    f"({Color.YELLOW}{idx}{Color.OFF}) {item} ({devdata.get('device_pn', '')}) - {devdata.get('name', '')}"
                )
            while True:
                select = await self.async_inupt(
                    f"Select {Color.YELLOW}ID{Color.OFF} or [{Color.RED}C{Color.OFF}]ancel: "
                )
                if not select or select.upper() in ["C", "CANCEL", ""]:
                    return None
                if select.isdigit() and 1 <= (select := int(select)) <= len(itemlist):
                    mdev = self.mqtt_devices.get(itemlist[select - 1])
                    break
        else:
            mdev = self.mqtt_devices.get(
                self.device_filter or next(iter(self.mqtt_devices), "")
            )
        # query MQTT command asynchronously
        control = None
        try:
            self.input_task = self.loop.create_task(
                asyncio.to_thread(common.query_mqtt_command, mdev, self.use_file)
            )
            await self.input_task
            control = self.input_task.result()
        except (asyncio.CancelledError, KeyboardInterrupt) as _:
            # Handle gracefully
            CONSOLE.warning(f"\n{Color.RED}[Input Cancelled - Hit Enter]{Color.OFF}")
        finally:
            if self.input_task.cancel():
                # If the task is still active, wait for required enter from input stream
                with contextlib.suppress(asyncio.CancelledError):
                    await self.input_task
            self.input_task = None
        if control:
            CONSOLE.info(
                f"Running command '{Color.CYAN}{control[0]}{Color.OFF}' with provided parameters:\n{json.dumps(control[1], indent=2)}"
            )
            if isinstance(
                response := await mdev.run_command(
                    cmd=control[0], parm_map=control[1], toFile=self.use_file
                ),
                dict,
            ):
                CONSOLE.info(f"{Color.GREEN}Command published.{Color.OFF}")
                if self.use_file and response:
                    CONSOLE.info(f"Mocked states:\n{json.dumps(response, indent=2)}")
                elif self.showMqttCommands and (hexcmd := mdev.get_last_publish()):
                    # print the decoded command
                    CONSOLE.info(hexcmd.decode())
                response = True
            else:
                CONSOLE.error(f"{Color.RED}Command failed.{Color.OFF}")
            return bool(response)
        CONSOLE.warning(f"{Color.YELLOW}MQTT device control aborted{Color.OFF}")
        return None

    def customize_cache(self) -> bool:
        """Customize a key in the Api cache and restart device details refresh."""
        CONSOLE.info("Site IDs and Device SNs for customization:")
        cache: dict = self.api.sites | self.api.devices
        for idx, item in enumerate(
            itemlist := list(cache.keys()),
            start=1,
        ):
            CONSOLE.info(
                f"({Color.YELLOW}{idx}{Color.OFF}) {item} - {cache.get(item).get('name') or (cache.get(item).get('site_info') or {}).get('site_name')}"
            )
        while True:
            select = input(
                f"Select {Color.YELLOW}ID{Color.OFF} or [{Color.RED}C{Color.OFF}]ancel: "
            )
            if not select or select.upper() in ["C", "CANCEL", ""]:
                break
            if select.isdigit() and 1 <= (select := int(select)) <= len(itemlist):
                break
        if isinstance(select, int):
            item = itemlist[select - 1]
            key = None
            while key is None:
                select = input(
                    f"Enter {Color.CYAN}key{Color.OFF} to be customized in '{Color.YELLOW}{item}{Color.OFF}' or [{Color.RED}C{Color.OFF}]ancel: "
                )
                if not select or select.upper() in ["C", "CANCEL", ""]:
                    break
                key = select
            value = None
            while key is not None and value is None:
                select = input(
                    f"Enter '{Color.YELLOW}{key}{Color.OFF}' {Color.CYAN}value{Color.OFF} in JSON format or [{Color.RED}C{Color.OFF}]ancel: "
                )
                if not select or select.upper() in ["C", "CANCEL", ""]:
                    break
                try:
                    value = json.loads(select.replace("'", '"') or "{}")
                except json.decoder.JSONDecodeError as err:
                    CONSOLE.info(
                        f"{Color.RED}Invalid JSON format entered{Color.OFF}: {err!s}"
                    )
            if value is not None:
                self.api.customizeCacheId(id=item, key=key, value=value)
                CONSOLE.info(
                    f"Customized part of {Color.YELLOW}{item}{Color.OFF}:\n"
                    f"{json.dumps(self.api.getCaches().get(item).get('customized') or {}, indent=2)}"
                )
            else:
                CONSOLE.info(f"{Color.RED}Customization cancelled!{Color.OFF}")
            input(f"Hit [{Color.YELLOW}Enter{Color.OFF}] to refresh all data...")
            self.next_dev_refr = 0
            self.next_refr = datetime.now().astimezone()
            return True
        return False

    async def print_wait_progress(self, seconds: int) -> None:
        """Print wait progress for data poller monitoring for given number of seconds."""
        for _ in range(seconds):
            self.print_waiter()
            if self.next_refr < datetime.now().astimezone():
                break
            await asyncio.sleep(1)

    def print_waiter(self) -> None:
        """Print the actual wait time."""
        if self.pause_output:
            return
        now = datetime.now().astimezone()
        # IDLE may be used with different stdin which does not support cursor placement, skip time progress display in that case
        if sys.stdin is sys.__stdin__:
            SAMELINE.info(
                f"Site refresh: {int((self.next_refr - now).total_seconds()):>3} sec,  Device details countdown: {int(self.next_dev_refr):>2}"
            )
        elif self.next_refr < now:
            CONSOLE.info(
                f"Site refresh: {int((self.next_refr - now).total_seconds()):>3} sec,  Device details countdown: {int(self.next_dev_refr):>2}",
            )

    def print_device_mqtt(
        self,
        deviceSn: str,
        *args,
        **kwargs,
    ) -> None:
        """Define Callback to print the extracted and refreshed device MQTT values from the Api cache."""
        if not (self.showMqttDevice and self.api.mqttsession):
            # Api data display active while message received, delay print to consolidate multiple messages
            if (self.print_task and not self.print_task.done()) or (
                self.next_refr - datetime.now().astimezone()
            ).total_seconds() <= 2:
                # add sn and skip refresh if delayed refresh still active
                self.delayed_sn_refresh.add(deviceSn)
                return
            self.delayed_sn_refresh.add(deviceSn)
            self.print_task = self.loop.create_task(
                self.print_api_data_delayed(delay=1)
            )
            return
        if self.pause_output:
            return
        common.clearscreen()
        # print header
        if self.use_file:
            CONSOLE.info("Using input source folder: %s", self.api.testDir())
        for sn, dev in [
            (sn, dev)
            for sn, dev in self.api.devices.items()
            if dev.get("mqtt_data")
            and (not self.device_filter or self.device_filter == sn)
        ]:
            CONSOLE.info(
                f"{' ' + ((Color.YELLOW + 'UPDATED ' + datetime.now().strftime('%H:%M:%S --> ')) if sn == deviceSn else Color.MAG) + dev.get('alias', 'NoAlias') + ' - ' + dev.get('name', 'NoName') + ' (' + dev.get('device_pn', '') + ') ' + Color.OFF:-^129}"
            )
            mdev: SolixMqttDevice = self.mqtt_devices.get(sn)
            mqtt = mdev.get_status(fromFile=self.use_file) if mdev else {}
            common.print_field_values(mqtt, print_topics=True)
        CONSOLE.info(f"{'-' * 120}")
        # Print MQTT stats
        if self.use_file:
            if self.folderdict.get("steps") is None:
                CONSOLE.info(
                    f"Active MQTT speed: {Color.CYAN}{self.folderdict.get('speed', 1):.2f}{Color.OFF}, Message cycle duration: {Color.CYAN}"
                    f"{self.folderdict.get('duration', 0) / self.folderdict.get('speed', 1):.0f} sec ({self.folderdict.get('progress', 0):6.2f} %){Color.OFF}, "
                    f"Timestamp cycle: {Color.CYAN}{self.folderdict.get('ts_index', 0) + 1:3d} / {self.folderdict.get('timestamps', 0):3d}{Color.OFF}, "
                    f"Timestamp: {Color.CYAN}{datetime.fromtimestamp(self.folderdict.get('timestamp', 0)).strftime('%Y-%m-%d %H:%M:%S')}{Color.OFF}"
                )
            else:
                CONSOLE.info(
                    f"MQTT step mode: {Color.YELLOW}{self.folderdict.get('progress', 0):6.2f} %{Color.OFF}, "
                    f"Timestamp cycle: {Color.YELLOW}{self.folderdict.get('ts_index', 0) + 1:3d} / {self.folderdict.get('timestamps', 0):3d}{Color.OFF}, "
                    f"Timestamp: {Color.YELLOW}{datetime.fromtimestamp(self.folderdict.get('timestamp', 0)).strftime('%Y-%m-%d %H:%M:%S')}{Color.OFF}"
                )
        else:
            trigger_sec = (
                int((self.triggered - datetime.now()).total_seconds())
                if self.triggered
                else None
            )
            CONSOLE.info(
                f"Active MQTT topics: {Color.GREEN if self.api.mqttsession.subscriptions else Color.RED}"
                f"{str(self.api.mqttsession.subscriptions or ' None ')[1:-1]}{Color.OFF}"
            )
            CONSOLE.info(
                f"Realtime Triggered: {Color.GREEN + str(trigger_sec) + ' sec' if self.triggered is not None else Color.RED + 'OFF'}{Color.OFF}, "
                f"Devices: {Color.CYAN + str(self.api.mqttsession.triggered_devices or ' None ')[1:-1]}{Color.OFF}"
            )
        CONSOLE.info(f"MQTT {self.api.mqttsession.mqtt_stats!s}")
        CONSOLE.info(
            f"'Received Messages : {json.dumps(self.api.mqttsession.mqtt_stats.dev_messages)}"
        )
        # clear any delayed refresh and print key options
        self.delayed_sn_refresh.clear()
        self.get_menu_options()
        CONSOLE.info("Api Requests: %s", self.api.request_count)
        self.print_waiter()

    async def print_api_data_delayed(
        self, mqtt_mixin: bool = True, delay: int = 0
    ) -> None:
        """Print the Api data in formatted structures with a delay."""
        await asyncio.sleep(delay)
        if self.pause_output:
            return
        common.clearscreen()
        self.print_api_data(mqtt_mixin=mqtt_mixin)
        CONSOLE.info("Api Requests: %s", self.api.request_count)
        CONSOLE.log(
            logging.INFO if self.showApiCalls else logging.DEBUG,
            self.api.request_count.get_details(last_hour=True),
        )
        self.print_waiter()

    def print_api_data(self, mqtt_mixin: bool = True) -> None:  # noqa: C901
        """Print the Api data in formatted structures."""
        if self.pause_output or not self.api or self.showMqttDevice:
            return
        col1 = 15
        col2 = 23
        col3 = 15
        # define colors
        co = Color.OFF
        cc = Color.MAG  # calculated values
        shown_sites = set()
        # print header
        if self.use_file:
            CONSOLE.info("Using input source folder: %s", self.api.testDir())
        CONSOLE.info(
            "Anker Solix Monitor (refresh %s s, details refresh countdown %s):",
            self.refresh_interval,
            self.next_dev_refr,
        )
        CONSOLE.info(
            "Sites: %s, Devices: %s, Device Filter: %s",
            len(self.api.sites),
            len(self.api.devices),
            f"{Color.MAG}{self.device_filter!s}{Color.OFF}",
        )
        grouped = {}
        for sn, dev in self.api.devices.items():
            if (site := dev.get("site_id", "")) not in self.api.sites:
                site = ""
            grouped[site] = [*grouped.get(site, []), sn]
        for sn, dev in [
            (sn, self.api.devices[sn])
            for site, sns in grouped.items()
            if (not self.site_selected or site == self.site_selected)
            for sn in sns
            if (not self.device_filter or self.device_filter == sn)
        ]:
            devtype = dev.get("type", "Unknown")
            admin = dev.get("is_admin", False)
            siteid = dev.get("site_id", "")
            site = self.api.sites.get(siteid) or {}
            details = site.get("site_details") or {}
            customized = dev.get("customized") or {}
            mdev: SolixMqttDevice = self.mqtt_devices.get(sn)
            mqtt = mdev.get_status(fromFile=self.use_file) if mdev else {}
            # color for updated or mixin MQTT value
            c = (
                Color.YELLOW
                if mqtt_mixin and mqtt and sn in self.delayed_sn_refresh
                else ""
            )
            # color for MQTT only values
            cm = Color.CYAN if mqtt else ""
            if not (siteid and siteid in shown_sites):
                CONSOLE.info("=" * 80)
                if siteid:
                    shown_sites.add(siteid)
                    shift = site.get("energy_offset_tz")
                    shift = (
                        " --:--"
                        if shift is None
                        else f"{(shift // 3600):0=+3.0f}:{(shift % 3600 // 60) if shift else 0:0=z2.0f}"
                    )
                    CONSOLE.info(
                        f"{Color.YELLOW}{'System (' + shift + ')':<{col1}}: {(site.get('site_info') or {}).get('site_name', 'Unknown')}  (Site ID: {siteid}){co}"
                    )
                    site_type = str(site.get("site_type", ""))
                    site_features = (
                        site.get("feature_switch") or site.get("function_switch") or {}
                    )
                    CONSOLE.info(
                        f"{'Type ID':<{col1}}: {str((site.get('site_info') or {}).get('power_site_type', '--')) + (' (' + site_type.capitalize() + ')') if site_type else '':<{col2}} "
                        f"Device Models  : {','.join((site.get('site_info') or {}).get('current_site_device_models', []))}"
                    )
                    offset = site.get("energy_offset_seconds")
                    CONSOLE.info(
                        f"{'Energy Time':<{col1}}: {'----.--.-- --:--:--' if offset is None else (datetime.now() + timedelta(seconds=offset)).strftime('%Y-%m-%d %H:%M:%S'):<{col2}} "
                        f"{'Last Check':<{col3}}: {site.get('energy_offset_check') or '----.--.-- --:--:--'}"
                    )
                    if (
                        (
                            (sb := site.get("solarbank_info") or {})
                            and len(sb.get("solarbank_list") or []) > 0
                        )
                        or (
                            (sb := site.get("solarbank_pps_info") or {})
                            and len(sb.get("pps_list") or []) > 0
                        )
                        or (
                            (sb := site.get("home_backup_system_info") or {})
                            and len(sb.get("solarbank_list") or []) > 0
                        )
                    ):
                        # print solarbank or solarbank_pps totals
                        soc = f"{int(float(sb.get('total_battery_power', '') or 0) * (1 if site.get('site_type') == SolixDeviceType.SOLARBANK_PPS.value else 100) or float(sb.get('total_bat_soc', '') or 0))!s:>4} %"
                        unit = sb.get("power_unit") or "W"
                        update_time = sb.get("updated_time") or "Unknown"
                        CONSOLE.info(
                            f"{'Cloud-Updated':<{col1}}: {update_time:<{col2}} "
                            f"{'Valid Data':<{col3}}: {'YES' if site.get('data_valid') else 'NO'} (Requeries: {site.get('requeries')})"
                        )
                        CONSOLE.info(
                            f"{'SoC Total':<{col1}}: {soc:<{col2}} "
                            f"{'Dischrg Pwr Tot':<{col3}}: {sb.get('battery_discharge_power') or sb.get('total_discharge_power', '----'):>4} {unit}"
                        )
                        CONSOLE.info(
                            f"{'Solar  Pwr Tot':<{col1}}: {sb.get('total_photovoltaic_power') or sb.get('total_pv_input_power') or '----'!s:>4} {unit:<{col2 - 5}} "
                            f"{'Battery Pwr Tot':<{col3}}: {str(sb.get('total_charging_power','----')).split('.', maxsplit=1)[0]:>4} W"
                        )
                        if "total_charge_power" in sb:
                            CONSOLE.info(
                                f"{'Charge Pwr Tot':<{col1}}: {sb.get('total_charge_power') or '----':>4} {unit:<{col2 - 5}} "
                                f"{'Gener. Pwr Tot':<{col3}}: {sb.get('third_party_diesel_power') or '----':>4} W"
                            )
                        CONSOLE.info(
                            f"{'Output Pwr Tot':<{col1}}: {str(sb.get('total_output_power', '----')).split('.', maxsplit=1)[0]:>4} {unit:<{col2 - 5}} "
                            f"{'Home Load Tot':<{col3}}: {sb.get('to_home_load') or sb.get('total_home_load_power') or '----':>4} W"
                        )
                        if "third_party_pv" in site or "third_party_pv_power" in sb:
                            CONSOLE.info(
                                f"{'Ext PV Surplus':<{col1}}: {site.get('third_party_pv') or sb.get('third_party_pv_power') or '----'!s:>4} {unit:<{col2 - 5}} "
                                f"{'Switch 0W':<{col3}}: {'ON' if site.get('switch_0w') else 'OFF'}"
                            )
                        # System config and power limit
                        if "legal_power_limit" in details:
                            CONSOLE.info(
                                f"{'Legal Pwr Limit':<{col1}}: {details.get('legal_power_limit', '----'):>4} {unit:<{col2 - 5}} "
                                f"{'Parallel Type':<{col3}}: {(details.get('parallel_type') or '---------')!s}"
                            )
                        if (
                            mode := site.get("scene_mode")
                            or site.get("user_scene_mode")
                            or site.get("ems_mode")
                        ):
                            mode_name = get_enum_name(
                                SolixEmsUsageMode
                                if "ems_mode" in site
                                else SolarbankUsageMode,
                                mode,
                                "Unknown" if mode else None,
                            )
                            feat1 = site_features.get("heating")
                            CONSOLE.info(
                                f"{'Active Mode':<{col1}}: {str(mode_name).capitalize() + ' (' + str(mode) + ')' if mode_name else '---------':<{col2}} "
                                f"{'Heating':<{col3}}: {'ON' if feat1 else '---' if feat1 is None else 'OFF'}"
                            )
                        if "off_grid" in site_features:
                            feat1 = site_features.get("off_grid")
                            feat2 = site_features.get("grid_online")
                            CONSOLE.info(
                                f"{'Offgrid Mode':<{col1}}: {'ON' if feat1 else '---' if feat1 is None else 'OFF':<{col2}} "
                                f"{'Grid Online':<{col3}}: {'YES' if feat2 else '---' if feat2 is None else 'NO'}"
                            )
                        if "offgrid_with_micro_inverter_alert" in site_features:
                            feat1 = site_features.get(
                                "offgrid_with_micro_inverter_alert"
                            )
                            feat2 = site_features.get("micro_inverter_power_exceed")
                            CONSOLE.info(
                                f"{'Offgrid Alert':<{col1}}: {'ON' if feat1 else '---' if feat1 is None else 'OFF':<{col2}} "
                                f"{'Inv. Pwr Exceed':<{col3}}: {'ON' if feat2 else '---' if feat2 is None else 'OFF'}"
                            )
                    if (hes := site.get("hes_info") or {}) and len(
                        hes.get("hes_list", [])
                    ) > 0:
                        # print hes totals
                        CONSOLE.info(
                            f"{'Parallel Devs':<{col1}}: {hes.get('numberOfParallelDevice', '---'):>3} {'':<{col2 - 4}} "
                            f"{'Battery count':<{col3}}: {hes.get('batCount', '---'):>3}"
                        )
                        CONSOLE.info(
                            f"{'Main SN':<{col1}}: {hes.get('main_sn', 'unknown'):<{col2}} "
                            f"{'System Code':<{col3}}: {hes.get('systemCode', 'unknown')} ({hes.get('countryCode', '--')})"
                        )
                        feat1 = hes.get("connected")
                        CONSOLE.info(
                            f"{'Connected':<{col1}}: {'YES' if feat1 else '---' if feat1 is None else ' NO':>3} {'':<{col2 - 4}} "
                            f"{'Repost time':<{col3}}: {hes.get('rePostTime', '---'):>3} min?"
                        )
                        CONSOLE.info(
                            f"{'Net status':<{col1}}: {hes.get('net', '---'):>3} {'':<{col2 - 4}} "
                            f"{'Real net':<{col3}}: {hes.get('realNet', '---'):>3}"
                        )
                        feat1 = hes.get("isAddHeatPump")
                        feat2 = hes.get("supportDiesel")
                        CONSOLE.info(
                            f"{'Has heat pump':<{col1}}: {'YES' if feat1 else '---' if feat1 is None else ' NO':>3} {'':<{col2 - 4}} "
                            f"{'Support diesel':<{col3}}: {'YES' if feat2 else '---' if feat2 is None else ' NO':>3}"
                        )
                        feat1 = hes.get("hasEvCharger")
                        feat2 = hes.get("emsDisable")
                        CONSOLE.info(
                            f"{'Has EV Charger':<{col1}}: {'YES' if feat1 else '---' if feat1 is None else ' NO':>3} {'':<{col2 - 4}} "
                            f"{'EMS Disable':<{col3}}: {'YES' if feat2 else '---' if feat2 is None else ' NO':>3}"
                        )
                    if ai_runtime := details.get("ai_ems_runtime"):
                        runtime = (
                            timedelta(seconds=int(sec) * (-1))
                            if str(sec := ai_runtime.get("left_time"))
                            .replace("-", "")
                            .replace(".", "")
                            .isdigit()
                            else None
                        )
                        status = ai_runtime.get("status")
                        CONSOLE.info(
                            f"{'AI Collection':<{col1}}: {('-' if runtime.days < 0 else '') + str(abs(runtime)):<{col2}} "
                            f"{'Collect Status':<{col3}}: {str(ai_runtime.get('status_desc')).capitalize()} ({status})"
                        )
                    if disaster := details.get("disaster_support"):
                        countries = ",".join(
                            [
                                country.get("code")
                                for country in disaster.get("support_country_code", [])
                            ]
                        )
                        CONSOLE.info(
                            f"{'Disaster Supp.':<{col1}}: {'Storm Guard' if disaster.get('support_auto_disaster') else 'None' if disaster else '------':<{col2}} "
                            f"{'Countries':<{col3}}: {countries or '--'}"
                        )
                        settings = details.get("device_disaster", {})
                        status = details.get("device_disaster_status", {})
                        if disaster.get("support_auto_disaster"):
                            m2 = str(status.get("auto_disaster_status", ""))
                            CONSOLE.info(
                                f"{'Storm Guard':<{col1}}: {'Enabled' if (v := settings.get('auto_disaster_switch')) else 'Disabled' if v is not None else '-----':<{col2}} "
                                f"{'SG Status':<{col3}}: {get_enum_name(SolixDisasterStatus, m2, 'unknown' if m2 else '-----').title()} ({m2})"
                            )
                            m2 = str(status.get("manual_disaster_status", ""))
                        if site.get("site_type") in [
                            SolixDeviceType.HES.value,
                            SolixDeviceType.POWERPANEL.value,
                            SolixDeviceType.SOLARBANK_PPS.value,
                            SolixDeviceType.SOLARBANK.value,
                            SolixDeviceType.HOME_BACKUP.value,
                        ]:
                            CONSOLE.info(
                                f"{'Manual Backup':<{col1}}: {'Enabled' if settings.get('manual_disaster_switch') else 'Disabled':<{col2}} "
                                f"{'Manual Status':<{col3}}: {get_enum_name(SolixDisasterStatus, m2, 'unknown' if m2 else '-----').title()} ({m2})"
                            )
                            for rng in settings.get("disaster_details"):
                                CONSOLE.info(
                                    f"{'Backup Start':<{col1}}: {convert_isotimestamp(rng.get('start_time')) or '----.--.-- --:--'!s:<{col2}} "
                                    f"{'Backup End':<{col3}}: {convert_isotimestamp(rng.get('end_time')) or '----.--.-- --:--'!s}"
                                )
                                CONSOLE.info(
                                    f"{'Charge Time':<{col1}}: {str(rng.get('charging_time', '')) or '----'!s:<{col2}} "
                                    f"{'UUID':<{col3}}: {rng.get('uuid', '')!s}"
                                )
                        if disaster := status.get("current_disaster_detail"):
                            m1 = str(disaster.get("disaster_type", ""))
                            if str(
                                m2 := (cm and mqtt.get("backup_charge_time", ""))
                                or disaster.get("charging_time", "")
                            ).isdigit():
                                m2 = str(timedelta(minutes=int(m2)))
                            CONSOLE.info(
                                f"{'In Progress':<{col1}}: {get_enum_name(SolixBackupStatus, m1, 'unknown' if m1 else '-----').replace('_', ' ').title() + ' (' + m1 + ')':<{col2}} "
                                f"{'Charge Time':<{col3}}: {m2 and (c or cm)}{m2 or '--:--'}{co}"
                            )
                            if str(m1 := disaster.get("start_time", "")):
                                m1 = convert_isotimestamp(m1) or m1
                            if str(m2 := disaster.get("end_time", "")):
                                m2 = convert_isotimestamp(m2) or m2
                            CONSOLE.info(
                                f"{'Backup Start':<{col1}}: {m1 or '----.--.-- --:--'!s:<{col2}} "
                                f"{'Backup End':<{col3}}: {m2 or '----.--.-- --:--'!s}"
                            )
                    CONSOLE.info("-" * 80)
            else:
                CONSOLE.info("-" * 80)
            CONSOLE.info(
                f"{'Device [' + dev.get('device_pn', '') + ']':<{col1}}: {c or Color.MAG}{(dev.get('name', 'NoName').strip()):<{col2}}{co} "
                f"{'Alias':<{col3}}: {c or Color.MAG}{dev.get('alias', 'Unknown')}{co}"
            )
            m1 = cm and mqtt.get("country_code", "")
            CONSOLE.info(
                f"{'Serial [' + (get_solix_product_code(sn) or '----') + ']':<{col1}}: {sn:<{col2 - 6}} {m1 and (c or cm)}{('(' + m1 + ')') if m1 else '':<{col2 - 18}}{co} "
                f"{'Admin':<{col3}}: {'YES' if admin else 'NO'}"
            )
            if group := dev.get("group_info"):
                CONSOLE.info(
                    f"{'Group ID':<{col1}}: {(group.get('group_id') or '-------')!s:<{col2}}"
                )
                CONSOLE.info(
                    f"{'Group Name':<{col1}}: {(group.get('group_name') or '-------')!s:<{col2}} "
                    f"{'Group Main SN':<{col3}}: {dev.get('group_main_sn', '-------')!s}"
                )
            if m1 := cm and mqtt.get("local_timestamp", 0):
                m1 = datetime.fromtimestamp(m1).strftime("%Y-%m-%d %H:%M:%S")
                m2 = cm and datetime.fromtimestamp(
                    mqtt.get("utc_timestamp", 0)
                ).strftime("%Y-%m-%d %H:%M:%S")
                CONSOLE.info(
                    f"{'Local Time':<{col1}}: {m1 and (c or cm)}{m1:<{col2}}{co} "
                    f"{'UTC Time':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                )
            if m2 := dev.get("energy_offset_check"):
                shift = dev.get("energy_offset_tz")
                shift = (
                    " --:--"
                    if shift is None
                    else f"{(shift // 3600):0=+3.0f}:{(shift % 3600 // 60) if shift else 0:0=z2.0f}"
                )
                offset = dev.get("energy_offset_seconds")
                energy_time = dev.get("energy_time")
                CONSOLE.info(
                    f"{'Energy [' + shift + ']':<{col1}}: {'----.--.-- --:--:--' if energy_time is None else energy_time:<{col2}} "
                    f"{'Last Check':<{col3}}: {m2 or '----.--.-- --:--:--'}"
                )
            if integrated := dev.get("intgr_device") or {}:
                CONSOLE.info(
                    f"{'Integrator':<{col1}}: {str(integrated.get('integrator')).capitalize():<{col2}} "
                    f"{'Access Group':<{col3}}: {integrated.get('access_group')!s}"
                )
            for fsn, fitting in (dev.get("fittings") or {}).items():
                CONSOLE.info(
                    f"{'Accessory':<{col1}}: {fitting.get('device_name', ''):<{col2}} "
                    f"{'Serialnumber':<{col3}}: {fsn}"
                )
            wt = dev.get("wireless_type") or ""
            net = (
                ((dev.get("relate_type") or [])[int(wt) : int(wt) + 1] or [""])[0]
                if str(wt).isdigit()
                else ""
            )
            CONSOLE.info(
                f"{'Wireless Type':<{col1}}: {(dev.get('wireless_type') or '') + (' (' + (net.capitalize() or 'Unknown') + ')') if wt else '':<{col2}} "
                f"{'Bluetooth MAC':<{col3}}: {dev.get('bt_ble_mac') or ''}"
            )
            CONSOLE.info(
                f"{'Wifi SSID':<{col1}}: {dev.get('wifi_name', ''):<{col2}} "
                f"{'Wifi MAC':<{col3}}: {dev.get('wifi_mac') or ''}"
            )
            online = dev.get("wifi_online")
            m2 = c and mqtt.get("wifi_signal", "")
            CONSOLE.info(
                f"{'Wifi State':<{col1}}: {('Unknown' if online is None else 'Online' if online else 'Offline'):<{col2}} "
                f"{'Signal':<{col3}}: {m2 and c}{m2 or dev.get('wifi_signal') or '---':>4} %{co} ({dev.get('rssi') or '---'} dBm)"
            )
            if support := dev.get("is_support_wired"):
                online = dev.get("wired_connected")
                CONSOLE.info(
                    f"{'Wired state':<{col1}}: {('Unknown' if online is None else 'Connected' if online else 'Disconnected'):<{col2}} "
                    f"{'Support Wired':<{col3}}: {('Unknown' if support is None else 'YES' if support else 'NO')}"
                )
            upgrade = dev.get("auto_upgrade")
            ota = dev.get("is_ota_update")
            m1 = c and mqtt.get("sw_version", "")
            m2 = cm and mqtt.get("ota_progress", "")
            CONSOLE.info(
                f"{'SW Version':<{col1}}: {m1 and c}{(m1 or (dev.get('sw_version', 'Unknown')) + ' (' + ('Unknown' if ota is None else 'Updt' if ota else 'Ok') + ')'):<{col2}}{co} "
                f"{'Auto-Upgrade':<{col3}}: {'Unknown' if upgrade is None else 'Enabled' if upgrade else 'Disabled'} (OTA {dev.get('ota_version') or 'Unknown'}) "
                f" {m2 and (c or cm)}{(str(m2) + ' %') if m2 else ''}{co}"
            )
            for item in dev.get("ota_children") or []:
                ota = item.get("need_update")
                forced = item.get("force_upgrade")
                CONSOLE.info(
                    f"{' -Component':<{col1}}: {item.get('device_type', 'Unknown') + ' (' + ('Unknown' if ota is None else 'Updt' if ota else 'Ok') + ')':<{col2}} "
                    f"{' -Version':<{col3}}: {item.get('rom_version_name') or 'Unknown'}{' (Forced)' if forced else ''}"
                )
            if mdev:
                CONSOLE.info(
                    f"{'MQTT Device':<{col1}}: {cm}{('Connected' if mdev.is_connected() else 'Disconnected'):<{col2}}{co} "
                    f"{'Subscription':<{col3}}: {cm}{('Active' if mdev.is_subscribed() else 'Inactive')}{co}"
                )
                if problems := (
                    {
                        key: v
                        for key in [
                            "over_temperature",
                            "usba_undervoltage",
                            "usba_fault",
                        ]
                        if (v := mqtt.get(key)) is not None
                    }
                    | {
                        f"usbc_{port}_fault": v
                        for port in range(1, 5)
                        if (v := mqtt.get(f"usbc_{port}_fault")) is not None
                    }
                ):
                    m1 = (c or cm) and [k for k, v in problems.items() if v]
                    CONSOLE.info(
                        f"{'Device Status':<{col1}}: {str(m1) and (c or cm)}{'Problem' if m1 else 'OK':<{col2}}{co} "
                        f"{'Problems':<{col3}}: {str(m1) and (c or cm)}{str(m1).strip('[]').replace('_', ' ') or 'None'}{co}"
                    )

            if devtype == SolixDeviceType.COMBINER_BOX.value:
                fa_unit = (
                    mqtt.get("temp_unit_fahrenheit")
                    or site_features.get("temperature_unit")
                    or dev.get("function_switch", {}).get("temperature_unit")
                )
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                CONSOLE.info(
                    f"{'Dock Status':<{col1}}: {str(dev.get('dock_status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('dock_status', '-')!s}"
                )
                unit = dev.get("power_unit", "W")
                # print station details
                m1 = c and mqtt.get("ac_output_power_signed", "")
                m2 = c and mqtt.get("ac_input_limit_total", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'AC Output Power':<{col1}}:{m1 and c}{m1 or dev.get('current_power') or '----':>5} {unit:<{col2 - 5}}{co} "
                        f"{'All AC In Limit':<{col3}}:{m2 and c}{m2 or dev.get('all_ac_input_limit') or '----':>5} W"
                    )
                m1 = c and str(mqtt.get("max_load_total", ""))
                if isinstance(opt := dev.get("all_power_limit_option"), list):
                    opt = [
                        item
                        for d in opt
                        if isinstance(d, dict)
                        for key, item in d.items()
                        if key == "limit"
                    ]
                m3 = c and str(mqtt.get("max_load_limit_total", ""))
                if m1 or opt or m3:
                    CONSOLE.info(
                        f"{'All Pwr Limit':<{col1}}:{m1 and c}{m1 or dev.get('all_power_limit', '----'):>5} {unit}{' (' + m3 + ' W)' if m3 else '':<{col2 - 6}}{co} "
                        f"{'Pwr Limit Opt':<{col3}}: {opt or '----'!s}"
                    )
                feat1 = dev.get("allow_grid_export")
                feat2 = dev.get("grid_export_limit") or "----"
                m1 = (
                    (
                        c
                        and (
                            mqtt.get("output_cutoff_data", "")
                            or mqtt.get("power_cutoff", "")
                        )
                    )
                    or dev.get("discharge_lower_limit", "")
                    or dev.get("power_cutoff", "")
                    or dev.get("output_cutoff_data", "")
                )
                if m3 := ((c or cm) and str(mqtt.get("max_soc", ""))) or dev.get(
                    "charge_upper_limit", ""
                ):
                    m3 = int(m3)
                if m1 or str(m3) or feat1:
                    CONSOLE.info(
                        f"{'Min / Max SoC':<{col1}}: {m1 and (c or cm)}{(m1 or '--')!s:>4} %{co} / "
                        f"{m3 and (c or cm)}{(str(m3) or '--')!s:>3} {'%':<{col2 - 13}}{co} "
                        f"{'Grid export':<{col3}}: {'ON' if feat1 else '---' if feat1 is None else 'OFF':>4} (Limit {feat2} W)"
                    )
                m1 = (c or cm) and str(
                    mqtt.get("backup_soc", "") or dev.get("backup_reserve", "")
                )
                m3 = (c or cm) and (
                    mqtt.get("backup_soc_switch", "")
                    or dev.get("backup_reserve_switch", "")
                )
                m2 = (c or cm) and str(mqtt.get("active_discharge_soc", ""))
                m4 = (c or cm) and str(mqtt.get("active_charge_soc", ""))
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'Backup SoC/Sw.':<{col1}}: {m1 and (c or cm)}{(m1 or '--')!s:>4} %  "
                        f"({str(m3) and c}{get_enum_name(SolixSwitchMode, m3, str(m3) or '---').upper():>3}{')':<{col2 - 12}}{co} "
                        f"{'Act SoC Min/Max':<{col3}}: {m2 and (c or cm)}{(m2 or '--')!s:>4} %{co} / {m4 and (c or cm)}{(m4 or '--')!s:>3} %{co}"
                    )
                unit = "W"
                m1 = cm and mqtt.get("grid_power_signed", "")
                m2 = cm and mqtt.get("ac_output_power", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Grid Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'AC Home Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co}"
                    )
                m1 = (cm and mqtt.get("battery_soc_total", "")) or dev.get(
                    "battery_soc"
                ) or dev.get("bat_soc")
                if m1:
                    CONSOLE.info(
                        f"{'Battery SoC Tot':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {'%':<{col2 - 5}}{co} "
                        f"{'Max Load Legal':<{col3}}: {details.get('legal_power_limit') or '----':>4} {unit}{co}"
                    )
                m1 = cm and mqtt.get("home_demand_total", "")
                m2 = cm and (
                    mqtt.get("device_output_power_signed_total", "")
                    or mqtt.get("device_output_power_signed_total", "")
                )
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Home Demand Tot':<{col1}}:{m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 5}}{co} "
                        f"{'Dev Pwr Out Tot':<{col3}}:{m2 and (c or cm)}{m2 or '----':>5} {unit}{co}"
                    )
                m1 = cm and mqtt.get("pv_power_total", "")
                m2 = cm and mqtt.get("battery_power_signed_total", "")
                m3 = cm and mqtt.get("pv_power_3rd_party", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'PV Tot / Extern':<{col1}}:{m1 and (c or cm)}{m1 or '----':>5} {unit} /{m3 or '----':>5} {unit:<{col2 - 14}}{co} "
                        f"{'Bat Power Total':<{col3}}:{m2 and (c or cm)}{m2 or '----':>5} {unit}{co}"
                    )
                m1 = ((c or cm) and mqtt.get("bat_charge_power", "")) or dev.get(
                    "bat_charge_power", ""
                )
                m2 = ((c or cm) and mqtt.get("bat_discharge_power", "")) or dev.get(
                    "bat_discharge_power", ""
                )
                m3 = cm and mqtt.get("charged_energy", "")
                m4 = cm and mqtt.get("discharged_energy", "")
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'Battery Charge':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {unit}{m3 and (c or cm)}{(' (' + m3 + ' kWh)') if m3 else '':<{col2 - 6}}{co} "
                        f"{'Battery Dischrg':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} {unit}{m4 and (c or cm)}{(' (' + m4 + ' kWh)') if m4 else ''}{co}"
                    )
                m1 = cm and mqtt.get("generator_power", "")
                m2 = cm and mqtt.get("generator_plug_status", "")
                if m1 or str(m2):
                    CONSOLE.info(
                        f"{'Generator Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 6}}{co} "
                        f"{'Generator Plug':<{col3}}: {str(m2) and (c or cm)}{('Connected' if m2 == 1 else 'Disconnected' if m2 == 0 else 'Unknown')} ({'-' if not m2 else str(m2)}){co}"
                    )
                for i in range(1, 7):
                    if m1 := cm and mqtt.get(f"device_{i}_sn", ""):
                        m2 = cm and mqtt.get(f"device_{i}_soc", "")
                        soc = f"{m2 or '---':>4} %"
                        m3 = cm and mqtt.get(f"device_{i}_pn", "")
                        m4 = cm and str(mqtt.get(f"device_{i}_exp_packs", ""))
                        m5 = cm and mqtt.get(f"device_{i}_type", "")
                        m6 = cm and mqtt.get(f"device_{i}_temperature", "")
                        if m6 and fa_unit:
                            m6 = f"{float(m6) * 1.8 + 32:>4} °F"
                        else:
                            m6 = f"{m6 or '---':>4} {'°F' if fa_unit else '°C'}"
                        CONSOLE.info(
                            f"{'Dev ' + str(i) + ('   [' + (c or cm) + m3 + co + ']' if m3 else ''):<{col1}}: "
                            f"{m1 and (c or cm)}{m1 + (' (' + m5 + ')' if m5 else ''):<{col2}}{co} "
                            f"{'Dev ' + str(i) + ' SoC/Exp/T':<{col3}}: {m2 and (c or cm)}{soc}{co} ({m4 and (c or cm)}{m4 or '-'}{co}) /{m6 and (c or cm)}{m6}{co}"
                        )
                        m1 = cm and mqtt.get(f"device_{i}_ac_output_power_signed", "")
                        m2 = cm and mqtt.get(f"device_{i}_battery_power", "")
                        m4 = cm and str(mqtt.get(f"device_{i}_battery_status", ""))
                        if m1 or m2:
                            CONSOLE.info(
                                f"{'Dev ' + str(i) + ' Out Pwr':<{col1}}:{m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 5}}{co} "
                                f"{'Dev ' + str(i) + ' Bat Pwr':<{col3}}:{m2 and (c or cm)}{m2 or '----':>5} {unit}{co} / "
                                f"{m4 and (c or cm)}{get_enum_name(SolixBatteryStatus, m4, 'unknown' if m4 else '-----').title() + ' (' + (m4 or '-') + ')'}{co}"
                            )
                        m1 = cm and mqtt.get(f"device_{i}_pv_power", "")
                        m2 = cm and mqtt.get(f"device_{i}_pv_1_power", "")
                        m4 = cm and mqtt.get(f"device_{i}_pv_2_power", "")
                        if m1 or m2 or m4:
                            CONSOLE.info(
                                f"{'Dev ' + str(i) + ' PV Total':<{col1}}:{m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 5}}{co} "
                                f"{'Dev ' + str(i) + ' PV 1 / 2':<{col3}}:{m2 and (c or cm)}{m2 or '----':>5} {unit}{co} /"
                                f"{m4 and (c or cm)}{m4 or '----':>5} {unit}{co}"
                            )
                        if m1 := cm and mqtt.get(f"device_{i}_pv_3_power", ""):
                            m2 = cm and mqtt.get(f"device_{i}_pv_4_power", "")
                            CONSOLE.info(
                                f"{'Dev ' + str(i) + ' PV 3':<{col1}}:{m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 5}}{co} "
                                f"{'Dev ' + str(i) + ' PV 4':<{col3}}:{m2 and (c or cm)}{m2 or '----':>5} {unit}{co}"
                            )
                        m1 = cm and str(mqtt.get(f"device_{i}_bt_mac", ""))
                        m2 = cm and mqtt.get(f"device_{i}_plug_status", "")
                        if m1 or str(m2):
                            CONSOLE.info(
                                f"{'Dev ' + str(i) + ' BT MAC':<{col1}}: {m1 and (c or cm)}{m1 or '------------':<{col2}}{co} "
                                f"{'Dev ' + str(i) + ' Plug':<{col3}}:{str(m2) and (c or cm)} {('Connected' if m2 == 1 else 'Disconnected' if m2 == 0 else 'Unknown')} ({'-' if m2 is None else str(m2)}){co}"
                            )
                    else:
                        break
                dev_circuits = dev.get("circuits", {})
                m1 = cm and mqtt.get("home_demand_circuit_total", "")
                m2 = cm and mqtt.get("home_demand_other", "")
                if dev_circuits or m1 or m2:
                    CONSOLE.info(
                        f"{'Circuit Total':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Home Other Load':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('other_load_power', '').rstrip('.0') or '----':>4} {unit}{co}"
                    )
                circuits = cm and mqtt.get("circuit_setup", {})
                for i in range(1, 13, 2):
                    m1 = (
                        cm and mqtt.get(f"home_demand_circuit_{i:02d}", "")
                    ) or dev_circuits.get(str(i), {}).get("power", "")
                    m2 = (
                        cm and mqtt.get(f"home_demand_circuit_{i + 1:02d}", "")
                    ) or dev_circuits.get(str(i + 1), {}).get("power", "")
                    if dev_circuits or m1 or m2:
                        m3 = (
                            cm and str(circuits.get(f"{i:02d}", {}).get("priority", ""))
                        ) or str(dev_circuits.get(f"{i}", {}).get("type", ""))
                        m4 = (
                            cm
                            and str(
                                circuits.get(f"{i + 1:02d}", {}).get("priority", "")
                            )
                        ) or str(dev_circuits.get(f"{i + 1}", {}).get("type", ""))
                        m7 = (
                            cm and str(circuits.get(f"{i:02d}", {}).get("id", ""))
                        ) or str(dev_circuits.get(f"{i}", {}).get("index", ""))
                        m8 = (
                            cm and str(circuits.get(f"{i + 1:02d}", {}).get("id", ""))
                        ) or str(dev_circuits.get(f"{i + 1}", {}).get("index", ""))
                        m5 = (
                            cm and mqtt.get(f"peers_circuit_{i:02d}", [])
                        ) or dev_circuits.get(f"{i}", {}).get("peers", [])
                        m6 = (
                            cm and mqtt.get(f"peers_circuit_{i + 1:02d}", [])
                        ) or dev_circuits.get(f"{i + 1}", {}).get("peers", [])
                        CONSOLE.info(
                            f"{'Pwr Circ. ' + '-'.join(map(str, [i, *m5])):<{col1}}: {m1 and (c or cm)}{(m1 or '----') if dev_circuits.get(str(i), {}).get('merge_branche') != 1 else '----':>4} {unit} (Prio/ID: {(m3 or '--') + '/' + (m7 or '--') + ')':<{col2 - 17}}{co} "
                            f"{'Pwr Circ. ' + '-'.join(map(str, [i + 1, *m6])):<{col3}}: {m2 and (c or cm)}{(m2 or '----') if dev_circuits.get(str(i + 1), {}).get('merge_branche') != 1 else '----':>4} {unit} (Prio/ID: {(m4 or '--') + '/' + (m8 or '--')}){co}"
                        )
                        if dev_circuits:
                            m1 = dev_circuits.get(f"{i}", {}).get("name", "")
                            m2 = dev_circuits.get(f"{i + 1}", {}).get("name", "")
                            m3 = dev_circuits.get(f"{i}", {}).get("remark", "")
                            m4 = dev_circuits.get(f"{i + 1}", {}).get("remark", "")
                            CONSOLE.info(
                                f"{'Name Circ. ' + '-'.join(map(str, [i, *m5])):<{col1}}: {m1 and c}{(m1 or '-') + ' / ' + (m3 or '-'):<{col2}}{co} "
                                f"{'Name Circ. ' + '-'.join(map(str, [i + 1, *m6])):<{col3}}: {m2 and c}{(m2 or '-') + ' / ' + (m4 or '-')}{co}"
                            )
                    else:
                        break
                m1 = cm and str(mqtt.get("prio_1_remaining_minutes", ""))
                m2 = cm and str(mqtt.get("prio_2_remaining_minutes", ""))
                m1 = timedelta(minutes=int(m1)) if m1.isdigit() else ""
                m2 = timedelta(minutes=int(m2)) if m2.isdigit() else ""
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Pr. 1 Remain':<{col1}}: {str(m1) and (c or cm)}{str(m1) or '--:--:--':<{col2}}{co} "
                        f"{'Pr. 2 Remain':<{col3}}: {str(m2) and (c or cm)}{str(m2) or '--:--:--'}{co}"
                    )
                m1 = (cm and str(mqtt.get("low_backup_soc", ""))) or dev.get(
                    "branch_conf_soc", ""
                )
                m2 = dev.get("ats_load_power", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Circ. Prio SOC':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {'%':<{col2 - 5}}{co} "
                        f"{'ATS Load Power':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co}"
                    )
                if aiems := (dev.get("schedule") or {}).get("ai_ems") or {}:
                    status = aiems.get("status")
                    CONSOLE.info(
                        f"{'AI Status':<{col1}}: {str(get_enum_name(SolarbankAiemsStatus, status, '-----')).capitalize() + ' (' + str(status) + ')':<{col2}} "
                        f"{'AI Enabled':<{col3}}: {'YES' if aiems.get('enable') else 'NO'}"
                    )
                site_preset = dev.get("set_system_output_power", "")
                if (schedule := dev.get("schedule") or dev.get("ems_schedule")) or site_preset:
                    CONSOLE.info("." * 80)
                    CONSOLE.info(
                        f"{'Schedule  (Now)':<{col1}}: {datetime.now().astimezone().strftime('%H:%M:%S UTC %z'):<{col2}} "
                        f"{'System Preset':<{col3}}: {str(site_preset).replace('W', '') or '---':>4} W"
                    )
                    if admin:
                        # print schedule
                        common.print_schedule(schedule or {})

            elif devtype in [
                SolixDeviceType.SOLARBANK.value,
                SolixDeviceType.HOME_BACKUP.value,
            ]:
                unit = dev.get("power_unit", "W")
                fa_unit = (
                    (cm and mqtt.get("temp_unit_fahrenheit"))
                    or site_features.get("temperature_unit")
                    or dev.get("function_switch", {}).get("temperature_unit")
                )
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                m2 = (c or cm) and str(mqtt.get("charging_status", ""))
                CONSOLE.info(
                    f"{'Charge Status':<{col1}}: {m2 and (c or cm)}{(get_enum_name(SolixPpsPortStatus, m2, m2).replace('_', '').title() if devtype == SolixDeviceType.HOME_BACKUP.value else m2) or str(dev.get('charging_status_desc', '-------')).capitalize():<{col2}}{co} "
                    f"{'Status Code':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('charging_status', '-')!s}{co}"
                )
                m1 = cm and mqtt.get("battery_soc", "")
                m2 = (
                    (c or cm)
                    and (
                        mqtt.get("output_cutoff_data", "")
                        or mqtt.get("power_cutoff", "")
                    )
                ) or (
                    dev.get("discharge_lower_limit", "")
                    or dev.get("power_cutoff", "")
                    or dev.get("output_cutoff_data", "")
                )
                if m3 := cm and mqtt.get("battery_soh", ""):
                    m3 = f"{float(m3):5.1f}"
                soc = f"{str(m1) or dev.get('battery_soc', '---'):>4} %"
                if (
                    dev.get("generation", 0) > 1
                    or devtype == SolixDeviceType.HOME_BACKUP.value
                ):
                    m4 = (c or cm) and (
                        mqtt.get("max_soc", "") or dev.get("charge_upper_limit", "")
                    )
                    CONSOLE.info(
                        f"{'Battery SoC/SoH':<{col1}}: {str(m1) and (c or cm)}{soc} /{m3 and (c or cm)}{m3 or ' --.-':>6} {'%':<{col2 - 15}}{co} "
                        f"{'Min / Max SoC':<{col3}}: {str(m2) and (c or cm)}{(str(m2) or '--')!s:>4} %{co} / "
                        f"{str(m4) and (c or cm)}{(str(m4) or '--')!s:>3} %{co}"
                    )
                    m1 = (c or cm) and str(
                        mqtt.get("backup_soc", "") or dev.get("backup_reserve", "")
                    )
                    m3 = (c or cm) and (
                        mqtt.get("backup_soc_switch", "")
                        or dev.get("backup_reserve_switch", "")
                    )
                    m2 = (c or cm) and str(mqtt.get("active_discharge_soc", ""))
                    m4 = (c or cm) and str(mqtt.get("active_charge_soc", ""))
                    if m1 or m2 or m3 or m4:
                        CONSOLE.info(
                            f"{'Backup SoC/Sw.':<{col1}}: {m1 and (c or cm)}{(m1 or '--')!s:>4} %  "
                            f"({str(m3) and c}{get_enum_name(SolixSwitchMode, m3, str(m3) or '---').upper():>3}{')':<{col2 - 12}}{co} "
                            f"{'Act SoC Min/Max':<{col3}}: {m2 and (c or cm)}{(m2 or '--')!s:>4} %{co} / {m4 and (c or cm)}{(m4 or '--')!s:>3} %{co}"
                        )
                else:
                    m4 = (cm and str(mqtt.get("temperature", ""))) or dev.get(
                        "temperature", ""
                    )
                    if m4 and fa_unit:
                        m4 = f"{float(m4) * 1.8 + 32:>4} °F"
                    else:
                        m4 = f"{m4 or '---':>4} {'°F' if fa_unit else '°C'}"
                    CONSOLE.info(
                        f"{'Battery SoC/SoH':<{col1}}: {m1 and c}{soc} /{m3 and (c or cm)}{m3 or ' --.-':>6} {'%':<{col2 - 15}}{co} "
                        f"{'Min SoC / Temp':<{col3}}: {m2 and (c or cm)}{m2 or (dev.get('power_cutoff') or dev.get('output_cutoff_data') or '--')!s:>4} %{co} "
                        f"/ {m4 and (c or cm)}{m4}{co}"
                    )
                energy = f"{str(dev.get('battery_energy', '')) or '----':>5} Wh"
                if "battery_capacity" in dev:
                    CONSOLE.info(
                        f"{'Battery Energy':<{col1}}: {cc}{energy:<{col2}}{co} "
                        f"{'Capacity':<{col3}}: {cc}{customized.get('battery_capacity') or dev.get('battery_capacity', '----')!s:>5} Wh{co}"
                    )
                unit = dev.get("power_unit", "W")
                if (
                    dev.get("generation", 0) > 1
                    or devtype != SolixDeviceType.SOLARBANK.value
                ):
                    m1 = cm and str(mqtt.get("expansion_packs", ""))
                    CONSOLE.info(
                        f"{'Exp. Batteries':<{col1}}: {m1 and (c or cm)}{m1 or dev.get('sub_package_num', '-'):>4} {'Pcs':<{col2 - 5}}{co} "
                        f"{'AC Socket Pwr':<{col3}}: {dev.get('ac_power') or dev.get('ac_output_power') or '---':>4} {unit}"
                    )
                m1 = cm and mqtt.get("light_off_switch", "")
                m2 = cm and mqtt.get("ac_socket_switch", "")
                m3 = cm and str(mqtt.get("light_mode", ""))
                if str(m1) or str(m2) or m3:
                    mode = str(
                        get_enum_name(SolarbankLightMode, m3, "unknown")
                    ).capitalize()
                    CONSOLE.info(
                        f"{'Light':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, not m1, str(not m1) or '---').upper():>3} "
                        f"{'(Mode: ' + mode + ')':<{col2 - 4}}{co} "
                        f"{'AC Socket Sw.':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and mqtt.get("device_sn", "")
                m2 = cm and mqtt.get("main_battery_soc", "")
                if m1 or m2:
                    m3 = (cm and mqtt.get("temperature", "")) or dev.get(
                        "temperature", ""
                    )
                    if m3 and fa_unit:
                        tmp = f"{float(m3) * 1.8 + 32:>4} °F"
                    else:
                        tmp = f"{m3 or '---':>4} {'°F' if fa_unit else '°C'}"
                    CONSOLE.info(
                        f"{'Main Bat SN':<{col1}}: {m1 and (c or cm)}{m1:<{col2}}{co} "
                        f"{'Main SoC/Temp':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} %{co} /{m3 and (c or cm)}{tmp}{co}"
                    )
                exp = dev.get("expansions", {})
                for i in range(1, 6):
                    m1 = (
                        cm
                        and (
                            mqtt.get(f"exp_{i}_sn", "")
                            or mqtt.get(f"exp_{i}_controller_sn", "")
                        )
                    ) or exp.get(str(i), {}).get("bms_sn", "")
                    m2 = (cm and mqtt.get(f"exp_{i}_soc", "")) or exp.get(
                        str(i), {}
                    ).get("soc", "")
                    if m1 or m2:
                        m3 = (cm and mqtt.get(f"exp_{i}_temperature", "")) or exp.get(
                            str(i), {}
                        ).get("temperature", "")
                        m4 = str(cm and mqtt.get(f"exp_{i}_heating", "")) or str(
                            exp.get(str(i), {}).get("heating_status", "")
                        )
                        if m3 and fa_unit:
                            tmp = f"{float(m3) * 1.8 + 32:>4} °F"
                        else:
                            tmp = f"{m3 or '---':>4} {'°F' if fa_unit else '°C'}"
                        CONSOLE.info(
                            f"{'Exp. ' + str(i) + ' SN':<{col1}}: {m1 and (c or cm)}{m1:<{col2}}{co} "
                            f"{'Exp. ' + str(i) + ' SoC/Temp':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} %{co} /{m3 and (c or cm)}{tmp}{co}{m4 and (c or cm)}{'(HEAT)' if m4 else ''}"
                        )
                        m1 = (
                            cm and str(mqtt.get(f"exp_{i}_battery_status", ""))
                        ) or str(exp.get(str(i), {}).get("charge_discharge", ""))
                        if m2 := cm and mqtt.get(f"exp_{i}_soh", ""):
                            m2 = f"{float(m2):6.2f}"
                        m4 = dev.get(f"exp_{i}_size", "")
                        if m1 or m2 or m3:
                            CONSOLE.info(
                                f"{'Exp. ' + str(i) + ' Status':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixBatteryStatus, m1, 'unknown' if m1 else '-----').title() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                                f"{'Exp. ' + str(i) + ' SoH/Size':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} %{co} / "
                                f"{cc}{m4 or dev.get('battery_size', '-----')!s:>5} Wh{co}"
                            )
                    else:
                        break
                # Solarbank power limits
                if "power_limit" in dev or "all_power_limit" in dev:
                    m1 = c and mqtt.get("max_load", "")
                    m3 = c and mqtt.get("max_load_total", "")
                    m2 = c and mqtt.get("ac_input_limit", "")
                    allpwr = m3 or dev.get("all_power_limit", "")
                    CONSOLE.info(
                        f"{'Power Limit':<{col1}}: {m1 and c}{m1 or dev.get('power_limit') or '----':>4} {m3 and c}{('(All ' + allpwr + ' ' + unit + ')') if allpwr else '':<{col2 - 5}}{co} "
                        f"{'AC Input Limit':<{col3}}: {m2 and c}{m2 or dev.get('ac_input_limit') or '----':>4} W{co}"
                    )
                    if isinstance(opt := dev.get("power_limit_option"), list):
                        opt = [
                            item
                            for d in opt
                            if isinstance(d, dict)
                            for key, item in d.items()
                            if key == "limit"
                        ]
                    CONSOLE.info(
                        f"{'Pwr Limit Opt':<{col1}}: {str(opt or '------').replace(' ', ''):<{col2}}{co} "
                        f"{'Limit Opt Real':<{col3}}: {(dev.get('power_limit_option_real') or '------')!s}"
                    )
                if "pv_power_limit" in dev:
                    m1 = c and mqtt.get("pv_limit", "")
                    m2 = c and get_enum_name(
                        SolixSwitchMode,
                        {0: 1, 1: 0}.get(mqtt.get("grid_export_disabled", "")),
                        "",
                    )
                    feat1 = dev.get("allow_grid_export")
                    feat2 = dev.get("grid_export_limit") or "----"
                    CONSOLE.info(
                        f"{'Solar Limit':<{col1}}: {m1 and c}{m1 or dev.get('pv_power_limit') or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Grid export':<{col3}}: {m2 and c}{str(m2).upper() or ('ON' if feat1 else '---' if feat1 is None else 'OFF'):>4}{co} (Limit {feat2} W)"
                    )
                m1 = (c or cm) and mqtt.get("photovoltaic_power", "")
                m2 = (c or cm) and mqtt.get("output_power", "")
                m3 = cm and mqtt.get("pv_yield", "")
                m4 = cm and mqtt.get("output_energy", "")
                CONSOLE.info(
                    f"{'Solar Power':<{col1}}: {m1 and (c or cm)}{m1 or dev.get('input_power') or '---':>4} {unit}{m3 and (c or cm)}{((' (' + m3 + ' kWh)') if m3 else ''):<{col2 - 6}}{co} "
                    f"{'Output Power':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('output_power') or dev.get('to_home_load') or '---'!s:>4} {unit}{m4 and (c or cm)}{((' (' + m4 + ' kWh)') if m4 else '')}{co}"
                )
                # show PV and battery voltage if available
                m1 = cm and mqtt.get("pv_voltage", "")
                m3 = cm and mqtt.get("battery_voltage", "")
                if m1 or m3:
                    m2 = cm and mqtt.get("output_voltage", "")
                    CONSOLE.info(
                        f"{'Voltage In/Out':<{col1}}: {m1 and (c or cm)}{m1 or '-.---':>6} V / {m2 or '-.---':>6} {'V':<{col2 - 18}}{co} "
                        f"{'Voltage Battery':<{col3}}: {m3 and (c or cm)}{m3 or '-.---':>6} V{co}"
                    )
                # show each MPPT for Solarbank 2+
                names = dev.get("pv_name") or {}
                if "solar_power_1" in dev:
                    name1 = names.get("pv1_name") or ""
                    name2 = names.get("pv2_name") or ""
                    m1 = c and mqtt.get("pv_1_power", "")
                    m2 = c and mqtt.get("pv_2_power", "")
                    CONSOLE.info(
                        f"{'Solar Ch_1':<{col1}}: {m1 and c}{m1 or dev.get('solar_power_1') or '---':>4} {unit}{co}{(' (' + name1 + ')' if name1 else ''):<{col2 - 6}} "
                        f"{'Solar Ch_2':<{col3}}: {m2 and c}{m2 or dev.get('solar_power_2') or '---':>4} {unit}{co}{(' (' + name2 + ')' if name2 else '')}"
                    )
                    if "solar_power_3" in dev:
                        name1 = names.get("pv3_name") or ""
                        name2 = names.get("pv4_name") or ""
                        m1 = c and mqtt.get("pv_3_power", "")
                        m2 = c and mqtt.get("pv_4_power", "")
                        CONSOLE.info(
                            f"{'Solar Ch_3':<{col1}}: {m1 and c}{m1 or dev.get('solar_power_3') or '---':>4} {unit}{co}{(' (' + name1 + ')' if name1 else ''):<{col2 - 6}} "
                            f"{'Solar Ch_4':<{col3}}: {m2 and c}{m2 or dev.get('solar_power_4') or '---':>4} {unit}{co}{(' (' + name2 + ')' if name2 else '')}"
                        )
                m2 = (c or cm) and mqtt.get("heating_power", "")
                m4 = cm and mqtt.get("consumed_energy", "")
                if m2 or "micro_inverter_power" in dev or "pei_heating_power" in dev:
                    name1 = names.get("micro_inverter_name") or ""
                    CONSOLE.info(
                        f"{'Inverter Power':<{col1}}: {dev.get('micro_inverter_power') or '---':>4} {unit + (' (' + name1 + ')' if name1 else ''):<{col2 - 5}} "
                        f"{'Heating Power':<{col3}}: {m2 and c}{m2 or dev.get('pei_heating_power', '').rstrip('.0') or '---':>4} {unit}{m4 and (c or cm)}{((' (' + m4 + ' kWh)') if m4 else '')}{co}"
                    )
                if "micro_inverter_power_limit" in dev:
                    CONSOLE.info(
                        f"{'Inverter Limit':<{col1}}: {dev.get('micro_inverter_power_limit') or '---':>4} {unit:<{col2 - 5}} "
                        f"{'Low Limit':<{col3}}: {dev.get('micro_inverter_low_power_limit') or '---':>4} {unit}"
                    )
                if "grid_to_battery_power" in dev:
                    m1 = c and mqtt.get("grid_to_battery_power", "")
                    CONSOLE.info(
                        f"{'Grid to Battery':<{col1}}: {m1 and c}{m1 or dev.get('grid_to_battery_power') or '---':>4} {unit:<{col2 - 5}}{co} "
                        f"{'AC Input Power':<{col3}}: {dev.get('other_input_power') or '---':>4} {unit}{co}"
                    )
                m1 = (c or cm) and mqtt.get("bat_charge_power", "")
                m2 = (c or cm) and mqtt.get("bat_discharge_power", "")
                m3 = cm and mqtt.get("charged_energy", "")
                m4 = cm and mqtt.get("discharged_energy", "")
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'Battery Charge':<{col1}}: {m1 and (c or cm)}{m1 or dev.get('bat_charge_power') or '---':>4} {unit}{m3 and (c or cm)}{(' (' + m3 + ' kWh)') if m3 else '':<{col2 - 6}}{co} "
                        f"{'Battery Dischrg':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('bat_discharge_power') or '---':>4} {unit}{m4 and (c or cm)}{(' (' + m4 + ' kWh)') if m4 else ''}{co}"
                    )
                if m1 := cm and mqtt.get("device_efficiency", ""):
                    m1 = f"{float(m1):6.2f}"
                if m2 := cm and mqtt.get("battery_efficiency", ""):
                    m2 = f"{float(m2):6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'System Eff.':<{col1}}: {cc}{m1 or '  --.--':>7} {'%':<{col2 - 8}}{co} "
                        f"{'Battery Eff.':<{col3}}: {cc}{m2 or '  --.--':>7} %{co}"
                    )
                preset = dev.get("set_output_power") or "---"
                m1 = (c or cm) and mqtt.get("battery_power_signed", "")
                m2 = (c or cm) and mqtt.get("home_load_preset", "")
                CONSOLE.info(
                    f"{'Battery Power':<{col1}}: {m1 and (c or cm)}{m1 or dev.get('charging_power') or '---':>4} {unit:<{col2 - 5}}{co} "
                    f"{'Device Preset':<{col3}}: {m2 and (c or cm)}{m2 or preset:>4} {unit}{co}"
                )
                demand = site.get("home_load_power") or ""
                load = (site.get("solarbank_info") or {}).get("to_home_load") or ""
                diff = ""
                if m1 := (c or cm) and str(mqtt.get("home_demand", "")):
                    demand = m1
                if m2 := (c or cm) and str(
                    mqtt.get("ac_output_power_signed", "")
                    or mqtt.get("ac_output_power", "")
                ):
                    load = m2
                if demand or load:
                    with contextlib.suppress(ValueError):
                        if float(demand) > float(load):
                            diff = "(-)"
                        elif float(demand) < float(load):
                            diff = "(+)"
                    CONSOLE.info(
                        f"{'Home Demand':<{col1}}: {str(m1) and (c or cm)}{demand or '---':>4} {unit:<{col2 - 5}}{co} "
                        f"{'SB Home Load':<{col3}}: {str(m2) and (c or cm)}{load or '---':>4} {unit}{co}  {diff}"
                    )
                # Total smart plug power and other power?
                if site.get("smart_plug_info"):
                    CONSOLE.info(
                        f"{'Smart Plugs':<{col1}}: {(site.get('smart_plug_info') or {}).get('total_power') or '---':>4} {unit:<{col2 - 5}} "
                        f"{'Other (Plan)':<{col3}}: {site.get('other_loads_power') or '---':>4} {unit}"
                    )
                if m1 := cm and str(mqtt.get("device_timeout_minutes", "")):
                    m2 = cm and str(mqtt.get("max_load_legal", ""))
                    CONSOLE.info(
                        f"{'Device Timeout':<{col1}}: {m1 and (c or cm)}{m1 + ' Minutes':<{col2}}{co} "
                        f"{'Max load legal':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} W{co}"
                    )
                # print schedule if Solarbank and not station managed
                if (
                    not dev.get("station_sn")
                    and devtype == SolixDeviceType.SOLARBANK.value
                ):
                    CONSOLE.info("." * 80)
                    if (
                        aiems := (dev.get("schedule") or {}).get("ai_ems") or {}
                    ) and not dev.get("station_sn"):
                        status = aiems.get("status")
                        CONSOLE.info(
                            f"{'AI Status':<{col1}}: {str(get_enum_name(SolarbankAiemsStatus, status, '-----')).capitalize() + ' (' + str(status) + ')':<{col2}} "
                            f"{'AI Enabled':<{col3}}: {'YES' if aiems.get('enable') else 'NO'}"
                        )
                    site_preset = dev.get("set_system_output_power") or "---"
                    CONSOLE.info(
                        f"{'Schedule  (Now)':<{col1}}: {datetime.now().astimezone().strftime('%H:%M:%S UTC %z'):<{col2}} "
                        f"{'System Preset':<{col3}}: {str(site_preset).replace('W', ''):>4} W"
                    )
                    if admin:
                        common.print_schedule(dev.get("schedule") or {})

            elif devtype == SolixDeviceType.INVERTER.value:
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                unit = dev.get("power_unit", "W")
                CONSOLE.info(
                    f"{'AC Power':<{col1}}: {dev.get('generate_power', '----'):>4} {unit:<{col2 - 5}} "
                    f"{'Inverter Limit':<{col3}}: {dev.get('preset_inverter_limit', '---'):>4} {unit}"
                )

            elif devtype == SolixDeviceType.SMARTMETER.value:
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                CONSOLE.info(
                    f"{'Grid Status':<{col1}}: {str(dev.get('grid_status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('grid_status', '-')!s}"
                )
                unit = "W"
                m1 = cm and mqtt.get("grid_to_home_power", "")
                m2 = cm and mqtt.get("pv_to_grid_power", "")
                m3 = cm and mqtt.get("grid_import_energy", "")
                m4 = cm and mqtt.get("grid_export_energy", "")
                CONSOLE.info(
                    f"{'Grid Import Pwr':<{col1}}: {m1 and (c or cm)}{m1 or dev.get('grid_to_home_power') or '----':>5} {unit}{m3 and (c or cm)}{(' (' + m3 + ' kWh)' if m3 else ''):<{col2 - 7}}{co} "
                    f"{'Grid Export Pwr':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('photovoltaic_to_grid_power') or '----':>5} {unit}{m4 and (c or cm)}{(' (' + m4 + ' kWh)' if m4 else '')}{co}"
                )
                for i in range(1, 4):
                    m1 = cm and mqtt.get(f"grid_power_signed_l{i}", "")
                    if (m2 := cm and mqtt.get(f"voltage_l{i}", "")) and "." in m2:
                        m2 = f"{float(m2):>6.2f}"
                    if (m4 := cm and mqtt.get(f"current_l{i}", "")) and "." in m4:
                        m4 = f"{float(m4):>6.3f}"
                    if m1 or m2 or m4:
                        CONSOLE.info(
                            f"{'Grid Power L' + str(i):<{col1}}: {m1 and (c or cm)}{m1 or '-----':>5} {unit:<{col2 - 6}}{co} "
                            f"{'Volt/Current L' + str(i):<{col3}}: {m2 and (c or cm)}{m2 or '---.--':>7} V /{m4 and (c or cm)}{(m4 or ' -.---') + ' A'}{co}"
                        )
                m1 = cm and mqtt.get("power_factor", "")
                if (m2 := cm and mqtt.get("voltage_l1l2", "")) and "." in m2:
                    m2 = f"{float(m2):>6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Power Factor':<{col1}}: {m1 and (c or cm)}{m1 or '---.--':>7} {'':<{col2 - 8}}{co} "
                        f"{'Voltage L1-L2':<{col3}}: {m2 and (c or cm)}{m2 or '-.---':>7} V{co}"
                    )
                m1 = cm and mqtt.get("grid_power_signed", "")
                if str(m2 := cm and mqtt.get("energy_local_timestamp", "")):
                    m2 = convert_isotimestamp(m2)
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Grid Power':<{col1}}: {m1 and (c or cm)}{m1 or '-----':>5} {unit:<{col2 - 6}}{co} "
                        f"{'Energy Time':<{col3}}: {m2 and (c or cm)}{m2 or '----.--.-- --:--:--'}{co} "
                    )
                for i in range(1, 4):
                    m1 = cm and mqtt.get(f"grid_import_energy_l{i}", "")
                    m2 = cm and mqtt.get(f"grid_export_energy_l{i}", "")
                    if m1 or m2:
                        CONSOLE.info(
                            f"{'Grid Import L' + str(i):<{col1}}: {m1 and (c or cm)}{m1 or '--.---':>9} {'kWh':<{col2 - 10}}{co} "
                            f"{'Grid Export L' + str(i):<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>9} kWh{co}"
                        )
                if (m1 := cm and mqtt.get("voltage_l2L3", "")) and "." in m1:
                    m1 = f"{float(m1):>6.2f}"
                if (m2 := cm and mqtt.get("voltage_l2L3", "")) and "." in m2:
                    m2 = f"{float(m2):>6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Voltage L1-L3':<{col1}}: {m1 and (c or cm)}{m1 or '---.--':>7} {'V':<{col2 - 8}}{co} "
                        f"{'Voltage L3-L3':<{col3}}: {m2 and (c or cm)}{m2 or '---.--':>7} V{co}"
                    )
                for i in range(1, 4):
                    m1 = cm and mqtt.get(f"system_output_power_signed_l{i}", "")
                    m2 = cm and mqtt.get(f"system_output_energy_l{i}", "")
                    if m1 or m2:
                        CONSOLE.info(
                            f"{'Sys Out Pwr L' + str(i):<{col1}}: {m1 and (c or cm)}{m1 or '-----':>5} {unit:<{col2 - 6}}{co} "
                            f"{'Sys Out Engy L' + str(i):<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>9} kWh{co}"
                        )
                m1 = cm and mqtt.get("home_consumption", "")
                if m1:
                    CONSOLE.info(
                        f"{'House Usage':<{col1}}: {m1 and (c or cm)}{m1 or '--.---':>9} {'kWh':<{col2 - 10}}{co} "
                    )

            elif devtype == SolixDeviceType.SMARTPLUG.value:
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                CONSOLE.info(
                    f"{'Device Error':<{col1}}: {'YES' if dev.get('err_code') else ' NO':<{col2}} "
                    f"{'Error Code':<{col3}}: {dev.get('err_code', '---')!s}"
                )
                feat1 = dev.get("auto_switch")
                feat2 = dev.get("priority")
                CONSOLE.info(
                    f"{'AI switched':<{col1}}: {'YES' if feat1 else '---' if feat1 is None else ' NO':>3} {'(Prio: ' + ('-' if feat2 is None else str(feat2)) + ')':<{col2 - 4}} "
                    f"{'Runtime':<{col3}}: {json.dumps(dev.get('running_time')).replace('null', '-------'):>3}"
                )
                unit = dev.get("power_unit", "W")
                if m1 := c and mqtt.get("power", ""):
                    m1 = f"{float(m1):.0f}"
                CONSOLE.info(
                    f"{'Plug Power':<{col1}}: {m1 and c}{m1 or dev.get('current_power', ''):>4} {unit:<{col2 - 5}}{co} "
                    f"{'Tag':<{col3}}: {dev.get('tag', '')}"
                )
                if (m1 := cm and mqtt.get("voltage", "")) and "." in m1:
                    m1 = f"{float(m1):>6.2f}"
                if (m2 := cm and mqtt.get("current", "")) and "." in m2:
                    m2 = f"{float(m2):>6.3f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Voltage':<{col1}}: {m1 and (c or cm)}{m1 or '---.--':>7} {'V':<{col2 - 8}}{co} "
                        f"{'Current':<{col3}}: {m2 and (c or cm)}{m2 or '-.---':>7} A{co}"
                    )
                if dev.get("energy_today"):
                    CONSOLE.info(
                        f"{'Energy Today':<{col1}}: {dev.get('energy_today') or '-.--':>4} {'kWh':<{col2 - 5}} "
                        f"{'Last Period':<{col3}}: {dev.get('energy_last_period') or '-.--':>4} kWh"
                    )
                m1 = cm and mqtt.get("ac_output_power_switch", "")
                m2 = cm and mqtt.get("output_energy", "")
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Plug Switch':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{'':<{col2 - 3}}{co} "
                        f"{'Output Energy':<{col3}}: {m2 and (c or cm)}{m2 or '-.---':>7} kWh{co}"
                    )
                m1 = cm and str(mqtt.get("toggle_timer_mode", ""))
                m2 = cm and mqtt.get("toggle_to_switch", "")
                if m1 or str(m2):
                    CONSOLE.info(
                        f"{'Sw. Timer Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixPlugTimerMode, m1, 'unknown').capitalize() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Toggle Sw. To':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and mqtt.get("toggle_to_delay_time", "")
                m2 = cm and mqtt.get("toggle_to_elapsed_time", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Toggle Timer':<{col1}}: {m1 and (c or cm)}{m1 or '--:--:--':>8} {'':<{col2 - 8}}{co}"
                        f"{'Elapsed/Remain':<{col3}}: {m2 and (c or cm)}{m2 or '--:--:--':>8} "
                        f"/ {(m1 and m2 and str(datetime.strptime(m1, '%H:%M:%S') - datetime.strptime(m2, '%H:%M:%S'))) or '--:--:--'}{co}"
                    )

            elif devtype in [
                SolixDeviceType.POWERPANEL.value,
                SolixDeviceType.HES.value,
            ]:
                if (main_sn := dev.get("main_sn")) and main_sn != sn:
                    CONSOLE.info(
                        f"{'Main SN':<{col1}}: {main_sn:<{col2}} "
                        f"{'Main PN':<{col3}}: {self.api.devices.get(main_sn, {}).get('device_pn', '-----')!s}"
                    )
                if hes := dev.get("hes_data") or {}:
                    CONSOLE.info(
                        f"{'Station ID':<{col1}}: {hes.get('station_id', '-------'):<{col2}}     (Type: {str(hes.get('type', '---')).upper()})"
                    )
                    CONSOLE.info(
                        f"{'Cloud Status':<{col1}}: {str(hes.get('status_desc', '-------')).capitalize() + ' (' + str(hes.get('online_status', '-')) + ')':<12}"
                        f"{'':<{col2 - 12}}{co} "
                        f"{'Network Status':<{col3}}: {str(hes.get('network_status_desc', '-------')).capitalize()} ({hes.get('network_status', '-')!s})"
                    )
                    CONSOLE.info(
                        f"{'Grid Status':<{col1}}: {str(hes.get('grid_status_desc', '-------')).capitalize() + ' (' + str(hes.get('grid_status', '-')) + ')':<12}"
                        f"{'':<{col2 - 12}}{co} "
                        f"{'Role Status':<{col3}}: {str(hes.get('role_status_desc', '-------')).capitalize()} ({hes.get('master_slave_status', '-')!s})"
                    )
                if "status_desc" in dev:
                    CONSOLE.info(
                        f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                        f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                    )
                m1 = cm and mqtt.get("plant_status", "")
                m2 = cm and mqtt.get("battery_status", "")
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Plant Status':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixPlantStatus, str(m1), 'unknown' if str(m1) else '-----').title() + ' (' + (str(m1) or '-') + ')':<12}{'':<{col2 - 12}}{co} "
                        f"{'Battery Status':<{col1}}: {str(m2) and (c or cm)}"
                        f"{get_enum_name(SolixBatteryStatus, str(m2), 'unknown' if str(m2) else '-----').title() + ' (' + (str(m2) or '-') + ')'}{co} "
                    )
                m1 = cm and mqtt.get("working_status", "")
                m2 = cm and mqtt.get("mode", "")
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Work Status':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixWorkingStatus, str(m1), 'unknown' if str(m1) else '-----').title() + ' (' + (str(m1) or '-') + ')':<12}{'':<{col2 - 12}}{co} "
                        f"{'Mode':<{col1}}: {str(m2) and (c or cm)}"
                        f"{get_enum_name(SolixMode, str(m2), 'unknown' if str(m2) else '-----').capitalize() + ' (' + (str(m2) or '-') + ')'}{co} "
                    )
                if m1 := cm and mqtt.get("last_update", ""):
                    m2 = cm and mqtt.get("local_time", "")
                    CONSOLE.info(
                        f"{'MQTT Msg Time':<{col1}}: {m1 and (c or cm)}{m1:<{col2}}{co} "
                        f"{'Local Time':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                    )
                unit = "W"
                avg = dev.get("average_power") or {}
                if m1 := cm and mqtt.get("photovoltaic_power", ""):
                    m2 = cm and mqtt.get("pv_to_home_power", "")
                    m3 = cm and mqtt.get("pv_yield", "")
                    CONSOLE.info(
                        f"{'Solar Power':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit}{m3 and (c or cm)}{((' (' + m3 + ' kWh)') if m3 else ''):<{col2 - 7}}{co} "
                        f"{'PV -> Home Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if m1 := cm and mqtt.get("pv_to_battery_power", ""):
                    m2 = cm and mqtt.get("pv_to_grid_power", "")
                    CONSOLE.info(
                        f"{'PV -> Batt Pwr':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit:<{col2 - 6}}{co} "
                        f"{'PV -> Grid Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if m1 := cm and mqtt.get("battery_power_signed", ""):
                    m2 = cm and mqtt.get("battery_to_home_power", "")
                    CONSOLE.info(
                        f"{'Battery Power':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit:<{col2 - 6}}{co} "
                        f"{'Bat -> Home Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if m1 := cm and mqtt.get("grid_to_battery_power", ""):
                    m2 = cm and mqtt.get("battery_to_grid_power", "")
                    CONSOLE.info(
                        f"{'Grid -> Bat Pwr':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit:<{col2 - 6}}{co} "
                        f"{'Bat -> Grid Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if m1 := cm and mqtt.get("generator_power", ""):
                    m2 = cm and mqtt.get("generator_plug_status", "")
                    CONSOLE.info(
                        f"{'Generator Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 6}}{co} "
                        f"{'Generator Plug':<{col3}}: {str(m2) and (c or cm)}{('Connected' if m2 == 1 else 'Disconnected' if m2 == 0 else 'Unknown')} ({'-' if not m2 else str(m2)}){co}"
                    )
                if m1 := cm and mqtt.get("generator_to_home_power", ""):
                    m2 = cm and mqtt.get("generator_to_battery_power", "")
                    CONSOLE.info(
                        f"{'Gen -> Home Pwr':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit:<{col2 - 6}}{co} "
                        f"{'Gen -> Bat Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if m1 := cm and mqtt.get("grid_power_signed", ""):
                    m2 = cm and mqtt.get("ac_output_power", "")
                    CONSOLE.info(
                        f"{'Grid Power':<{col1}}: {m1 and (c or cm)}{m1:>5} {unit:<{col2 - 6}}{co} "
                        f"{'AC Home Pwr':<{col3}}: {m2 and (c or cm)}{m2 or '-':>5} {unit}{co}"
                    )
                if "battery_capacity" in dev:
                    CONSOLE.info(
                        f"{'Battery Energy':<{col1}}: {cc}{str(dev.get('battery_energy', '')) or '-----':>5} {'Wh':<{col2 - 6}}{co} "
                        f"{'Capacity':<{col3}}: {cc}{customized.get('battery_capacity') or dev.get('battery_capacity', '-----')!s:>5} Wh{co}"
                    )
                m1 = cm and mqtt.get("battery_soc", "")
                m2 = cm and str(mqtt.get("battery_count", ""))
                if m1 or m2 or avg:
                    CONSOLE.info(
                        f"{'Battery SoC':<{col1}}: {m1 and (c or cm)}{m1 or avg.get('state_of_charge') or '---':>5} {'%':<{col2 - 6}}{co} "
                        f"{'Battery Count':<{col3}}: {m2 and (c or cm)}{m2 or str(dev.get('batCount', '')) or '-'}{co}"
                    )
                if m1 := cm and mqtt.get("battery_voltage", ""):
                    m1 = f"{float(m1):6.2f}"
                if m2 := cm and mqtt.get("battery_soh", ""):
                    m2 = f"{float(m2):6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Battery Volt':<{col1}}: {m1 and (c or cm)}{m1:>6} {'V':<{col2 - 7}}{co} "
                        f"{'Battery SoH':<{col3}}: {m2 and (c or cm)}{m2 or '--.--':>6} %{co}"
                    )
                m1 = cm and mqtt.get("charged_energy", "")
                m2 = cm and mqtt.get("discharged_energy", "")
                if m3 := cm and mqtt.get("battery_efficiency", ""):
                    m3 = f"{float(m3):6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Charged Energy':<{col1}}: {m1 and (c or cm)}{m1 or '----.---':>8} {'kWh':<{col2 - 9}}{co} "
                        f"{'Dischrgd Energy':<{col3}}: {m2 and (c or cm)}{m2 or '----.---':>8} {'kWh'}  {m3 and cc}({m3 or '--.--'} %){co}"
                    )
                if avg:
                    unit = str(avg.get("power_unit") or "").upper()
                    CONSOLE.info(
                        f"{'Valid ⌀ before':<{col1}}: {avg.get('valid_time', 'Unknown'):<{col2}} "
                        f"{'Last Check':<{col3}}: {avg.get('last_check', 'Unknown')!s}"
                    )
                    CONSOLE.info(
                        f"{'Solar Power ⌀':<{col1}}: {avg.get('solar_power_avg') or '-.--':>5} {unit:<{col2 - 6}} "
                        f"{'Home Usage ⌀':<{col3}}: {avg.get('home_usage_avg') or '-.--':>5} {unit}"
                    )
                    CONSOLE.info(
                        f"{'EV Charge Pwr ⌀':<{col1}}: {avg.get('ev_charge_power_avg') or '-.--':>5} {unit:<{col2 - 6}} "
                    )
                    CONSOLE.info(
                        f"{'Charge Power ⌀':<{col1}}: {avg.get('charge_power_avg') or '-.--':>5} {unit:<{col2 - 6}} "
                        f"{'Discharge Pwr ⌀':<{col3}}: {avg.get('discharge_power_avg') or '-.--':>5} {unit}"
                    )
                    CONSOLE.info(
                        f"{'Grid Import ⌀':<{col1}}: {avg.get('grid_import_avg') or '-.--':>5} {unit:<{col2 - 6}} "
                        f"{'Grid Export ⌀':<{col3}}: {avg.get('grid_export_avg') or '-.--':>5} {unit}"
                    )
            elif devtype == SolixDeviceType.EV_CHARGER.value:
                CONSOLE.info(
                    f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                    f"{'Status Code':<{col3}}: {dev.get('status', '-')!s}"
                )
                m1 = c and str(mqtt.get("ocpp_connect_status", ""))
                m2 = cm and str(mqtt.get("cp_signal_status", ""))
                code = (c and m1) or str(dev.get("ocpp_connect_status"))
                desc = get_enum_name(
                    SolixOcppConnectionStatus, code, "unknown" if code else "-------"
                )
                CONSOLE.info(
                    f"{'OCPP Status':<{col1}}: {str(m1) and (c or cm)}{desc.capitalize() + ' (' + (code or '-') + ')':<15}{'':<{col2 - 15}}{co} "
                    f"{'CP Sig. Status':<{col1}}: {str(m2) and (c or cm)}"
                    f"{get_enum_name(SolixCpSignalStatus, m2, 'unknown' if m2 else '-------').capitalize() + ' (' + (m2 or '-') + ')'}{co} "
                )
                CONSOLE.info(
                    f"{'Device Error':<{col1}}: {'YES' if dev.get('err_code') else ' NO':<{col2}} "
                    f"{'Error Code':<{col3}}: {dev.get('err_code', '---')!s}"
                )
                CONSOLE.info(
                    f"{'Group':<{col1}}: {(dev.get('group_info') or '-------')!s:<{col2}} "
                    f"{'Access Group':<{col3}}: {integrated.get('access_group', '-------')!s}"
                )
                m1 = cm and str(mqtt.get("ev_charger_status", ""))
                m2 = cm and mqtt.get("boost_status", "")
                code = (c and m1) or str(dev.get("ev_charger_status", ""))
                desc = get_enum_name(
                    SolixEvChargerStatus, code, "unknown" if code else "-------"
                )
                CONSOLE.info(
                    f"{'Charger Status':<{col1}}: {m1 and (c or cm)}{desc.capitalize() + ' (' + (code or '-') + ')':<{col2}}{co} "
                    f"{'Boost Status':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper()}{co} "
                )
                if str(m1 := cm and mqtt.get("charging_start_timestamp", "")):
                    m1 = convert_isotimestamp(m1)
                if str(
                    m2 := cm and mqtt.get("charging_duration_seconds", "")
                ).isdigit():
                    m2 = timedelta(seconds=int(m2))
                if m1 or str(m2):
                    CONSOLE.info(
                        f"{'Charge Started':<{col1}}: {m1 and (c or cm)}{m1 or '----.--.-- --:--:--':<{col2}}{co} "
                        f"{'Charge Duration':<{col3}}: {m2 and (c or cm)}{(str(m2)) or '- D --:--:--'}{co} "
                    )
                m1 = cm and mdev.ev_charger_mode_state()
                m2 = str(cm and mqtt.get("plug_status", ""))
                m3 = str(cm and mqtt.get("start_countdown_seconds", ""))
                m4 = str(cm and mqtt.get("plug_countdown_seconds", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Charging Mode':<{col1}}: {m1 and (c or cm)}{str(m1 or '-------').replace('_', ' ').capitalize() + ' (' + (m3 or '---') + ' Sec)':<{col2}}{co} "
                        f"{'Plug Status':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixConnectionStatus, m2, m2 or '-------').capitalize()} ({m4 or '---'} Sec){co} "
                    )
                m1 = str(cm and mqtt.get("phase_operating_mode", ""))
                if str(m2 := cm and mqtt.get("charging_window_seconds", "")).isdigit():
                    m2 = timedelta(seconds=int(m2))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Phase Op. Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixPhaseMode, m1, m1 or '-------').replace('_', ' ').capitalize() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Charge Window':<{col3}}: {m2 and (c or cm)}{str(m2) or '--:--:--'}{co}"
                    )
                m1 = (c and mqtt.get("bat_charge_power", "")) or dev.get(
                    "bat_charge_power", ""
                )
                m2 = cm and mqtt.get("charging_energy", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Charging Power':<{col1}}: {m1 and c}{m1 or '-----':>7} {'W':<{col2 - 8}}{co} "
                        f"{'Charging Energy':<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>8} kWh{co}"
                    )
                m1 = cm and mqtt.get("power_l1", "")
                m2 = cm and mqtt.get("charging_energy_l1", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Power L1':<{col1}}: {m1 and (c or cm)}{m1 or '-----':>7} {'W':<{col2 - 8}}{co} "
                        f"{'Ch. Energy L1':<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>8} kWh{co}"
                    )
                m1 = cm and mqtt.get("power_l2", "")
                m2 = cm and mqtt.get("charging_energy_l2", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Power L2':<{col1}}: {m1 and (c or cm)}{m1 or '-----':>7} {'W':<{col2 - 8}}{co} "
                        f"{'Ch. Energy L2':<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>8} kWh{co}"
                    )
                m1 = cm and mqtt.get("power_l3", "")
                m2 = cm and mqtt.get("charging_energy_l3", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Power L3':<{col1}}: {m1 and (c or cm)}{m1 or '-----':>7} {'W':<{col2 - 8}}{co} "
                        f"{'Ch. Energy L3':<{col3}}: {m2 and (c or cm)}{m2 or '--.---':>8} kWh{co}"
                    )
                if (m1 := cm and mqtt.get("current_l1", "")) and "." in m1:
                    m1 = f"{float(m1):>6.3f}"
                if (m2 := cm and mqtt.get("voltage_l1", "")) and "." in m2:
                    m2 = f"{float(m2):>6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Current L1':<{col1}}: {m1 and (c or (c or cm))}{m1 or '---.---':>7} {'A':<{col2 - 8}}{co} "
                        f"{'Voltage L1':<{col3}}: {m2 and (c or (c or cm))}{m2 or '----.--':>7} V{co}"
                    )
                if (m1 := cm and mqtt.get("current_l2", "")) and "." in m1:
                    m1 = f"{float(m1):>6.3f}"
                if (m2 := cm and mqtt.get("voltage_l2", "")) and "." in m2:
                    m2 = f"{float(m2):>6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Current L2':<{col1}}: {m1 and (c or (c or cm))}{m1 or '---.---':>7} {'A':<{col2 - 8}}{co} "
                        f"{'Voltage L2':<{col3}}: {m2 and (c or (c or cm))}{m2 or '----.--':>7} V{co}"
                    )
                if (m1 := cm and mqtt.get("current_l3", "")) and "." in m1:
                    m1 = f"{float(m1):>6.3f}"
                if (m2 := cm and mqtt.get("voltage_l3", "")) and "." in m2:
                    m2 = f"{float(m2):>6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Current L3':<{col1}}: {m1 and (c or (c or cm))}{m1 or '---.---':>7} {'A':<{col2 - 8}}{co} "
                        f"{'Voltage L3':<{col3}}: {m2 and (c or (c or cm))}{m2 or '----.--':>7} V{co}"
                    )
                if stats := dev.get("total_stats"):
                    if str(m4 := stats.get("charge_time", "")).isdigit():
                        m4 = (
                            str(timedelta(seconds=int(m4)))
                            if int(m4) != 0
                            else "0:00:00"
                        )
                    CONSOLE.info(
                        f"{'Total Charged':<{col1}}: {str(stats.get('charge_total') or '-----.---')[:-1]:>8} {stats.get('charge_unit') or '':<{col2 - 9}} "
                        f"{'Charges (Time)':<{col3}}: {stats.get('charge_count') or '---':>4}  ({str(m4) or '-:--:--'})"
                    )
                    CONSOLE.info(
                        f"{'Total Cost':<{col1}}: {(stats.get('cost') or '----.---')!s:>8} {stats.get('cost_unit') or '':<{col2 - 9}} "
                        f"{'Total Mileage':<{col3}}: {stats.get('mile_age') or '----.--':>8} km"
                    )
                    CONSOLE.info(
                        f"{'Total Savings':<{col1}}: {(stats.get('cost_saving') or '----.---')!s:>8} {stats.get('cost_unit') or '':<{col2 - 9}} "
                        f"{'Total CO2 Saved':<{col3}}: {str(stats.get('co2_saving') or '----.---')[:-1]:>8} {stats.get('co2_saveing_unit') or ''}"
                    )
                m1 = cm and mqtt.get("auto_start_switch", "")
                m2 = cm and mqtt.get("auto_charge_restart_switch", "")
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Autostart Sw.':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} "
                        f"{'':<{col2 - 4}}{co} "
                        f"{'Auto Restart':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and mqtt.get("plug_lock_switch", "")
                if str(m1):
                    CONSOLE.info(
                        f"{'Plug Lock Sw.':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1 - 1, str(m1) or '---').upper():>3} "
                        f"{'':<{col2 - 4}}{co} "
                    )
                m1 = cm and mqtt.get("random_delay_switch", "")
                m2 = cm and mqtt.get("auto_phase_switch", "")
                m4 = str(cm and mqtt.get("installed_phases", ""))
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Rand. Delay Sw.':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} "
                        f"{'':<{col2 - 4}}{co} "
                        f"{'Auto Phase Sw.':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3} (Phases: {m4 or '-'}){co}"
                    )
                m1 = cm and mqtt.get("load_balance_switch", "")
                m2 = cm and str(mqtt.get("main_breaker_limit", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Load Bal. Sw.':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} "
                        f"{'':<{col2 - 4}}{co} "
                        f"{'Main Br. Limit':<{col3}}: {m2 and (c or cm)}{(m2 or '---'):>3} A{co}"
                    )
                m1 = cm and mqtt.get("solar_evcharge_switch", "")
                m2 = str(cm and mqtt.get("solar_evcharge_mode", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'PV Charge Sw.':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} "
                        f"{'':<{col2 - 4}}{co} "
                        f"{'PV Charge Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixEvChargerSolarMode, m2, m2 or '-------').replace('_', ' ').capitalize():>3} "
                        f"({m2 or '-'}){co}"
                    )
                if (
                    (m1 := str(cm and mqtt.get("solar_evcharge_min_current", "")))
                    .replace(".", "", 1)
                    .isdigit()
                ):
                    m1 = str(int(m1))
                if (
                    (m2 := str(cm and mqtt.get("max_evcharge_current", "")))
                    .replace(".", "", 1)
                    .isdigit()
                ):
                    m2 = str(int(m2))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'PV Chrg min A':<{col1}}: {m1 and (c or cm)}{m1 or '--':>3} "
                        f"{'A':<{col2 - 4}}{co} "
                        f"{'Charge max A':<{col3}}: {m2 and (c or cm)}{m2 or '--':>3} A{co}"
                    )
                if (
                    (m1 := str(cm and mqtt.get("min_current_limit", "")))
                    .replace(".", "", 1)
                    .isdigit()
                ):
                    m1 = str(int(m1))
                if (
                    (m2 := str(cm and mqtt.get("max_current_limit", "")))
                    .replace(".", "", 1)
                    .isdigit()
                ):
                    m2 = str(int(m2))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Min Chrg Limit':<{col1}}: {m1 and (c or cm)}{m1 or '--':>3} "
                        f"{'A':<{col2 - 4}}{co} "
                        f"{'Max Chrg Limit':<{col3}}: {m2 and (c or cm)}{m2 or '--':>3} A{co}"
                    )
                m1 = str(cm and mqtt.get("schedule_switch", ""))
                m2 = str(cm and mqtt.get("weekend_mode", ""))
                m3 = str(cm and mqtt.get("schedule_mode", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Chrg Sched. Sw.':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixSwitchModeV2, m1, m1 or '---').upper():>3} "
                        f"{(m3 and (c or cm))}{'(' + get_enum_name(SolixPpsOutputModeV2, m3, 'unknown' if m3 else '-------').capitalize() + ')':<{col2 - 4}}{co} "
                        f"{'Weekend Mode':<{col3}}: {m2 and (c or cm)}"
                        f"{get_enum_name(SolixScheduleWeekendMode, m2, 'unknown' if m2 else '-------').capitalize()} ({m2 or '-'}){co} "
                    )
                m1 = str(cm and mqtt.get("week_start_time", ""))
                m3 = str(cm and mqtt.get("week_end_time", ""))
                m2 = str(cm and mqtt.get("weekend_start_time", ""))
                m4 = str(cm and mqtt.get("weekend_end_time", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'WK Chrg Time':<{col1}}: {m1 and (c or cm)}{m1 or '--:--':>5} - {m3 or '--:--':<{col2 - 8}}{co} "
                        f"{'WE Chrg Time':<{col3}}: {m2 and (c or cm)}{m2 or '--:--':>5} - {m4 or '--:--':>5}{co}"
                    )
                m1 = str(cm and mqtt.get("wipe_up_mode", ""))
                m2 = str(cm and mqtt.get("wipe_down_mode", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Wipe Up Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixEvChargerWipeMode, m1, m1 or '-------').replace('_', ' ').capitalize() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Wipe Down Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixEvChargerWipeMode, m2, m2 or '-------').replace('_', ' ').capitalize()} "
                        f"({m2 or '-'}){co}"
                    )
                m1 = str(cm and mqtt.get("smart_touch_mode", ""))
                if (
                    (m2 := str(cm and mqtt.get("light_brightness", "")))
                    .replace(".", "", 1)
                    .isdigit()
                ):
                    m2 = str(int(m2))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Smrt Touch Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixSmartTouchMode, m1, m1 or '-------').replace('_', ' ').capitalize() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Light Brightn.':<{col3}}: {m2 and (c or cm)}{m2 or '---':>3} %{co}"
                    )
                m1 = cm and mqtt.get("light_off_schedule_switch", "")
                m2 = str(cm and mqtt.get("light_off_start_time", ""))
                m4 = str(cm and mqtt.get("light_off_end_time", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Light Off Sched':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} {'':<{col2 - 4}}{co} "
                        f"{'Light Off Time':<{col3}}: {m2 and (c or cm)}{m2 or '--:--':>5} - {m4 or '--:--':>5}{co}"
                    )
                m1 = cm and mqtt.get("modbus_switch", "")
                m3 = str(cm and mqtt.get("ip_address", ""))
                m2 = str(cm and mqtt.get("tcp_port", ""))
                m4 = str(cm and mqtt.get("tcp_timeout_seconds", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Modbus Sw/IP':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} "
                        f"{(m3 and (c or cm))}{'(' + (m3 or '---.---.---.---') + ')':<{col2 - 4}}{co} "
                        f"{'TCP Port/TiOut':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} ({m4 or '---'} Sec){co}"
                    )

            elif devtype in [
                SolixDeviceType.PPS.value,
                SolixDeviceType.SOLARBANK_PPS.value,
                SolixDeviceType.CHARGER.value,
                SolixDeviceType.POWERBANK.value,
                SolixDeviceType.POWERCOOLER.value,
            ]:
                fa_unit = bool(mqtt.get("temp_unit_fahrenheit"))
                if m2 := str(dev.get("status", "")):
                    CONSOLE.info(
                        f"{'Cloud Status':<{col1}}: {str(dev.get('status_desc', '-------')).capitalize():<{col2}} "
                        f"{'Status Code':<{col3}}: {m2!s}"
                    )
                if m2 := (c or cm) and str(mqtt.get("charging_status", "")):
                    CONSOLE.info(
                        f"{'Charge Status':<{col1}}: {m2 and (c or cm)}{get_enum_name(SolixPpsChargingStatus, m2 or dev.get('charging_status'), '-------').replace('_', '').title():<{col2}}{co} "
                        f"{'Status Code':<{col3}}: {m2 and (c or cm)}{m2 or dev.get('charging_status', '-')!s}{co}"
                    )
                m1 = cm and str(mqtt.get("last_update", ""))
                m2 = cm and mqtt.get("remaining_time_hours", "")
                m4 = cm and str(mqtt.get("battery_status", ""))
                if m1 or str(m2) or m4:
                    CONSOLE.info(
                        f"{'Last Update':<{col1}}: {m1 and (c or cm)}{m1:<{col2}}{co} "
                        f"{'Time Remaining':<{col1}}: {str(m2) and (c or cm)}"
                        f"{(timedelta(hours=m2) if str(m2) else '--:--')!s}{co} / "
                        f"{m4 and (c or cm)}{get_enum_name(SolixPpsBatteryStatus, m4, 'unknown' if m4 else '-----').title() + ' (' + (m4 or '-') + ')'}{co}"
                    )
                m1 = cm and mqtt.get("light_switch", "")
                m3 = cm and str(mqtt.get("light_timeout_minutes", ""))
                m2 = cm and str(mqtt.get("light_mode", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Light Sw./Tout':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{co} / "
                        f"{m3 and (c or cm)}{(m3 or '---') + ' Min.':<{col2 - 6}}{co} "
                        f"{'Light Mode':<{col1}}: {m2 and (c or cm)}"
                        f"{get_enum_name(SolixPpsDisplayMode, m2, 'unknown' if m2 else '----').capitalize() + ' (' + (m2 or '-') + ')':<{col2 - 6}}{co} "
                    )
                m1 = cm and mqtt.get("display_switch", "")
                m2 = cm and str(mqtt.get("display_timeout_seconds", ""))
                m3 = cm and str(mqtt.get("display_mode", ""))
                if str(m1) or m2 or m3:
                    CONSOLE.info(
                        f"{'Display Ctrl':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{co} / "
                        f"{m3 and (c or cm)}{get_enum_name(SolixPpsDisplayMode, m3, 'unknown' if m3 else '----').capitalize() + ' (' + m3 + ')':<{col2 - 6}}{co} "
                        f"{'Display Timeout':<{col3}}: {m2 and (c or cm)}{(m2 or '----'):>4} Sec.{co}"
                    )
                m1 = cm and str(mqtt.get("display_brightness", ""))
                m3 = cm and str(mqtt.get("display_brightness_level", ""))
                m2 = cm and str(mqtt.get("display_timeout_mode", ""))
                if not m1 and m3:
                    # convert level into percentage, capped by 5% min and 100% max
                    m1 = min(100, max(5, int(m3) * 20))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Display Bright.':<{col1}}: {m1 and (c or cm)}{m1 or '---':>3} {'%' + ('' if not m3 else ' (' + m3 + ')'):<{col2 - 4}}{co} "
                        f"{'Display Timeout':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixDisplayTimeoutMode, m2, '----').replace('_', ''):>4} Sec.  (Mode: {m2 or '-'}){co}"
                    )
                if disaster := dev.get("disaster_support"):
                    countries = ",".join(
                        [
                            country.get("code")
                            for country in disaster.get("support_country_code", [])
                        ]
                    )
                    CONSOLE.info(
                        f"{'Disaster Supp.':<{col1}}: {'Storm Guard' if disaster.get('support_auto_disaster') else 'None' if disaster else '------':<{col2}} "
                        f"{'Countries':<{col3}}: {countries or '--'}"
                    )
                    settings = dev.get("device_disaster", {})
                    status = dev.get("device_disaster_status", {})
                    m2 = str(status.get("auto_disaster_status", ""))
                    CONSOLE.info(
                        f"{'Storm Guard':<{col1}}: {'Enabled' if (v := settings.get('auto_disaster_switch')) else 'Disabled' if v is not None else '-----':<{col2}} "
                        f"{'SG Status':<{col3}}: {get_enum_name(SolixDisasterStatus, m2, 'unknown' if m2 else '-----').title()} ({m2})"
                    )
                m1 = (
                    cm and (str(mqtt.get("usage_mode", "")) or mqtt.get("ems_mode", ""))
                    if devtype == SolixDeviceType.PPS.value
                    else ""
                )
                m2 = cm and mqtt.get("storm_guard_switch", "")
                m4 = cm and mqtt.get("storm_guard_timestamp", "")
                if str(m1) or str(m2):
                    if str(m4):
                        m4 = convert_isotimestamp(m4) or m4
                    CONSOLE.info(
                        f"{'Usage Mode':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixPpsUsageMode if 'usage_mode' in mqtt else SolixEmsUsageMode, m1, '----').replace('_', ' ').title() + ' (' + (str(m1) or '-') + ')':<{col2}}{co} "
                        f"{'Storm Guard':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, '---').upper()} ({str(m2) or '-'}) {m4 or ''!s}{co}"
                    )
                m1 = (cm and str(mqtt.get("active_tariff", ""))) or str(
                    dev.get("preset_tariff", "")
                )
                m2 = cm and mqtt.get("preset_load_type", "")
                if m1 or str(m2):
                    CONSOLE.info(
                        f"{'TOU Tariff':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixTariffTypes, int(m1) if m1.isdigit() else None, '----').replace('_', ' ').title() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Cust. Load Type':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixPpsPresetLoadType, m2, '----').replace('_', ' ').title()} ({str(m2) or '-'}){co}"
                    )
                m1 = cm and str(mqtt.get("working_status", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Work Status':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixPpsWorkStatus, m1, '----').replace('_', ' ').title() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                    )
                m1 = (
                    cm and str(mqtt.get("usage_mode", ""))
                    if devtype == SolixDeviceType.CHARGER.value
                    else ""
                )
                m2 = cm and str(mqtt.get("knob_mode", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Usage Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixChargerUsageMode, m1, '----').replace('_', ' ').replace('_', ' ').title() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                        f"{'Knob Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixKnobMode, m2, '----').title()} ({m2 or '-'}){co}"
                    )
                m1 = cm and mqtt.get("clock_switch", "")
                m3 = cm and str(mqtt.get("clock_mode", ""))
                m2 = cm and mqtt.get("holiday_switch", "")
                if str(m1) or str(m2) or m3:
                    CONSOLE.info(
                        f"{'Clock Control':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{co} / "
                        f"{m3 and (c or cm)}{'Mode: ' + get_enum_name(SolixClockMode, m3, '---').strip('_') + ' (' + (m3 or '-') + ')':<{col2 - 6}}{co} "
                        f"{'Holiday Switch':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and str(mqtt.get("theme_id", ""))
                m3 = cm and str(mqtt.get("theme_type", ""))
                m2 = cm and mqtt.get("display_theme", {}).get("theme_name", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Clock Theme ID':<{col1}}: {m1 and (c or cm)}{(m1 or '----------') + (' (Type: ' + m3 + ')' if m3 else ''):<{col2}}{co} "
                        f"{'Theme Name':<{col3}}: {m2 and (c or cm)}{m2 or '----------'}{co}"
                    )
                m1 = cm and str(mqtt.get("clock_display_start_hour", ""))
                m3 = cm and str(mqtt.get("clock_display_end_hour", ""))
                m2 = cm and str(mqtt.get("clock_display_weekdays", "")).replace(
                    "'", ""
                ).replace(" ", "")
                if m1 or m2 or m3:
                    m1 = (
                        f"{int(m1):02d}:{mqtt.get('clock_display_start_minute') or 0:02d}"
                        if m1
                        else f"{int(m1) // 60:02d}:{int(m1) % 60:02d}"
                        if (
                            m1 := (
                                cm and str(mqtt.get("clock_display_start_minutes", ""))
                            )
                        )
                        else m1
                    )
                    m3 = (
                        f"{int(m3):02d}:{mqtt.get('clock_display_end_minute') or 0:02d}"
                        if m3
                        else f"{int(m3) // 60:02d}:{int(m3) % 60:02d}"
                        if (
                            m3 := (
                                cm and str(mqtt.get("clock_display_end_minutes", ""))
                            )
                        )
                        else m3
                    )
                    CONSOLE.info(
                        f"{'Clock schedule':<{col1}}: {m1 and (c or cm)}{m1 or '--:--'}{co} - {m3 and (c or cm)}{m3 or '--:--':<{col2 - 8}}{co} "
                        f"{'Weekdays':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                    )
                m1 = cm and mqtt.get("display_night_switch", "")
                m3 = cm and str(mqtt.get("display_night_brightness_level", ""))
                m2 = cm and str(mqtt.get("display_night_start_minutes", ""))
                m4 = cm and str(mqtt.get("display_night_end_minutes", ""))
                if str(m1) or m2 or m4:
                    m2 = f"{int(m2) // 60:02d}:{int(m2) % 60:02d}" if m2 else m2
                    m4 = f"{int(m4) // 60:02d}:{int(m4) % 60:02d}" if m4 else m4
                    # convert level into percentage, capped by 5% min and 100% max
                    CONSOLE.info(
                        f"{'Night Sw/Bright':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{co} / "
                        f"{m3 and (c or cm)}{min(100, max(5, int(m3) * 20)) if m3 else '---':>3} {'%' + ('' if not m3 else ' (' + m3 + ')'):<{col2 - 10}}{co} "
                        f"{'Night schedule':<{col3}}: {m2 and (c or cm)}{m2 or '--:--'}{co} - {m4 and (c or cm)}{m4 or '--:--'}{co}"
                    )
                m1 = cm and mqtt.get("ac_output_power_switch", "")
                m2 = cm and mqtt.get("dc_output_power_switch", "")
                m3 = cm and str(mqtt.get("ac_output_mode", ""))
                m5 = cm and str(mqtt.get("ac_output_voltage_mode", ""))
                m4 = cm and str(mqtt.get("dc_12v_output_mode", ""))
                if str(m1) or str(m2) or m3 or m4 or m5:
                    # V2 PPS have different smart mode states than V1
                    v2 = get_enum_name(SolixPpsOutputModeV2, mdev.pn)
                    CONSOLE.info(
                        f"{'AC Out Ctrl':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{co} / "
                        f"{(m3 or m5) and (c or cm)}{get_enum_name(SolixPpsAcOutputMode if m5 else SolixPpsOutputModeV2 if v2 else SolixPpsOutputMode, m5 or m3, 'unknown' if (m5 or m3) else '-----').title().replace('_', ' ') + ' (' + (m5 or m3 or '-') + ')':<{col2 - 6}}{co} "
                        f"{'DC Out Ctrl':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co} / "
                        f"{m4 and (c or cm)}{get_enum_name(SolixPpsOutputModeV2 if v2 else SolixPpsOutputMode, m4, 'unknown' if m4 else '-----').title().replace('_', ' ') + ' (' + (m4 or '-') + ')'}{co}"
                    )
                m1 = cm and mqtt.get("dc_12v_auto_on", "")
                if str(m1):
                    CONSOLE.info(
                        f"{'DC 12V Auto On':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{'':<{col2 - 3}}{co} "
                    )
                m1 = cm and mqtt.get("backup_charge_switch", "")
                m2 = cm and str(mqtt.get("exp_1_type", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Backup charge':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{'':<{col2 - 3}}{co} "
                        f"{'Exp. Type':<{col3}}: {m2 and (c or cm)}{m2 or 'Unknown'}{co}"
                    )
                m1 = cm and mqtt.get("backup_charge_switch", "")
                m2 = cm and mqtt.get("ac_fast_charge_switch", "")
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Backup charge':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{'':<{col2 - 3}}{co} "
                        f"{'Fast charge':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and mqtt.get("ac_adapter_sn", "")
                m2 = cm and mqtt.get("ac_adapter_pn", "")
                if m1 or m2:
                    CONSOLE.info(
                        f"{'AC Adapt. SN':<{col1}}: {m1 and (c or cm)}{m1 or '----------------':<{col2}}{co} "
                        f"{'AC Adapt. PN':<{col3}}: {m2 and (c or cm)}{m2 or '-----'}{co}"
                    )
                    m1 = cm and str(mqtt.get("ac_adapter_status", ""))
                    m2 = cm and str(mqtt.get("ac_adapter_power", ""))
                    m4 = cm and str(mqtt.get("ac_adapter_voltage", ""))
                    if m1 or m2 or m4:
                        CONSOLE.info(
                            f"{'Adpt. Status':<{col1}}: {m1 and (c or cm)}{(get_enum_name(SolixPpsAcAdapterStatus, m1, 'Unknown').replace('_', ' ').title() + ' (' + str(m1) + ')'):<{col2}}{co} "
                            f"{'Adpt. Pwr/Volt':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} W {co} / {m4 and (c or cm)}{round(float(m4)) if m4 else '---':>3} V{co}"
                        )
                    m1 = cm and str(mqtt.get("ac_adapter_120v_input_limit", ""))
                    m3 = cm and str(mqtt.get("ac_adapter_240v_input_limit", ""))
                    m2 = cm and str(mqtt.get("ac_adapter_120v_charge_limit", ""))
                    m4 = cm and str(mqtt.get("ac_adapter_240v_charge_limit", ""))
                    if str(m1) or m2 or m3 or m4:
                        CONSOLE.info(
                            f"{'Input 120/240V':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} W{co} / {m3 and (c or cm)}{m3 or '----':>4} {'W':<{col2 - 14}}{co} "
                            f"{'Charge 120/240V':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} W{co} / {m4 and (c or cm)}{m4 or '----':>4} W{co}"
                        )
                m1 = cm and mqtt.get("port_memory_switch", "")
                m2 = cm and mqtt.get("energy_saving_switch", "")
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Port Memory':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3}{'':<{col2 - 3}}{co} "
                        f"{'Energy Saving':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3}{co}"
                    )
                m1 = cm and (mqtt.get("battery_soc", "") or dev.get("battery_soc", ""))
                m2 = cm and mqtt.get("power_cutoff", "")
                m3 = cm and (
                    str(mqtt.get("expansion_packs", ""))
                    or str(dev.get("expansion_packs", ""))
                )
                m4 = cm and str(mqtt.get("max_soc", ""))
                if str(m1) or str(m2):
                    CONSOLE.info(
                        f"{'Battery SoC Tot':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} %{co} (Expansions: {m3 and (c or cm)}{m3 or '-'}{co}{')':<{col2 - 20}}"
                        f"{'SoC Min/Max':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} % / {m4 or '---':>3} %{co}"
                    )
                m1 = cm and str(mqtt.get("backup_soc", ""))
                m3 = cm and mqtt.get("backup_soc_switch", "")
                m2 = cm and str(mqtt.get("active_discharge_soc", ""))
                m4 = cm and str(mqtt.get("active_charge_soc", ""))
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'Backup SoC/Sw.':<{col1}}: {m1 and (c or cm)}{(m1 or '---')!s:>4} %  "
                        f"({str(m3) and c}{get_enum_name(SolixSwitchMode, m3, str(m3) or '---').upper():>3}{')':<{col2 - 12}}{co} "
                        f"{'Act SoC Min/Max':<{col3}}: {m2 and (c or cm)}{(m2 or '--')!s:>4} %{co} / {m4 and (c or cm)}{(m4 or '--')!s:>3} %{co}"
                    )
                if m1 := cm and (
                    mqtt.get("main_battery_soc", "") or mqtt.get("battery_soc", "")
                ):
                    soc = f"{m1:>4} %"
                    m2 = (cm and str(mqtt.get("temperature", ""))) or dev.get(
                        "temperature", ""
                    )
                    batstr = "Main B." if "main_battery_soc" in mqtt else "Battery"
                    if m2 and fa_unit:
                        m2 = f"{float(m2) * 1.8 + 32:>4} °F"
                    else:
                        m2 = f"{m2 or '---':>4} {'°F' if fa_unit else '°C'}"
                    if m3 := cm and mqtt.get("battery_soh", ""):
                        m3 = f"{float(m3):6.1f}"
                    CONSOLE.info(
                        f"{batstr + ' SoC/SoH':<{col1}}: {m1 and (c or cm)}{soc} /{m3 or ' --.-':>6} {'%':<{col2 - 15}}{co} "
                        f"{batstr + ' Temp.':<{col3}}: {m2 and (c or cm)}{m2:>7}{co}"
                    )
                for i in range(1, 6):
                    if m1 := cm and mqtt.get(f"exp_{i}_soc", ""):
                        soc = f"{m1 or '---':>4} %"
                        m3 = cm and mqtt.get(f"exp_{i}_temperature", "")
                        if m3 and fa_unit:
                            m3 = f"{float(m3) * 1.8 + 32:>4} °F"
                        else:
                            m3 = f"{m3 or '---':>4} {'°F' if fa_unit else '°C'}"
                        if m2 := cm and mqtt.get(f"exp_{i}_soh", ""):
                            m2 = f"{float(m2):5.1f}"
                        m4 = dev.get(f"exp_{i}_size", "")
                        CONSOLE.info(
                            f"{'Exp. ' + str(i) + ' SoC/Temp':<{col1}}: {m1 and (c or cm)}{soc}{co} / {m3 and (c or cm)}{m3:<{col2 - 9}}{co} "
                            f"{'Exp. ' + str(i) + ' SoH/Size':<{col3}}: {m2 and (c or cm)}{m2 or '---.-':>5} %{co} / {cc}{m4 or dev.get('battery_size', '-----')!s:>5} Wh{co}"
                        )
                    else:
                        break
                energy = f"{str(dev.get('battery_energy', '')) or '----':>4} Wh"
                if "battery_capacity" in dev:
                    if m1 := cm and mqtt.get("battery_soc_ah", ""):
                        m1 = f" ({m1 or '-.---'} Ah)"
                    CONSOLE.info(
                        f"{'Battery Energy':<{col1}}: {cc}{energy}{co}{m1 and (c or cm)}{m1:{col2 - len(energy)}}{co} "
                        f"{'Capacity':<{col3}}: {cc}{customized.get('battery_capacity') or dev.get('battery_capacity', '----')!s:>4} Wh{co}"
                    )
                unit = "W"
                m1 = cm and str(
                    mqtt.get("max_load", "") or mqtt.get("output_power_limit", "")
                )
                m2 = cm and str(mqtt.get("device_timeout_minutes", ""))
                if m1 or (m2 and devtype != SolixDeviceType.CHARGER.value):
                    CONSOLE.info(
                        f"{'Max. Load/Out':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Device Timeout':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} Min.{co}"
                    )
                m1 = (cm and mqtt.get("photovoltaic_power", "")) or dev.get(
                    "input_power", ""
                )
                m2 = (
                    (cm and mqtt.get("output_power", ""))
                    or dev.get("output_power", "")
                    or dev.get("to_home_load", "")
                )
                if m1 or (m2 and devtype != SolixDeviceType.CHARGER.value):
                    m3 = cm and mqtt.get("pv_yield", "")
                    m4 = cm and mqtt.get("output_energy", "")
                    m5 = get_enum_name(
                        SolixPpsDcChargingStatus,
                        cm and str(mqtt.get("pv_1_status", "")),
                        "",
                    )
                    CONSOLE.info(
                        f"{'Solar Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit}{m3 and (c or cm)}"
                        f"{((' (' + m3 + ' kWh)') if m3 else (' (' + m5 + ')') if m5 else ''):<{col2 - 6}}{co} "
                        f"{'Output Power':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{m4 and (c or cm)}{((' (' + m4 + ' kWh)') if m4 else '')}{co}"
                    )
                # show each MPPT if available
                m1 = (cm and mqtt.get("pv_1_power", "")) or dev.get("solar_power_1")
                m2 = (cm and mqtt.get("pv_2_power", "")) or dev.get("solar_power_2")
                if m1 or m2:
                    names = dev.get("pv_name") or {}
                    name1 = names.get("pv1_name") or ""
                    name2 = names.get("pv2_name") or ""
                    CONSOLE.info(
                        f"{'Solar Ch_1':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {unit}{co}{(' (' + name1 + ')' if name1 else ''):<{col2 - 6}} "
                        f"{'Solar Ch_2':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} {unit}{co}{(' (' + name2 + ')' if name2 else '')}"
                    )
                m1 = (cm and mqtt.get("bat_charge_power", "")) or dev.get(
                    "bat_charge_power", ""
                )
                m2 = (cm and mqtt.get("bat_discharge_power", "")) or dev.get(
                    "bat_discharge_power", ""
                )
                if (m1 and devtype != SolixDeviceType.CHARGER.value) or m2:
                    m3 = cm and mqtt.get("charged_energy", "")
                    m4 = cm and mqtt.get("discharged_energy", "")
                    CONSOLE.info(
                        f"{'Battery Charge':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {unit}{m3 and (c or cm)}{(' (' + m3 + ' kWh)') if m3 else '':<{col2 - 6}}{co} "
                        f"{'Battery Dischrg':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} {unit}{m4 and (c or cm)}{(' (' + m4 + ' kWh)') if m4 else ''}{co}"
                    )
                if m1 := cm and mqtt.get("device_efficiency", ""):
                    m1 = f"{float(m1):6.2f}"
                if m2 := cm and mqtt.get("battery_efficiency", ""):
                    m2 = f"{float(m2):6.2f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'System Eff.':<{col1}}: {cc}{m1 or '  --.--':>7} {'%':<{col2 - 8}}{co} "
                        f"{'Battery Eff.':<{col3}}: {cc}{m2 or '  --.--':>7} %{co}"
                    )
                m1 = (cm and mqtt.get("battery_power_signed", "")) or dev.get(
                    "charging_power"
                )
                m2 = str(dev.get("sub_pack_temp_alarm", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Battery Power':<{col1}}: {m1 and (c or cm)}{m1 or '---':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Exp Temp Alert':<{col3}}: {m2 or '-'}{co}"
                    )
                m1 = cm and mqtt.get("dc_input_power", "")
                m3 = cm and mqtt.get("dc_input_power_total", "")
                m2 = cm and str(mqtt.get("dc_charging_status", ""))
                m4 = cm and str(mqtt.get("dc_input_plug_status", ""))
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'DC In Pwr/Tot':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit}{co} / {m3 and (c or cm)}{m3 or '----':>4} {unit:<{col2 - 14}}{co} "
                        f"{'DC Charge/Plug':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixPpsDcChargingStatus, m2, 'unknown' if m2 else '----').capitalize() + ' (' + (m2 or '-') + ')'}{co} "
                        f"/ {m4 and (c or cm)}{get_enum_name(SolixConnectionStatus, m4, 'unknown' if m4 else '----').title()} ({m4 or '-'}){co}"
                    )
                m1 = cm and mqtt.get("dc_output_power_total", "")
                if m2 := cm and str(mqtt.get("dc_output_timeout_seconds", "")):
                    m2 = str(timedelta(seconds=int(m2)))
                elif m2 := cm and str(mqtt.get("dc_output_timeout_minutes", "")):
                    m2 = str(timedelta(minutes=int(m2)))
                if m1 or m2:
                    if "." in str(m1):
                        m1 = f"{float(m1):5.2f}"
                    CONSOLE.info(
                        f"{'DC Out Pwr Tot':<{col1}}: {m1 and (c or cm)}{m1 or '----':>5} {unit:<{col2 - 6}}{co} "
                        f"{'DC Out Timeout':<{col3}}: {m2 and (c or cm)}{m2 or '--:--'}{co}"
                    )
                m1 = cm and mqtt.get("input_power_total", "")
                m2 = cm and str(mqtt.get("ac_input_plug_status", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Input Pwr Total':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'AC Input Plug':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixConnectionStatus, m2, 'unknown' if m2 else '----').title()} ({m2 or '-'}){co}"
                    )
                m1 = cm and mqtt.get("ac_input_power", "")
                m3 = cm and str(mqtt.get("ac_input_status", ""))
                m2 = cm and mqtt.get("ac_input_limit", "")
                if m1 or m2 or m3:
                    CONSOLE.info(
                        f"{'AC Input Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit}{co} / "
                        f"{m3 and (c or cm)}{get_enum_name(SolixChargerPortStatus, m3, 'unknown' if m3 else '----').capitalize() + ' (' + (m3 or '-') + ')':<{col2 - 9}}{co} "
                        f"{'AC Charge Limit':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co}"
                    )
                m1 = cm and mqtt.get("ac_output_power", "")
                m3 = cm and str(mqtt.get("ac_frequency", ""))
                m2 = cm and mqtt.get("output_power_total", "")
                if m4 := cm and str(mqtt.get("ac_output_timeout_seconds", "")):
                    m4 = str(timedelta(seconds=int(m4)))
                elif m4 := cm and str(mqtt.get("ac_output_timeout_minutes", "")):
                    m4 = str(timedelta(minutes=int(m4)))
                if m1 or m2 or m3 or m4:
                    CONSOLE.info(
                        f"{'AC Output Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit}{m3 and (c or cm)}{' / ' + (m3 or '--') + ' Hz':<{col2 - 6}}{co} "
                        f"{'Out Tot/AC Off':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co} / {m4 and (c or cm)}{m4 or '-:--:--'}{co}"
                    )
                m1 = cm and mqtt.get("ac_output_timer_seconds", "")
                m3 = cm and mqtt.get("ac_output_timer_switch", "")
                if str(m1) or str(m3):
                    m2 = cm and mqtt.get("ac_output_timer_remaining_seconds", "")
                    m4 = cm and mqtt.get("ac_output_timer_remaining_timestamp", "")
                    if str(m1).isdigit():
                        m1 = timedelta(seconds=m1)
                    if str(m2).isdigit():
                        m2 = (
                            timedelta(seconds=sec)
                            if (
                                sec := max(
                                    0,
                                    int(
                                        m2
                                        - (
                                            int(datetime.now().timestamp()) - m4
                                            if (m4)
                                            else 0
                                        )
                                    ),
                                )
                            )
                            else ""
                        )
                    CONSOLE.info(
                        f"{'AC Out Timer':<{col1}}: {str(m1) and (c or cm)}{str(m1) or '--:--:--':>8} "
                        f"{str(m3) and (c or cm)}({get_enum_name(SolixSwitchMode, m3, str(m3) or '---').upper() + ')':<{col2 - 10}}{co} "
                        f"{'AC Out Remain':<{col3}}: {m2 and (c or cm)}{str(m2) or '--:--:--':>8}{co}"
                    )
                m1 = str(dev.get("phase", ""))
                m2 = (cm and str(mqtt.get("branch_ct_number", ""))) or str(
                    dev.get("branch_ct_number", "")
                )
                m3 = (cm and str(mqtt.get("main_ct_number", ""))) or str(
                    dev.get("main_ct_number", "")
                )
                m4 = str(dev.get("main_branch_check_status", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Phase installed':<{col1}}: L({m1 and c}{m1 or '-'}{co}) / Main CT({m3 and c}{m3 or '-'}{co}{')':<{col2 - 16}}{co} "
                        f"{'Branch / Status':<{col3}}: Br CT({m2 and c}{m2 or '-'}{co}) / Check({m4 or '-'}){co}"
                    )
                m1 = (cm and str(mqtt.get("charge_protect_threshold", ""))) or str(
                    dev.get("charge_protect_threshold", "")
                )
                m2 = str(dev.get("protection_status", ""))
                m3 = (cm and str(mqtt.get("discharge_protect_threshold", ""))) or str(
                    dev.get("discharge_protect_threshold", "")
                )
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Prot. Threshold':<{col1}}: Chg({m1 and c}{m1 or '---':>3}{co}) / Dischg({m3 and c}{m3 or '---':>3}{co}{')':<{col2 - 21}} "
                        f"{'Protect Status':<{col3}}: {m2 or '-'}"
                    )
                for idx in [
                    "usb",
                    "usbc_1",
                    "usbc_2",
                    "usbc_3",
                    "usbc_4",
                    "usba_1",
                    "usba_2",
                    "usba_3",
                    "usba_4",
                    "dc_12v_1",
                    "dc_12v_2",
                    "ac_1",
                    "ac_2",
                    "powerbank",
                ]:
                    if m1 := cm and str(mqtt.get(f"{idx}_power", "")):
                        m1 = f"{float(m1):>5.2f}"
                        if m3 := cm and str(mqtt.get(f"{idx}_status", "")):
                            m3 = f" ({get_enum_name(SolixChargerPortStatus, m3, m3) if devtype == SolixDeviceType.CHARGER.value else get_enum_name(SolixPpsPortStatus, m3, m3)!s})"
                        if m2 := cm and str(mqtt.get(f"{idx}_voltage", "")):
                            m2 = f"{float(m2):>5.2f}"
                        if m4 := cm and str(mqtt.get(f"{idx}_current", "")):
                            m4 = f"{float(m4):>5.3f}"
                        if (
                            m5 := cm and mqtt.get(f"{idx}_switch", "")
                        ) == "" and idx.startswith("usba"):
                            # Alternatively check shared switch for USB A
                            m5 = cm and mqtt.get("usba_switch", "")
                        idxstr = (
                            idx.replace("usb", "usb-" if idx != "usb" else idx)
                            .replace("_", "" if idx.startswith("usb") else " ")
                            .replace("power", "pwr")
                            .upper()
                        )
                        CONSOLE.info(
                            f"{idxstr + ' Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>5} {unit}{m3:<{col2 - 7}}{co} "
                            f"{idxstr + ' V/A/Sw':<{col3}}: {m2 and (c or cm)}{m2 or '--.--':>5} V / {m4 and (c or cm)}{m4 or '-.---':>5} A ({get_enum_name(SolixSwitchMode, m5, str(m5) or '---').upper()}){co}"
                        )
                for idx in [
                    "usbc_1",
                    "usbc_2",
                    "usbc_3",
                    "usbc_4",
                    "usba",
                    "ac_1",
                    "ac_2",
                ]:
                    m1 = cm and mqtt.get(f"{idx}_timer_seconds", "")
                    m3 = cm and mqtt.get(f"{idx}_timer_switch", "")
                    m6 = cm and mqtt.get(f"{idx}_priority", "")
                    idxstr = (
                        idx.replace("usb", "usb-" if idx != "usb" else idx)
                        .replace("_", "" if idx.startswith("usb") else " ")
                        .upper()
                    )
                    if str(m1) or str(m3) or str(m6):
                        m2 = cm and mqtt.get(f"{idx}_timer_remaining_seconds", "")
                        m4 = cm and mqtt.get(f"{idx}_timer_remaining_timestamp", "")
                        if str(m1).isdigit():
                            m1 = timedelta(seconds=m1)
                        if str(m2).isdigit():
                            m2 = (
                                timedelta(seconds=sec)
                                if (
                                    sec := max(
                                        0,
                                        int(
                                            m2
                                            - (
                                                int(datetime.now().timestamp()) - m4
                                                if (m4)
                                                else 0
                                            )
                                        ),
                                    )
                                )
                                else ""
                            )
                        CONSOLE.info(
                            f"{idxstr + ' Timer':<{col1}}: {m1 and (c or cm)}{str(m1) or '--:--:--':>8} {str(m3) and (c or cm)}({get_enum_name(SolixSwitchMode, m3, str(m3) or '--').upper() + ')':<{col2 - 10}}{co} "
                            f"{idxstr + ' Remain':<{col3}}: {m2 and (c or cm)}{str(m2) or '--:--:--':>8}{co}  {str(m6) and (c or cm)}(Prio {str(m6) or '-'}){co}"
                        )
                    m1 = cm and str(mqtt.get(f"{idx}_start_hour", ""))
                    m3 = cm and mqtt.get(f"{idx}_start_switch", "")
                    m2 = cm and str(mqtt.get(f"{idx}_start_weekdays", "")).replace(
                        "'", ""
                    ).replace(" ", "")
                    if m1 or m2 or str(m3):
                        m1 = (
                            f"{int(m1):02d}:{mqtt.get(f'{idx}_start_minute') or 0:02d}"
                            if m1
                            else m1
                        )
                        CONSOLE.info(
                            f"{idxstr + ' Start':<{col1}}: {m1 and (c or cm)}{m1 or '--:--':>5}{co} {str(m3) and (c or cm)}({get_enum_name(SolixSwitchMode, m3, str(m3) or '--').upper() + ')':<{col2 - 7}}{co} "
                            f"{idxstr + ' Weekdays':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                        )
                    m1 = cm and str(mqtt.get(f"{idx}_end_hour", ""))
                    m3 = cm and mqtt.get(f"{idx}_end_switch", "")
                    m2 = cm and str(mqtt.get(f"{idx}_end_weekdays", "")).replace(
                        "'", ""
                    ).replace(" ", "")
                    if m1 or m2 or str(m3):
                        m1 = (
                            f"{int(m1):02d}:{mqtt.get(f'{idx}_end_minute') or 0:02d}"
                            if m1
                            else m1
                        )
                        CONSOLE.info(
                            f"{idxstr + ' End':<{col1}}: {m1 and (c or cm)}{m1 or '--:--':>5}{co} {str(m3) and (c or cm)}({get_enum_name(SolixSwitchMode, m3, str(m3) or '--').upper() + ')':<{col2 - 7}}{co} "
                            f"{idxstr + ' Weekdays':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                        )
                if (m1 := cm and mqtt.get("ac_1_voltage", "")) and "." in m1:
                    m1 = f"{float(m1):>5.2f}"
                if (m3 := cm and mqtt.get("ac_1_current", "")) and "." in m3:
                    m3 = f"{float(m3):>5.3f}"
                m5 = cm and mqtt.get("ac_1_switch", "")
                m6 = cm and mqtt.get("ac_2_switch", "")
                if m1 or m3 or str(m5):
                    if (m2 := cm and mqtt.get("ac_2_voltage", "")) and "." in m2:
                        m2 = f"{float(m2):>5.2f}"
                    if (m4 := cm and mqtt.get("ac_2_current", "")) and "." in m4:
                        m4 = f"{float(m4):>5.3f}"
                    CONSOLE.info(
                        f"{'AC 1 V/A/Sw':<{col1}}: {m1 and (c or cm)}{m1 or '--.--':>5} V{co} / {m3 and (c or cm)}{m3 or '-.---':>5} A{co} "
                        f"{str(m5) and (c or cm)}{'(' + get_enum_name(SolixSwitchMode, m5, str(m5) or '--').upper() + ')':<{col2 - 18}}{co} "
                        f"{'AC 2 V/A/Sw':<{col3}}: {m2 and (c or cm)}{m2 or '--.--':>5} V{co} / {m4 and (c or cm)}{m4 or '-.---':>5} A{co} "
                        f"{str(m6) and (c or cm)}({get_enum_name(SolixSwitchMode, m6, str(m6) or '--').upper()}){co}"
                    )
                m1 = cm and mqtt.get("device_switch", "")
                m3 = cm and str(mqtt.get("temperature", ""))
                m2 = cm and str(mqtt.get("charger_mode", ""))
                if (m3 and devtype == SolixDeviceType.CHARGER.value) or str(m1) or m2:
                    if m3 and fa_unit:
                        m3 = f"{float(m3) * 1.8 + 32:>4} °F"
                    else:
                        m3 = f"{m3 or '---':>4} {'°F' if fa_unit else '°C'}"
                    CONSOLE.info(
                        f"{'Device / Temp':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper() + ' / ' + m3:<{col2}}{co} "
                        f"{'Charger Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixChargerMode, m2, 'Unknown (' + str(m2) + ')').capitalize()}{co}"
                    )
                m1 = cm and mqtt.get("output_power", "")
                m2 = cm and mqtt.get("charge_power_limit", "")
                if (m1 and devtype == SolixDeviceType.CHARGER.value) or m2:
                    CONSOLE.info(
                        f"{'Output Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Charge Limit':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co}"
                    )
                m1 = cm and mqtt.get("reverse_power_limit", "")
                m2 = cm and mqtt.get("reverse_power_limit_min", "")
                m4 = cm and mqtt.get("reverse_power_limit_max", "")
                if m1 or m2 or m4:
                    CONSOLE.info(
                        f"{'Reverse Limit':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Reverse Ctrl':<{col3}}: {m2 and (c or cm)}{m2 or '????'} - {m4 or '????'} {unit}{co}"
                    )
                m1 = cm and str(mqtt.get("car_battery_type", ""))
                m2 = cm and str(mqtt.get("car_battery_voltage_type", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Battery Type':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixBatteryType, m1, str(m1) or '-----').replace('_', ' ').title():<{col2}}{co} "
                        f"{'Start Voltage':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixBatteryVoltageType, m2, str(m2) or '-----').replace('_', ' ').title():>6}{co}"
                    )
                if m1 := cm and mqtt.get("battery_voltage", ""):
                    m1 = f"{float(m1):.1f}"
                if m2 := cm and mqtt.get("charge_voltage_limit", ""):
                    m2 = f"{float(m2):.1f}"
                if m1 or m2:
                    if (m3 := cm and mqtt.get("battery_current", "")) and "." in m3:
                        m3 = f"{float(m3):.1f}"
                    CONSOLE.info(
                        f"{'Battery V / A':<{col1}}: {m1 and (c or cm)}{m1 or '--.-':>4} V{co} / {m3 and (c or cm)}{m3 or '--.-':>4} {'A':<{col2 - 14}}{co} "
                        f"{'Voltage Limit':<{col3}}: {m2 and (c or cm)}{m2 or '--.-':>4} V{co}"
                    )
                m1 = cm and mqtt.get("charge_power_limit_min", "")
                m3 = cm and mqtt.get("charge_power_limit_max", "")
                if m2 := cm and mqtt.get("charge_voltage_limit_min", ""):
                    m2 = f"{float(m2):.1f}"
                if m4 := cm and mqtt.get("charge_voltage_limit_max", ""):
                    m4 = f"{float(m4):.1f}"
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Charge Ctrl':<{col1}}: {m1 and (c or cm)}{(m1 or '????') + ' - ' + (m3 or '????') + ' ' + unit:<{col2}}{co} "
                        f"{'Voltage Ctrl':<{col3}}: {m2 and (c or cm)}{m2 or '??.?'} - {m4 or '??.?'} V{co}"
                    )
                m1 = cm and str(mqtt.get("active_device_timeout_minutes", ""))
                m2 = cm and str(mqtt.get("device_timeout_minutes", ""))
                m4 = cm and mqtt.get("device_timeout_switch", "")
                if m1:
                    CONSOLE.info(
                        f"{'Device Timeout':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {' Min.':<{col2 - 5}}{co} "
                        f"{'Timeout Ctrl':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} Min. {'(Awake ' + get_enum_name(SolixSwitchMode, m4, str(m4) or '--').upper() + ')'}{co}"
                    )
                # attached device info
                m1 = cm and str(mqtt.get("device_1_status", ""))
                m2 = cm and str(mqtt.get("xt60i_cable", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Dev 1 Status':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixConnectionStatus, m1, m1 or '---').capitalize():<{col2}}{co} "
                        f"{'XT60i Cable':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixConnectionStatus, m2, m2 or '---').capitalize()}{co}"
                    )
                m1 = cm and mqtt.get("device_1_output_power", "")
                m2 = cm and str(mqtt.get("device_1_mode", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Dev 1 Power':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit:<{col2 - 5}}{co} "
                        f"{'Dev 1 Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixPpsPortStatus, m2, m2 or '----').capitalize()}{co}"
                    )
                if (m1 := mqtt.get("device_1_sn")) is not None:
                    m2 = cm and mqtt.get("device_1_soc", "")
                    soc = f"{m2 or '---':>4} %"
                    m3 = cm and mqtt.get("device_1_pn", "")
                    m4 = cm and mqtt.get("device_1_temperature", "")
                    if m4 and fa_unit:
                        m4 = f"{float(m4) * 1.8 + 32:>4} °F"
                    else:
                        m4 = f"{m4 or '---':>4} {'°F' if fa_unit else '°C'}"
                    CONSOLE.info(
                        f"{('Dev 1   [' + (c or cm) + (m3 or '-----') + co + ']'):<{col1}}: {(c or cm)}{(m1 or '-' * 17):<{col2}}{co} "
                        f"{'Dev 1 SoC / Tmp':<{col3}}: {(c or cm)}{soc} / {m4}{co}"
                    )
                    m1 = cm and str(mqtt.get("device_1_bt_mac", ""))
                    m2 = cm and mqtt.get("device_1_plug_status", "")
                    if m1 or str(m2):
                        CONSOLE.info(
                            f"{'Dev 1 BT MAC':<{col1}}: {m1 and (c or cm)}{m1 or '------------':<{col2}}{co} "
                            f"{'Dev 1 Plug':<{col3}}:{str(m2) and (c or cm)} {('Connected' if m2 == 1 else 'Disconnected' if m2 == 0 else 'Unknown')} ({'-' if m2 is None else str(m2)}){co}"
                        )
                m1 = cm and str(mqtt.get("silent_mode_start_minutes", ""))
                m3 = cm and str(mqtt.get("silent_mode_end_minutes", ""))
                if m1 or m3:
                    if m1:
                        m1 = f"{int(m1) // 60:02d}:{int(m1) % 60:02d}"
                    if m3:
                        m3 = f"{int(m3) // 60:02d}:{int(m3) % 60:02d}"
                    m2 = cm and str(mqtt.get("silent_mode_weekdays", "")).replace(
                        "'", ""
                    ).replace(" ", "")
                    m5 = cm and mqtt.get("silent_mode_switch", "")
                    CONSOLE.info(
                        f"{'Silent Mode':<{col1}}: {m1 and (c or cm)}{m1 or '--:--'}{co} - {m3 and (c or cm)}{m3 or '--:--'}{co} "
                        f"{str(m5) and (c or cm)}({get_enum_name(SolixSwitchMode, m5, str(m5) or '---').upper():>3}{')':<{col2 - 18}}{co} "
                        f"{'Weekdays':<{col3}}: {m2 and (c or cm)}{m2}{co}"
                    )
                m1 = cm and mqtt.get("backup_switch", "")
                m3 = cm and str(mqtt.get("backup_status", ""))
                m2 = cm and str(mqtt.get("backup_charge_soc", ""))
                if str(m1) or m2:
                    CONSOLE.info(
                        f"{'Backup Sw./Stat':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():>3} / "
                        f"{get_enum_name(SolixBackupStatus, m3, str(m3) or '-----').replace('_', ' ').title() + ' (' + m3 + ')':<{col2 - 6}}{co} "
                        f"{'Charge SOC':<{col3}}: {m2 and (c or cm)}{m2 or '---':>4} %{co}"
                    )
                m1 = cm and mqtt.get("backup_start_timestamp", "")
                m2 = cm and mqtt.get("backup_end_timestamp", "")
                if str(m1) or str(m2):
                    if str(m1):
                        m1 = convert_isotimestamp(m1) or m1
                    if str(m2):
                        m2 = convert_isotimestamp(m2) or m2
                    CONSOLE.info(
                        f"{'Backup Start':<{col1}}: {m1 and (c or cm)}{m1 or '----.--.-- --:--'!s:<{col2}}{co} "
                        f"{'Backup End':<{col3}}: {m2 and (c or cm)}{m2 or '----.--.-- --:--'!s}{co}"
                    )
                m1 = cm and mqtt.get("ac_output_next_toggle_time")
                m2 = cm and mqtt.get("ac_output_next_toggle_switch")
                m4 = cm and mqtt.get("ac_output_next_toggle_active")
                if m1:
                    CONSOLE.info(
                        f"{'AC Out Toggle':<{col1}}: {m1 and (c or cm)}{m1 or '----.--.-- --:--'!s:<{col2}}{co} "
                        f"{'AC Out Toggle':<{col3}}: {str(m2) and (c or cm)}{get_enum_name(SolixSwitchMode, m2, str(m2) or '---').upper():>3} / "
                        f"{'Active' if m4 is True else 'Inactive' if m4 is False else '------'}{co}"
                    )
                if schedule := dev.get("schedule"):
                    # print Api schedule
                    CONSOLE.info(f"{'.' * 80}")
                    common.print_schedule(schedule)
                else:
                    # print MQTT schedules
                    if schedule := (c or cm) and mqtt.get("custom_mode_schedule"):
                        CONSOLE.info(f"{'-' * 80}")
                        common.print_pps_schedule(
                            {"custom_mode_schedule": schedule}, c or cm
                        )
                    if schedule := dev.get("pps_use_time") or (
                        (c or cm) and mqtt.get("tou_mode_schedule")
                    ):
                        CONSOLE.info(f"{'-' * 80}")
                        common.print_pps_schedule(
                            {"tou_mode_schedule": schedule}, c or cm
                        )
                    if schedule := (c or cm) and mqtt.get("ac_output_schedule"):
                        CONSOLE.info(f"{'-' * 80}")
                        common.print_pps_schedule(
                            {"ac_output_schedule": schedule}, c or cm
                        )
                for idx in range(1, 3):
                    m1 = cm and mqtt.get(f"zone_{idx}_switch", "")
                    m4 = cm and str(mqtt.get(f"zone_{idx}_target_temperature", ""))
                    m2 = cm and str(mqtt.get(f"zone_{idx}_temperature", ""))
                    if str(m1) or m2 or m4:
                        if m2 and fa_unit:
                            m2 = f"{float(m2):>4} °F"
                        else:
                            m2 = f"{m2 or '---':>4} {'°F' if fa_unit else '°C'}"
                        if m4 and fa_unit:
                            m4 = f"{float(m4):>4} °F"
                        else:
                            m4 = f"{m4 or '---':>4} {'°F' if fa_unit else '°C'}"
                        CONSOLE.info(
                            f"{'Zone ' + str(idx) + ' Switch':<{col1}}: {str(m1) and (c or cm)}{get_enum_name(SolixSwitchMode, m1, str(m1) or '---').upper():<{col2}}{co} "
                            f"{'Zone ' + str(idx) + ' Temp.':<{col3}}: {m2 and (c or cm)}{m2}{co} (Tgt: {m4 and (c or cm)}{m4}{co})"
                        )
                m1 = cm and str(mqtt.get("cooling_mode", ""))
                m2 = cm and str(mqtt.get("voltage_protection_mode", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Cooling Mode':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixCoolingMode, m1, m1 or '----').title():<{col2}}{co} "
                        f"{'Volt Prot Mode':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixVoltageProtectionMode, m2, m2 or '----').title()}{co}"
                    )
                m1 = cm and str(mqtt.get("door_1_status", ""))
                m2 = cm and str(mqtt.get("door_2_status", ""))
                if m1 or m2:
                    CONSOLE.info(
                        f"{'Door 1 Status':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixDoorStatus, m1, m1 or '----').title():<{col2}}{co} "
                        f"{'Door 2 Status':<{col3}}: {m2 and (c or cm)}{get_enum_name(SolixDoorStatus, m2, m2 or '----').title()}{co}"
                    )
                for idx in range(1, 3):
                    m1 = cm and str(mqtt.get(f"battery_{idx}_status", ""))
                    m2 = cm and str(mqtt.get(f"battery_{idx}_sn", ""))
                    if m1 or m2:
                        CONSOLE.info(
                            f"{'Bat. ' + str(idx) + ' Status':<{col1}}: {m1 and (c or cm)}{get_enum_name(SolixBatteryStatus, m1, 'unknown' if m1 else '-----').title() + ' (' + (m1 or '-') + ')':<{col2}}{co} "
                            f"{'Bat. ' + str(idx) + ' SN':<{col3}}: {m2 and (c or cm)}{m2 or '----------------'}{co}"
                        )
                    m1 = cm and str(mqtt.get(f"battery_{idx}_charge_power", ""))
                    m3 = cm and str(mqtt.get(f"battery_{idx}_soc", ""))
                    m2 = cm and str(mqtt.get(f"battery_{idx}_discharge_power", ""))
                    if m1 or m2:
                        CONSOLE.info(
                            f"{'Bat. ' + str(idx) + ' Chrg/SOC':<{col1}}: {m1 and (c or cm)}{m1 or '----':>4} {unit} / {m3 and (c or cm)}{m3 or '---':>4} {'%':<{col2 - 14}}{co} "
                            f"{'Bat. ' + str(idx) + ' Dischrg':<{col3}}: {m2 and (c or cm)}{m2 or '----':>4} {unit}{co}"
                        )

            else:
                if "battery_capacity" in dev:
                    CONSOLE.info(
                        f"{'Capacity':<{col1}}: {cc}{customized.get('battery_capacity') or dev.get('battery_capacity', '----')!s:>4} {'Wh':<{col2 - 5}}{co} "
                        f"{'Battery Count':<{col3}}: {dev.get('batCount') or 'Unknown'}"
                    )
                CONSOLE.warning(
                    f"Further details for device type {str(devtype).capitalize()} are not supported"
                )
            # print optional device energy details
            if self.energy_stats and (energy := dev.get("energy_details")):
                today: dict = energy.get("today") or {}
                yesterday: dict = energy.get("last_period") or {}
                unit = "kWh"
                CONSOLE.info("-" * 80)
                CONSOLE.info(
                    f"{'Today':<{col1}}: {today.get('date', '----------'):<{col2}} "
                    f"{'Yesterday':<{col3}}: {yesterday.get('date', '----------')!s}"
                )
                if value := today.get("solar_production"):
                    CONSOLE.info(
                        f"{'Solar Yield':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                        f"{'Solar Yield':<{col3}}: {yesterday.get('solar_production') or '-.--':>6} {unit}"
                    )
                if value := today.get("ac_consumed"):
                    CONSOLE.info(
                        f"{'Consumed AC/DC':<{col1}}: {value or '-.--':>6} / {today.get('dc_consumed') or '-.--':>5} {unit:<{col2 - 15}} "
                        f"{'Consumed AC/DC':<{col3}}: {yesterday.get('ac_consumed') or '-.--':>6} / {yesterday.get('dc_consumed') or '-.--':>5} {unit}"
                    )
                if value := today.get("ac_charged"):
                    CONSOLE.info(
                        f"{'Charged AC/DC':<{col1}}: {value or '-.--':>6} / {today.get('dc_charged') or '-.--':>5} {unit:<{col2 - 15}} "
                        f"{'Charged AC/DC':<{col3}}: {yesterday.get('ac_charged') or '-.--':>6} / {yesterday.get('dc_charged') or '-.--':>5} {unit}"
                    )
                if value := today.get("import_energy"):
                    CONSOLE.info(
                        f"{'Import Energy':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                        f"{'Import Energy':<{col3}}: {yesterday.get('import_energy') or '-.--':>6} {unit}"
                    )
                if value := today.get("export_energy"):
                    CONSOLE.info(
                        f"{'Export Energy':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                        f"{'Export Energy':<{col3}}: {yesterday.get('export_energy') or '-.--':>6} {unit}"
                    )
        # print optional user vehicles
        if self.showVehicles and (vehicles := self.api.account.get("vehicles") or {}):
            CONSOLE.info("=" * 80)
            CONSOLE.info(
                f"{Color.BLUE}Electric vehicle details for user '{self.api.account.get('nickname') or 'Unknown'}':{co}"
            )
            keys = set(vehicles.keys())
            for vehicleid, vehicle in vehicles.items():
                CONSOLE.info(
                    f"{'EV Name':<{col1}}: {Color.BLUE}{vehicle.get('vehicle_name', 'Unknown')}{co}  (Vehicle ID: {vehicleid})"
                )
                ev = SolixVehicle(vehicle=vehicle)
                CONSOLE.info(
                    f"{'EV Brand':<{col1}}: {ev.brand or 'Unknown':<{col2}} "
                    f"{'EV model':<{col3}}: {ev.model or 'Unknown'}"
                )
                CONSOLE.info(
                    f"{'Consumption':<{col1}}: {(round(ev.energy_consumption_per_100km, 1) if ev.energy_consumption_per_100km else '--.-')!s:>4} {'kWh / 100 km':<{col2 - 5}} "
                    f"{'EV Year':<{col3}}: {(ev.productive_year or '----')!s}"
                )
                CONSOLE.info(
                    f"{'Charge Limit':<{col1}}: {(round(ev.ac_max_charging_power, 1) if ev.ac_max_charging_power else '--.-')!s:>4} {'kW':<{col2 - 5}} "
                    f"{'Capacity':<{col3}}: {(round(ev.battery_capacity, 1) if ev.battery_capacity else '--.-')!s:>5} kWh"
                )
                CONSOLE.info(
                    f"{'Is Charging':<{col1}}: {('YES' if vehicle.get('is_smart_charging') else 'NO'):<{col2}} "
                    f"{'Is Default EV':<{col3}}: {('YES' if vehicle.get('is_default_vehicle') else 'NO')}"
                )
                keys.discard(vehicleid)
                if keys:
                    CONSOLE.info("-" * 80)
        # print optional site energy details
        if self.energy_stats and not self.device_filter:
            for site_id, site in [
                (s, d)
                for s, d in self.api.sites.items()
                if (not self.site_selected or s == self.site_selected)
            ]:
                details = site.get("site_details") or {}
                customized = site.get("customized") or {}
                price = "--.--"
                CONSOLE.info("=" * 80)
                CONSOLE.info(
                    f"{Color.CYAN}Energy details for System {(site.get('site_info') or {}).get('site_name', 'Unknown')} (Site ID: {site_id}):{co}"
                )
                if len(totals := site.get("statistics") or []) >= 3:
                    CONSOLE.info(
                        f"{'Total Produced':<{col1}}: {totals[0].get('total', '----.--'):>7} {str(totals[0].get('unit', '')).upper():<{col2 - 9}}  "
                        f"{'Carbon Saved':<{col3}}: {totals[1].get('total', '---.--'):>6} {str(totals[1].get('unit', '')).upper()}"
                    )
                    if co2 := details.get("co2_ranking") or {}:
                        CONSOLE.info(
                            f"{'CO2 Ranking':<{col1}}: {co2.get('ranking') or '----':>6} {'(' + str(co2.get('tree') or '--.-') + ' Trees)':<{col2 - 8}}  "
                            f"{'Message':<{col3}}: {co2.get('content')}"
                        )
                    price = (
                        f"{float(price):.2f}"
                        if (price := str(details.get("price")))
                        .replace("-", "", 1)
                        .replace(".", "", 1)
                        .isdigit()
                        else "--.--"
                    )
                    unit = details.get("site_price_unit") or ""
                    CONSOLE.info(
                        f"{'Max Savings':<{col1}}: {totals[2].get('total', '----.--'):>7} {totals[2].get('unit', ''):<{col2 - 9}}  "
                        f"{'Price kWh':<{col3}}: {price:>6} {unit} (Fix)"
                    )
                if (ai_profits := site.get("aiems_profit")) and (
                    unit := ai_profits.get("unit") or ""
                ):
                    CONSOLE.info(
                        f"{'AI Savings':<{col1}}: {ai_profits.get('aiems_profit_total', '---.--'):>6} {unit:<{col2 - 8}}  "
                        f"{'AI Advantage':<{col3}}: {ai_profits.get('aiems_self_use_diff', '---.--'):>6} {unit} ({ai_profits.get('percentage', '---.--')} %)"
                    )
                price_type = details.get("price_type") or ""
                dynamic = (
                    details.get("dynamic_price")
                    or customized.get("dynamic_price")
                    or {}
                )
                dyn_details = details.get("dynamic_price_details") or {}
                provider = SolixPriceProvider(provider=dynamic)
                if price_type or dynamic:
                    dyn_price = None
                    dyn_unit = None
                    if price_type == SolixPriceTypes.DYNAMIC.value or dynamic:
                        dyn_price = (
                            f"{float(price):.2f}"
                            if (price := dyn_details.get("dynamic_price_total") or "")
                            .replace("-", "", 1)
                            .replace(".", "", 1)
                            .isdigit()
                            else "--.--"
                        )
                        dyn_unit = dyn_details.get("spot_price_unit") or ""
                    elif price_type == SolixPriceTypes.USE_TIME.value and (
                        dev := self.api.devices.get(
                            (
                                next(
                                    iter(
                                        (site.get("solarbank_info") or {}).get(
                                            "solarbank_list"
                                        )
                                        or [{}]
                                    ),
                                    {},
                                )
                            ).get("device_sn")
                            or ""
                        )
                    ):
                        dyn_price = (
                            f"{float(price):.2f}"
                            if (price := dev.get("preset_tariff_price") or "")
                            .replace("-", "", 1)
                            .replace(".", "", 1)
                            .isdigit()
                            else "---.--"
                        )
                        dyn_unit = dev.get("preset_tariff_currency")
                    CONSOLE.info(
                        f"{'Active Price':<{col1}}: {dyn_price or price:>6} {(dyn_unit or unit) + ' (' + (price_type.capitalize() or '------') + ')':<{col2 - 7}} "
                        f"{'Price Provider':<{col3}}: {provider!s}"
                    )
                    if (spot := dyn_details.get("spot_price_mwh")) is not None:
                        spot = (
                            f"{float(price):.2f}"
                            if (price := spot)
                            .replace("-", "", 1)
                            .replace(".", "", 1)
                            .isdigit()
                            else "---.--"
                        )
                        today = (
                            f"{float(price):.2f}"
                            if (
                                price := dyn_details.get("spot_price_mwh_avg_today")
                                or ""
                            )
                            .replace("-", "", 1)
                            .replace(".", "", 1)
                            .isdigit()
                            else "---.--"
                        )
                        tomorrow = (
                            f"{float(price):.2f}"
                            if (
                                price := dyn_details.get("spot_price_mwh_avg_tomorrow")
                                or ""
                            )
                            .replace("-", "", 1)
                            .replace(".", "", 1)
                            .isdigit()
                            else "---.--"
                        )
                        unit = dyn_details.get("spot_price_unit") or ""
                        time = str(dyn_details.get("spot_price_time") or "")[-5:]
                        CONSOLE.info(
                            f"{'Spot Price':<{col1}}: {spot:>6} {unit + '/MWh (' + (time or '--:--') + ')':<{col2 - 7}} "
                            f"{'Avg today/tomor':<{col3}}: {today:>6} / {tomorrow:>6} {unit + '/MWh'}"
                        )

                        CONSOLE.info(
                            f"{'Price Fee':<{col1}}: {dyn_details.get('dynamic_price_fee') or '-.----':>8} {unit:<{col2 - 9}} "
                            f"{'Price VAT':<{col3}}: {dyn_details.get('dynamic_price_vat') or '--.--':>6} %"
                        )
                        CONSOLE.info(
                            f"{'Poll Time':<{col1}}: {dyn_details.get('dynamic_price_poll_time') or '':<{col2}} "
                            f"{'Calc Time':<{col3}}: {dyn_details.get('dynamic_price_calc_time') or ''}"
                        )
                if energy := site.get("energy_details") or {}:
                    today: dict = energy.get("today") or {}
                    yesterday: dict = energy.get("last_period") or {}
                    forecast: dict = energy.get("pv_forecast_details") or {}
                    dev_energies = {
                        f"{'..' + sn[-12:]}": d.get("energy_details")
                        for sn, d in self.api.devices.items()
                        if d.get("site_id") == site_id and d.get("energy_details")
                    }
                    unit = "kWh"
                    if value := forecast.get("forecast_24h"):
                        CONSOLE.info(
                            f"{'PV Trend 24h':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Local Time':<{col3}}: {forecast.get('local_time') or ''}"
                        )
                        u = (forecast.get("trend_unit") or "").capitalize()
                        thishour = forecast.get("trend_this_hour") or ""
                        if "k" not in u.lower():
                            thishour = (
                                f"{float(thishour):.0f}"
                                if str(thishour)
                                .replace(".", "", 1)
                                .replace("-", "", 1)
                                .isdigit()
                                else ""
                            )
                        nexthour = forecast.get("trend_next_hour") or ""
                        if "k" not in u.lower():
                            nexthour = (
                                f"{float(nexthour):.0f}"
                                if str(nexthour)
                                .replace(".", "", 1)
                                .replace("-", "", 1)
                                .isdigit()
                                else ""
                            )
                        CONSOLE.info(
                            f"{'PV This/Next h':<{col1}}: {thishour or '-----':>6} / {nexthour or '-----':>5} {u:<{col2 - 15}} "
                            f"{'Trend Poll Time':<{col3}}: {forecast.get('poll_time') or ''}  {'(' + str(forecast.get('time_this_hour') or '--:--')[-5:] + ')'}"
                        )
                        CONSOLE.info(
                            f"{'PV Trend Today':<{col1}}: {forecast.get('forecast_today') or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'PV Trend Tomor.':<{col3}}: {forecast.get('forecast_tomorrow') or '-.--':>6} {unit}"
                        )
                        CONSOLE.info(
                            f"{'Produced Today':<{col1}}: {forecast.get('produced_today') or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Remain Today':<{col3}}: {forecast.get('remaining_today') or '-.--':>6} {unit}"
                        )
                    CONSOLE.info("-" * 80)
                    CONSOLE.info(
                        f"{'Today':<{col1}}: {today.get('date', '----------'):<{col2}} "
                        f"{'Yesterday':<{col3}}: {yesterday.get('date', '----------')!s}"
                    )
                    if m1 := c and mqtt.get("pv_yield_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("solar_production") or m1:
                        CONSOLE.info(
                            f"{'Solar Energy':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Solar Energy':<{col3}}: {yesterday.get('solar_production') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("solar_production"):
                                y = (item.get("last_period") or {}).get(
                                    "solar_production"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("solar_production_pv1"):
                        CONSOLE.info(
                            f"{'Solar Ch 1/2':<{col1}}: {value or '-.--':>6} / {today.get('solar_production_pv2') or '-.--':>5} {unit:<{col2 - 15}} "
                            f"{'Solar Ch 1/2':<{col3}}: {yesterday.get('solar_production_pv1') or '-.--':>6} / {yesterday.get('solar_production_pv2') or '-.--':>5} {unit}"
                        )
                    if value := today.get("solar_production_pv3"):
                        CONSOLE.info(
                            f"{'Solar Ch 3/4':<{col1}}: {value or '-.--':>6} / {today.get('solar_production_pv4') or '-.--':>5} {unit:<{col2 - 15}} "
                            f"{'Solar Ch 3/4':<{col3}}: {yesterday.get('solar_production_pv3') or '-.--':>6} / {yesterday.get('solar_production_pv4') or '-.--':>5} {unit}"
                        )
                    if value := today.get("solar_production_microinverter"):
                        CONSOLE.info(
                            f"{'Solar Ch AC':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Solar Ch AC':<{col3}}: {yesterday.get('solar_production_microinverter') or '-.--':>6} {unit}"
                        )
                    if m1 := c and mqtt.get("charged_energy_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("battery_charge") or m1:
                        CONSOLE.info(
                            f"{'Charged':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Charged':<{col3}}: {yesterday.get('battery_charge') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("battery_charge"):
                                y = (item.get("last_period") or {}).get(
                                    "battery_charge"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("pv_charge_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("solar_to_battery") or m1:
                        CONSOLE.info(
                            f"{'Charged Solar':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Charged Solar':<{col3}}: {yesterday.get('solar_to_battery') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("solar_to_battery"):
                                y = (item.get("last_period") or {}).get(
                                    "solar_to_battery"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("grid_charged_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("grid_to_battery") or m1:
                        CONSOLE.info(
                            f"{'Charged Grid':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Charged Grid':<{col3}}: {yesterday.get('grid_to_battery') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("grid_to_battery"):
                                y = (item.get("last_period") or {}).get(
                                    "grid_to_battery"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("generator_to_battery"):
                        CONSOLE.info(
                            f"{'Chrg. Generator':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Chrg. Generator':<{col3}}: {yesterday.get('generator_to_battery') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get(
                                "generator_to_battery"
                            ):
                                y = (item.get("last_period") or {}).get(
                                    "generator_to_battery"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("grid_discharged_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("battery_to_grid") or m1:
                        CONSOLE.info(
                            f"{'Discharged Grid':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Discharged Grid':<{col3}}: {yesterday.get('battery_to_grid') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("grid_to_battery"):
                                y = (item.get("last_period") or {}).get(
                                    "grid_to_battery"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("3rd_party_pv_to_bat"):
                        CONSOLE.info(
                            f"{'Charged Ext PV':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Charged Ext PV':<{col3}}: {yesterday.get('3rd_party_pv_to_bat') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get(
                                "3rd_party_pv_to_bat"
                            ):
                                y = (item.get("last_period") or {}).get(
                                    "3rd_party_pv_to_bat"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("discharged_energy_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("battery_discharge") or m1:
                        CONSOLE.info(
                            f"{'Discharged':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Discharged':<{col3}}: {yesterday.get('battery_discharge') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("battery_discharge"):
                                y = (item.get("last_period") or {}).get(
                                    "battery_discharge"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("home_consumption_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("home_usage") or m1:
                        CONSOLE.info(
                            f"{'House Usage':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'House Usage':<{col3}}: {yesterday.get('home_usage') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("home_usage"):
                                y = (item.get("last_period") or {}).get("home_usage")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("pv_consumption_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("solar_to_home") or m1:
                        CONSOLE.info(
                            f"{'Solar Usage':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Solar Usage':<{col3}}: {yesterday.get('solar_to_home') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("solar_to_home"):
                                y = (item.get("last_period") or {}).get("solar_to_home")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("3rd_party_pv_to_home"):
                        CONSOLE.info(
                            f"{'Ext PV Usage':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Ext PV Usage':<{col3}}: {yesterday.get('3rd_party_pv_to_home') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get(
                                "3rd_party_pv_to_home"
                            ):
                                y = (item.get("last_period") or {}).get(
                                    "3rd_party_pv_to_home"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("battery_consumption_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("battery_to_home") or m1:
                        CONSOLE.info(
                            f"{'Battery Usage':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Battery Usage':<{col3}}: {yesterday.get('battery_to_home') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("battery_to_home"):
                                y = (item.get("last_period") or {}).get(
                                    "battery_to_home"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("ev_charge"):
                        CONSOLE.info(
                            f"{'EV Charge Usage':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'EV Charge Usage':<{col3}}: {yesterday.get('ev_charge') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("ev_charge"):
                                y = (item.get("last_period") or {}).get("ev_charge")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("generator_to_home"):
                        CONSOLE.info(
                            f"{'Generator Usage':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Generator Usage':<{col3}}: {yesterday.get('generator_to_home') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("generator_to_home"):
                                y = (item.get("last_period") or {}).get(
                                    "generator_to_home"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("grid_consumption_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("grid_to_home") or m1:
                        CONSOLE.info(
                            f"{'Grid Usage':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Grid Usage':<{col3}}: {yesterday.get('grid_to_home') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("grid_to_home"):
                                y = (item.get("last_period") or {}).get("grid_to_home")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("other_load_total"):
                        CONSOLE.info(
                            f"{'Other Load':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Other Load':<{col3}}: {yesterday.get('other_load_total') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("other_load_total"):
                                y = (item.get("last_period") or {}).get(
                                    "other_load_total"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("grid_import_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("grid_import") or m1:
                        CONSOLE.info(
                            f"{'Grid Import':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Grid Import':<{col3}}: {yesterday.get('grid_import') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("grid_import"):
                                y = (item.get("last_period") or {}).get("grid_import")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("grid_export_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("grid_export") or m1:
                        CONSOLE.info(
                            f"{'Grid Export':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Grid Export':<{col3}}: {yesterday.get('grid_export') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("grid_export"):
                                y = (item.get("last_period") or {}).get("grid_export")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("pv_export_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("solar_to_grid") or m1:
                        CONSOLE.info(
                            f"{'Solar Export':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Solar Export':<{col3}}: {yesterday.get('solar_to_grid') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get("solar_to_grid"):
                                y = (item.get("last_period") or {}).get("solar_to_grid")
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if value := today.get("3rd_party_pv_to_grid"):
                        CONSOLE.info(
                            f"{'Ext PV Export':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Ext PV Export':<{col3}}: {yesterday.get('3rd_party_pv_to_grid') or '-.--':>6} {unit}"
                        )
                        for key, item in dev_energies.items():
                            if t := (item.get("today") or {}).get(
                                "3rd_party_pv_to_grid"
                            ):
                                y = (item.get("last_period") or {}).get(
                                    "3rd_party_pv_to_grid"
                                )
                                CONSOLE.info(
                                    f"{'-' + key:<{col1}}: {t or '-.--':>6} {unit:<{col2 - 7}} "
                                    f"{'-' + key:<{col3}}: {y or '-.--':>6} {unit}"
                                )
                    if m1 := c and mqtt.get("generator_energy_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("generator_energy") or m1:
                        CONSOLE.info(
                            f"{'Generator Prod':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Generator Prod':<{col3}}: {yesterday.get('generator_energy') or '-.--':>6} {unit}"
                        )
                    if m1 := c and mqtt.get("generator_charged_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("generator_to_battery") or m1:
                        CONSOLE.info(
                            f"{'Generator Batt':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Generator Batt':<{col3}}: {yesterday.get('generator_to_battery') or '-.--':>6} {unit}"
                        )
                    if m1 := c and mqtt.get("generator_consumed_today", ""):
                        m1 = f"{float(m1):.2f}"
                    if value := today.get("generator_to_home") or m1:
                        CONSOLE.info(
                            f"{'Generator Home':<{col1}}: {m1 and c}{m1 or value or '-.--':>6} {unit:<{col2 - 7}}{co} "
                            f"{'Generator Home':<{col3}}: {yesterday.get('generator_to_home') or '-.--':>6} {unit}"
                        )
                    if value := today.get("ac_socket"):
                        CONSOLE.info(
                            f"{'AC Socket':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'AC Socket':<{col3}}: {yesterday.get('ac_socket') or '-.--':>6} {unit}"
                        )
                    if value := today.get("smartplugs_total"):
                        CONSOLE.info(
                            f"{'Smartplugs':<{col1}}: {value or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'Smartplugs':<{col3}}: {yesterday.get('smartplugs_total') or '-.--':>6} {unit}"
                        )
                    for idx, plug_t in enumerate(today.get("smartplug_list") or []):
                        plug_y = (yesterday.get("smartplug_list") or [])[idx]
                        CONSOLE.info(
                            f"{'-' + plug_t.get('alias', 'Plug ' + str(idx + 1)):<{col1}}: {plug_t.get('energy') or '-.--':>6} {unit:<{col2 - 7}} "
                            f"{'-' + plug_y.get('alias', 'Plug ' + str(idx + 1)):<{col3}}: {plug_y.get('energy') or '-.--':>6} {unit}"
                        )
                    if value := today.get("solar_percentage"):
                        CONSOLE.info(
                            f"{'Sol/Bat/Gri %':<{col1}}: {float(value or '0') * 100:>3.0f}/{float(today.get('battery_percentage') or '0') * 100:>3.0f}/{float(today.get('other_percentage') or '0') * 100:>3.0f} {'%':<{col2 - 12}} "
                            f"{'Sol/Bat/Gri %':<{col3}}: {float(yesterday.get('solar_percentage') or '0') * 100:>3.0f}/{float(yesterday.get('battery_percentage') or '0') * 100:>3.0f}/{float(yesterday.get('other_percentage') or '0') * 100:>3.0f} %"
                        )
        CONSOLE.info("=" * 80)
        # Print MQTT stats if session active
        if self.api.mqttsession:
            if self.use_file:
                if self.folderdict.get("steps") is None:
                    CONSOLE.info(
                        f"Active MQTT speed: {Color.CYAN}{self.folderdict.get('speed', 1):.2f}{co}, Message cycle duration: {Color.CYAN}"
                        f"{self.folderdict.get('duration', 0) / self.folderdict.get('speed', 1):.0f} sec ({self.folderdict.get('progress', 0):6.2f} %){Color.OFF}, "
                        f"Timestamp cycle: {Color.CYAN}{self.folderdict.get('ts_index', 0) + 1:3d} / {self.folderdict.get('timestamps', 0):3d}{Color.OFF}, "
                        f"Timestamp: {Color.CYAN}{convert_isotimestamp(self.folderdict.get('timestamp', 0))}{Color.OFF}"
                    )
                else:
                    CONSOLE.info(
                        f"MQTT step mode: {Color.YELLOW}{self.folderdict.get('progress', 0):6.2f} %{Color.OFF}, "
                        f"Timestamp cycle: {Color.YELLOW}{self.folderdict.get('ts_index', 0) + 1:3d} / {self.folderdict.get('timestamps', 0):3d}{Color.OFF}, "
                        f"Timestamp: {Color.YELLOW}{convert_isotimestamp(self.folderdict.get('timestamp', 0))}{Color.OFF}"
                    )
            else:
                trigger_sec = (
                    int((self.triggered - datetime.now()).total_seconds())
                    if self.triggered
                    else None
                )
                CONSOLE.info(
                    f"Active MQTT topics: {Color.GREEN}{str(self.api.mqttsession.subscriptions or ' None ')[1:-1]}{co}"
                )
                CONSOLE.info(
                    f"Realtime Triggered: {Color.GREEN + str(trigger_sec) + ' sec' if self.triggered is not None else Color.RED + 'OFF'}{co}, "
                    f"Devices: {Color.CYAN + str(self.api.mqttsession.triggered_devices or ' None ')[1:-1]}{co}"
                )
            CONSOLE.info(f"MQTT {self.api.mqttsession.mqtt_stats!s}")
        # clear any delayed refresh and print key options
        self.delayed_sn_refresh.clear()
        self.get_menu_options()

    async def async_inupt(self, prompt: str) -> str:
        """Get interruptable intput without blocking the event loop."""
        result = None
        self.input_task = self.loop.create_task(asyncio.to_thread(input, prompt))
        await self.input_task
        result = self.input_task.result()
        self.input_task = None
        return result

    async def main(self) -> None:  # noqa: C901
        """Run Main routine to start the monitor in a loop."""
        # pylint: disable=logging-fstring-interpolation
        # get running loop to run blocking code
        self.loop = asyncio.get_running_loop()
        CONSOLE.info("Anker Solix Monitor:")
        # get list of possible example and export folders to test the monitor against
        exampleslist: list = self.get_subfolders(
            Path(__file__).parent / "examples"
        ) + self.get_subfolders(Path(__file__).parent / "exports")
        # interval count for details refresh
        details_refresh: int = 10
        if self.interactive:
            if exampleslist:
                exampleslist.sort()
                CONSOLE.info("\nSelect the input source for the monitor:")
                CONSOLE.info(f"({Color.CYAN}0{Color.OFF}) Real time from Anker cloud")
                for idx, filename in enumerate(exampleslist, start=1):
                    CONSOLE.info(f"({Color.YELLOW}{idx}{Color.OFF}) {filename}")
                CONSOLE.info(f"({Color.RED}Q{Color.OFF}) Quit")
            selection = await self.async_inupt(
                f"Input Source number {Color.CYAN}0{Color.YELLOW}-{len(exampleslist)}{Color.OFF}) or [{Color.RED}Q{Color.OFF}]uit: ",
            )
            if (
                selection is None
                or selection.upper() in ["Q", "QUIT"]
                or not selection.isdigit()
                or int(selection) < 0
                or int(selection) > len(exampleslist)
            ):
                return False
            if (folderselection := int(selection)) == 0:
                self.use_file = False
            else:
                self.use_file = True
                self.folderdict["folder"] = exampleslist[folderselection - 1]
        else:
            self.use_file = False
        try:
            async with ClientSession() as websession:
                user = "" if self.use_file else common.user()
                if not self.use_file:
                    CONSOLE.info("Trying Api authentication for user %s...", user)

                # Create a logger for the API with appropriate level
                if self.debug_http:
                    api_logger = CONSOLE
                else:
                    # Create a logger that suppresses DEBUG messages
                    api_logger = logging.getLogger(f"{__name__}.api")
                    api_logger.setLevel(logging.INFO)
                    # Add the same handler as CONSOLE but with INFO level
                    handler = logging.StreamHandler()
                    handler.setLevel(logging.INFO)
                    handler.setFormatter(logging.Formatter("%(message)s"))
                    api_logger.addHandler(handler)
                    api_logger.propagate = False

                self.api = AnkerSolixApi(
                    user,
                    "" if self.use_file else common.password(),
                    "" if self.use_file else common.country(),
                    websession,
                    api_logger,
                )
                if self.use_file:
                    # set the correct test folder for Api
                    self.api.testDir(self.folderdict.get("folder"))
                elif await self.api.async_authenticate():
                    CONSOLE.info(
                        f"Anker Cloud authentication: {Color.GREEN}OK{Color.OFF}"
                    )
                else:
                    # Login validation will be done during first API call
                    CONSOLE.info(
                        f"Anker Cloud authentication: {Color.CYAN}CACHED{Color.OFF}"
                    )

                if self.interactive:
                    while True:
                        resp = await self.async_inupt(
                            f"How many seconds refresh interval should be used? ({Color.YELLOW}5-600{Color.OFF}, default: {Color.CYAN}30{Color.OFF}): ",
                        )
                        if not resp:
                            self.refresh_interval = 30
                            break
                        if resp.isdigit() and 5 <= int(resp) <= 600:
                            self.refresh_interval = int(resp)
                            break

                    # ask for including energy details
                    while True:
                        resp = await self.async_inupt(
                            f"Do you want to include daily site energy statistics? ([{Color.YELLOW}Y{Color.OFF}]es / [{Color.CYAN}N{Color.OFF}]o = default): ",
                        )
                        if not resp or resp.upper() in ["N", "NO"]:
                            break
                        if resp.upper() in ["Y", "YES"]:
                            self.energy_stats = True
                            break

                # Run loop to update Solarbank parameters
                self.next_refr = datetime.now().astimezone()
                self.next_dev_refr = 0
                site_names: list | None = None
                startup: bool = True
                deferred: bool = False
                mqtt_task: asyncio.Task | None = None
                while True:
                    now = datetime.now().astimezone()
                    if self.next_refr <= now:
                        # Ask whether monitor should be limited to selected site ID
                        if not site_names:
                            CONSOLE.info("Getting site list...")
                            sites = (
                                await self.api.get_site_list(fromFile=self.use_file)
                            ).get("site_list") or []
                            site_names = ["All"] + [
                                (
                                    ", ".join(
                                        [
                                            str(s.get("site_id")),
                                            str(s.get("site_name")),
                                            f"Type: {((t := s.get('power_site_type')) or 'unknown')!s} ({getattr(SolixSiteType, 't_' + str(t), 'unknown')})",
                                        ]
                                    )
                                )
                                for s in sites
                            ]
                            if self.interactive and len(site_names) > 2:
                                CONSOLE.info("Select which Site to be monitored:")
                                for idx, sitename in enumerate(site_names):
                                    CONSOLE.info(
                                        f"({Color.YELLOW}{idx}{Color.OFF}) {sitename}"
                                    )
                                selection = await self.async_inupt(
                                    f"Enter site number ({Color.YELLOW}0-{len(site_names) - 1}{Color.OFF}) or nothing for {Color.CYAN}All{Color.OFF}: ",
                                )
                                if (
                                    selection
                                    and selection.isdigit()
                                    and 1 <= int(selection) < len(site_names)
                                ):
                                    self.site_selected = site_names[
                                        int(selection)
                                    ].split(",", maxsplit=1)[0]
                        if not (self.use_file or site_names):
                            # ask which endpoint limit should be applied or use command line arg
                            if self.interactive:
                                selection = await self.async_inupt(
                                    f"Enter Api endpoint limit for request throttling ({Color.YELLOW}1-50, 0 = disabled{Color.OFF}) "
                                    f"[Default: {Color.CYAN}{self.api.apisession.endpointLimit()}{Color.OFF}]: ",
                                )
                                if (
                                    selection
                                    and selection.isdigit()
                                    and 0 <= int(selection) <= 50
                                ):
                                    self.api.apisession.endpointLimit(int(selection))
                            else:
                                # Set endpoint limit from command line argument
                                self.api.apisession.endpointLimit(self.endpoint_limit)

                        CONSOLE.info("\nRunning site refresh...")
                        await self.api.update_sites(
                            fromFile=self.use_file, siteId=self.site_selected
                        )
                        self.next_dev_refr -= 1
                        if not self.use_file and self.energy_stats and deferred:
                            CONSOLE.info("Running energy details refresh...")
                            await self.api.update_device_energy(fromFile=self.use_file)
                            deferred = False
                        self.next_refr = datetime.now().astimezone() + timedelta(
                            seconds=self.refresh_interval
                        )
                    if self.next_dev_refr < 0:
                        CONSOLE.info(
                            "Running device and site details refresh%s...",
                            ", excluding " + str({SolixDeviceType.VEHICLE.value})
                            if self.site_selected or not self.showVehicles
                            else "",
                        )
                        # skip Vehicle data if dedicated site selected or vehicles disabled
                        await self.api.update_device_details(
                            fromFile=self.use_file,
                            exclude={SolixDeviceType.VEHICLE.value}
                            if self.site_selected or not self.showVehicles
                            else None,
                        )
                        await self.api.update_site_details(fromFile=self.use_file)
                        # run also energy refresh if requested
                        if self.energy_stats:
                            if startup and not self.use_file:
                                CONSOLE.info(
                                    "Deferring initial energy details refresh..."
                                )
                                startup = False
                                deferred = True
                            else:
                                CONSOLE.info("Running energy details refresh...")
                                await self.api.update_device_energy(
                                    fromFile=self.use_file
                                )
                                startup = False
                        self.next_refr = datetime.now().astimezone() + timedelta(
                            seconds=self.refresh_interval
                        )
                        self.next_dev_refr = details_refresh

                        # Auto-start MQTT session if enabled via command line
                        if (
                            self.enable_mqtt
                            and not self.api.mqttsession
                            and not self.use_file
                        ):
                            CONSOLE.info("Auto-starting MQTT session...")
                            if mqttsession := await self.api.startMqttSession(
                                fromFile=self.use_file
                            ):
                                # generate actual MQTT devices and track them in class
                                self.generate_mqtt_devices()
                                devs = [
                                    dev
                                    for dev in self.api.devices.values()
                                    if dev.get("mqtt_supported")
                                ]
                                if mqttsession.is_connected():
                                    CONSOLE.info(
                                        f"{Color.GREEN}MQTT session connected{Color.OFF}, subscribing eligible devices..."
                                    )
                                    for dev in devs:
                                        # subscribe device
                                        topic = f"{mqttsession.get_topic_prefix(deviceDict=dev)}#"
                                        if mqtterror := mqttsession.subscribe(topic):
                                            CONSOLE.info(
                                                f"{Color.RED}Failed subscription for topic: {topic} ({mqtterror!s}){Color.OFF}"
                                            )
                                        await asyncio.sleep(0.1)
                                    # set the value print as callback for mqtt value refreshes
                                    self.api.mqtt_update_callback(
                                        func=self.print_device_mqtt
                                    )
                                    # Auto-trigger realtime if enabled via command line
                                    if self.enable_realtime and self.mqtt_devices:
                                        CONSOLE.info(
                                            f"{Color.CYAN}Auto-triggering real time MQTT data for {self.rt_timeout} seconds... "
                                        )
                                        for mdev in self.mqtt_devices.values():
                                            if await mdev.realtime_trigger(
                                                timeout=self.rt_timeout
                                            ):
                                                mqttsession.triggered_devices.add(
                                                    mdev.sn
                                                )
                                            else:
                                                mqttsession.triggered_devices.discard(
                                                    mdev.sn
                                                )
                                        if mqttsession.triggered_devices:
                                            self.triggered = datetime.now() + timedelta(
                                                seconds=self.rt_timeout
                                            )
                                    if not devs:
                                        CONSOLE.info(
                                            f"{Color.YELLOW}No eligible MQTT devices found!{Color.OFF}"
                                        )
                                else:
                                    CONSOLE.info(
                                        f"{Color.YELLOW}MQTT client not fully connected yet, skipping subscription and real-time trigger{Color.OFF}"
                                    )
                            else:
                                CONSOLE.info(
                                    f"{Color.RED}Failed to start MQTT session!{Color.OFF}"
                                )
                        # Generate device list for output filter toggle
                        if not self.device_names:
                            self.device_names = ["All"] + [
                                (
                                    ", ".join(
                                        [
                                            str(d.get("device_sn")),
                                            str(d.get("name")),
                                            f"Type: {d.get('device_pn')} ({d.get('type') or 'unknown'})",
                                            f"System: {d.get('site_id')}",
                                        ]
                                    )
                                )
                                for d in self.api.devices.values()
                                if (
                                    not self.site_selected
                                    or d.get("site_id") == self.site_selected
                                )
                            ]
                        # Ask if output should be filtered to certain device
                        if (
                            self.interactive
                            and self.device_filter is None
                            and len(self.device_names) > 2
                        ):
                            self.pause_output = True
                            CONSOLE.info(
                                "Select which device should be filtered in output:"
                            )
                            for idx, devicename in enumerate(self.device_names):
                                CONSOLE.info(
                                    f"({Color.YELLOW}{idx}{Color.OFF}) {devicename}"
                                )
                            selection = await self.async_inupt(
                                f"Enter device number ({Color.YELLOW}0-{len(self.device_names) - 1}{Color.OFF}) or nothing for {Color.CYAN}All{Color.OFF}: ",
                            )
                            if (
                                selection
                                and selection.isdigit()
                                and 1 <= int(selection) < len(self.device_names)
                            ):
                                self.device_filter = self.device_names[
                                    int(selection)
                                ].split(",", maxsplit=1)[0]
                            else:
                                self.device_filter = ""
                            self.pause_output = False

                    if self.showMqttDevice:
                        self.print_device_mqtt(deviceSn=None)
                    else:
                        common.clearscreen()
                        # print the data with MQTT mixin if MQTT session is active
                        self.print_api_data(mqtt_mixin=bool(self.api.mqttsession))
                    CONSOLE.info("Api Requests: %s", self.api.request_count)
                    CONSOLE.log(
                        logging.INFO if self.showApiCalls else logging.DEBUG,
                        self.api.request_count.get_details(last_hour=True),
                    )
                    try:
                        # start task to print wait progress
                        wait_task = self.loop.create_task(
                            self.print_wait_progress(seconds=self.refresh_interval)
                        )
                        # key press loop
                        while True:
                            try:
                                if wait_task.done():
                                    break
                                break_refresh = False
                                # Check if realtime trigger is timed out
                                if self.triggered and self.triggered <= datetime.now():
                                    self.triggered = None
                                    if self.api.mqttsession:
                                        self.api.mqttsession.triggered_devices = set()
                                # Check if a key was pressed and handle interrupts for loop
                                try:
                                    k = await self.loop.run_in_executor(
                                        None, common.getkey
                                    )
                                except asyncio.CancelledError:
                                    # Handle gracefully
                                    CONSOLE.warning(
                                        f"\n{Color.RED}[Input Cancelled]{Color.OFF}"
                                    )
                                    raise
                                if k:
                                    k = k.lower()
                                    if k == "k":
                                        # print key menu
                                        self.pause_output = True
                                        self.get_menu_options(details=True)
                                        self.pause_output = False
                                        break
                                    if (
                                        k in ["o", "p", "n"]
                                        and self.use_file
                                        and exampleslist
                                    ):
                                        selection = None
                                        if k == "o":
                                            # query other folder
                                            self.pause_output = True
                                            CONSOLE.info(
                                                "Select the input source for the monitor:"
                                            )
                                            for idx, filename in enumerate(
                                                exampleslist, start=1
                                            ):
                                                CONSOLE.info(
                                                    f"({Color.YELLOW}{idx}{Color.OFF}) {filename}"
                                                )
                                            CONSOLE.info(
                                                f"({Color.RED}C{Color.OFF}) Cancel"
                                            )
                                            while True:
                                                selection = await self.async_inupt(
                                                    f"Enter source file number ({Color.YELLOW}1-{len(exampleslist)}{Color.OFF}) or [{Color.RED}C{Color.OFF}]ancel: ",
                                                )
                                                if (
                                                    not selection
                                                    or selection.upper()
                                                    in [
                                                        "C",
                                                        "CANCEL",
                                                        "",
                                                    ]
                                                ):
                                                    selection = None
                                                    self.pause_output = False
                                                    break
                                                if selection.isdigit() and 1 <= int(
                                                    selection
                                                ) <= len(exampleslist):
                                                    self.pause_output = False
                                                    break
                                        elif k == "n":
                                            # next folder
                                            selection = (
                                                (folderselection + 1)
                                                if folderselection < len(exampleslist)
                                                else 1
                                            )
                                        elif k == "p":
                                            # previous folder
                                            selection = (
                                                (folderselection - 1)
                                                if folderselection > 1
                                                else len(exampleslist)
                                            )
                                        if selection:
                                            folderselection = int(selection)
                                            self.api.testDir(
                                                exampleslist[folderselection - 1]
                                            )
                                            self.api.clearCaches()
                                            # cancel file poller task
                                            if mqtt_task:
                                                mqtt_task.cancel()
                                            self.api.request_count.recycle(
                                                last_time=datetime.now()
                                            )
                                            self.folderdict["folder"] = (
                                                self.api.testDir()
                                            )
                                            self.device_filter = None
                                            self.site_selected = None
                                            site_names = None
                                            self.device_names = []
                                            self.mqtt_devices = {}
                                            self.next_dev_refr = 0
                                            break_refresh = True
                                        else:
                                            break
                                    elif k == "i":
                                        if self.use_file:
                                            CONSOLE.info(
                                                f"{Color.YELLOW}\nRefreshing sites...{Color.OFF}"
                                            )
                                            # set device details refresh to future to reload only site info
                                            self.next_dev_refr += 1
                                            break_refresh = True
                                        elif self.api.mqttsession:
                                            # Cycle through devices and publish immediate status request for each applicable device
                                            if self.api.mqttsession.is_connected():
                                                if self.mqtt_devices:
                                                    CONSOLE.info(
                                                        f"{Color.CYAN}\nSending MQTT status requests for devices...{Color.OFF}"
                                                    )
                                                    for (
                                                        mdev
                                                    ) in self.mqtt_devices.values():
                                                        if not mdev.is_passive():
                                                            await mdev.status_request()
                                                    await asyncio.sleep(1)
                                                else:
                                                    CONSOLE.info(
                                                        f"{Color.YELLOW}\nNo eligible MQTT devices found!{Color.OFF}"
                                                    )
                                            else:
                                                CONSOLE.info(
                                                    f"{Color.RED}\nMQTT status request requires connected MQTT session...{Color.OFF}"
                                                )
                                        else:
                                            CONSOLE.info(
                                                f"{Color.RED}\nMQTT status request requires active MQTT session...{Color.OFF}"
                                            )
                                    elif k == "l" and self.use_file:
                                        CONSOLE.info(
                                            f"{Color.YELLOW}\nRefreshing all details...{Color.OFF}"
                                        )
                                        self.next_dev_refr = 0
                                        break_refresh = True
                                    elif (
                                        k.isdigit()
                                        and self.use_file
                                        and self.api.mqttsession
                                    ):
                                        CONSOLE.info(
                                            f"{Color.GREEN}\nStepping {k} MQTT messages...{Color.OFF}"
                                        )
                                        self.folderdict["steps"] = int(k)
                                        await asyncio.sleep(1)
                                        break
                                    elif (
                                        k == "y"
                                        and self.use_file
                                        and self.api.mqttsession
                                    ):
                                        CONSOLE.info(
                                            f"{Color.GREEN}\nPlaying MQTT messages...{Color.OFF}"
                                        )
                                        self.folderdict.pop("steps", None)
                                        await asyncio.sleep(1)
                                        break
                                    elif (
                                        k == "+"
                                        and self.use_file
                                        and self.api.mqttsession
                                    ):
                                        if (
                                            speed := self.folderdict.get("speed", 1)
                                        ) < 16:
                                            CONSOLE.info(
                                                f"{Color.GREEN}\nIncreasing MQTT message speed...{Color.OFF}"
                                            )
                                            self.folderdict["speed"] = round(
                                                min(16, 2 * speed), 2
                                            )
                                            await asyncio.sleep(1)
                                            break
                                        CONSOLE.info(
                                            f"{Color.RED}\nMax MQTT message speed reached!{Color.OFF}"
                                        )
                                    elif (
                                        k == "-"
                                        and self.use_file
                                        and self.api.mqttsession
                                    ):
                                        if (
                                            speed := self.folderdict.get("speed", 1)
                                        ) > 0.25:
                                            CONSOLE.info(
                                                f"{Color.CYAN}\nDecreasing MQTT message speed...{Color.OFF}"
                                            )
                                            self.folderdict["speed"] = round(
                                                max(0.25, speed / 2), 2
                                            )
                                            await asyncio.sleep(1)
                                            break
                                        CONSOLE.info(
                                            f"{Color.RED}\nMin MQTT message speed reached!{Color.OFF}"
                                        )
                                    elif k == "e":
                                        # Toggle vehicle display
                                        if self.showVehicles:
                                            CONSOLE.info(
                                                f"{Color.RED}\nDisabling Electric Vehicle display...{Color.OFF}"
                                            )
                                            self.showVehicles = False
                                        else:
                                            CONSOLE.info(
                                                f"{Color.YELLOW}\nEnabling Electric Vehicle display...!{Color.OFF}"
                                            )
                                            self.showVehicles = True
                                        if self.use_file:
                                            break_refresh = True
                                    elif k == "s":
                                        # Toggle MQTT session state
                                        if not self.api.mqttsession:
                                            CONSOLE.info(
                                                f"{Color.YELLOW}\nStarting MQTT session...{Color.OFF}"
                                            )
                                            if (
                                                mqttsession
                                                := await self.api.startMqttSession(
                                                    fromFile=self.use_file
                                                )
                                            ):
                                                # generate MQTT devices and track them
                                                self.generate_mqtt_devices()
                                                devs = [
                                                    dev
                                                    for dev in self.api.devices.values()
                                                    if dev.get("mqtt_supported")
                                                ]
                                                if self.use_file:
                                                    # set the value print as callback for mqtt value refreshes
                                                    self.api.mqtt_update_callback(
                                                        func=self.print_device_mqtt
                                                    )
                                                    # Create task for polling mqtt messages from files for testing
                                                    mqtt_task = self.loop.create_task(
                                                        mqttsession.file_poller(
                                                            folderdict=self.folderdict,
                                                            speed=1,
                                                        )
                                                    )
                                                    CONSOLE.info(
                                                        f"{Color.GREEN}MQTT file data poller task was started.{Color.OFF}"
                                                    )
                                                    await asyncio.sleep(1)
                                                    break
                                                if mqttsession.is_connected():
                                                    CONSOLE.info(
                                                        f"{Color.GREEN}MQTT session connected{Color.OFF}, subscribing eligible devices..."
                                                    )
                                                    for dev in devs:
                                                        topic = f"{mqttsession.get_topic_prefix(deviceDict=dev)}#"
                                                        if (
                                                            mqtterror
                                                            := mqttsession.subscribe(
                                                                topic
                                                            )
                                                        ):
                                                            CONSOLE.info(
                                                                f"{Color.RED}Failed subscription for topic: {topic} ({mqtterror!s}){Color.OFF}"
                                                            )
                                                        await asyncio.sleep(0.1)
                                                    if devs:
                                                        # set the value print as callback for mqtt value refreshes
                                                        self.api.mqtt_update_callback(
                                                            func=self.print_device_mqtt
                                                        )
                                                    else:
                                                        CONSOLE.info(
                                                            f"{Color.YELLOW}No eligible MQTT devices found!{Color.OFF}"
                                                        )
                                                else:
                                                    CONSOLE.info(
                                                        f"{Color.RED}Failed to connect client of MQTT session!{Color.OFF}"
                                                    )
                                            else:
                                                CONSOLE.info(
                                                    f"{Color.RED}Failed to start MQTT session!{Color.OFF}"
                                                )
                                        else:
                                            CONSOLE.info(
                                                f"{Color.RED}\nStopping MQTT session...!{Color.OFF}"
                                            )
                                            if mqtt_task:
                                                mqtt_task.cancel()
                                                # Wait for the task to finish cancellation
                                                try:
                                                    await mqtt_task
                                                except asyncio.CancelledError:
                                                    CONSOLE.info(
                                                        "MQTT file data poller task was cancelled."
                                                    )
                                            self.api.stopMqttSession()
                                            self.triggered = None
                                            self.mqtt_devices = {}
                                            if self.showMqttDevice:
                                                self.showMqttDevice = False
                                                CONSOLE.info(
                                                    f"{Color.CYAN}Toggling back to Api device display for next refresh...{Color.OFF}"
                                                )
                                                if self.use_file:
                                                    break_refresh = True
                                    elif k == "a":
                                        # Toggle Api call display
                                        if self.showApiCalls:
                                            CONSOLE.info(
                                                f"{Color.RED}\nDisabling Api call display...{Color.OFF}"
                                            )
                                            self.showApiCalls = False
                                        else:
                                            CONSOLE.info(
                                                f"{Color.YELLOW}\nEnabling Api call display for next refresh...!{Color.OFF}"
                                            )
                                            self.showApiCalls = True
                                        if self.use_file:
                                            break_refresh = True
                                    elif k == "t" and not self.use_file:
                                        # Toggle MQTT command display for live mode
                                        if self.showMqttCommands:
                                            CONSOLE.info(
                                                f"{Color.RED}\nDisabling MQTT command display...{Color.OFF}"
                                            )
                                            self.showMqttCommands = False
                                        else:
                                            CONSOLE.info(
                                                f"{Color.YELLOW}\nEnabling MQTT command display for next control...!{Color.OFF}"
                                            )
                                            self.showMqttCommands = True
                                    elif k == "m":
                                        # Toggle Mqtt device or Api device data display
                                        if self.api.mqttsession:
                                            if self.showMqttDevice:
                                                CONSOLE.info(
                                                    f"{Color.CYAN}\nEnabling Api device display...{Color.OFF}"
                                                )
                                                self.showMqttDevice = False
                                            else:
                                                CONSOLE.info(
                                                    f"{Color.YELLOW}\nEnabling MQTT device display...!{Color.OFF}"
                                                )
                                                self.showMqttDevice = True
                                            await asyncio.sleep(1)
                                            break
                                        CONSOLE.info(
                                            f"{Color.RED}\nNo MQTT session active to enable MQTT device display!{Color.OFF}"
                                        )
                                        self.showMqttDevice = False
                                    elif k == "r" and not self.use_file:
                                        # Real time trigger
                                        if self.api.mqttsession:
                                            if not self.api.mqttsession.is_connected():
                                                CONSOLE.info(
                                                    f"{Color.YELLOW}\nMQTT session not connected, trying reconnection...{Color.OFF}"
                                                )
                                                self.api.startMqttSession(
                                                    fromFile=self.use_file
                                                )
                                            # Cycle through devices and publish trigger for each applicable device
                                            if self.api.mqttsession.is_connected():
                                                if self.mqtt_devices:
                                                    CONSOLE.info(
                                                        f"{Color.CYAN}\nTriggering real time MQTT data for {self.rt_timeout} seconds...{Color.OFF}"
                                                    )
                                                    for (
                                                        mdev
                                                    ) in self.mqtt_devices.values():
                                                        if (
                                                            not mdev.is_passive()
                                                            and await mdev.realtime_trigger(
                                                                timeout=self.rt_timeout,
                                                                toFile=self.use_file,
                                                            )
                                                        ):
                                                            self.api.mqttsession.triggered_devices.add(
                                                                mdev.sn
                                                            )
                                                        else:
                                                            self.api.mqttsession.triggered_devices.discard(
                                                                mdev.sn
                                                            )
                                                    if self.api.mqttsession.triggered_devices:
                                                        self.triggered = (
                                                            datetime.now()
                                                            + timedelta(
                                                                seconds=self.rt_timeout
                                                            )
                                                        )
                                                    else:
                                                        self.triggered = None
                                                else:
                                                    CONSOLE.info(
                                                        f"{Color.YELLOW}\nNo eligible MQTT devices found!{Color.OFF}"
                                                    )
                                            else:
                                                CONSOLE.info(
                                                    f"{Color.RED}\nReal time MQTT data requires connected MQTT session...{Color.OFF}"
                                                )
                                        else:
                                            CONSOLE.info(
                                                f"{Color.RED}\nReal time MQTT data requires active MQTT session...{Color.OFF}"
                                            )
                                    elif k == "d":
                                        # print the whole cache
                                        self.pause_output = True
                                        CONSOLE.info(
                                            "\nApi cache:\n%s",
                                            json.dumps(self.api.getCaches(), indent=2),
                                        )
                                        await self.async_inupt(
                                            f"Hit [{Color.CYAN}Enter{Color.OFF}] to continue...\n",
                                        )
                                        self.pause_output = False
                                        break
                                    elif k == "f":
                                        # toggle the filtered device sn
                                        if len(self.device_names) > 2:
                                            self.pause_output = True
                                            CONSOLE.info(
                                                "Select which device should be filtered in output:"
                                            )
                                            for idx, devicename in enumerate(
                                                self.device_names
                                            ):
                                                CONSOLE.info(
                                                    f"({Color.YELLOW}{idx}{Color.OFF}) {devicename}"
                                                )
                                            selection = await self.async_inupt(
                                                f"Enter device number ({Color.YELLOW}0-{len(self.device_names) - 1}{Color.OFF}) or nothing for {Color.CYAN}All{Color.OFF}: ",
                                            )
                                            if (
                                                selection
                                                and selection.isdigit()
                                                and 1
                                                <= int(selection)
                                                < len(self.device_names)
                                            ):
                                                self.device_filter = self.device_names[
                                                    int(selection)
                                                ].split(",", maxsplit=1)[0]
                                            else:
                                                self.device_filter = ""
                                            self.pause_output = False
                                            break
                                        CONSOLE.info(
                                            f"\n{Color.RED}Only single device available...{Color.OFF}"
                                        )
                                    elif k == "v":
                                        # print all extracted MQTT values (MQTT session cache) and device data
                                        if self.api.mqttsession:
                                            self.pause_output = True
                                            CONSOLE.info(
                                                "\nMQTT value cache:\n%s",
                                                json.dumps(
                                                    self.api.mqttsession.mqtt_data,
                                                    indent=2,
                                                ),
                                            )
                                            for dev in [
                                                dev
                                                for dev in self.api.devices.values()
                                                if (
                                                    not self.site_selected
                                                    or dev.get("site_id")
                                                    == self.site_selected
                                                )
                                                and dev.get("mqtt_data")
                                            ]:
                                                CONSOLE.info(
                                                    f"Extracted MQTT device data: {Color.MAG}{dev.get('name') or 'NoName'} - "
                                                    f"{dev.get('device_sn')} ({dev.get('device_pn')}){Color.OFF}\n"
                                                    f"{json.dumps(dev.get('mqtt_data'), indent=2)}"
                                                )
                                            await self.async_inupt(
                                                f"Hit [{Color.CYAN}Enter{Color.OFF}] to continue...\n",
                                            )
                                            self.pause_output = False
                                            break
                                        CONSOLE.info(
                                            f"{Color.RED}\nMQTT device data require active MQTT session...{Color.OFF}"
                                        )
                                    elif k == "c":
                                        # control an MQTT device
                                        if self.api.mqttsession:
                                            self.pause_output = True
                                            CONSOLE.info(
                                                f"\n{Color.YELLOW}Controlling MQTT device...{Color.OFF}"
                                            )
                                            result = await self.control_device()
                                            await self.async_inupt(
                                                f"Hit [{Color.YELLOW}Enter{Color.OFF}] to continue monitoring...",
                                            )
                                            self.pause_output = False
                                            if result:
                                                break_refresh = True
                                            else:
                                                await asyncio.sleep(1)
                                                break
                                        else:
                                            CONSOLE.info(
                                                f"{Color.RED}\nMQTT device control requires active MQTT session...{Color.OFF}"
                                            )
                                    elif k == "z":
                                        self.pause_output = True
                                        CONSOLE.info(
                                            f"\n{Color.YELLOW}Customizing Api cache entry...{Color.OFF}"
                                        )
                                        result = None
                                        # try:
                                        self.input_task = self.loop.create_task(
                                            asyncio.to_thread(self.customize_cache)
                                        )
                                        await self.input_task
                                        result = self.input_task.result()
                                        self.input_task = None
                                        self.pause_output = False
                                        if result:
                                            break_refresh = True
                                        else:
                                            break
                                    elif k in ["esc", "q"]:
                                        CONSOLE.info(
                                            f"{Color.RED}\nStopping monitor...{Color.OFF}"
                                        )
                                        raise asyncio.CancelledError  # noqa: TRY301
                                    if break_refresh:
                                        self.next_refr = datetime.now().astimezone()
                                        wait_task.cancel()
                                    await asyncio.sleep(0.5)
                            except (asyncio.CancelledError, KeyboardInterrupt) as _:
                                if self.input_task:
                                    self.input_task.cancel()
                                    try:
                                        await self.input_task
                                    except asyncio.CancelledError:
                                        CONSOLE.warning(
                                            f"\n{Color.RED}[Input Cancelled, hit ENTER]{Color.OFF}"
                                        )
                                    self.input_task = None
                                    self.pause_output = False
                                    # uncancel the other tasks
                                    if wait_task and not break_refresh:
                                        wait_task.uncancel()
                                    if mqtt_task:
                                        mqtt_task.uncancel()
                                    continue
                                # Raise error if no input task was cancelled
                                raise
                    except (asyncio.CancelledError, KeyboardInterrupt) as _:
                        if self.input_task:
                            self.input_task.cancel()
                            try:
                                await self.input_task
                            except asyncio.CancelledError:
                                CONSOLE.warning(
                                    f"\n{Color.RED}[Input Cancelled, hit ENTER]{Color.OFF}"
                                )
                            self.input_task = None
                            self.pause_output = False
                            # uncancel the other tasks
                            if wait_task:
                                wait_task.uncancel()
                            if mqtt_task:
                                mqtt_task.uncancel()
                            continue
                        if mqtt_task:
                            mqtt_task.cancel()
                            try:
                                await mqtt_task
                            except asyncio.CancelledError:
                                CONSOLE.info("MQTT file poller task was cancelled.")
                                raise
                        wait_task.cancel()
                        try:
                            await wait_task
                        except asyncio.CancelledError:
                            CONSOLE.info("Data poller wait task was cancelled.")
                            raise
        except (
            asyncio.CancelledError,
            KeyboardInterrupt,
            ClientError,
            AnkerSolixError,
        ) as err:
            if isinstance(err, ClientError | AnkerSolixError):
                CONSOLE.error("\n%s: %s", type(err), err)
                if self.api:
                    CONSOLE.info("Api Requests: %s", self.api.request_count)
                    CONSOLE.info(self.api.request_count.get_details(last_hour=True))
            return False
        finally:
            if self.api:
                if self.api.mqttsession:
                    CONSOLE.info("Disconnecting from MQTT server...")
                    self.api.mqttsession.cleanup()


# run async main
if __name__ == "__main__":
    try:
        # Parse command line arguments
        arg: argparse.Namespace = parse_arguments()

        # Print configuration when in non-interactive mode
        if arg.live_cloud:
            CONSOLE.info("Launch settings:")
            CONSOLE.info(f"  Live cloud mode: {Color.GREEN}Enabled{Color.OFF}")
            CONSOLE.info(
                f"  MQTT session: {(Color.GREEN + 'Enabled') if arg.enable_mqtt else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  MQTT display mode: {(Color.GREEN + 'Pure MQTT') if arg.mqtt_display else (Color.CYAN + 'Mixed API+MQTT')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  Real-time trigger: {(Color.GREEN + 'Enabled') if arg.realtime_trigger else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  Refresh interval: {Color.CYAN}{arg.interval}{Color.OFF} seconds"
            )
            CONSOLE.info(
                f"  Energy statistics: {(Color.GREEN + 'Enabled') if arg.energy_stats else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            if arg.site_id:
                CONSOLE.info(
                    f"  Monitoring site: {Color.YELLOW}{arg.site_id}{Color.OFF}"
                )
            if arg.device_id:
                CONSOLE.info(
                    f"  Device filter: {Color.YELLOW}{arg.device_id}{Color.OFF}"
                )
            CONSOLE.info(
                f"  Electric vehicles: {(Color.GREEN + 'Enabled') if arg.no_vehicles else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  API call statistics: {(Color.GREEN + 'Enabled') if arg.api_calls else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  HTTP debug logging: {(Color.GREEN + 'Enabled') if arg.debug_http else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info(
                f"  Endpoint limit: {(Color.CYAN + str(arg.endpoint_limit)) if arg.endpoint_limit else (Color.RED + 'Disabled')}{Color.OFF}"
            )
            CONSOLE.info("")

        if not asyncio.run(AnkerSolixApiMonitor(arg).main(), debug=False):
            CONSOLE.warning("Aborted!")
    except KeyboardInterrupt:
        CONSOLE.warning("Aborted!")
    except Exception as exception:  # pylint: disable=broad-exception-caught
        CONSOLE.exception("%s: %s", type(exception), exception)
        raise
