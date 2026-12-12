#!/bin/zsh
# Reinstall the iPhone app every day (free Apple ID builds expire after 7 days).
# It only succeeds when the phone is reachable (cable, or same Wi-Fi after pairing),
# so running daily gives plenty of chances inside each 7-day window.
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
DATA="$(grep ^MONOLISTEN_DATA= "$DIR/.env" | cut -d= -f2-)"; DATA="${DATA:-$HOME/MonoListen-data}"
CHECKOUT="$("$DIR/scripts/build-checkout.sh")"
PLIST="$HOME/Library/LaunchAgents/com.monolisten.ios-refresh.plist"
cat > "$PLIST" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>com.monolisten.ios-refresh</string>
  <key>ProgramArguments</key><array><string>/bin/zsh</string><string>-c</string><string>cd "\$0" &amp;&amp; { git pull -q --ff-only || echo "pull failed, building what is there"; } &amp;&amp; exec scripts/ios-install.sh</string><string>$CHECKOUT</string></array>
  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>21</integer><key>Minute</key><integer>0</integer></dict>
  <key>StandardOutPath</key><string>$DATA/ios-refresh.log</string>
  <key>StandardErrorPath</key><string>$DATA/ios-refresh.log</string>
</dict></plist>
PL
launchctl bootout "gui/$(id -u)/com.monolisten.ios-refresh" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "Daily iPhone reinstall scheduled for 9 PM. Log: $DATA/ios-refresh.log"
