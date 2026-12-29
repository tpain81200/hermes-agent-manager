#!/usr/bin/env bash
# Install Hermes Agent Manager for the current user, on Linux or macOS. No root needed. Safe to run again (update/repair).
#   ./install.sh                 install and start as a service
#   ./install.sh --tailscale     also publish it on your private Tailscale network (HTTPS)
#   ./install.sh --no-service    only prepare it; start it yourself with ./ham run
set -euo pipefail
cd "$(dirname "$0")"
APP="$PWD"; SERVICE=1; TAILSCALE=0
for a in "$@"; do
  case "$a" in
    --tailscale) TAILSCALE=1 ;;
    --no-service) SERVICE=0 ;;
    -h|--help) sed -n '2,5s/^# \{0,1\}//p' install.sh; exit 0 ;;
    *) echo "Unknown option: $a" >&2; exit 2 ;;
  esac
done
[ "$(id -u)" != 0 ] || { echo "Run this as the user that runs Hermes, not as root." >&2; exit 1; }
OS="$(uname -s)"
case "$OS" in Linux|Darwin) ;; *) echo "Only Linux and macOS are supported." >&2; exit 1 ;; esac
if [ -f ham.env ]; then set -a; . ./ham.env; set +a; fi
HH="${HAM_HERMES_HOME:-$HOME/.hermes}"
if [ ! -d "$HH" ]; then
  echo "Note: Hermes was not found in $HH. Install it (https://hermes-agent.nousresearch.com/docs/) and the agents appear here by themselves."
elif [ ! -S "$HH/gateway.sock" ]; then
  echo "Note: the Hermes gateway is not running. Reading works without it; talking to agents needs it."
fi

mkdir -p data
chmod 700 data
./ham venv

# Agents call `ask-owner` to ask for a password or a yes/no in the app.
if ! command -v ask-owner >/dev/null 2>&1; then
  mkdir -p "$HOME/.local/bin"
  printf '#!/bin/sh\nexec "%s/.venv/bin/python" -I "%s/tools/ask-owner" "$@"\n' "$APP" "$APP" > "$HOME/.local/bin/ask-owner"
  chmod 755 "$HOME/.local/bin/ask-owner"
fi

# Agents without any chat app talk through the app itself, those that come later too (docs/PLATFORM.md).
./ham platform auto || echo "The app could not become a chat platform of Hermes yet. It tries again by itself while it runs."

if [ "$SERVICE" = 1 ]; then
  if [ "$OS" = Linux ] && ! systemctl --user show-environment >/dev/null 2>&1; then
    echo "There is no systemd user session here, so it was not made a service."
    SERVICE=0
  else
    ./ham service
    if [ "$OS" = Linux ] && [ "$(loginctl show-user "$(id -un)" -p Linger --value 2>/dev/null)" != yes ]; then
      loginctl enable-linger 2>/dev/null || echo "To keep it running after you log out: sudo loginctl enable-linger $(id -un)"
    fi
  fi
fi
if [ "$TAILSCALE" = 1 ]; then ./ham tailscale || echo "Tailscale was not set up. Try again later with: ./ham tailscale"; fi

LINK="$(./ham setup-link)"
echo
[ "$SERVICE" = 1 ] || echo "First start it: ./ham run"
case "$LINK" in
  *setup=*)
    echo "Open this on this computer and choose your password:"
    echo "  $LINK"
    echo "From another device: the address you published, followed by /login${LINK##*/login}"
    echo "The code works once." ;;
  *) echo "Ready: $LINK" ;;
esac
if [ "$OS" = Darwin ] && [ "$SERVICE" = 1 ] && [ -t 1 ]; then open "$LINK"; fi
