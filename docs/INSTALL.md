# Install and run

`./install.sh` needs no root. It makes `.venv`, puts `ask-owner` in `~/.local/bin` (unless you already have one), and starts a
service for your user: systemd on Linux, launchd on macOS. Run it again after an update (`git pull && ./install.sh`).

`./ham help` lists the commands: `start`, `stop`, `restart`, `status`, `logs`, `password`, `setup-link`, `tailscale`, `run`, `test`, `uninstall`.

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
| `HAM_HOST` | `127.0.0.1` | address to listen on |
| `HAM_PUBLIC_HOST` | | names it is published under, comma separated (also in Settings) |
| `HAM_TAILSCALE` | `1` | `0`: do not look up the Tailscale name |
| `HAM_HERMES_HOME` | `~/.hermes` | |
| `HAM_CLAUDE_DIR` | `~/.claude` | |
| `HAM_CLAUDE_BIN`, `HAM_HERMES_BIN` | found on the PATH | |
| `HAM_DATA_DIR`, `HAM_BACKUP_DIR` | `data`, `backups` | |
| `HAM_IMPORT_STORAGE` | | prefix of the browser preferences an earlier app kept on the same address, taken over once |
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
