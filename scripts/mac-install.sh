#!/bin/zsh
# Build the iPhone app for this Mac ("Designed for iPhone", Apple Silicon only) and put it
# in ~/Applications as Mono-Listen. Signed by the same paid team as the iPhone (ios/.team).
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
  echo "No team id. Sign in to Xcode > Settings > Accounts, then run:"
  echo "  scripts/mac-install.sh <TEAM_ID>   (the 10-character id shown in Xcode)"
  exit 1
fi
echo "$TEAM" > "$DIR/ios/.team"
xcodegen generate -q
# Optional App Store Connect API key (ios/.asc-key, git-ignored) so builds can sign without
# Xcode's saved login. Format: three lines KEY_ID=..., ISSUER_ID=..., KEY_PATH=/path/AuthKey_X.p8
AUTH=()
if [[ -f "$DIR/ios/.asc-key" ]]; then
  source "$DIR/ios/.asc-key"
  AUTH=(-authenticationKeyPath "$KEY_PATH" -authenticationKeyID "$KEY_ID" -authenticationKeyIssuerID "$ISSUER_ID")
fi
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
  -allowProvisioningUpdates "${AUTH[@]}" -allowProvisioningDeviceRegistration DEVELOPMENT_TEAM="$TEAM" \
  MARKETING_VERSION="$(cat "$DIR/VERSION")" CURRENT_PROJECT_VERSION="$(git -C "$DIR" rev-list --count HEAD)" build | grep -E "error|BUILD" || true
APP="$DERIVED/Build/Products/Release-iphoneos/MonoListen.app"
[[ -d "$APP" ]] || { echo "Build failed: no app at $APP"; exit 3; }
# macOS only runs an iPhone app from a wrapper bundle (Name.app/Wrapper/X.app plus a
# WrappedBundle link), the layout the App Store uses; a bare .app gives "incorrect
# executable format". The Share extension is left out: macOS can't find a provisioning
# profile for it outside Xcode and then refuses the whole app. So it is removed and the
# app re-signed with the same certificate and entitlements.
STAGE="$(mktemp -d)/Mono-Listen.app"
mkdir -p "$STAGE/Wrapper"
ditto "$APP" "$STAGE/Wrapper/MonoListen.app"
rm -rf "$STAGE/Wrapper/MonoListen.app/PlugIns"
IDENT=$(codesign -dv --verbose=2 "$APP" 2>&1 | grep '^Authority=' | head -1 | cut -d= -f2-)
codesign -f -s "$IDENT" --preserve-metadata=entitlements,identifier,flags "$STAGE/Wrapper/MonoListen.app"
ln -s Wrapper/MonoListen.app "$STAGE/WrappedBundle"
mkdir -p "$HOME/Applications"
osascript -e 'quit app id "com.zmarra.monolisten"' 2>/dev/null || true
rm -rf "$DEST"
mv "$STAGE" "$DEST"
touch "$DEST"
echo "Installed $DEST at $(date)"
