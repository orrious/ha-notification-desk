"""Configure the desk and optional speaker and delivery mappings."""

import probatio as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers import selector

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
    async def async_step_init(self, user_input=None):
        opts = self.config_entry.options
        mappings = dict(opts.get("speakers", {}))
        errors = {}
        if user_input is not None:
            person = user_input.get("person")
            name = user_input.get("speaker", "").strip()
            if name and not person:
                errors["person"] = "missing_person"
            elif name and mappings.get(name, person) != person:
                errors["speaker"] = "duplicate"
            else:
                if person:
                    mappings = {k: v for k, v in mappings.items() if v != person}
                    if name:
                        mappings[name] = person
                return self.async_create_entry(
                    data={
                        "speakers": mappings,
                        "retention": int(user_input["retention"]),
                        "voice": user_input["voice"],
                        "ack_events": user_input["ack_events"],
                        "routes": sorted(
                            {
                                v.strip()
                                for v in user_input.get("routes", [])
                                if v.strip()
                            }
                        ),
                    }
                )
        return self.async_show_form(
            step_id="init",
            errors=errors,
            description_placeholders={
                "mappings": ", ".join(f"{k} → {v}" for k, v in mappings.items())
                or "None"
            },
            data_schema=vol.Schema(
                {
                    vol.Required("voice", default=opts.get("voice", False)): bool,
                    vol.Optional("person"): selector.EntitySelector(
                        {"domain": "person"}
                    ),
                    vol.Optional("speaker"): str,
                    vol.Optional(
                        "routes",
                        description={"suggested_value": opts.get("routes", [])},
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
