# Client API (version 1)

How a native mobile or desktop app (or a script) talks to a Hermes Agent Manager server. The web app uses the same
routes. Everything is JSON unless noted. Times are Unix seconds (floats).

`GET /healthz` needs no login: `{"ok": true, "app": "hermes-agent-manager", "version": "0.1.0", "api": 1}`.
Use it to check that an address the user typed is really this server. `api` changes only when something here breaks.

## 1. Address

- Default address is `http://127.0.0.1:9121`. From other devices use the HTTPS address the owner published
  (for example `https://my-machine.my-tailnet.ts.net` from `tailscale serve`).
- The server refuses host names it does not know with status **421**. The owner adds names under
  Settings, Server, or with `HAM_PUBLIC_HOST`. A Tailscale name is found automatically.
- A reverse proxy may put its own login page in front (docs/CONNECT.md). Then every request, `/healthz` too, is answered with a redirect
  or an HTML page instead of JSON. Read the form, send the code, and add the cookies you get to every request and to `/ws`.
- Do not send the password to a plain `http://` address that is not this device. Warn the user.

## 2. Signing in

There is one owner password. A native client swaps it once for a token and keeps only the token, in the platform's
secure storage.

```
POST /api/token
{"password": "...", "client": "Pixel 9"}
-> 200 {"token": "hamt_...", "token_type": "Bearer", "expires_at": 1893456000.0, "id": "4f1c..."}
```

| Status | Meaning |
|---|---|
| 403 | wrong password |
| 409 | no password has been set on the server yet (`"setup_needed": true`): open the web page to finish setup |
| 421 | host name not allowed |
| 429 | too many wrong tries; the message says how long to wait, `retry_after` has the seconds |

Then send on every request:

```
Authorization: Bearer hamt_...
```

- With a bearer token no `Origin` and no `X-HAM-Request` header are needed. (Browsers sign in with a cookie and need both.)
- A token lives 90 days, and its life is extended while it is used. **401** on any call means: sign in again.
- `POST /api/logout` with the header ends that token. A password change ends all of them.
- `GET /api/login` (no login needed): `{"password_set", "signed_in", "setup_needed", "name", "app", "version", "api"}`.
- `GET /api/devices` lists sign-ins: `{"devices": [{"id", "client", "kind": "browser"|"token", "created", "used", "until", "current"}]}`.
  `POST /api/devices/revoke {"id"}` ends one.

## 3. Start-up data

`GET /api/bootstrap`

```json
{
  "app": "hermes-agent-manager", "version": "0.4.0", "api": 1,
  "name": "Hermes",
  "agents": [
    {"id": "default", "label": "Hermes", "picture": "",
     "chat": {"id": "20260101_...", "source": "telegram", "title": "...", "message_count": 12,
              "last_activity_at": 0.0, "started_at": 0.0, "ended_at": null, "routed": true, "chat_type": "dm", "model": "..."}}
  ],
  "profiles": [{"id": "default", "label": "Hermes", "agent": true}],
  "platforms": {"telegram": "Telegram"},
  "voice": {"ready": true, "engine": "fish", "local": true},
  "features": {"agent_line": false, "owner_input": true, "claude_code": true, "system_cron": true},
  "timezone": "America/New_York", "allow_writes": true,
  "bridge": {"connected": true, "error": null}
}
```

- `agents` is the list to show, in order. `id` is the Hermes profile; every other route calls it `profile`.
- `chat` is the agent's main conversation (the one its chat app uses: Telegram, Slack, Signal, ...), or `null`.
- `picture` is empty, or changes with the agent's picture: `GET /api/agents/picture?profile=&v=<picture>`. Set one with
  `POST /api/agents/picture {"profile", "data_b64"}` (PNG, JPEG, WebP; 3 MB, 2048 x 2048), remove it with `POST /api/agents/picture/remove {"profile"}`.
- `servers`, and `server` and `up` on an agent: only when other servers were added, see section 9.
- `bridge.connected` is false while Hermes itself is not running. Reading still works, sending does not.

`GET /api/status` (poll every 10 s or so): `{"gateway": {"service", "pid_alive", "uptime", "version", "chat": {"<profile>": {"platform", "state", "at"}}}, "bridge", "claude_running", "watches": {"<profile>:<session>": {"running", "pending"}}, "now"}`.

## 4. Conversations

