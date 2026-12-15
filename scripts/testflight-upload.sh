#!/bin/zsh
# Archive Mono-Listen and upload it to App Store Connect for TestFlight (internal testers).
# Uses the Apple ID signed in to Xcode > Settings > Accounts and the paid team in ios/.team.
# The app record (bundle id com.zmarra.monolisten) must already exist in App Store Connect.
# The build number is the commit count, so every upload from a newer commit is accepted.
# Usage: scripts/testflight-upload.sh [TEAM_ID]
set -e
DIR="$(cd "$(dirname "$0")/.." && pwd)"
cd "$DIR/ios"
export PATH="/opt/homebrew/bin:$PATH"
TEAM="${1:-$(cat "$DIR/ios/.team" 2>/dev/null)}"
if [[ -z "$TEAM" ]]; then
  echo "No team id. Run: scripts/testflight-upload.sh <TEAM_ID>"
  exit 1
fi
if [[ -n "$(git -C "$DIR" status --porcelain -- ios)" ]]; then
  echo "Uncommitted changes under ios/. Commit them first so the build number matches the code."
  exit 1
fi
xcodegen generate -q
# Optional App Store Connect API key (ios/.asc-key, git-ignored) so builds can sign without
# Xcode's saved login. Format: three lines KEY_ID=..., ISSUER_ID=..., KEY_PATH=/path/AuthKey_X.p8
AUTH=()
if [[ -f "$DIR/ios/.asc-key" ]]; then
  source "$DIR/ios/.asc-key"
  AUTH=(-authenticationKeyPath "$KEY_PATH" -authenticationKeyID "$KEY_ID" -authenticationKeyIssuerID "$ISSUER_ID")
fi
WORK="$(mktemp -d)"
ARCHIVE="$WORK/MonoListen.xcarchive"
xcodebuild -project MonoListen.xcodeproj -scheme MonoListen -configuration Release \
  -destination "generic/platform=iOS" -archivePath "$ARCHIVE" \
  -allowProvisioningUpdates "${AUTH[@]}" DEVELOPMENT_TEAM="$TEAM" \
  MARKETING_VERSION="$(cat "$DIR/VERSION")" CURRENT_PROJECT_VERSION="$(git -C "$DIR" rev-list --count HEAD)" \
  archive | grep -E "error|ARCHIVE" || true
[[ -d "$ARCHIVE" ]] || { echo "Archive failed."; exit 2; }
cat > "$WORK/ExportOptions.plist" <<PL
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>method</key><string>app-store-connect</string>
  <key>destination</key><string>upload</string>
  <key>teamID</key><string>$TEAM</string>
  <key>signingStyle</key><string>automatic</string>
  <key>manageAppVersionAndBuildNumber</key><false/>
  <key>testFlightInternalTestingOnly</key><true/>
</dict></plist>
PL
xcodebuild -exportArchive -archivePath "$ARCHIVE" -exportOptionsPlist "$WORK/ExportOptions.plist" \
  -exportPath "$WORK/export" -allowProvisioningUpdates "${AUTH[@]}"
echo "Uploaded build $(git -C "$DIR" rev-list --count HEAD) ($(cat "$DIR/VERSION")). It shows in TestFlight after Apple finishes processing (usually 5-30 minutes)."
