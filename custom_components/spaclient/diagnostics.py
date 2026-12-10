"""Diagnostics support for Spa Client.

Downloadable from Settings > Devices & services > Spa Client > ⋮ >
Download diagnostics. The IP address and MAC address are redacted so the file
can be attached to a GitHub issue.
"""
from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_HOST

from .const import DOMAIN, SPA

# Config entry: the spa's address on the local network
TO_REDACT_ENTRY = {CONF_HOST}
# Spa client: network address and module MAC address
TO_REDACT_SPA = {"socket_host_ip", "id_macaddr", "id_mac_nic"}
# Connection objects, not spa data
SKIPPED_ATTRIBUTES = {"socket_l", "socket_s", "_reader"}


async def async_get_config_entry_diagnostics(hass, config_entry):
    """Return diagnostics for a config entry."""
    spa = hass.data[DOMAIN][config_entry.entry_id][SPA]

    variables = {}
    for name, value in vars(spa).items():
        if name in SKIPPED_ATTRIBUTES:
            continue
        if isinstance(value, (bytes, bytearray)):
            # Raw status frame, useful to decode protocol differences
            value = value.hex(" ")
        variables[name] = value

    return {
        "entry": async_redact_data(config_entry.as_dict(), TO_REDACT_ENTRY),
        "connected": spa.get_gateway_status(),
        "spa": async_redact_data(variables, TO_REDACT_SPA),
    }
