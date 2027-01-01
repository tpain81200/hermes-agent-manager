# Install and run

`./install.sh` needs no root. It makes `.venv`, puts `ask-owner` in `~/.local/bin` (unless you already have one), and starts a
service for your user: systemd on Linux, launchd on macOS. It is safe to run again.

`./ham help` lists the commands: `start`, `stop`, `restart`, `status`, `logs`, `password`, `setup-link`, `tailscale`, `run`, `test`, `uninstall`.

## Updates

The app says when a newer version is out, and whether the server, the app on this device, or both are behind. What is new:
[CHANGELOG.md](../CHANGELOG.md).

**The server**: press *Update server* on Home or in Settings, Updates. It downloads from the place your copy was installed from (its git
remote `origin`), installs new Python packages when the version needs them, and tries the new version. When that does not start or answer,
the server goes back to the version it had. The app is away for a moment. Agents go on working; Live calls and Claude Code sessions that
run in the app end. The Hermes gateway is never restarted: when a version needs that, the app tells you.

The server restarts by handing over its own process, so it needs no root and works the same as a systemd service (user or system), under
launchd and with `./ham run`. It refuses, and says why, when

- the folder is not a git checkout, is not on a branch, or has no `origin`,
- files of the app were changed, or the copy has commits of its own,
- the service may not write to the folder, or it was started in another way than `python -m server.app` or a program that calls
  `server.app.main()`.

**By hand**, also for the step from a version before 0.4.0: `git pull && ./install.sh` in the folder of the app.

**The app**: Android, Linux and macOS get a download link. An iPhone app comes from whoever builds it for you.

**What is asked, and where**: at most every six hours, and only while an app or browser is connected, the server reads `release.json` and the
list of releases of its repository at GitHub. No sign-in, no version, name or number of your installation is sent; GitHub sees the internet
address, as with any request. A copy from elsewhere, or from a private repository, is asked with `git fetch`, with the sign-in git has there.
Settings, *Look for updates*, turns it off; `HAM_UPDATE_CHECK=0` does too.

## First password

There is no default password. `./ham setup-link` prints a link with a one-time code. The code is in `data/setup_code`, readable only by
you, and is gone once a password exists. Without a browser: `./ham password`. The same command sets a new one when you forgot it.

## Reach it from other devices

Step by step, with the app: [CONNECT.md](CONNECT.md).

The server listens on `127.0.0.1:9121` only.

**Tailscale (easiest).** `./ham tailscale` publishes it inside your own Tailscale network with HTTPS. The name is found by itself.
It stops when Tailscale already serves something else.

**Your own reverse proxy.** Forward an HTTPS name to the server, with WebSockets, and add the name in Settings, Server.
If the proxy is in a container or on another machine, set `HAM_HOST` to an address it can reach. Never publish the plain HTTP port on the internet.

## ham.env

Everything has a default, and most things are in Settings. What must be known before the start goes into `ham.env` next to `ham`
(`NAME=value` lines), then `./ham restart`.

| Name | Default | |
|---|---|---|
| `HAM_PORT` | `9121` | |
| `HAM_CHANNEL_PORT` | off | Older way to do without Signal: [APP-ONLY.md](APP-ONLY.md). New: [PLATFORM.md](PLATFORM.md) |
| `HAM_HOST` | `127.0.0.1` | address to listen on |
| `HAM_PUBLIC_HOST` | | names it is published under, comma separated (also in Settings) |
| `HAM_TAILSCALE` | `1` | `0`: do not look up the Tailscale name |
| `HAM_HERMES_HOME` | `~/.hermes` | |
| `HAM_CLAUDE_DIR` | `~/.claude` | |
| `HAM_CLAUDE_BIN`, `HAM_HERMES_BIN` | found on the PATH | |
| `HAM_DATA_DIR`, `HAM_BACKUP_DIR` | `data`, `backups` | |
| `HAM_IMPORT_STORAGE` | | prefix of the browser preferences an earlier app kept on the same address, taken over once |
| `HAM_UPDATE_CHECK` | `1` | `0`: never look for updates |
| `HAM_ALLOW_WRITES` | `1` | `0`: no changes to skills, memory, jobs or settings |
| `HAM_TERMINAL_URL` | | your web terminal, offered when an agent asks you to run a command |
| `HAM_GATEWAY_UNIT`, `HAM_GATEWAY_LABEL` | `hermes-gateway`, `ai.hermes.gateway` | service name of Hermes, for the status only |
| `HAM_SERVICE_NAME` | `hermes-agent-manager` | |
| `HAM_PYTHON` | newest found | |

