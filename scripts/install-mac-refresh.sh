#!/bin/zsh
# Reinstall the Mac copy of the app when it gets close to the 7-day expiry of free
# Apple ID builds (checked nightly; rebuilds only when the copy is 5+ days old).
# Not needed with the paid team (builds last a year, TestFlight delivers updates).
# --remove turns the nightly job off.
set -e
if [[ "$1" == "--remove" ]]; then
  launchctl bootout "gui/$(id -u)/com.monolisten.mac-refresh" 2>/dev/null || true
  rm -f "$HOME/Library/LaunchAgents/com.monolisten.mac-refresh.plist"
  echo "Nightly job com.monolisten.mac-refresh removed."
  exit 0
fi
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$(grep ^MONOLISTEN_DATA= "$DIR/.env" | cut -d= -f2-)"; DATA="${DATA:-$HOME/MonoListen-data}"
CHECKOUT="$("$DIR/scripts/build-checkout.sh")"
PLIST="$HOME/Library/LaunchAgents/com.monolisten.mac-refresh.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.monolisten.mac-refresh</string>
  <key>ProgramArguments</key><array><string>/bin/zsh</string><string>-c</string><string>cd "\$0" &amp;&amp; { git pull -q --ff-only || echo "pull failed, building what is there"; } &amp;&amp; exec scripts/mac-install.sh --if-old</string><string>$CHECKOUT</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>15</integer></dict>
  <key>StandardOutPath</key><string>$DATA/mac-refresh.log</string>
  <key>StandardErrorPath</key><string>$DATA/mac-refresh.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/com.monolisten.mac-refresh" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Daily Mac reinstall scheduled for 9:15 PM. Log: $DATA/mac-refresh.log"
