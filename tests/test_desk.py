from datetime import timedelta

import pytest
from homeassistant.components import conversation
from homeassistant.core import Context, SupportsResponse
from homeassistant.exceptions import ServiceValidationError

from custom_components.notification_desk.runtime import DOMAIN


async def call(hass, op, user=None, **data):
    return await hass.services.async_call(
        DOMAIN,
        op,
        data,
        blocking=True,
        return_response=True,
        context=Context(user_id=user),
    )


def ref(row):
    return {k: row[k] for k in ("notification_id", "audience", "revision")}


async def test_scope(hass, entry):
    assert hass.states.get("notify.notification_desk")
    await hass.services.async_call(
        "notify",
        "send_message",
        {"entity_id": "notify.notification_desk", "message": "house"},
        blocking=True,
    )
    data = dict(
        notification_id="book",
        title="Library",
        audience=["person.alice", "person.bob"],
        message="ready",
    )
    assert (await call(hass, "create", **data))["created"]
    assert not (await call(hass, "create", **data))["created"]
    assert (await call(hass, "get_pending"))["count"] == 1
    rows = (await call(hass, "get_pending", "alice"))["notifications"]
    assert len(rows) == 2
    item = next(r for r in rows if r["message"] == "ready")
    with pytest.raises(ServiceValidationError):
        await call(hass, "dismiss", "bob", **ref(item))
    await call(hass, "acknowledge", "alice", **ref(item))
    assert (await call(hass, "get_history", "alice"))["count"] == 1
    assert (await call(hass, "get_pending", "bob"))["count"] == 2
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert (await call(hass, "get_history", "alice"))["count"] == 1
    assert (await call(hass, "get_history", "bob"))["count"] == 0


async def choose(hass, entry, action):
    flow = await hass.config_entries.options.async_init(entry.entry_id)
    assert action in flow["menu_options"]
    return await submit(hass, flow, next_step_id=action)


async def submit(hass, flow, **data):
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], user_input=data
    )
    if result["type"] == "create_entry":
        await hass.async_block_till_done()
    return result


async def configure(hass, entry, private=False):
    add = await choose(hass, entry, "add")
    assert (await submit(hass, add, person="person.alice", speaker="studio"))[
        "type"
    ] == "create_entry"
    flow = await choose(hass, entry, "settings")
    assert flow["type"] == "form", flow
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"],
        user_input={
            "voice": True,
            "retention": 30,
            "routes": ["office_mail"],
            "private_routes": ["office_mail=person.alice"] if private else [],
            "ack_events": True,
        },
    )
    assert result["type"] == "create_entry", result
    await hass.async_block_till_done()
    assert entry.state.value == "loaded"


async def test_voice(hass, entry):
    await configure(hass, entry)
    await call(
        hass, "create", audience="person.alice", title="Library", message="Book ready"
    )
    await call(hass, "create", audience="person.bob", title="Mail", message="Secret")

    async def ask(text):
        result = await conversation.async_converse(
            hass, text, None, Context(user_id="bob"), language="en", device_id="kitchen"
        )
        return result.response.speech["plain"]["speech"]

    assert await ask("read my notifications") == "No pending notifications."

    async def lookup(call):
        assert call.data["sentence"]
        return {"speaker": "studio"}

    hass.services.async_register(
        "voice_match_speaker", "lookup", lookup, supports_response=SupportsResponse.ONLY
    )
    assert await ask("read my notifications") == "Book ready."
    assert "10 minutes" in await ask("snooze the library notification for ten minutes")
    assert (await call(hass, "get_pending", "alice"))["count"] == 0
    assert (await call(hass, "get_pending", "bob"))["count"] == 1