Your own app icon: put `icon.svg`, `icon-192.png` and `icon-512.png` in `icons/` in the data folder.

## Voices

- **Fish Audio**: make a key at fish.audio and paste it in Settings. What agents say aloud is then sent to Fish Audio.
- **Local (Piper)**: part of Hermes as an extra: `hermes pm install --extra piper`. Pick a voice in Settings and it is downloaded once.
- **Everywhere**: a voice you choose in Settings, for all agents or for one, is also used for voice notes in Signal, Slack, Telegram and
  so on. For that the app adds a text-to-speech provider named `ham` to the agent's Hermes config (`tts.providers.ham`) and selects it.
  Nothing is touched until you change a voice, the config is copied to `backups/` first, and your other providers stay. Hermes needs no
  restart. `./ham voice` shows what each agent uses; `./ham voice restore` goes back to what Hermes had before.
- **Speech to text** always runs on your computer through Hermes, unless you set another provider in Hermes yourself.

## Several servers

Settings, Servers, *Add a server*: enter the `https://` address of another Hermes Agent Manager, the code if a page in front asks for one,
and its password. Its agents then appear next to yours, in the web app and in the native app. Two agents with the same name get the name
of their server behind it. Voices, skills, memory and jobs of an agent stay on its own server; its name in your list and whether you see
it are only yours. Claude Code, the Agent Line, system jobs and the general voice stay per server.

- Both servers need version 0.2 or newer. An older one works, but without notifications and pictures.
- Your server does the talking: only it has to reach the other one, your phone does not.
- When a server is away, its agents show that and everything else goes on. It comes back by itself.
- Remove it in the same place. That also ends the sign-in on the other server.

## Notifications (native app)

New messages, questions that wait for you, and finished or failed jobs. On by default; Settings, *This app* turns it off. A tap opens the
conversation. Except on iPhones with a push key, no push service and no account are involved, and that sets the limits:

| | Works | Limits |
|---|---|---|
| Android | also with the app closed | A small lasting notification, and some battery: the app keeps one connection open. After a restart of the phone open the app once. Some phones stop apps to save battery: set its battery use to *Unrestricted* |
| iPhone | while the app is open and about half a minute after; always, when the server has an Apple push key and the app was built with push | A closed app can only be told through Apple's push service: [iPhone push](IOS-PUSH.md). Without a key, use the web app's notice after calls, or your chat app |
| macOS, Linux | while the app runs, also minimised | Linux needs `notify-send` |
| Windows | inside the app only | |

A job that runs more often than every half hour only tells when it fails.

## When something is wrong

| You see | Do |
|---|---|
| "This address is not allowed yet" | Open it on the computer itself, add the name in Settings, Server |
| "Not connected" at the top | Start the Hermes gateway: `hermes gateway status` |
| The Talk button says it needs https | Use the `https://` address, see above |
| It does not start | `./ham logs` |
| No scheduled jobs under System schedules | The user has no crontab, or the service may not read it. Nothing else is affected |

## Remove

`./ham tailscale off`, `./ham uninstall`, then delete the folder. Hermes is not changed, except for things you edited through the app
(skills, memory, jobs, the speech-to-text model); `uninstall` gives it back the voice it had. Copies of edited skills and memory are in `backups/`.
