"""Local Assist sentences. Never infer a person from a room or a spoken name."""

import asyncio
import re

from homeassistant.components.conversation.trigger import async_attach_trigger
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.script import ScriptRunResult

from .store import HOUSE

COMMANDS = {
    "count": ["do I have [any] notifications", "how many notifications do I have"],
    "read": ["read [all] [my] notifications"],
    "household": ["read [the] household notifications"],
    "critical": ["read [my] critical notifications"],
    "acknowledge": ["acknowledge [the] {name} notification"],
    "dismiss": ["clear [the] {name} notification", "dismiss [the] {name} notification"],
    "snooze": ["snooze [the] {name} notification for {minutes} minutes"],
    "clear": ["clear [all] my notifications"],
    "clear_house": ["clear [all] household notifications"],
}


async def identify(desk, trigger):
    if not (trigger.get("device_id") or trigger.get("satellite_id")):
        return desk.person(
            trigger.get("user_input", {}).get("context", {}).get("user_id")
        )
    speakers = desk.entry.options.get("speakers", {})
    if speakers and desk.hass.services.has_service("voice_match_speaker", "lookup"):
        try:
            async with asyncio.timeout(2):
                response = await desk.hass.services.async_call(
                    "voice_match_speaker",
                    "lookup",
                    {"sentence": trigger["sentence"]},
                    blocking=True,
                    return_response=True,
                )
            person = speakers.get(response["speaker"])
            if person and desk.hass.states.get(person):
                return person
        except Exception:
            return None
    return None


def normalize(text):
    return " ".join(re.findall(r"\w+", text.replace("_", " ").casefold()))


async def respond(desk, trigger):
    op = trigger["id"]
    person = await identify(desk, trigger)
    rows = await desk.query(person)
    if op in ("clear", "clear_house"):
        if op == "clear" and not person:
            return "I couldn't identify you. Nothing was cleared."
        audience = person if op == "clear" else HOUSE
        items = [
            r
            for r in rows
            if r["audience"] == audience
            and r["priority"] != "critical"
            and r["status"] == "pending"
        ]
        await desk.change("dismiss", items)
        return f"Cleared {len(items)} notifications. Critical and snoozed messages were kept."
    items = [r for r in rows if r["status"] == "pending"]
    if op == "household":
        items = [r for r in items if r["audience"] == HOUSE]
    if op == "critical":
        items = [r for r in items if r["priority"] == "critical"]
    if op == "count":
        label = "household " if not person else ""
        return f"You have {len(items)} {label}notification{'s' if len(items) != 1 else ''}."
    if not items:
        return "No pending notifications."
    if op in ("read", "household", "critical"):
        spoken = items[:5]
        await desk.change("read", spoken)
        text = " ".join(r["message"].rstrip(". ") + "." for r in spoken)
        if len(items) > 5:
            text += f" {len(items) - 5} more in Notification Desk."
        return text
    slots = trigger["slots"]
    name = normalize(str(slots["name"]))
    matches = [
        r
        for r in items
        if name and name in (normalize(r["title"]), normalize(r["notification_id"]))
    ]
    if len(matches) != 1:
        return "I couldn't find one matching notification. Nothing changed."
    if op == "snooze":
        raw = str(slots["minutes"]).casefold()
        minutes = {
            "one": 1,
            "two": 2,
            "five": 5,
            "ten": 10,
            "fifteen": 15,
            "twenty": 20,
            "thirty": 30,
            "sixty": 60,
        }.get(raw, raw)
        if (
            not re.fullmatch("[0-9]{1,4}", str(minutes))
            or not 1 <= int(minutes) <= 1440
        ):
            return "Choose between one and 1440 minutes."
        await desk.change(op, matches, duration=int(minutes) * 60)
        return f"Snoozed for {minutes} minutes."
    await desk.change(op, matches)
    return "Acknowledged." if op == "acknowledge" else "Dismissed."


async def attach(desk):
    async def handle(variables):
        try:
            text = await respond(desk, variables["trigger"])
        except ServiceValidationError as exc:
            text = str(exc)
        return ScriptRunResult(
            conversation_response=text, service_response=None, variables={}
        )

    for op, commands in COMMANDS.items():
        remove = await async_attach_trigger(
            desk.hass, {"command": commands}, handle, {"trigger_data": {"id": op}}
        )
        desk.entry.async_on_unload(remove)
