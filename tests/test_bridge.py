from datetime import timedelta

import pytest
from homeassistant.setup import async_setup_component
from test_desk import call, configure, ref

pytest.importorskip("custom_components.supernotify")


async def test_supernotify(hass, entry, freezer):
    await configure(hass, entry, private=True)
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
            data=dict(
                notification_id="{{ notification_id }}",
                instance_id="{{ notification_id }}",
            ),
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

    # Use real send IDs from the fork, including one older than the latest reminder.
    from homeassistant.core import Context

    desk = entry.runtime_data
    import sqlite3
    from contextlib import closing

    def attempts():
        with closing(sqlite3.connect(desk.store.path)) as db:
            return [
                r[0]
                for r in db.execute("SELECT send_id FROM attempts ORDER BY revision")
            ]

    (first,) = await hass.async_add_executor_job(attempts)
    assert first and first != result["id"]
    await call(hass, "snooze", "alice", duration="00:01:00", **ref(item))
    assert await hass.config_entries.async_reload(entry.entry_id)
    freezer.tick(timedelta(minutes=2))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    ids = await hass.async_add_executor_job(attempts)
    assert len(calls) == 3 and len(set([*ids, result["id"]])) == 3
    assert ids[0] == first
    assert [c["notification_id"] for c in calls] == [result["id"], *ids]
    assert calls[-1]["instance_id"] == result["id"]
    assert calls[-1]["message"] == "First"
    (item,) = (await call(hass, "get_pending", "alice"))["notifications"]
    assert len(item["deliveries"]) == 2
    await call(hass, "snooze", "alice", duration="00:01:00", **ref(item))
    for uid in ("bob", "alice", "alice"):
        await hass.services.async_call(
            "supernotify",
            "acknowledge",
            {"notification_id": first, "person": "person.alice"},
            blocking=True,
            context=Context(user_id=uid),
        )
        await hass.async_block_till_done()
        assert (await call(hass, "get_history", "alice"))["count"] == int(
            uid == "alice"
        )
    freezer.tick(timedelta(minutes=2))
    await entry.runtime_data.tick()
    await hass.async_block_till_done()
    assert len(calls) == 3
    (closed,) = (await call(hass, "get_history", "alice"))["notifications"]
    assert (
        closed["notification_id"] == result["id"] and closed["status"] == "acknowledged"
    )
    assert len(closed["deliveries"]) == 2
