#!/bin/zsh
# Build Mono-Listen and install it on your iPhone (free Apple ID signing).
# Free builds expire after 7 days; scripts/install-weekly-ios.sh runs this every few days.
# Usage: scripts/ios-install.sh [TEAM_ID]
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR/ios"
export PATH="/opt/homebrew/bin:$PATH"
TEAM="${1:-$(cat "$DIR/ios/.team" 2>/dev/null)}"
if [[ -z "$TEAM" ]]; then
  echo "No team id. Add your Apple ID in Xcode > Settings > Accounts, then run:"
  echo "  scripts/ios-install.sh <TEAM_ID>   (the 10-character id shown in Xcode)"
  exit 1
fi
echo "$TEAM" > "$DIR/ios/.team"
xcodegen generate -q
DEVICE=$(xcrun devicectl list devices 2>/dev/null | awk '/iPhone/ && /physical/ && !/unavailable/ && /(available|connected)/ {for(i=1;i<=NF;i++) if ($i ~ /^[0-9A-F]{8}-/) print $i}' | head -1)
if [[ -z "$DEVICE" ]]; then
  echo "iPhone not found. Unlock it and connect by cable, or be on the same Wi-Fi after pairing."
  exit 2
fi
xcodebuild -project MonoListen.xcodeproj -scheme MonoListen -configuration Release \
  -destination "platform=iOS,id=$DEVICE" -derivedDataPath "$HOME/Library/Developer/Xcode/DerivedData/MonoListen-device" \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration DEVELOPMENT_TEAM="$TEAM" \
  MARKETING_VERSION="$(cat "$DIR/VERSION")" CURRENT_PROJECT_VERSION="$(git -C "$DIR" rev-list --count HEAD)" build | grep -E "error|BUILD" || true
APP="$HOME/Library/Developer/Xcode/DerivedData/MonoListen-device/Build/Products/Release-iphoneos/MonoListen.app"
xcrun devicectl device install app --device "$DEVICE" "$APP"
echo "Installed on $DEVICE at $(date)"
