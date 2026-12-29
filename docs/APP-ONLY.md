# App only: the older way, standing in for Signal

**There is a better way now: [the app as a chat platform of its own](PLATFORM.md).** It needs no Signal settings, brings files too, and loses
nothing while the app is stopped. This page is for servers that still use the stand-in.

You can talk to your agents only through this app and keep every conversation that began in Signal.

**Do not simply switch Signal off in Hermes.** The old conversations still open and answer then, but Hermes refuses to put results of
background helpers and scheduled reports into them, because their chat app has no connection. Instead, let the app stand in for the Signal
service. Hermes keeps its connection, and nothing goes to Signal.

1. In `ham.env`: `HAM_CHANNEL_PORT=9131` (any free port). `./ham restart`.
2. In the `.env` of every agent (`~/.hermes/profiles/<agent>/.env`, or `~/.hermes/.env`): `SIGNAL_HTTP_URL=http://127.0.0.1:9131`.
   Leave the other `SIGNAL_` lines as they are; they say who the owner is.
3. `hermes -p <agent> config set approvals.destructive_slash_confirm false`, so `/new` works at once. Its question can only be answered in a
   chat app.
4. Restart the Hermes gateway.

Back: undo the lines and restart the gateway.

What to know

- Nothing can come in through the stand-in. What you write goes through the app and its sign-in only. A message you still send in Signal is
  not answered.
- An agent reaches nobody but you: a message to another person or a group in Signal fails with an error.
- Scheduled reports land in the agent's conversation and are told as news. So is what is not in a conversation, such as Hermes restarting.
- Notifications need the phone or computer app, with *Notifications* on in its settings. A browser shows none for these.
- While this app is stopped, reports cannot be delivered, just as when the Signal service was stopped. Hermes connects again by itself.
- Files other than pictures and sound show their name only.
- The Signal accounts themselves are not touched. Keep the Signal service installed if you may want to go back.
