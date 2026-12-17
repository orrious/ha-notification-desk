import pytest
from homeassistant.setup import async_setup_component

from custom_components.notification_desk.runtime import DOMAIN


@pytest.fixture
async def entry(hass, enable_custom_integrations, tmp_path):
    hass.config.config_dir = str(tmp_path)
    assert await async_setup_component(hass, "homeassistant", {})
    hass.states.async_set("person.alice", "home", {"user_id": "alice"})
    hass.states.async_set("person.bob", "home", {"user_id": "bob"})
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data={}
    )
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    entry = result["result"]
    assert entry.state.value == "loaded"
    return entry