| Route | What |
|---|---|
| `GET /api/hermes/sessions?profile=all` | `{"sessions": [...], "pinned": {"<profile>": "<session id>"}}`, newest first |
| `GET /api/hermes/session?profile=&id=` | one session; look at `can_send`, `routed`, `main`, `ended_at` |
| `GET /api/hermes/messages?profile=&id=&limit=150` | `{"rows": [...], "has_more"}` oldest to newest. Page back with `before_id`, forward with `after_id` |
| `POST /api/chat/new {"profile", "title"?}` | start a new conversation: `{"ok", "profile", "session_id"}` |
| `POST /api/chat/attach {"profile", "session_id", "filename", "data_b64"}` | stage an image (10 MB): returns `handle` for `send` |
| `POST /api/chat/document {"profile", "filename", "data_b64"}` | save a document (25 MB): returns `note`; add that line to the message text |
| `POST /api/chat/voice {"profile", "session_id", "mime", "data_b64", "duration"?}` | voice note: speech to text, then sent as a message |
| `POST /api/chat/read {"profile", "session_id", "at"?}` | an agent's main conversation was read, up to the message of time `at` (its `ts`; now, when left out). Every device gets `read` |
| `GET /api/media/row?profile=&session=&id=&i=` | an attachment of a stored message (`410`: no longer kept) |
| `GET /api/voice/file/<id>` | audio of a voice note or a spoken reply |
| `POST /api/hermes/session/rename {"profile", "id", "title", "confirm": true}` | rename |
| `GET /api/platform-move`, `POST /api/platform-move/plan`, `POST /api/platform-move/start {"action": "move\|undo\|recover", "source", "agents", "confirm": true}` | moving conversations into the app and back (Settings); this server only |
| `POST /api/hermes/session/unarchive {"profile", "id"}` | bring back an archived conversation; it is pinned in Hermes, so the daily sweep leaves it |

Useful session fields: `id, profile, source, title, preview, last_at, message_count, ended_at, chat_pinned, turn_running,
machine` (scheduled run, hide by default), `parent_session_id` (a sub-agent when `source` is `subagent`), `last_message` and
`read_at` (only on pinned rows). It is unread when `last_message` is the agent's and its `ts` is after `read_at`.

A question that Hermes asks a chat app only in words arrives as a normal `approval` card with a `prompt_id` that begins with `words:`.
A file an agent sent is a `media` item of kind `file`; `GET /api/media/row` gives it with its name.

A scheduled report is an `assistant` row with the name of its job in `report`.

Row fields: `id, role, kind` (`user`, `assistant`, `tool`, `notice`, ...), `text, ts, tool_calls, media: [{i, kind, name, fetchable}],
voice: {id, kind, transcript, duration}, meta: {submission_id, ...}`. Text is Markdown. Ignore kinds you do not know.

## 5. The live socket

`GET /ws` (WebSocket). Send the `Authorization` header on the upgrade. Clients that cannot set headers may offer two
sub-protocols instead: `ham.v1` and `ham.token.<token>`; the server answers with `ham.v1`.

Close code **4401** means the sign-in ended: ask for the password again. On any other close, reconnect with back-off,
then send `watch` again for each open conversation (with the last row id you have).

**You send** JSON objects with `op`; put your own `nonce` string in each and match the `ack`.

| `op` | Fields | |
|---|---|---|
| `ping` | | answer `{"type": "pong", "nonce"}` |
| `watch` | `profile, session_id, after_id` | follow a conversation. `after_id`: last row id you have, or `1` when you have none |
| `unwatch` | `profile, session_id` | |
| `send` | `profile, session_id, text, attachments: [handle]` | a normal message; queued when the agent is busy |
| `steer` | same as `send` | "send now": goes into the running work |
| `steer_queued`, `cancel` | `profile, session_id, admission_id` | act on a queued message |
| `interrupt` | `profile, session_id` | stop the running turn |
| `respond` | `profile, session_id, kind, prompt_id, answer` | answer a card. `kind` `approval`: `once`, `session`, `always`, `deny`. `kind` `clarify`: free text |
| `live_send` | `profile, session_id, text, interrupted` | words from a Live call, see below |

Wait for a `watch` message with `"attached": true` before sending. Every request gets
`{"type": "ack", "nonce", "ok", "op", "error"?, "receipt"?: {"admission_id", "submission_id", "status"}}`
(`watch` and `unwatch` are answered by `watch` messages, or by an `ack` with an error).

