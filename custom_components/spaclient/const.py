"""Const file for Spa Client."""
import logging

_LOGGER = logging.getLogger(__name__)
CONF_SYNC_TIME = "sync_time"
DOMAIN = "spaclient"
FILTER_CYCLE_TIMES = ["Begins", "Runs"]
SPA = "spa"

SPACLIENT_COMPONENTS = [
    "binary_sensor",
    "button",
    "climate",
    "light",
    "sensor",
    "switch",
    "time",
]

FAULT_MSG = {
    15: "Sensors are out of sync",
    16: "The water flow is low",
    17: "The water flow has failed",
    18: "The settings have been reset",
    19: "Priming Mode",
    20: "The clock has failed",
    21: "The settings have been reset",
    22: "Program memory failure",
    26: "Sensors are out of sync -- Call for service",
    27: "The heater is dry",
    28: "The heater may be dry",
    29: "The water is too hot",
    30: "The heater is too hot",
    31: "Sensor A Fault",
    32: "Sensor B Fault",
    33: "Safety trip - Pump suction blockage",
    34: "A pump may be stuck on",
    35: "Hot fault",
    36: "The GFCI test failed",
    37: "Standby Mode (Hold Mode)"
}

ICONS = {
    "Auxiliary 1": "mdi:numeric-1-circle-outline",
    "Auxiliary 2": "mdi:numeric-2-circle-outline",
    "Blower": "mdi:weather-windy",
    "Circulation Pump": "mdi:pump",
    "Fault Log": "mdi:archive-alert",
    "Filter Cycle": "mdi:sync",
    "Heat Mode": "mdi:alpha-r-box-outline",
    "Hold Mode": "mdi:car-brake-hold",
    "Mister": "mdi:auto-fix",
    "Pump 1": "mdi:pump",
    "Pump 2": "mdi:pump",
    "Pump 3": "mdi:pump",
    "Pump 4": "mdi:pump",
    "Pump 5": "mdi:pump",
    "Pump 6": "mdi:pump",
    "Spa Thermostat": "mdi:hot-tub",
    "Stop Pumps": "mdi:pump-off",
    "Temperature Range": "mdi:thermometer-lines",
}
