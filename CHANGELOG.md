# What is new

The newest version is at the top. How to update: [docs/INSTALL.md](docs/INSTALL.md#updates).

## 0.4.2

- **iPhone notifications** in Settings, in the web app and in the app: choose the key file, save, done. No terminal and no restart. It shows
  for which app a key is installed, never the key, and can remove it. Apple's own .p8 file works too, with three values typed in.
- **The iPhone app** now uses that key: news arrives when the app is closed, a tap opens the conversation, and nothing is told twice. It needs
  a new build from a paid Apple account ([iPhone push](docs/IOS-PUSH.md)); with a free one it builds without push. Not tried on a real iPhone yet.
- The list of chats has room for dates of last year.

## 0.4.1

- **Approval cards** show the whole command, also when it contains ``` marks itself. Before, part of it could be missing from the card.
- **iPhone push, server side:** with an Apple push key the server can tell a closed iPhone app about news. Without a key nothing changes.

## 0.4.0

- **Update notices.** The app says when a newer version is out, and what is behind: the server, the app on this device, or both. With the
  web app there is only the server.
- **Update server**, a button in the web app and in the app. It takes only what the copy on your server was installed from, refuses when files
  there were changed, tries the new version, and goes back by itself when that does not start.
- A link to the matching download for Android, Linux and macOS, and to this page.
- Looking for updates can be turned off in Settings.
- **Messages at the bottom.** A new message from an agent is a small card above the message box or the navigation. It goes away by itself, or
  with a swipe or its close button. Nothing covers the Back button any more, on phones also not a request that waits for your answer.
- The server stops and restarts faster when apps are connected.

This version has to be installed by hand once: `git pull && ./install.sh` on the server, and the new app from the download page. Android apps
from before December 31, 2026 had another signature: uninstall those first, then sign in again.

## 0.3.1

- Approvals reach you wherever you are in the app: a card on every page, and a notification.
- Android builds have a lasting signature, so later versions install over this one.

## 0.3.0

- Live calls on a phone start on the loudspeaker, with a button for it.
- Share text, links and files from other apps to an agent.
- What was read on one device is read on all of them.
- The app is a chat app of its own for Hermes: no Telegram, Signal or other chat app is needed. Conversations can move over in Settings,
  and back.
- Finished sub-agent chats are archived after a day and can be brought back.

## 0.2.0

- Several servers in one list, notifications in the app, and a picture for each agent.
- One voice for everything, also for voice notes in other chat apps, and an own voice per agent.
- Downloads for Android, Linux and macOS.

## 0.1.0

- The first version: chats with all agents, Live calls, scheduled jobs, skills, memory, logs, private requests and Claude Code sessions, in the
  web app and in the Flutter app.
