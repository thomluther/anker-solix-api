"""Anker Solix MQTT cooler device control methods for AnkerSolixApi.

This module contains control methods specific to Anker Solix Cooler devices.
These methods provide comprehensive device control via MQTT commands.
"""

from __future__ import annotations  # noqa: TID251

from typing import TYPE_CHECKING

from .mqtt_device import SolixMqttDevice
from .mqttcmdmap import SolixMqttCommands

if TYPE_CHECKING:
    from .api import AnkerSolixApi

# Define supported Models for this class
MODELS = {
    "A17A3",  # SOLIX Everfrost 2 23L
    "A17A4",  # SOLIX Everfrost 2 40L
    "A17A5",  # SOLIX Everfrost 2 58L
}
# Define possible controls per Model
# Those commands are only supported once also described for a message type in the model mapping (except realtime trigger)
# Models can be removed from a feature to block command usage even if message type is described in the mapping
FEATURES = {
    SolixMqttCommands.status_request: MODELS,
    SolixMqttCommands.realtime_trigger: MODELS,
    SolixMqttCommands.temp_unit_switch: MODELS,
    SolixMqttCommands.display_mode_select: MODELS,
    SolixMqttCommands.display_switch: MODELS,
    SolixMqttCommands.zone_1_switch: MODELS,
    SolixMqttCommands.zone_2_switch: MODELS,
    SolixMqttCommands.zone_1_temperature: MODELS,
    SolixMqttCommands.zone_2_temperature: MODELS,
    SolixMqttCommands.cooling_mode: MODELS,
    SolixMqttCommands.voltage_protection_mode: MODELS,
}


class SolixMqttDeviceCooler(SolixMqttDevice):
    """Define the class to handle an Anker Solix MQTT device for controls."""

    def __init__(self, api_instance: AnkerSolixApi, device_sn: str) -> None:
        """Initialize."""
        self.models = MODELS
        self.features = FEATURES
        super().__init__(api_instance=api_instance, device_sn=device_sn)

