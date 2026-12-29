#!/bin/bash
# Build from committed sources only, leaving the working checkout untouched.
set -euo pipefail
fail() { printf '%s\n' "$1" >&2; exit 1; }
[[ $# -le 1 ]] || fail 'Usage: bash macos/build-local-arm64.sh [REVISION]'
[[ $(uname -s) == Darwin && $(uname -m) == arm64 ]] ||
  fail 'Use a native Apple Silicon terminal on macOS (disable Rosetta).'
for tool in git node npm uv xcrun hdiutil codesign shasum lsof; do
  command -v "$tool" >/dev/null || fail "Missing tool: $tool"
done
xcrun --find swiftc >/dev/null || fail 'Install the Xcode Command Line Tools.'
if lsof -nP -iTCP:8000 -sTCP:LISTEN >/dev/null; then
  fail 'Quit Research Explorer and free port 8000 for the smoke test.'
fi

cd "$(dirname "$0")/.."
root=$(git rev-parse --show-toplevel)
sha=$(git rev-parse --verify --end-of-options "${1-HEAD}^{commit}") ||
  fail 'Choose a trusted commit available in this local repository.'
printf 'Building Research Explorer for arm64 from %s\n' "$sha"
work=$(mktemp -d "${TMPDIR:-/tmp}/explorer-local.XXXXXXXX")
trap 'rm -rf "$work"' EXIT
git clone --quiet --local --no-checkout "$root" "$work/source"
cd "$work/source"
git checkout --quiet --detach "$sha"
[[ $(git rev-parse HEAD) == "$sha" ]] || fail 'Unexpected source revision.'
npm ci --prefix frontend
bash macos/package.sh
bash macos/verify-dmg.sh

# Export only after the relocated app, bundled CLI and WebKit smoke tests pass.
name=Research-Explorer-arm64.dmg
cd dist
shasum -a 256 -c "$name.sha256"
mkdir -p "$root/dist"
out=$(mktemp -d "$root/dist/arm64-${sha:0:12}.XXXXXXXX")
cp "$name" "$name.sha256" "$out/"
(cd "$out" && shasum -a 256 -c "$name.sha256")
printf '%s\n' "$sha" > "$out/source-commit.txt"
printf 'Verified local disk image: %s/%s\n' "$out" "$name"
