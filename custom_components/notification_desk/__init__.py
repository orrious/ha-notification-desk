"""Notification Desk integration."""

from pathlib import Path

import probatio as vol
from homeassistant.components import frontend, panel_custom
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import Platform
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from .runtime import DOMAIN, Desk
from .store import PRIORITIES
from .voice import attach

PANEL = "notification-desk"
URL = "/notification_desk/panel.js"
ID = vol.All(str, vol.Match(r"^[A-Za-z0-9_.-]{1,64}\Z"))
TEXT = vol.All(str, str.strip, vol.Length(min=1, max=8000))
PERIOD = vol.All(
    cv.positive_time_period,
    lambda t: int(t.total_seconds()),
    vol.Range(min=1, max=31536000),
)
ONE = {
    vol.Required("notification_id"): ID,
    vol.Required("audience"): str,
    vol.Required("revision"): cv.positive_int,
}
SCHEMAS = {
    "create": {
        vol.Optional("notification_id"): ID,
        vol.Required("audience"): vol.All(cv.ensure_list, [str]),
        vol.Required("message"): TEXT,
        vol.Optional("title"): vol.All(str, vol.Length(max=200)),
        vol.Optional("priority"): vol.In(PRIORITIES),
        vol.Optional("expires_in"): PERIOD,
        vol.Optional("remind_in"): PERIOD,
        vol.Optional("clear_on_read"): bool,
        vol.Optional("delivery"): cv.slug,
    },
    "update": {
        vol.Required("notification_id"): ID,
        vol.Required("message"): TEXT,
        vol.Optional("title"): vol.All(str, vol.Length(max=200)),
    },
    "get_pending": {vol.Optional("include_snoozed", default=False): bool},
    "get_history": {},
    "clear": {vol.Required("audience"): str},
    "snooze": {**ONE, vol.Required("duration"): PERIOD},
    **{name: ONE for name in ("read", "acknowledge", "dismiss", "resume")},
}


async def async_setup(hass, config):
    await hass.http.async_register_static_paths(
        [StaticPathConfig(URL, str(Path(__file__).with_name("panel.js")), False)]
    )
    return True


async def async_setup_entry(hass, entry):
    desk = entry.runtime_data = Desk(hass, entry)
    entry.async_on_unload(desk.stop)
    await desk.start()

    async def handle(call):
        data = dict(call.data)
        op = call.service
        if op == "create":
            return await desk.create(data)
        if op == "update":
            async with desk.lock:
                await desk.maintain()
                rows = await desk.db(
                    "rows",
                    "id=? AND status IN ('pending','snoozed')",
                    (data["notification_id"],),
                )
            if not rows:
                raise ServiceValidationError("No active notification.")
            return await desk.change(op, rows, **data)
        person = desk.person(call.context.user_id)
        rows = await desk.query(person, op == "get_history")
        if op.startswith("get_"):
            if op == "get_pending" and not data.get("include_snoozed"):
                rows = [r for r in rows if r["status"] == "pending"]
            for row in rows:
                row.pop("delivery", None)
                row.pop("attempt", None)
            return {"notifications": rows, "count": len(rows), "person": person}
        rows = [r for r in rows if r["audience"] == data["audience"]]
        if op == "clear":
            return await desk.change(
                "dismiss",
                [
                    r
                    for r in rows
                    if r["priority"] != "critical" and r["status"] == "pending"
                ],
            )
        matches = [
            r
            for r in rows
            if r["notification_id"] == data["notification_id"]
            and r["revision"] == data["revision"]
        ]
        if not matches:
            raise ServiceValidationError(
                "Message unavailable or changed. Refresh and try again."
            )
        return await desk.change(op, matches, **data)

    for name, schema in SCHEMAS.items():
        response = (
            SupportsResponse.ONLY
            if name.startswith("get_")
            else SupportsResponse.OPTIONAL
        )
        if name in ("create", "update"):
            async_register_admin_service(
                hass,
                DOMAIN,
                name,
                handle,
                vol.Schema(schema),
                supports_response=response,
            )
        else:
            hass.services.async_register(
                DOMAIN, name, handle, vol.Schema(schema), supports_response=response
            )
        entry.async_on_unload(
            lambda name=name: hass.services.async_remove(DOMAIN, name)
        )
    if entry.options.get("voice"):
        await attach(desk)
    entry.async_on_unload(
        hass.bus.async_listen("supernotify_acknowledged", desk.acknowledged)
    )
    await hass.config_entries.async_forward_entry_setups(entry, [Platform.NOTIFY])
    frontend.add_extra_js_url(hass, URL)
    entry.async_on_unload(lambda: frontend.remove_extra_js_url(hass, URL))
    await panel_custom.async_register_panel(
        hass,
        PANEL,
        "notification-desk-panel",
        sidebar_title="Notification Desk",
        sidebar_icon="mdi:inbox-multiple",
        module_url=URL,
    )
    entry.async_on_unload(lambda: frontend.async_remove_panel(hass, PANEL))
    entry.async_on_unload(entry.add_update_listener(reload_options))
    return True


async def reload_options(hass, entry):
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass, entry):
    return await hass.config_entries.async_unload_platforms(entry, [Platform.NOTIFY])
