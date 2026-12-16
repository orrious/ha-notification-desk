"""Standard Home Assistant notify target for household messages."""

from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature

from .store import HOUSE


async def async_setup_entry(hass, entry, async_add_entities):
    async_add_entities([Household(entry)])


class Household(NotifyEntity):
    _attr_name = "Notification Desk"
    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, entry):
        self._attr_unique_id = entry.entry_id
        self.desk = entry.runtime_data

    async def async_send_message(self, message, title=None):
        await self.desk.create(
            {"audience": [HOUSE], "message": message, "title": title or ""}
        )
