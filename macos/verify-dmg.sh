#!/bin/bash
# CI acceptance test. Only the relocated, disposable copy gets the Swift smoke entry point.
set -euo pipefail
cd "$(dirname "$0")/.."
name="Research-Explorer-$(uname -m).dmg"
work=$(mktemp -d "${TMPDIR:-/tmp}/verify-explorer.XXXXXXXX")
mount="$work/volume"
mounted=false
cleanup() {
  if $mounted; then hdiutil detach "$mount" || return; fi
  rm -rf "$work"
}
trap cleanup EXIT
(cd dist && shasum -a 256 -c "$name.sha256")
hdiutil attach -readonly -noautoopen -nobrowse -mountpoint "$mount" "dist/$name"
mounted=true
test "$(readlink "$mount/Applications")" = /Applications
test -s "$mount/Sources/git-2.56.1.tar.gz"
app="$work/Moved Explorer.app"
ditto "$mount/Research Explorer.app" "$app"
hdiutil detach "$mount"
mounted=false

codesign --verify --strict --deep "$app"
for key in CFBundleShortVersionString CFBundleVersion CFBundleIdentifier; do
  test "$(plutil -extract "$key" raw "$app/Contents/Info.plist")" = "$(plutil -extract "$key" raw macos/Info.plist)"
done
if plutil -extract ScientistCheckout raw "$app/Contents/Info.plist" &>/dev/null; then
  echo "Unexpected developer checkout in the standalone bundle" >&2
  exit 1
fi
resources="$app/Contents/Resources"
runtime="$resources/Runtime"
test -s "$resources/Web/index.html"
fixture="$work/research project"
git init -q -b experiments/trial "$fixture"
echo '{"id":"trial","title":"Trial","description":"","parents":[]}' > "$fixture/experiment.json"
git -C "$fixture" remote add origin https://github.com/example/lab.git
printf '[project]\nrepository = "https://github.com/example/lab.git"\n' > "$fixture/remote.toml"
git -C "$fixture" add experiment.json remote.toml
git -C "$fixture" -c user.name=Test -c user.email=test@example.com commit -qm Initial
git clone -q "$fixture" "$work/another project"
printf '[repositories]\nlab = "%s"\n' "$fixture" > "$work/repos.toml"

# Neither a system Git nor checkout packages are on this search path.
env -i HOME="$work" PATH="$runtime/bin" "$runtime/bin/python3.12" -IB - "$runtime" "$fixture" <<'PY'
import sys
from pathlib import Path
import scientist.desktop, scientist.desktop_preferences, fastapi, uvicorn, pydantic_core
from scientist.repository import ResearchRepository

root = Path(sys.argv[1]).resolve()
assert Path(sys.prefix).resolve() == root
for module in (scientist, fastapi, uvicorn, pydantic_core):
    assert Path(module.__file__).resolve().is_relative_to(root)
repo = ResearchRepository(Path(sys.argv[2]))
assert repo.get_experiment("trial").manifest.id == "trial"
print("Verified bundled Git, backend, native dependencies and a real experiment")
PY
home="$work/agent home"
mkdir "$home"
env -i HOME="$home" PATH="$home/.local/bin:$runtime/bin" \
  "$runtime/bin/python3.12" -IB macos/verify-agent.py "$resources" "$fixture"
codesign --verify --strict --deep "$app"
xcrun swiftc -swift-version 5 -target "$(uname -m)-apple-macosx13.0" \
  macos/Smoke.swift macos/Explorer.swift macos/Server.swift macos/Preferences.swift macos/Activity.swift macos/AgentIntegration.swift macos/Updates.swift macos/OpenInAgent.swift \
  -o "$app/Contents/MacOS/ResearchExplorer"
codesign --force --sign - "$app"
SCIENTIST_REX="$work/no-rex" "$app/Contents/MacOS/ResearchExplorer" \
  "$work/repos.toml" "$work/another project" --bundled
codesign --verify --strict --deep "$app"
"$runtime/bin/python3.12" -IB - "$work/repos.toml" <<'PY'
import socket, sys, tomllib
from pathlib import Path
assert list(tomllib.loads(Path(sys.argv[1]).read_text())["repositories"]) == ["second", "lab"]
with socket.socket() as sock:
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("127.0.0.1", 8000))
    sock.listen()
PY
