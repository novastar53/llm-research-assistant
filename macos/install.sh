#!/bin/bash
# Build and install from the existing checkout. No downloads or elevated privileges.
set -euo pipefail

fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ $(uname -s) == Darwin ]] || fail "Build Research Explorer on a Mac."
root=$(cd "$(dirname "$0")/.." && pwd -P)
cd "$root"
destination="$HOME/Applications"
monitor=false
while (( $# )); do
  case "$1" in
    --monitor-runs) monitor=true ;;
    --output-dir) shift; destination=${1:?Missing output directory} ;;
    *) fail "Usage: bash macos/install.sh [--monitor-runs] [--output-dir DIRECTORY]" ;;
  esac
  shift
done
[[ -x .venv/bin/python ]] || fail "Run uv sync in $root first."
.venv/bin/python -I -c 'import scientist.desktop, scientist.desktop_preferences' || fail "Refresh this checkout with uv sync."
[[ -f frontend/dist/index.html ]] || fail "Build the frontend first with npm run build --prefix frontend."
xcrun --find swiftc >/dev/null || fail "Install the Xcode command line tools first."
mkdir -p "$destination"
app="$destination/Research Explorer.app"
if [[ -e "$app" || -L "$app" ]]; then
  [[ ! -L "$app" && $(plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist") == com.vikrampawar.ResearchExplorer ]] ||
    fail "Refusing to replace a different application at $app."
fi

stage=$(mktemp -d "$destination/.explorer.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
bundle="$stage/Research Explorer.app"
contents="$bundle/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources" "$stage/AppIcon.iconset"
cp macos/Info.plist "$contents/Info.plist"
plutil -insert ScientistCheckout -string "$root" "$contents/Info.plist"
plutil -insert ScientistMonitorRuns -bool "$monitor" "$contents/Info.plist"
xcrun swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx13.0" -O \
    macos/main.swift macos/Explorer.swift macos/Server.swift macos/Preferences.swift macos/Activity.swift -o "$contents/MacOS/ResearchExplorer"
xcrun swift macos/Icon.swift docs/images/robot-scientist-banner.png "$stage/AppIcon.iconset"
iconutil -c icns "$stage/AppIcon.iconset" -o "$contents/Resources/AppIcon.icns"
codesign --force --sign - "$bundle"
codesign --verify --strict "$bundle"

if [[ -d "$app" ]]; then
  mv "$app" "$stage/previous.app"
fi
if ! mv "$bundle" "$app"; then
  if [[ -d "$stage/previous.app" ]]; then mv "$stage/previous.app" "$app"; fi
  fail "Could not install Research Explorer."
fi
printf 'Installed %s\nOpen Research Explorer from Finder or Spotlight.\n' "$app"
