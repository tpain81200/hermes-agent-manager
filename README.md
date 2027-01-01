# Hermes Agent Manager App

A private web app (and API for a mobile/desktop app) for your own [Hermes Agent](https://hermes-agent.nousresearch.com/docs/)
installation. It runs next to Hermes on Linux or macOS, for one owner, with a password.

- **Live call**: talk hands-free with any agent. One tap on Home, on the Live page, or next to an agent in the chat list.
  Hang up whenever you like: the agent finishes its work and you get a notification. Push to talk for noisy places, a speaking style per agent
  (brief, warm, storyteller or your own words), and a small face that moves with the voice (can be turned off).
- **Chats**: every conversation of every agent. The conversation from your chat app (Telegram, Signal, Slack, ...) continues here, both ways. No chat app? Then this app is the chat app.
- **Agents are discovered**: each Hermes profile appears by itself. Names, order, voices and the main chat are set in Settings.
- **Several servers as one**: add other Hermes Agent Manager servers in Settings, and all their agents appear in one list: chats, Live calls,
  approvals, jobs and voices. A server that is switched off does not disturb the rest.
- **Notifications** (app): new messages, questions and finished jobs, from all servers, without a push account (a closed iPhone app needs an [Apple push key](docs/IOS-PUSH.md)).
- **Pictures**: give each agent its own.
- **Updates**: the app says when a newer version is out and what is behind, and the server updates itself with one tap ([what is new](CHANGELOG.md)).
- **Private requests**: an agent can ask for a password or a yes/no; the answer never enters the chat or the model.
- **The rest**: scheduled jobs, skills, memory, logs, toolsets and plugins, agent-to-agent conversations, Claude Code sessions.

## Screenshots

Demo data only.

### Web app on a computer

<table>
<tr>
<td align="center" valign="top"><img src="docs/screenshots/web-desktop-home.png" width="420" alt="Home, with a Live call one tap away"><br>Home, with a Live call one tap away</td>
<td align="center" valign="top"><img src="docs/screenshots/web-desktop-chat.png" width="420" alt="A chat, shared with the chat app"><br>A chat, shared with the chat app</td>
</tr>
<tr>
<td align="center" valign="top"><img src="docs/screenshots/web-desktop-live.png" width="420" alt="A Live call"><br>A Live call</td>
<td align="center" valign="top"><img src="docs/screenshots/web-desktop-voice.png" width="420" alt="Voice settings"><br>Voice settings</td>
</tr>
</table>

### Web app on a phone

<table>
<tr>
<td align="center" valign="top"><img src="docs/screenshots/web-phone-home.png" width="200" alt="Home"><br>Home</td>
<td align="center" valign="top"><img src="docs/screenshots/web-phone-chat.png" width="200" alt="Chat"><br>Chat</td>
<td align="center" valign="top"><img src="docs/screenshots/web-phone-live.png" width="200" alt="Live call"><br>Live call</td>
<td align="center" valign="top"><img src="docs/screenshots/web-phone-voice.png" width="200" alt="Voice settings"><br>Voice settings</td>
</tr>
</table>

### Flutter app

The same pages, as an app for phones and computers (pictures from the Linux build).

<table>
<tr>
<td align="center" valign="top"><img src="docs/screenshots/app-home.png" width="200" alt="Home"><br>Home</td>
<td align="center" valign="top"><img src="docs/screenshots/app-chat.png" width="200" alt="Chat"><br>Chat</td>
<td align="center" valign="top"><img src="docs/screenshots/app-live.png" width="200" alt="Live call"><br>Live call</td>
<td align="center" valign="top"><img src="docs/screenshots/app-settings.png" width="200" alt="Settings"><br>Settings</td>
</tr>
</table>

<table>
<tr>
<td align="center" valign="top"><img src="docs/screenshots/app-desktop-home.png" width="420" alt="Home on a computer"><br>Home on a computer</td>
<td align="center" valign="top"><img src="docs/screenshots/app-desktop-chat.png" width="420" alt="Chats on a computer"><br>Chats on a computer</td>
</tr>
</table>

## Install

You need a working Hermes with its gateway running, and Python 3.12 or newer (the one Hermes brings along is used when it is there).

```
git clone <this repository> hermes-agent-manager
cd hermes-agent-manager
./install.sh                  # add --tailscale to reach it from your phone
```

It prints a link. Open it, choose your password, and you land in **Settings**. More: [docs/INSTALL.md](docs/INSTALL.md). Updates: a button in the app.

## Set it up in the app

| In Settings | |
|---|---|
| Fish Audio key | Paste it, press *Save and test*. Kept on the server in a private file and never shown again |
| Voice | Search Fish Audio's voices, or download a free local one. It counts everywhere: Live calls and the voice notes agents send in Signal, Slack, Telegram and so on. Each agent can have its own; the others use the default |
| Speak with | Automatic (Fish Audio, with the local voice as backup) or local only |
| Speech to text | The Whisper model Hermes uses, from `tiny` to `large-v3` |
| Assistant, agents | Names, order, hidden agents, main chat app, archiving of finished sub-agent chats after a day (on unless turned off) |
| Server, password | Web addresses, password, signed-in browsers and apps |

A key and voice already set up in Hermes are used until you choose something here.

## Parts

| Folder | |
|---|---|
| `server/` | Python (aiohttp). Reads Hermes' files, talks to its gateway |
| `web/` | The web app: plain JavaScript modules, no build step |
| `app/` | The Flutter app for phones and computers, with the same pages as the web app |
| `tools/` | `ask-owner`, the helper agents use for private requests |
| `tests/` | `./ham test`, and `./ham test --browser` with headless Chrome. Offline: they never touch your real Hermes |
| `docs/` | [Install](docs/INSTALL.md), [connect the app](docs/CONNECT.md), [in the car](docs/CAR.md), [the app as your only chat app](docs/PLATFORM.md), [iPhone push and CarPlay](docs/IOS-PUSH.md), [API for clients](docs/API.md), [security](docs/SECURITY.md) |

## Limits

- One owner, one password. Whoever has the password controls your agents, and through them your user account.
- Live calls need `https://` or the computer itself (browsers block the microphone elsewhere).
- Groups and channels are read-only here, because a reply would be read by other people.
- It uses Hermes' local control socket and session files. A large Hermes update can require an update here.

No license has been chosen yet. Hermes Agent is a project of Nous Research; this is an independent companion.
