"""Person-scoped inbox operations and durable wake-ups."""

import asyncio
import logging
from datetime import timedelta

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util
from homeassistant.util.ulid import ulid_now

from .store import HOUSE, Invalid, Store, keys

DOMAIN = "notification_desk"
LOGGER = logging.getLogger(__name__)


class Desk:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.store = Store(hass.config.path(".storage", "notification_desk.sqlite"))
        self.lock = asyncio.Lock()
        self.cancel = None
        self.closed = False
        # An endpoint may reply before notify returns its generated ID.
        self.inflight = {}

    async def db(self, method, *args):
        try:
            return await self.hass.async_add_executor_job(
                self.store.transact, method, *args
            )
        except Invalid as exc:
            raise ServiceValidationError(str(exc)) from exc

    def person(self, user_id):
        if not user_id:
            return None
        matches = [
            s.entity_id
            for s in self.hass.states.async_all("person")
            if s.attributes.get("user_id") == user_id
        ]
        return matches[0] if len(matches) == 1 else None

    def emit(self, action, rows):
        for row in rows:
            self.hass.bus.async_fire(
                "notification_desk_changed",
                {
                    "notification_id": row["notification_id"],
                    "revision": row["revision"],
                    "action": action,
                    "status": row["status"],
                    "operation_id": ulid_now(),
                },
            )

    async def start(self):
        await self.db("init")
        await self.tick()

    def stop(self):
        self.closed = True
        if self.cancel:
            self.cancel()

    async def tick(self, _time=None):
        async with self.lock:
            if self.closed:
                return
            await self.maintain()

    async def maintain(self):
        now = dt_util.utcnow()
        changes = await self.db(
            "tick", now.timestamp(), self.entry.options.get("retention", 30)
        )
        for row in changes:
            self.emit("expire" if row["status"] == "expired" else "resume", [row])
        await self.schedule()

    async def schedule(self):
        deadlines, queued = await self.db("schedule")
        if self.closed:
            return
        if self.cancel:
            self.cancel()
        now = dt_util.utcnow()
        delay = min([3600] + [max(0.01, d - now.timestamp()) for d in deadlines])
        self.cancel = async_track_point_in_utc_time(
            self.hass, self.tick, now + timedelta(seconds=delay)
        )
        for row in queued:
            # Claim before sending. A crash during a call must not replay audio on boot.
            if not await self.db("claim", row, now.timestamp()):
                continue
            self.entry.async_create_task(
                self.hass, self.realert(row), "Notification Desk reminder"
            )

    def allowed(self, route, audience):
        owner = self.entry.options.get("private_routes", {}).get(route)
        return (
            route in self.entry.options.get("routes", [])
            and (owner is None or owner == audience)
            and (audience == HOUSE or self.hass.states.get(audience) is not None)
        )

    async def realert(self, row):
        route = row["delivery"]
        state = "unavailable"
        attempt = None
        async with self.lock:
            if self.closed:
                return
            if not await self.db("current", row, dt_util.utcnow().timestamp()):
                await self.db("dispatch", row, "cancelled", None)
                return
            key = keys([row])[0]
            self.inflight[key] = set()
        personal = row["audience"] != HOUSE
        full_text = personal and route in self.entry.options.get("private_routes", {})
        if self.allowed(route, row["audience"]) and self.hass.services.has_service(
            "supernotify", "notify"
        ):
            try:
                async with asyncio.timeout(30):
                    result = await self.hass.services.async_call(
                        "supernotify",
                        "notify",
                        {
                            **(
                                {"target": {"person_id": [row["audience"]]}}
                                if personal
                                else {}
                            ),
                            "delivery": [route],
                            "delivery_selection": "fixed",
                            "force_resend": True,
                            "message": row["message"]
                            if full_text
                            else "A message is waiting.",
                            **({"title": row["title"]} if full_text else {}),
                            "priority": row["priority"],
                            "extra_data": {"instance_id": row["notification_id"]},
                        },
                        blocking=True,
                        return_response=True,
                    )
                if result:
                    attempt = result.get("id")
                    state = "sent" if result.get("delivered") else "not_sent"
            except Exception:
                LOGGER.warning("Supernotify reminder outcome unknown")
                state = "unconfirmed"
        async with self.lock:
            early = self.inflight.pop(key)
            if await self.db("dispatch", row, state, attempt) and not self.closed:
                self.emit("reminder_result", [row])
            if not self.closed and attempt and attempt in early:
                await self.maintain()
                await self.resolve(attempt, row["audience"], None)

    async def query(self, person, history=False):
        async with self.lock:
            await self.maintain()
            return await self.db("visible", person, history)

    async def create(self, data):
        data = dict(data)
        audiences = sorted(set(data["audience"]))
        if not audiences or (HOUSE in audiences and len(audiences) > 1):
            raise ServiceValidationError(
                "Choose either household or one or more people."
            )
        for audience in audiences:
            if audience != HOUSE and (
                not audience.startswith("person.")
                or self.hass.states.get(audience) is None
            ):
                raise ServiceValidationError("Unknown recipient.")
        if data.get("delivery") and not all(
            self.allowed(data["delivery"], audience) for audience in audiences
        ):
            raise ServiceValidationError("Select an approved reminder delivery.")
        if "remind_in" in data and (
            not data.get("delivery")
            or ("expires_in" in data and data["remind_in"] >= data["expires_in"])
        ):
            raise ServiceValidationError(
                "Choose a delivery and a reminder before expiration."
            )
        data["audience"] = audiences
        data.setdefault("notification_id", ulid_now())
        data.setdefault("priority", "medium")
        data.setdefault("title", "")
        data.setdefault("clear_on_read", False)
        async with self.lock:
            await self.maintain()
            rows = await self.db("create", data, dt_util.utcnow().timestamp())
            self.emit("create", rows)
            await self.schedule()
            return {"notification_id": data["notification_id"], "created": bool(rows)}

    async def change(self, action, rows, **data):
        async with self.lock:
            await self.maintain()
            changed = await self.db(
                "change", action, keys(rows), dt_util.utcnow().timestamp(), data
            )
            self.emit(action, changed)
            await self.schedule()
            return {"count": len(changed)}

    async def acknowledged(self, event):
        """Resolve a send ID only for the signed-in recipient and current content."""
        uid = event.context.user_id
        send_id = event.data.get("notification_id")
        if (
            not uid
            or not self.entry.options.get("ack_events")
            or not isinstance(send_id, str)
        ):
            return
        person = self.person(uid)
        label = event.data.get("person")
        if label and label != person:
            return
        async with self.lock:
            if self.closed:
                return
            await self.maintain()
            if await self.resolve(send_id, person, label):
                return
            for (_, audience, _), pending in self.inflight.items():
                if (audience == person or (audience == HOUSE and not label)) and len(
                    pending
                ) < 64:
                    pending.add(send_id)

    async def resolve(self, send_id, person, label):
        """Called under the desk lock. Only a unique, current link can close a copy."""
        matches = await self.db("linked", send_id, person)
        if len(matches) != 1 or (label and matches[0]["audience"] != person):
            return False
        changed = await self.db(
            "change", "acknowledge", keys(matches), dt_util.utcnow().timestamp(), {}
        )
        self.emit("acknowledge", changed)
        await self.schedule()
        return True
