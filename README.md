# Notification Desk

A local inbox for Home Assistant 2026.12.2. Open **Notification Desk** in the sidebar to see your personal and household messages together, newest first. A group icon identifies shared messages. Tap a row for actions. Snoozed messages show their return time. Resolved messages are available through the history action.

## Install the beta through HACS

1. Back up your Home Assistant configuration. In HACS, open the menu and choose **Custom repositories**.
2. Add `https://github.com/orrious/ha-notification-desk` as an **Integration**.
3. Open **Notification Desk**, choose **Download**, enable prereleases and select `v0.1.0-beta.2`. HACS downloads `notification_desk.zip` from the release.
4. Restart Home Assistant. Under **Settings → Devices & services → Add integration**, select **Notification Desk**.
5. Reload the browser or reopen the Companion app to load the sidebar module. Open **Notification Desk**. The built-in Notifications entry remains available.
6. Under **Settings → People**, link each personal inbox to a unique HA user via its person entity. Keep those entity IDs stable. Renaming or reusing an ID can change access to stored messages.

For manual installation, extract [notification_desk.zip](https://github.com/orrious/ha-notification-desk/releases/download/v0.1.0-beta.2/notification_desk.zip) directly into `/config/custom_components/notification_desk/`. Check that `manifest.json` is in that directory and follow steps 4–6.

The drawer uses HA's frontend components, theme variables and dialog manager. It relies on the current sidebar item ID and dialog events, which can change with frontend releases. The direct path `/notification-desk` also opens the drawer and returns to the default dashboard on close.

## Try a message

Run this in **Developer tools → Actions** as an administrator. Change the audience to an existing person entity such as `person.paul` to try a private message.

```yaml
action: notification_desk.create
data:
  audience: household
  title: Library
  message: Your reserved book is ready.
  priority: medium
  expires_in: "24:00:00"
  clear_on_read: false
```

The response includes `notification_id` and `created`. Supply an opaque unique ID for retries. An identical request with the same ID is ignored while retained. Conflicting payloads fail. The household has one shared copy, so one acknowledgment resolves it for everyone. A YAML list of person IDs gives each recipient a separate copy. Household and personal recipients cannot be mixed on one ID. For simple shared messages use `notify.send_message` targeting `notify.notification_desk`.

## Actions

All actions below use the `notification_desk` domain. Create and update use HA's admin service helper, which also permits system automations. Queries return only household items and the current user's linked person. An unlinked or absent user gets household access only.

- `get_pending` accepts `include_snoozed: true`. `get_history` lists acknowledged, dismissed and expired copies. Both return `notifications`, `count` and `person`. In a script, use `response_variable: inbox` and read `inbox.notifications`.
- Pass the current row's `notification_id`, `audience` and `revision` to `read`, `acknowledge`, `dismiss`, `snooze` or `resume`. Snooze also requires a duration such as `"00:10:00"`. Stale revisions fail. Snoozes survive restarts. Closing a message cancels the wake-up.
- `read` marks an item read. With `clear_on_read`, it also acknowledges it. `clear` takes one audience and skips critical and snoozed messages.
- `update` accepts the ID, message and optional title while all copies remain active. It resets their read flags.
- `notification_desk_changed` carries the ID, revision, action, status and operation ID. Refresh the scoped query after changes. Events omit the text and audience.

## Optional local Assist

Enable voice under **Configure → General settings**. Disable overlapping sentence handlers first. The built-in English conversation agent can respond through the existing Assist TTS stage, including Piper.

Try “Do I have any notifications?”, “Read my notifications”, “Read household notifications”, “Read my critical notifications”, “Snooze the library notification for ten minutes”, “Acknowledge the library notification”, “Clear my notifications” or “Clear household notifications”. Named commands require a unique matching title or ID. Read returns up to five pending messages in priority order. A message counts as read when the reply is prepared. Audio playback cannot be confirmed.

On devices reporting a device or satellite ID, use **Configure → Add user** to link each Voice Match Speaker label to a person. **Edit user** lets you change either value. **Remove user** asks for confirmation and only removes the voice link. Existing beta 1 links are retained. Desk calls `voice_match_speaker.lookup` with the current sentence. Failed or missing matches get household access only. Requests without device identifiers rely on the signed-in account. Verify your satellite supplies a device ID before enabling personal voice access. Voice matching can be wrong and people nearby can hear replies. Use non-sensitive messages.

## Optional Supernotify 2.22.0-beta.4

Approve a named delivery such as `office_mail` in Configure before using the following example. Add this entry under Supernotify's existing `delivery` mapping and select it explicitly on the initial send. Replace the example person. The separate office delivery must accept an `instance_id` override and must never route reminders back into Desk.

```yaml
desk:
  transport: generic
  action: notification_desk.create
  target_required: never
  inclusion: [explicit]
  options:
    raw: true
  data:
    notification_id: "{{ notification_id }}"
    audience: person.paul
    priority: "{{ notification_priority }}"
    delivery: office_mail
```

For inbox-only delivery omit the inner `delivery` field. Reminders support one audience per routed message. At wake or manual resume Desk asks Supernotify for the saved fixed delivery with generic text, force resend and the original ID in `extra_data.instance_id`. Each send has a separate attempt ID. An unavailable route or uncertain delivery leaves the item pending without automatic retries. Check the expanded row for the outcome. This beta does not control EchoMuse rings, clear physical endpoints, or send Companion push buttons.

Optional Supernotify acknowledgment handling requires a signed-in event context and an unchanged revision-one item. A conflicting person label is ignored along with the event. Use Desk actions for later revisions.

## Data and testing

Back up `.storage/notification_desk.sqlite` with HA stopped. Messages are stored locally in plaintext and survive integration removal. Resolved items are purged once all copies have been closed for the configured period, initially 30 days. HA traces, other integrations and announcements can expose content. Protect backups and automation permissions.

Use Python 3.14, install `requirements-test.txt` in a clean environment, then run `python -m pytest --asyncio-mode=auto tests`. The optional bridge test requires Supernotify beta 4 with its dependencies importable as `custom_components.supernotify`. It uses a simulated delivery endpoint.
