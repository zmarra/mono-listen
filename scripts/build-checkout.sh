#!/bin/zsh
# Set up (or update) a copy of the repo outside iCloud Drive for the nightly launchd jobs.
# macOS blocks background jobs from reading iCloud Drive ("can't open input file"), so the
# nightly iPhone and Mac reinstalls build from this copy instead of the project folder.
# It follows origin/main (or BRANCH, while a change waits to be merged) and gets the untracked signing files (ios/.team, Config.swift)
# copied in from the project folder. Prints the checkout's path.
# Usage: [BRANCH=name] scripts/build-checkout.sh   (run by install-ios-refresh.sh and install-mac-refresh.sh)
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$(grep ^MONOLISTEN_DATA= "$DIR/.env" | cut -d= -f2-)"; DATA="${DATA:-$HOME/MonoListen-data}"
CHECKOUT="$DATA/build-checkout"
if [[ ! -d "$CHECKOUT/.git" ]]; then
  git clone -q "$(git -C "$DIR" remote get-url origin)" "$CHECKOUT" >&2
fi
BRANCH="${BRANCH:-main}"
git -C "$CHECKOUT" fetch -q origin >&2
git -C "$CHECKOUT" checkout -q -B "$BRANCH" "origin/$BRANCH" >&2
for f in ios/.team ios/.asc-key ios/Shared/Config.swift; do
  [[ -f "$DIR/$f" ]] && cp "$DIR/$f" "$CHECKOUT/$f"
done
echo "$CHECKOUT"
