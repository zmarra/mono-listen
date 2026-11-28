#!/bin/zsh
# Start the Mono-Listen server at login and keep it running.
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
PLIST="$HOME/Library/LaunchAgents/com.monolisten.server.plist"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/MonoListen-data"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.monolisten.server</string>
  <key>ProgramArguments</key><array>
    <string>$DIR/.venv.nosync/bin/python</string><string>-m</string><string>monolisten.server</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>StandardOutPath</key><string>$HOME/MonoListen-data/launchd.log</string>
  <key>StandardErrorPath</key><string>$HOME/MonoListen-data/launchd.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/com.monolisten.server" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Installed. Logs: ~/MonoListen-data/server.log"
