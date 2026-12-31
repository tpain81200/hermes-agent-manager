#!/usr/bin/env bash
# publish.sh TAG NAME FILE NOTES: replaces the release TAG by one with FILE, called "NAME <version of the app>".
# Servers read the version from that title (server/updates.py). GitHub sometimes refuses a tag that was deleted a moment ago,
# so it tries more than once: otherwise there would be no download at all until the next build.
set -u
cd "$(dirname "$0")/.."
version="$(sed -nE 's/^version: ([0-9.]+).*/\1/p' app/pubspec.yaml)"
for wait in 5 10 20 40 60 0; do
  gh release delete "$1" --yes --cleanup-tag 2>/dev/null || true
  sleep 3
  if why="$(gh release create "$1" "$3" --target "$GITHUB_SHA" --title "$2 $version" --notes "$4" 2>&1)"; then echo "$why"; exit 0; fi
  echo "::warning::publishing $1: $(tr '\n' ' ' <<<"$why" | cut -c1-300)"
  sleep "$wait"
done
exit 1
