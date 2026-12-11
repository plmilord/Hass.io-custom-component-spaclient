"""Init file for Spa Client integration."""
import asyncio

from .const import (
    _LOGGER,
    CONF_SYNC_TIME,
    DOMAIN,
    SPA,
    SPACLIENT_COMPONENTS,
)
from .spaclient import spaclient
from homeassistant.const import (
    CONF_HOST,
    CONF_NAME,
    EVENT_HOMEASSISTANT_STOP,
)
from homeassistant.exceptions import ConfigEntryNotReady
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup_entry(hass, config_entry):
    """Set up Spa Client from a config entry."""

    if not config_entry.title:
        # Entries created before v3.5 were saved without a title.
        hass.config_entries.async_update_entry(config_entry, title=config_entry.data.get(CONF_NAME, "Spa Client"))

    spa = spaclient(config_entry.data[CONF_HOST])
    data = {SPA: spa, "tasks": [], "sync_time_task": None}
    hass.data.setdefault(DOMAIN, {})[config_entry.entry_id] = data

    try:
        if not await spa.validate_connection():
            raise ConfigEntryNotReady("Unable to connect to the spa")

        await spa.send_additional_information_request()
        await spa.send_configuration_request()
        await spa.send_fault_log_request()
        await spa.send_filter_cycles_request()
        await spa.send_gfci_test_request()
        await spa.send_information_request()
        await spa.send_module_identification_request()
        await spa.send_preferences_request()

        data["tasks"] = [
            hass.async_create_background_task(spa.keep_alive_call(), "spaclient keep alive"),
            hass.async_create_background_task(spa.read_all_msg(), "spaclient reader"),
        ]
        await update_listener(hass, config_entry)
        _remove_standby_switch(hass, spa)
        await hass.config_entries.async_forward_entry_setups(config_entry, SPACLIENT_COMPONENTS)
    except (OSError, TimeoutError) as err:
        await _async_close(data)
        hass.data[DOMAIN].pop(config_entry.entry_id)
        raise ConfigEntryNotReady("Spa did not respond during setup") from err
    except BaseException:
        await _async_close(data)
        hass.data[DOMAIN].pop(config_entry.entry_id)
        raise

    config_entry.async_on_unload(config_entry.add_update_listener(update_listener))

    async def async_stop(event):
        await _async_close(data)

    config_entry.async_on_unload(
        hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, async_stop)
    )

    return True


def _remove_standby_switch(hass, spa):
    """v3.7 replaced the Standby mode switch with the Stop pumps button."""
    registry = er.async_get(hass)
    unique_id = f"{spa.get_macaddr().replace(':', '')}#standby_mode"
    if entity_id := registry.async_get_entity_id("switch", DOMAIN, unique_id):
        registry.async_remove(entity_id)


async def async_unload_entry(hass, config_entry) -> bool:
    """Unload a config entry."""

    if unload_ok := await hass.config_entries.async_unload_platforms(config_entry, SPACLIENT_COMPONENTS):
        data = hass.data[DOMAIN].pop(config_entry.entry_id)
        await _async_close(data)
    return unload_ok


async def _async_close(data):
    """Stop all readers and timers before closing the spa connection."""
    tasks = list(data["tasks"])
    if data["sync_time_task"] is not None:
        tasks.append(data["sync_time_task"])
    data["tasks"] = []
    data["sync_time_task"] = None
    for task in tasks:
        task.cancel()
    await asyncio.gather(*tasks, return_exceptions=True)
    await data[SPA].close()


async def update_listener(hass, config_entry):
    """Handle options update."""

    data = hass.data[DOMAIN][config_entry.entry_id]
    if task := data["sync_time_task"]:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        data["sync_time_task"] = None

    if config_entry.options.get(CONF_SYNC_TIME):
        spa = data[SPA]

        async def sync_time():
            while config_entry.options.get(CONF_SYNC_TIME):
                if spa.get_gateway_status():
                    try:
                        await spa.set_current_time()
                    except OSError:
                        _LOGGER.debug("Spa disconnected during time sync")
                await asyncio.sleep(86400)

        data["sync_time_task"] = hass.async_create_background_task(
            sync_time(), "spaclient time sync"
        )


class SpaClientDevice(Entity):
    """Representation of a Spa Client device."""

    # Entity names come from translations (entity.<platform>.<translation_key>.name),
    # prefixed with the spa name given during setup
    _attr_has_entity_name = True

    def __init__(self, spaclient, config_entry):
        """Initialize the Spa Client device."""
        self._device_name = config_entry.data[CONF_NAME]
        self._spaclient = spaclient

    # The spa pushes its state: entities are updated when it changes, not polled
    _attr_should_poll = False

    async def async_added_to_hass(self):
        """Update the entity each time the spa reports a change."""
        self.async_on_remove(self._spaclient.add_listener(self.async_write_ha_state))

    @property
    def unique_id(self):
        """Return a unique ID."""
        return f"{self._spaclient.get_macaddr().replace(':', '')}#spa_client"

    @property
    def device_info(self):
        """Return the device information for this entity."""
        return {
            "identifiers": {(DOMAIN, self._spaclient.get_macaddr().replace(':', ''))},
            "model": self._spaclient.get_model_name(),
            "manufacturer": "Balboa Water Group",
            "name": self._device_name,
            "sw_version": self._spaclient.get_ssid(),
        }
