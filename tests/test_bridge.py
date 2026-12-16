from datetime import timedelta

import pytest
from homeassistant.setup import async_setup_component
from test_desk import call, configure, ref
from test_desk import entry as entry

pytest.importorskip("custom_components.supernotify")


async def test_supernotify(hass, entry, freezer):
    await configure(hass, entry)
    calls = []

    async def send(request):
        calls.append(dict(request.data))

    hass.services.async_register("testing", "office", send)
    delivery = dict(
        transport="generic",
        target_required="never",
        inclusion=["default", "explicit"],
        options={"raw": True},
    )
    deliveries = {
        "desk": dict(
            **delivery,
            action="notification_desk.create",
            data=dict(
                notification_id="{{ notification_id }}",
                audience="person.alice",
                delivery="office_mail",
                priority="{{ notification_priority }}",
            ),
        ),
        "office_mail": dict(
            **delivery,
            action="testing.office",
            data=dict(notification_id="mail", instance_id="{{ notification_id }}"),
        ),
    }
    assert await async_setup_component(
        hass, "supernotify", {"supernotify": {"delivery": deliveries}}
    )
    await hass.async_block_till_done()
    result = await hass.services.async_call(
        "supernotify",
        "notify",
        {"message": "First"},
        blocking=True,
        return_response=True,
    )
    await hass.async_block_till_done()
    (row,) = (await call(hass, "get_pending", "alice"))["notifications"]
    assert row["notification_id"] == result["id"] == calls[0]["instance_id"]
    await call(hass, "snooze", "alice", duration="00:10:00", **ref(row))
    freezer.tick(timedelta(minutes=11))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    (item,) = (await call(hass, "get_pending", "alice"))["notifications"]
    assert len(calls) == 2 and calls[-1]["instance_id"] == row["notification_id"]
    assert item["reminder"] == "sent"
