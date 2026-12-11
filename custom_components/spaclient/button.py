"""Support for Spa Client buttons."""
# Import the device class from the component that you want to support
from . import SpaClientDevice
from .const import DOMAIN, ICONS, SPA
from homeassistant.components.button import ButtonEntity


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Setup the Spa Client buttons."""
    spaclient = hass.data[DOMAIN][config_entry.entry_id][SPA]
    async_add_entities([StopPumps(spaclient, config_entry)], True)


class StopPumps(SpaClientDevice, ButtonEntity):
    """Turn every pump off at once, like the Soak function of the spa."""

    def __init__(self, spaclient, config_entry):
        """Initialise the button."""
        super().__init__(spaclient, config_entry)
        self._attr_translation_key = "stop_pumps"
        self._spaclient = spaclient
        self._icon = ICONS.get('Stop Pumps')

    @property
    def unique_id(self) -> str:
        """Return a unique ID."""
        return f"{self._spaclient.get_macaddr().replace(':', '')}#stop_pumps"

    @property
    def icon(self):
        """Return the icon of the device."""
        return self._icon

    async def async_press(self) -> None:
        """Send the command."""
        self._spaclient.stop_pumps()

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._spaclient.get_gateway_status()
