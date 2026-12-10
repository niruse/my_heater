"""Extension button: one press gives a running heater TIMER_EXTEND_MINUTES more before the
auto-off timer presses OFF (Nir, 12-10). It sends no IR; it only moves the timer."""
import logging

from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .climate import TIMER_EXTEND_MINUTES

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, config_entry: ConfigEntry,
                            async_add_entities: AddEntitiesCallback):
    async_add_entities([MyHeaterExtendButton(hass, config_entry)])


class MyHeaterExtendButton(ButtonEntity):
    _attr_icon = "mdi:timer-plus-outline"

    def __init__(self, hass: HomeAssistant, config_entry: ConfigEntry):
        self.hass = hass
        self._entry_id = config_entry.entry_id
        heater = config_entry.data.get("heater_name", "My Heater")
        self._attr_name = f"{heater} הארכה {TIMER_EXTEND_MINUTES} דקות"
        self._attr_unique_id = f"{config_entry.entry_id}_extend_timer"

    async def async_press(self) -> None:
        entity = self.hass.data.get(DOMAIN, {}).get("entities", {}).get(self._entry_id)
        if entity is None:
            _LOGGER.warning("%s: the heater of this button is not loaded", self.entity_id)
            return
        await entity.async_extend_timer(TIMER_EXTEND_MINUTES)
