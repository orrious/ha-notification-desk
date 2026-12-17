"""Exercise the beta-3 SQLite upgrade and overlapping send/acknowledgement operations."""

import asyncio
import sqlite3
from contextlib import closing
from datetime import timedelta

from homeassistant.core import Context, SupportsResponse
from test_desk import call, configure, ref

from custom_components.notification_desk.store import Store, keys


def test_upgrade_preserves_beta_three_rows(tmp_path):
    store = Store(tmp_path / "desk.sqlite")
    with closing(sqlite3.connect(store.path)) as db, db:
        db.executescript("""
        PRAGMA user_version=1;
        CREATE TABLE messages(id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL,
            created REAL NOT NULL,title TEXT NOT NULL,message TEXT NOT NULL,
            priority TEXT NOT NULL,expires REAL,clear_on_read INTEGER NOT NULL);
        CREATE TABLE copies(id TEXT REFERENCES messages ON DELETE CASCADE, audience TEXT,
            status TEXT NOT NULL DEFAULT 'pending',read INTEGER NOT NULL DEFAULT 0,
            revision INTEGER NOT NULL DEFAULT 1,wake REAL,changed REAL NOT NULL,
            delivery TEXT,reminder TEXT,attempt TEXT,PRIMARY KEY(id,audience));
        INSERT INTO messages VALUES('old','hash',1,'Title','Text','medium',NULL,0);
        INSERT INTO copies VALUES('old','person.alice','snoozed',1,4,80,20,'mail',NULL,'prior');
        INSERT INTO copies VALUES('old','person.bob','pending',0,1,NULL,1,NULL,NULL,NULL);
        """)
    store.transact("init")
    store.transact("init")
    (row,) = store.transact("visible", "person.alice", False)
    assert row["message"] == "Text" and row["wake"] == 80 and row["read"]
    assert len(row["deliveries"]) == 1 and row["attempt"] == "prior"
    assert not store.transact("linked", "prior", "person.alice")
    assert not store.transact("linked", "old", "person.alice")
    assert store.transact("linked", "old", "person.bob")
    (due,) = store.transact("tick", 81, 30)
    assert store.transact("claim", due, 81)
    assert not store.transact("claim", due, 81)
    store.transact("dispatch", due, "sent", "fresh")
    assert store.transact("linked", "fresh", "person.alice")
    assert not store.transact("linked", "fresh", "person.bob")


async def test_early_ack_and_private_default(hass, entry, freezer):
    await configure(hass, entry)
    desk = entry.runtime_data
    calls = []

    async def send(request):
        calls.append(dict(request.data))
        person = request.data["target"]["person_id"][0]
        uid = "alice" if person == "person.alice" else "bob"
        # Simulate the listener completing before the service response arrives.
        from homeassistant.core import Event

        await desk.acknowledged(
            Event(
                "supernotify_acknowledged",
                {"notification_id": "new-" + uid},
                context=Context(user_id="alice"),
            )
        )
        return {"id": "new-" + uid, "delivered": 1}

    hass.services.async_register(
        "supernotify", "notify", send, supports_response=SupportsResponse.OPTIONAL
    )
    data = dict(
        notification_id="original",
        title="Private",
        message="Secret",
        audience=["person.alice", "person.bob"],
        delivery="office_mail",
        remind_in=60,
    )
    assert (await call(hass, "create", **data))["created"]
    assert not (await call(hass, "create", **data))["created"]
    assert not calls
    freezer.tick(timedelta(seconds=61))
    await asyncio.gather(desk.tick(), desk.tick())
    await hass.async_block_till_done()
    assert len(calls) == 2
    assert all(
        c["message"] == "A message is waiting." and "title" not in c for c in calls
    )
    assert (await call(hass, "get_history", "alice"))["count"] == 1
    (bob,) = (await call(hass, "get_pending", "bob"))["notifications"]
    assert len(bob["deliveries"]) == 1
    await call(hass, "snooze", "bob", duration=60, **ref(bob))
    hass.bus.async_fire(
        "supernotify_acknowledged",
        {"notification_id": "new-bob"},
        context=Context(user_id="bob"),
    )
    await hass.async_block_till_done()
    freezer.tick(timedelta(seconds=61))
    await desk.tick()
    await hass.async_block_till_done()
    assert len(calls) == 2 and (await call(hass, "get_history", "bob"))["count"] == 1


def test_late_result_cannot_reopen_closed_copy(tmp_path):
    store = Store(tmp_path / "desk.sqlite")
    store.transact("init")
    store.transact(
        "create",
        dict(
            notification_id="id",
            audience=["person.alice"],
            message="Test",
            title="",
            priority="medium",
            clear_on_read=False,
            delivery="mail",
            remind_in=10,
        ),
        0,
    )
    (due,) = store.transact("tick", 10, 30)
    assert store.transact("claim", due, 10)
    read = store.transact("change", "read", keys([due]), 11, {})
    assert store.transact("current", due, 11)
    store.transact("change", "acknowledge", keys(read), 12, {})
    assert not store.transact("current", due, 12)
    assert not store.transact("dispatch", due, "sent", "late")
    assert not store.transact("linked", "late", "person.alice")
    (closed,) = store.transact("visible", "person.alice", True)
    assert (
        closed["status"] == "acknowledged"
        and closed["deliveries"][0]["outcome"] == "sent"
    )
    store.transact("tick", 86400 * 31, 30)
    with closing(sqlite3.connect(store.path)) as db:
        assert db.execute("SELECT count(*) FROM attempts").fetchone()[0] == 0


async def test_private_route_binding(hass, entry):
    await configure(hass, entry, private=True)
    from homeassistant.exceptions import ServiceValidationError
    from test_desk import choose, submit
    import pytest

    for audience in ["person.bob", "household", ["person.alice", "person.bob"]]:
        with pytest.raises(ServiceValidationError):
            await call(
                hass,
                "create",
                message="Private",
                audience=audience,
                delivery="office_mail",
            )
    for pairs in [
        ["missing=person.alice"],
        ["office_mail=person.missing"],
        ["office_mail=person.alice", "office_mail=person.bob"],
    ]:
        form = await choose(hass, entry, "settings")
        result = await submit(
            hass,
            form,
            private_routes=pairs,
            routes=["office_mail"],
            retention=30,
            voice=True,
            ack_events=True,
        )
        assert result["errors"] == {"private_routes": "invalid_route"}
        hass.config_entries.options.async_abort(result["flow_id"])
    assert entry.options["private_routes"] == {"office_mail": "person.alice"}
