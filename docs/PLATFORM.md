# The app as your only chat app

Hermes talks to people through chat platforms: Telegram, Signal, Slack and so on. This app is one of them. You need no other chat app,
no phone number and no bot. It is a normal Hermes plugin (`plugin/ham`); Hermes itself is not changed.

`./install.sh` turns it on for every agent that has no chat app, and for agents you add later. Agents with a chat app keep it.

```
./ham platform status            which agents use it
./ham platform on AGENT          turn it on (an agent can also have another chat app)
./ham platform off AGENT         turn it off; its conversation can still be read, not continued
```

These need no restart of Hermes, but its gateway must be running. Made for Hermes 1.1 or newer, on Linux and macOS.

What you get: the conversation with its history, `/new` and `/compress`, approval and question cards, results of background work as new
messages, scheduled reports in the conversation, files and pictures the agent sends, spoken replies, and notifications for all of it.

What to know

- What an agent sends is kept for 30 days in `plugin-data/ham` of its Hermes folder. While the app is stopped nothing is lost: it is told
  when the app is back.
- An agent reaches only you. A message to anybody else is refused.
- Nothing can be said to an agent through the plugin. What you write goes through the app and its sign-in only. The plugin hands Hermes one
  fixed line when a conversation begins ("This conversation is now in the app"), without a model, because Hermes brings results of background
  work back only to a conversation that was opened through its platform.
- Turning it on sets `cron.mirror_delivery: true` (reports are part of the conversation) and `approvals.destructive_slash_confirm: false`
  (`/new` works at once). Turning it off puts both back.
- Notifications need the phone or computer app, with *Notifications* on in its settings.
- When only some agents use it, the main profile has the plugin too, without a chat: Hermes has to know the platform when it starts.

## Moving a conversation from another chat app

The conversation moves with its whole history, its settings, and the scheduled jobs that report to it. This works for an agent that talks
with one person in that app and is set up with lines in its `.env`.

**In the app:** Settings, *Move conversations from one app to another*. Pick the app and the agents, look at what would change, confirm.
The app stops the Hermes gateway itself, moves, starts it and checks that the app platform is connected; if anything fails, everything is put
back. It never starts while an agent is working. *Undo* is in the same place. This needs a gateway installed as a service of your own user
(`hermes gateway install`, Linux or macOS); with a system-wide service use the terminal. Only moving into this app is offered: moving between
two other chat apps cannot be done safely.

**In the terminal:**

1. `./ham platform move --from signal AGENT` shows what would change.
2. Stop the Hermes gateway (`hermes gateway stop`).
3. `./ham platform move --from signal --apply AGENT`
4. Start the gateway again.

Copies of all files go to `backups/platform-move-<time>/` first. Back, with everything said since: `./ham platform move --undo AGENT`, again
with the gateway stopped. The other app's account is not touched; only its lines in `.env` are switched off.

Look at instructions that name the old app: scheduled jobs (the tool lists them), `SOUL.md`, skills, and your own plugins or hooks that check
the platform's name. It is `ham` now, and the person is `owner`.
