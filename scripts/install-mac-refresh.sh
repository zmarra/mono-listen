#!/bin/zsh
# Reinstall the Mac copy of the app when it gets close to the 7-day expiry of free
# Apple ID builds (checked nightly; rebuilds only when the copy is 5+ days old).
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$(grep ^MONOLISTEN_DATA= "$DIR/.env" | cut -d= -f2-)"; DATA="${DATA:-$HOME/MonoListen-data}"
PLIST="$HOME/Library/LaunchAgents/com.monolisten.mac-refresh.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.monolisten.mac-refresh</string>
  <key>ProgramArguments</key><array><string>$DIR/scripts/mac-install.sh</string><string>--if-old</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>15</integer></dict>
  <key>StandardOutPath</key><string>$DATA/mac-refresh.log</string>
  <key>StandardErrorPath</key><string>$DATA/mac-refresh.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/com.monolisten.mac-refresh" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Daily Mac reinstall scheduled for 9:15 PM. Log: $DATA/mac-refresh.log"