async def test_replay(hass, entry, freezer):
    await configure(hass, entry)
    calls = []

    async def send(call):
        calls.append(dict(call.data))
        return {"id": "next", "delivered": 1}

    hass.services.async_register(
        "supernotify", "notify", send, supports_response=SupportsResponse.OPTIONAL
    )
    payload = await call(
        hass, "create", audience="household", message="Milk", delivery="office_mail"
    )
    await call(
        hass,
        "snooze",
        notification_id=payload["notification_id"],
        audience="household",
        revision=1,
        duration="00:10:00",
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert not calls
    freezer.tick(timedelta(minutes=11))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert len(calls) == 1
    assert calls[0]["extra_data"]["instance_id"] == payload["notification_id"]
    assert (await call(hass, "get_pending"))["count"] == 1


async def test_expiry_and_stale_actions(hass, entry, freezer):
    key = dict(notification_id="abc", audience="household", revision=1)
    await call(
        hass,
        "create",
        notification_id="abc",
        audience="household",
        message="Old",
        expires_in="00:05:00",
    )
    with pytest.raises(ServiceValidationError):
        await call(hass, "snooze", duration="00:06:00", **key)
    await call(hass, "update", notification_id="abc", message="New")
    with pytest.raises(ServiceValidationError):
        await call(hass, "dismiss", **key)
    freezer.tick(timedelta(minutes=6))
    (row,) = (await call(hass, "get_history"))["notifications"]
    assert (row["message"], row["status"]) == ("New", "expired")


async def test_cancel(hass, entry, freezer):
    await configure(hass, entry)
    calls = []

    async def send(call):
        calls.append(call)

    hass.services.async_register(
        "supernotify", "notify", send, supports_response=SupportsResponse.OPTIONAL
    )
    await call(
        hass,
        "create",
        notification_id="milk",
        message="Milk",
        audience="household",
        delivery="office_mail",
    )
    key = dict(notification_id="milk", audience="household")
    await call(hass, "snooze", revision=1, duration="00:01:00", **key)
    await call(hass, "snooze", revision=2, duration="00:03:00", **key)
    freezer.tick(timedelta(minutes=2))
    assert not (await call(hass, "get_pending"))["count"]
    await call(hass, "dismiss", revision=3, **key)
    freezer.tick(timedelta(minutes=5))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert not calls
    assert not (await call(hass, "get_pending", include_snoozed=True))["count"]


async def test_ack_context(hass, entry):
    await configure(hass, entry)
    await call(
        hass,
        "create",
        notification_id="a",
        message="Mail",
        audience=["person.alice", "person.bob"],
    )
    for uid in (None, "bob", "alice", "alice"):
        hass.bus.async_fire(
            "supernotify_acknowledged",
            {"notification_id": "a", "person": "person.alice"},
            context=Context(user_id=uid),
        )
        await hass.async_block_till_done()
        assert (await call(hass, "get_history", "alice"))["count"] == int(
            uid == "alice"
        )
    with pytest.raises(ServiceValidationError):
        await call(hass, "update", notification_id="a", message="Changed")
    assert (await call(hass, "get_pending", "bob"))["count"] == 1


async def test_bulk_clear(hass, entry):
    for priority in ("critical", "medium"):
        await call(
            hass,
            "create",
            message=priority,
            audience="household",
            priority=priority,
            clear_on_read=True,
        )
    assert (await call(hass, "clear", audience="household"))["count"] == 1
    (item,) = (await call(hass, "get_pending"))["notifications"]
    assert item["priority"] == "critical"
    await call(hass, "read", **ref(item))
    assert (await call(hass, "get_history"))["count"] == 2


async def test_action_descriptions(hass, entry):
    from homeassistant.helpers.service import async_get_all_descriptions

    from custom_components.notification_desk import SCHEMAS

    descriptions = (await async_get_all_descriptions(hass))[DOMAIN]
    assert set(descriptions) == set(SCHEMAS)
    assert "duration" in descriptions["snooze"]["fields"]


async def test_manage_existing_users(hass, entry):
    old = {
        "speakers": {"studio": "person.alice", "guest": "person.bob"},
        "retention": 42,
        "voice": True,
        "routes": ["office_mail"],
        "ack_events": True,
    }
    hass.config_entries.async_update_entry(entry, options=old)
    await hass.async_block_till_done()
    await call(hass, "create", message="Private", audience="person.alice")
    flow = await choose(hass, entry, "edit")
    form = await submit(hass, flow, mapping="studio")
    assert {
        str(k): k.description["suggested_value"] for k in form["data_schema"].schema
    } == {"person": "person.alice", "speaker": "studio"}
    invalid = await submit(hass, form, person="person.bob", speaker="guest")
    assert invalid["errors"] == {"speaker": "duplicate", "person": "linked"}
    assert entry.options == old
    assert (await submit(hass, invalid, person="person.alice", speaker=" new "))[
        "type"
    ] == "create_entry"
    assert entry.options == {
        **old,
        "speakers": {"new": "person.alice", "guest": "person.bob"},
    }
    flow = await choose(hass, entry, "remove")
    confirm = await submit(hass, flow, mapping="new")
    assert confirm["step_id"] == "confirm_remove"
    assert "new" in entry.options["speakers"]
    assert (await submit(hass, confirm))["type"] == "create_entry"
    assert entry.options == {**old, "speakers": {"guest": "person.bob"}}
    assert (await call(hass, "get_pending", "alice"))["count"] == 1
    hass.states.async_remove("person.bob")
    confirm = await submit(hass, await choose(hass, entry, "remove"), mapping="guest")
    await submit(hass, confirm)
    assert entry.options["speakers"] == {}
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["menu_options"] == {"add": "Add user", "settings": "General settings"}
    hass.config_entries.options.async_abort(menu["flow_id"])


@pytest.mark.parametrize("linked", [False, True])
async def test_options_with_cached_beta_one_description(hass, entry, linked):
    from homeassistant.helpers.translation import async_get_translations

    if linked:
        await configure(hass, entry)
    prefix = f"component.{DOMAIN}.options.step."
    translations = {
        prefix
        + "init.description": "Speaker mappings — {mappings}. Select a person and enter their exact enrolled label.",
        **await async_get_translations(hass, "en", "options", [DOMAIN]),
    }
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    key = prefix + menu["step_id"] + "."
    description = translations[key + "description"]
    assert (
        description.format(**(menu.get("description_placeholders") or {}))
        == description
    )
    for action in menu["menu_options"]:
        assert translations[key + "menu_options." + action]
    hass.config_entries.options.async_abort(menu["flow_id"])


async def test_due_only(hass, entry, freezer):
    await configure(hass, entry)
    sends = []

    async def send(call):
        sends.append(dict(call.data))
        return {"id": "retry" + str(len(sends)), "delivered": 1}

    hass.services.async_register(
        "supernotify", "notify", send, supports_response=SupportsResponse.OPTIONAL
    )

    async def current():
        (r,) = (await call(hass, "get_pending", "alice", include_snoozed=True))[
            "notifications"
        ]
        return ref(r)

    await call(
        hass,
        "create",
        audience="person.alice",
        notification_id="abc",
        message="Library",
        delivery="office_mail",
        remind_in="00:01:00",
    )
    assert not sends
    freezer.tick(timedelta(seconds=61))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert len(sends) == 1 and sends[0]["target"] == {"person_id": ["person.alice"]}
    await call(hass, "snooze", "alice", duration=100, **await current())
    await call(hass, "resume", "alice", **await current())
    freezer.tick(timedelta(seconds=101))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert len(sends) == 1
    await call(hass, "update", notification_id="abc", message="Edited")
    for key in ("abc", "retry1"):
        hass.bus.async_fire(
            "supernotify_acknowledged",
            {"notification_id": key},
            context=Context(user_id="alice"),
        )
        await hass.async_block_till_done()
        assert (await current())["notification_id"] == "abc"
    await call(hass, "snooze", "alice", duration=60, **await current())
    freezer.tick(timedelta(seconds=61))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert len(sends) == 2
    hass.bus.async_fire(
        "supernotify_acknowledged",
        {"notification_id": "retry2"},
        context=Context(user_id="alice"),
    )
    await hass.async_block_till_done()
    assert (await call(hass, "get_history", "alice"))["count"] == 1


async def test_timer_expiry(hass, entry, freezer):
    await configure(hass, entry)
    payload = dict(
        audience="household", message="Milk", delivery="office_mail", expires_in=120
    )
    with pytest.raises(ServiceValidationError):
        await call(hass, "create", **payload, remind_in=120)
    await call(hass, "create", **payload, remind_in=60)
    freezer.tick(timedelta(seconds=121))
    await entry.runtime_data.tick()
    (closed,) = (await call(hass, "get_history"))["notifications"]
    assert closed["status"] == "expired" and not closed["deliveries"]
