"""Support for Spa Client climate device."""
# Import the device class from the component that you want to support
from . import SpaClientDevice
from .const import _LOGGER, DOMAIN, ICONS, SPA
import math
from homeassistant.components.climate import ClimateEntity, ClimateEntityFeature, HVACAction, HVACMode
from homeassistant.const import ATTR_TEMPERATURE, PRECISION_HALVES, PRECISION_WHOLE, UnitOfTemperature


SUPPORT_HVAC = [HVACMode.HEAT, HVACMode.OFF]

# The HVAC mode is the spa's heat mode, as in the Balboa integration of Home Assistant.
# Ready in Rest is shown as Auto: the spa enters it by itself (pump 1 started in Rest).
HEAT_MODE_TO_HVAC_MODE = {"Ready": HVACMode.HEAT, "Rest": HVACMode.OFF, "Ready in Rest": HVACMode.AUTO}
HVAC_MODE_TO_HEAT_MODE = {HVACMode.HEAT: "Ready", HVACMode.OFF: "Rest"}

# Home Assistant 2026.11 renamed the climate temperature properties to native_*
NATIVE_TEMPERATURE_API = hasattr(ClimateEntity, "native_temperature_unit")


def fahrenheit_to_celsius(value):
    """Convert a temperature to Celsius, rounded to the spa's 0.5 °C step."""
    return math.floor((value - 32) * 5 / 9 * 2 + 0.5) / 2


async def async_setup_entry(hass, config_entry, async_add_entities):
    """Setup the Spa Client climate device."""

    spaclient = hass.data[DOMAIN][config_entry.entry_id][SPA]
    entities = []

    entities.append(SpaThermostat(spaclient, config_entry))

    async_add_entities(entities, True)


class SpaThermostat(SpaClientDevice, ClimateEntity):
    """Representation of a climate device."""
    # Still read by Home Assistant 2024.x (our minimum version); newer versions ignore it
    _enable_turn_on_off_backwards_compatibility = False

    def __init__(self, spaclient, config_entry):
        """Initialize the device."""
        super().__init__(spaclient, config_entry)
        self._attr_translation_key = "thermostat"
        self._spaclient = spaclient
        self._icon = ICONS.get('Spa Thermostat')

    @property
    def unique_id(self) -> str:
        """Return a unique ID."""
        return f"{self._spaclient.get_macaddr().replace(':', '')}#spa_thermostat"

    @property
    def icon(self):
        """Return the icon of the device."""
        return self._icon

    @property
    def hvac_mode(self):
        """Return the spa's heat mode: Ready = Heat, Rest = Off, Ready in Rest = Auto."""
        return HEAT_MODE_TO_HVAC_MODE.get(self._spaclient.get_heat_mode())

    @property
    def hvac_modes(self):
        """Return available HVAC modes."""
        return SUPPORT_HVAC

    @property
    def supported_features(self):
        """Return the list of supported features."""
        return (
            ClimateEntityFeature.TARGET_TEMPERATURE
            | ClimateEntityFeature.TURN_ON
            | ClimateEntityFeature.TURN_OFF
        )

    # Temperatures are reported in the spa's own scale (°F, or 0.5 °C steps);
    # Home Assistant converts them to the unit system of the user.

    @property
    def native_temperature_unit(self):
        """Return the temperature scale the spa is set to."""
        if self._spaclient.temp_scale == "Celsius":
            return UnitOfTemperature.CELSIUS
        return UnitOfTemperature.FAHRENHEIT

    def _from_spa(self, value):
        """Spa value (°F, or half degrees Celsius) to the native unit."""
        if value is None:
            return None
        if self._spaclient.temp_scale == "Celsius":
            return value / 2
        return value

    @property
    def native_current_temperature(self):
        """Return the current temperature."""
        return self._from_spa(self._spaclient.get_current_temp())

    @property
    def native_target_temperature(self):
        """Return the target temperature."""
        return self._from_spa(self._spaclient.get_set_temp())

    async def async_set_temperature(self, **kwargs):
        """Set the target temperature, received in the native unit."""
        temperature = kwargs[ATTR_TEMPERATURE]
        if self._spaclient.temp_scale == "Celsius":
            temperature *= 2
        # Round half up (round() would turn 100.5 into 100)
        await self._spaclient.set_temperature(math.floor(temperature + 0.5))

    async def async_set_hvac_mode(self, hvac_mode):
        """Heat = Ready, Off = Rest (the spa then only heats during filter cycles)."""
        if heat_mode := HVAC_MODE_TO_HEAT_MODE.get(hvac_mode):
            self._spaclient.set_heat_mode(heat_mode)

    async def async_turn_on(self):
        """Turn on = Ready."""
        await self.async_set_hvac_mode(HVACMode.HEAT)

    async def async_turn_off(self):
        """Turn off = Rest."""
        await self.async_set_hvac_mode(HVACMode.OFF)

    def _limit(self, fahrenheit):
        """Range limits are always reported by the spa in °F."""
        if self._spaclient.temp_scale == "Celsius":
            return fahrenheit_to_celsius(fahrenheit)
        return fahrenheit

    @property
    def min_temp(self):
        """Return the minimum temperature, in the native unit."""
        if self._spaclient.get_temp_range() == "High":
            return self._limit(self._spaclient.get_high_range_min())
        return self._limit(self._spaclient.get_low_range_min())

    @property
    def max_temp(self):
        """Return the maximum temperature, in the native unit."""
        if self._spaclient.get_temp_range() == "High":
            return self._limit(self._spaclient.get_high_range_max())
        return self._limit(self._spaclient.get_low_range_max())

    @property
    def precision(self):
        """Show temperatures by 0.5 °C or 1 °F, like the spa."""
        if self.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS:
            return PRECISION_HALVES
        return PRECISION_WHOLE

    if not NATIVE_TEMPERATURE_API:
        # Before Home Assistant 2026.11, the same values had these names

        @property
        def temperature_unit(self):
            """Return the temperature scale the spa is set to."""
            return self.native_temperature_unit

        @property
        def current_temperature(self):
            """Return the current temperature."""
            return self.native_current_temperature

        @property
        def target_temperature(self):
            """Return the target temperature."""
            return self.native_target_temperature

    @property
    def available(self) -> bool:
        """Return True if entity is available."""
        return self._spaclient.get_gateway_status()

    @property
    def hvac_action(self):
        """Return whether the heater is running right now."""
        # 0 = Off, 1 = Heating, 2 = Heat waiting (not heating yet)
        if self._spaclient.get_heating() == 1:
            return HVACAction.HEATING
        if self._spaclient.get_heat_mode() == "Rest":
            return HVACAction.OFF
        return HVACAction.IDLE

    @property
    def target_temperature_step(self):
        """Return the setpoint step: the spa works in 0.5 °C or 1 °F."""
        if self.hass.config.units.temperature_unit == UnitOfTemperature.CELSIUS:
            return 0.5
        return 1
