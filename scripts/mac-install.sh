#!/bin/zsh
# Build the iPhone app for this Mac ("Designed for iPhone", Apple Silicon only) and put it
# in ~/Applications as Mono-Listen. Same free Apple ID signing as the iPhone, so the build
# also expires after 7 days; scripts/install-mac-refresh.sh reinstalls it nightly.
# Usage: scripts/mac-install.sh [--if-old] [TEAM_ID]
#   --if-old: only rebuild when the installed copy is 5+ days old, so the nightly job
#   doesn't quit the app mid-listen more often than it has to.
set -e
DEST="$HOME/Applications/Mono-Listen.app"
if [[ "$1" == "--if-old" ]]; then
  shift
  if [[ -d "$DEST" && -n "$(find "$DEST" -maxdepth 0 -mtime -5)" ]]; then
    echo "$(date): installed copy is under 5 days old, nothing to do"
    exit 0
  fi
fi
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR/ios"
export PATH="/opt/homebrew/bin:$PATH"
if [[ "$(uname -m)" != "arm64" ]]; then
  echo "iPhone apps only run on Apple Silicon Macs."
  exit 1
fi
TEAM="${1:-$(cat "$DIR/ios/.team" 2>/dev/null)}"
if [[ -z "$TEAM" ]]; then
  echo "No team id. Add your Apple ID in Xcode > Settings > Accounts, then run:"
  echo "  scripts/mac-install.sh <TEAM_ID>   (the 10-character id shown in Xcode)"
  exit 1
fi
echo "$TEAM" > "$DIR/ios/.team"
xcodegen generate -q
# The "Designed for iPhone" variant is spelled differently across Xcode versions (Xcode 27
# says "Designed for [iPad,iPhone]", whose comma -destination can't parse), so pick the Mac
# by its id from the list Xcode prints; arch=arm64 selects the iPhone-app run destination.
MAC_ID=$(xcodebuild -project MonoListen.xcodeproj -scheme MonoListen -showdestinations 2>/dev/null \
  | grep 'platform:macOS' | grep 'variant:Designed for' | grep -o 'id:[^,}]*' | head -1 | sed 's/^id://')
if [[ -z "$MAC_ID" ]]; then
  echo "Xcode doesn't offer a 'Designed for iPhone' Mac destination. Check SUPPORTS_MACOS_DESIGNED_FOR_IPHONE_IPAD in ios/project.yml."
  exit 2
fi
DERIVED="$HOME/Library/Developer/Xcode/DerivedData/MonoListen-mac"
xcodebuild -project MonoListen.xcodeproj -scheme MonoListen -configuration Release \
  -destination "id=$MAC_ID,arch=arm64" -derivedDataPath "$DERIVED" \
  -allowProvisioningUpdates -allowProvisioningDeviceRegistration DEVELOPMENT_TEAM="$TEAM" \
  MARKETING_VERSION="$(cat "$DIR/VERSION")" CURRENT_PROJECT_VERSION="$(git -C "$DIR" rev-list --count HEAD)" build | grep -E "error|BUILD" || true
APP="$DERIVED/Build/Products/Release-iphoneos/MonoListen.app"
[[ -d "$APP" ]] || { echo "Build failed: no app at $APP"; exit 3; }
mkdir -p "$HOME/Applications"
osascript -e 'quit app "Mono-Listen"' 2>/dev/null || true
rm -rf "$DEST"
ditto "$APP" "$DEST"
touch "$DEST"
echo "Installed $DEST at $(date)"