**You receive** objects with `type`:

| `type` | Content |
|---|---|
| `gateway` | `connected`, `error`: link to Hermes |
| `watch` | `profile, session_id, running, pending, prompts, attached, error`: state of a conversation |
| `event` | `profile, session_id, event: {type, payload}, state: {running, pending, prompts}` |
| `rows` | `profile, session_id, rows`: new stored messages, same shape as `/api/hermes/messages`. This is the truth; streamed text is only a preview of it |
| `voice` | `profile, session_id, row_id, voice`: a spoken reply to a voice note is ready |
| `routes` | an agent's main conversation changed: load `/api/bootstrap` again |
| `sessions_changed` | load the session list again |
| `read` | `profile, at`: its main conversation was read up to then, on any device |
| `settings` | names, voices or agents changed: load `/api/bootstrap` again |
| `news` | `notice`: a new message, a question or a finished job, see below |
| `servers` | `servers`: the state of an added server changed |
| `owner_input` | `pending`: an agent asks for something private, see section 8 |

**News**, for notifications: `{"id", "at", "kind", "profile", "session_id", "label", "title", "text", "picture", "page", "tag"}`. `kind` is `reply`,
`waiting` (needs an answer), `job` or `job_failed`. `page` is where a tap goes (`chats/<profile>/<id>`), a newer entry with the same `tag`
replaces the older one. `GET /api/news?after=<at>` -> `{"news", "now"}` lists those of the last day since the server started.

Event types worth handling: `message.start`, `message.delta` (`payload.text` is a piece of the reply), `message.interim`,
`message.complete` (`payload.text` full reply, `status`), `tool.start` / `tool.complete` (`payload.name`),
`approval.request` / `clarify.request` (also in `state.prompts`: `{"kind", "prompt_id", "command", "description", "choices"}`).

## 6. Live call (hands-free talking)

