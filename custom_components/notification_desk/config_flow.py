"""Configure the desk and optional speaker and delivery mappings."""

import probatio as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.translation import async_get_translations

from .runtime import DOMAIN


class Flow(config_entries.ConfigFlow, domain=DOMAIN):
    async def async_step_user(self, user_input=None):
        if self._async_current_entries():
            return self.async_abort(reason="single_instance_allowed")
        if user_input is not None:
            return self.async_create_entry(title="Notification Desk", data={})
        return self.async_show_form(step_id="user", data_schema=vol.Schema({}))

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        return Options()


class Options(config_entries.OptionsFlow):
    original = None

    @property
    def mappings(self):
        return dict(self.config_entry.options.get("speakers", {}))

    async def async_step_init(self, user_input=None):
        # The beta 1 init form may still have a cached {mappings} description.
        return await self.async_step_manage()

    async def async_step_manage(self, user_input=None):
        # A list requires the browser to have the current options translations.
        # A mapping carries the labels even across cached frontend upgrades.
        labels = {"add": "Add user"}
        if self.mappings:
            labels.update(edit="Edit user", remove="Remove user")
        labels["settings"] = "General settings"
        translations = await async_get_translations(
            self.hass,
            self.context.get("language") or self.hass.config.language,
            "options",
            [DOMAIN],
        )
        prefix = f"component.{DOMAIN}.options.step.manage.menu_options."
        return self.async_show_menu(
            step_id="manage",
            menu_options={
                key: translations.get(prefix + key) or label
                for key, label in labels.items()
            },
        )

    async def async_step_add(self, user_input=None):
        self.original = None
        return await self.async_step_mapping(user_input)

    async def async_step_edit(self, user_input=None):
        return await self._select("edit", user_input)

    async def async_step_remove(self, user_input=None):
        return await self._select("remove", user_input)

    async def _select(self, action, user_input):
        mappings = self.mappings
        if user_input is not None:
            label = user_input["mapping"]
            self.original = (label, mappings[label])
            if action == "remove":
                return await self.async_step_confirm_remove()
            return await self.async_step_mapping()
        choices = [
            {"value": label, "label": f"{person} — {label}"}
            for label, person in sorted(mappings.items(), key=lambda item: item[1])
        ]
        return self.async_show_form(
            step_id=action,
            data_schema=vol.Schema(
                {
                    vol.Required("mapping"): selector.SelectSelector(
                        {"options": choices, "mode": "list"}
                    )
                }
            ),
        )

    def _save(self, changes):
        return self.async_create_entry(data={**self.config_entry.options, **changes})

    async def async_step_confirm_remove(self, user_input=None):
        label, person = self.original
        if user_input is not None:
            mappings = self.mappings
            if mappings.get(label) != person:
                return self.async_abort(reason="changed")
            del mappings[label]
            return self._save({"speakers": mappings})
        return self.async_show_form(
            step_id="confirm_remove",
            description_placeholders={"speaker": label, "person": person},
            data_schema=vol.Schema({}),
            last_step=True,
        )

    async def async_step_mapping(self, user_input=None):
        errors = {}
        mappings = self.mappings
        existing = {}
        if self.original:
            label, person = self.original
            if mappings.get(label) != person:
                return self.async_abort(reason="changed")
            del mappings[label]
            existing = {"speaker": label, "person": person}
        if user_input is not None:
            name = user_input["speaker"].strip()
            person = user_input["person"]
            if not name:
                errors["speaker"] = "empty"
            elif name in mappings:
                errors["speaker"] = "duplicate"
            if not self.hass.states.get(person):
                errors["person"] = "missing_person"
            elif person in mappings.values():
                errors["person"] = "linked"
            if not errors:
                mappings[name] = person
                return self._save({"speakers": mappings})
        schema = vol.Schema(
            {
                vol.Required("person"): selector.EntitySelector({"domain": "person"}),
                vol.Required("speaker"): str,
            }
        )
        return self.async_show_form(
            step_id="mapping",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                schema, user_input or existing
            ),
            last_step=True,
        )

    async def async_step_settings(self, user_input=None):
        opts = self.config_entry.options
        errors = {}
        if user_input is not None:
            routes = {v.strip() for v in user_input.get("routes", []) if v.strip()}
            private = {}
            for pair in user_input.get("private_routes", []):
                route, _, person = pair.partition("=")
                route, person = route.strip(), person.strip()
                if (
                    route not in routes
                    or route in private
                    or not person.startswith("person.")
                    or not self.hass.states.get(person)
                ):
                    errors["private_routes"] = "invalid_route"
                    break
                private[route] = person
            if not errors:
                return self._save(
                    {
                        "retention": int(user_input["retention"]),
                        "voice": user_input["voice"],
                        "ack_events": user_input["ack_events"],
                        "routes": sorted(routes),
                        "private_routes": private,
                    }
                )
        pairs = [f"{k}={v}" for k, v in opts.get("private_routes", {}).items()]
        return self.async_show_form(
            step_id="settings",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required("voice", default=opts.get("voice", False)): bool,
                    vol.Optional(
                        "routes",
                        description={"suggested_value": opts.get("routes", [])},
                    ): selector.TextSelector({"multiple": True}),
                    vol.Optional(
                        "private_routes",
                        description={"suggested_value": pairs},
                    ): selector.TextSelector({"multiple": True}),
                    vol.Required(
                        "ack_events", default=opts.get("ack_events", False)
                    ): bool,
                    vol.Required(
                        "retention", default=opts.get("retention", 30)
                    ): selector.NumberSelector(
                        {"min": 1, "max": 3650, "mode": "box", "step": 1}
                    ),
                }
            ),
        )
