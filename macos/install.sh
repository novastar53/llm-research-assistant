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
if [[ "$destination" == build ]]; then
  python3 macos/dev_build.py --check-app
elif [[ -e "$app" || -L "$app" ]]; then
  [[ ! -L "$app" && $(plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist") == com.vikrampawar.ResearchExplorer ]] ||
    fail "Refusing to replace a different application at $app."
fi

stage=$(mktemp -d "$destination/.explorer.XXXXXXXX")
trap 'rm -rf "$stage"' EXIT
bundle="$stage/Research Explorer.app"
bash macos/build-app.sh "$stage" "$bundle" development "$monitor"

if [[ -d "$app" ]]; then
  mv "$app" "$stage/previous.app"
fi
if ! mv "$bundle" "$app"; then
  if [[ -d "$stage/previous.app" ]]; then mv "$stage/previous.app" "$app"; fi
  fail "Could not install Research Explorer."
fi
printf 'Installed %s\nOpen Research Explorer from Finder or Spotlight.\n' "$app"