1. `POST /api/live/session {"profile"}` -> `{"ok", "profile", "session_id", "created"}`: the conversation to talk in
   (the agent's main one, or a new one when there is none).
2. Open `/ws`, `watch` that session, and `POST /api/live/warm {"profile"}` so the first answer is quick.
3. Record the microphone. When the person stops talking, send that piece as a WAV file (16-bit, mono, 16 kHz, up to 4 MB):

   ```
   POST /api/live/transcribe?profile=<id>
   Content-Type: audio/wav
   -> {"ok": true, "transcript": "what is on my calendar", "ms": 412}
   ```
4. Send the words: `{"op": "live_send", "profile", "session_id", "text", "interrupted": false}`. Set `interrupted` when the
   person talked over the spoken reply. The `ack` carries `steer.mode` (`sent`, `steered`, `queued`).
5. Collect `message.delta` text, cut it into sentences, strip Markdown, and speak each one:

   ```
   POST /api/live/speak
   {"profile": "<id>", "text": "You have two meetings today."}        (800 characters at most)
   -> audio stream: signed 16-bit little-endian mono PCM
      X-Sample-Rate: 24000
      X-Voice-Engine: fish | piper
   ```
   Play it while it arrives; do not assume a chunk has an even number of bytes. Close the request to stop speaking.
   `503` means no voice is available: show the text only.

6. When the call ends: `POST /api/live/hangup {"profile", "session_id", "text"?, "interrupted"?}` -> `{"ok", "waiting"}`. `text` is what was
   said right before hanging up and not sent yet. Hanging up does not end the agent's turn. With `waiting: true` it is still at work, and a
   notice follows.

**Notices.** When that work ends, or the agent needs an answer, every open `/ws` gets
`{"type": "notice", "notice": {"id", "at", "kind", "profile", "session_id", "label", "title", "text"}}`.
`GET /api/live/notices?after=<at>` lists those of the last day, for a client that was not connected. Browsers can subscribe to Web Push:
`GET /api/push`, `POST /api/push/subscribe {"subscription"}`, `POST /api/push/unsubscribe {"endpoint"}`. The messages are encrypted for the
browser and go through its maker's push service; no account is needed.
The iPhone app: `POST /api/push/apple {"token", "app": "<bundle id>", "sandbox": false, "news": true, "calls": true}` -> `{"ok", "on"}`. `on` says
whether this server has a key for that app and so reaches it when it is closed. `POST /api/push/apple/remove {}` ends it, as signing out does.

Rules: while `state.prompts` or a private request is open, do not send speech. Those must be answered by touch, and the server refuses
`live_send` while a prompt is open. Mute the microphone or use echo cancellation while speaking.

## 7. Settings

`GET /api/settings`. Keys never appear in it, only whether one is stored.

```json
{
  "name": "Hermes", "timezone": "America/New_York", "platform": "auto", "public_hosts": [], "archive_helpers": true, "update_check": true,
  "agents": {"default": {"label": "Hermes", "custom_label": "", "hidden": false, "fish_voice": "", "piper_voice": "", "chat": "auto",
                         "everywhere": true, "chats": [{"key": "...", "platform": "telegram", "title": "..."}], "stt_model": "base"}},
  "voice": {"engine": "auto", "fish_model": "s2.1-pro-free", "fish_voice": "", "piper_voice": "",
            "problem": "", "fish_key": {"set": true, "source": "app"}, "piper": {"installed": true, "voices": ["en_US-amy-medium"]}},
  "apple_push": {"set": true, "app": "com.example.app"},
  "stt": {"model": "base", "models": ["tiny", "base", "small", "medium", "large-v3", "turbo"]},
  "options": {"engines": ["auto", "fish", "piper"], "fish_models": ["..."], "piper_voices": [{"id", "label", "installed"}],
              "platforms": {"telegram": "Telegram"}}
}
```

| Route | What |
|---|---|
| `POST /api/settings` | change any of `name, timezone, platform, public_hosts, order, voice: {engine, fish_model, fish_voice, piper_voice}, agents: {"<id>": {label, hidden, fish_voice, piper_voice, chat}}`. Send only what changes. Returns the new settings |
| `POST /api/settings/fish-key {"key"}` | store the Fish Audio key (`""` removes it) |
| `POST /api/settings/fish-test {}` | `{"ok", "ms"?, "error"?}`: makes one very short clip with the stored key |
| `GET /api/settings/fish-voices?q=&mine=1` | `{"voices": [{"id", "title", "languages", "mine"}]}` |
| `POST /api/settings/piper-voice {"id"}` | download a local voice |
| `POST /api/settings/voice-everywhere {}` | use the voices from Settings for Hermes' own voice notes now, without changing one |
| `POST /api/settings/stt {"model", "profile"?}` | speech-to-text model, saved in Hermes' own config (all agents without `profile`) |
| `POST /api/settings/speaking {"profile", "style", "custom"}` | how an agent talks in calls and voice notes. `options.styles` lists the styles; `custom` is your own text for the style `custom`. Hermes gets it as instructions for that one spoken turn. It is not saved in the conversation |
| `POST /api/settings/apple-push {"file", "key_id"?, "team_id"?, "app"?}` | store the key for iPhone notifications. `file` is the text of the key file ([iPhone push](IOS-PUSH.md)); the other three only with Apple's own .p8. At most 16 KB |
| `POST /api/settings/apple-push/remove {}` | remove that key |
| `POST /api/password {"current", "new"}` | change the password. Ends every other sign-in |

`engine`: `auto` uses Fish Audio when there is a key and the local voice when it fails; `fish` is the same but shown as a choice;
`piper` never leaves the machine.

Changing `voice`, or an agent's `fish_voice` or `piper_voice`, also changes the voice notes in chat apps. An agent's own voice goes
before the default in `voice`. `everywhere` says whether Hermes follows Settings for that agent; `voice.problem` says in words why it
could not (the choice itself is saved).

## 8. Private requests

An agent can ask for a password or a yes/no with the `ask-owner` helper. `GET /api/owner-input` lists them
(`{"pending": [{"id", "profile", "label_profile", "kind": "secret"|"terminal"|"confirm", "label", "purpose", "command", "expires"}]}`), and

```
POST /api/owner-input/respond
{"id", "profile", "action": "secret", "secret": "..."}
{"id", "profile", "action": "confirm", "answer": true}
{"id", "profile", "action": "done", "ok": true, "output": ""}      (kind terminal)
{"id", "profile", "action": "cancel"}
```

Never store or log the secret.

**Approvals** are in the same list: kind `confirm` with `"approval": true`. `label` is the action in one line, `purpose` the exact action,
which must be shown in full, with *Approve* (`"answer": true`) and *Deny*. One answer is for that one action, once. `403`, `404`, `410` and `502`
mean that it was not approved. They come from two sides:

- Hermes itself asks in a conversation that is on no screen: the line between two agents, a side chat, a chat on another page. (An open chat
  shows its own card, see `respond` in section 5.) Hermes refuses after some minutes without an answer.
- A plugin of an agent asks before an action: one line `{"v": 1, "op": "confirm", "style": "approval", "profile", "token", "label", "purpose", "timeout"}`
  to the socket that `ask-owner` uses, then it waits on that connection. The answer goes to that connection only.

There is no route or tool with which an agent can answer. Each one also arrives as `news` of kind `waiting` and as a Web Push.
Scheduled runs are never asked about: Hermes refuses there at once.

## 9. Several servers

After other servers were added, their agents are in every list, and `profile` is `"<server id>~<profile>"`. A client treats that as any other
id: every agent route and socket operation takes it, and this server passes the request on. On such an agent `server` is `{"id", "name"}`
and `up` says whether messages can reach it.

| Route | What |
|---|---|
| `GET /api/servers` | `{"servers": [{"id", "name", "url", "state", "error", "hermes", "agents"}]}`; `state`: `online`, `offline`, `sign_in`, `connecting` |
| `POST /api/servers/check {"url"}` or `{"id"}` | begin to add one, or to sign in again: `{"attempt", "step", "name", "title", "label", "digits", "error"}` |
| `POST /api/servers/code {"attempt", "code"}` | when `step` is `code`: a page in front wants it. Answers with the next step |
| `POST /api/servers/add {"attempt", "password", "name"}` | when `step` is `password`, or `ready` (no password needed) |
| `POST /api/servers/rename {"id", "name"}`, `/remove {"id"}`, `/retry {}` | |

No route returns a sign-in. `502` with a text means that the other server is away or wants a new sign-in.

## 10. Updates

`update` in the start-up data, and `GET /api/updates`, which adds `blocked`: why the server could not update itself now (empty when it could).

```json
{
  "check": true, "checked_at": 0.0, "error": "",
  "server": {"version": "0.4.0", "latest": "0.5.0", "behind": true, "gateway_restart": false},
  "apps": {"android": {"version": "0.5.0", "url": "https://..."}, "linux": {}, "macos": {}},
  "app_latest": "0.5.0", "changelog": "https://...",
  "job": {"state": "done", "step": "", "from": "0.3.1", "to": "0.4.0", "error": "", "at": 0.0}
}
```

- A client compares its own version with `apps.<platform>.version`: that download exists. Platforms without one use `app_latest`.
- A server without `update` is older than 0.4.0.
- `POST /api/updates/check {}` looks again. `POST /api/updates/server {"confirm": true}` starts the update, or answers `409` with the reason.
  Then ask `GET /api/updates` until `job.state` is `done` or `failed` (before: `preparing`, `installing`, `starting`). The server is away for
  a while and may answer in between while it is only being tried.

### Publishing a version

1. The same number in `server/config.py` (`VERSION`), `release.json` (`version`) and the first heading of `CHANGELOG.md`.
2. When the app changed too: `app/pubspec.yaml` (with a higher number after the `+`), `appVersion` in `app/lib/core/updates.dart`, and `app` in
   `release.json`. Else leave all three, and nobody is told to install an app.
3. When the Hermes gateway has to be restarted for it: add the version to `gateway_restart` in `release.json`.
4. The version before must still be able to read the files in `data/`, because a server can go back.

The tests check 1 and 2. Servers see the version as soon as it is on the branch, apps when GitHub has built the download: its version is the
last word of the release's title.

## 11. Other routes the web app uses

Scheduled jobs: `GET /api/cron/jobs`, `GET /api/cron/runs?profile=&job=`, `POST /api/cron/{pause,resume,trigger,delete,update}`
with `{"profile", "job", "confirm": true}`. Skills, memory, logs: `/api/manage/*`. Skills hub, toolsets, plugins, MCP: `/api/caps/*`.
Agent-to-agent conversations: `/api/agentline`. Claude Code: `/api/claude/*` and `cc.*` socket operations. These work with a token too,
but may change between versions; read `server/` before depending on them.

## 12. Errors

`{"error": "text for the user"}` with a 4xx or 5xx status. `502` means Hermes refused or is not running. Changes that need care want
`"confirm": true`; ask the user first.
