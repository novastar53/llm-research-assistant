#!/bin/bash
# Internal build step shared by the development installer and the DMG builder.
set -euo pipefail
stage=${1:?Missing build directory}
bundle=${2:?Missing app path}
mode=${3:?Missing build mode}
monitor=${4:?Missing monitoring setting}
contents="$bundle/Contents"
mkdir -p "$contents/MacOS" "$contents/Resources" "$stage/AppIcon.iconset"
# Both installers expose the same opt-in links. Never write to the user's home during build.
agent="$contents/Resources/Agent"
workflow="$agent/research-explorer"
mkdir -p "$workflow/references/docs"
install -m 755 macos/open-agent.sh "$agent/open-agent.sh"
install -m 755 macos/agent-cli.sh "$agent/scientist"
cp macos/agent-briefing.md "$agent/agent-briefing.md"
cp macos/agent-instructions.md "$workflow/SKILL.md"
cp AGENTS.md README.md "$workflow/references/"
cp docs/rex.md docs/runpod.md "$workflow/references/docs/"
cp macos/Info.plist "$contents/Info.plist"
if [[ "$mode" == development ]]; then
  plutil -insert ScientistCheckout -string "$PWD" "$contents/Info.plist"
elif [[ "$mode" != standalone || ! -x "$contents/Resources/Runtime/bin/python3.12" ]]; then
  echo "Missing standalone runtime" >&2
  exit 1
fi
plutil -insert ScientistMonitorRuns -bool "$monitor" "$contents/Info.plist"
xcrun swiftc -parse-as-library -swift-version 5 -target "$(uname -m)-apple-macosx13.0" -O \
    macos/main.swift macos/Explorer.swift macos/Server.swift macos/Preferences.swift macos/Activity.swift macos/AgentIntegration.swift macos/Updates.swift macos/OpenInAgent.swift -o "$contents/MacOS/ResearchExplorer"
xcrun swift macos/Icon.swift docs/images/robot-scientist-banner.png "$stage/AppIcon.iconset"
iconutil -c icns "$stage/AppIcon.iconset" -o "$contents/Resources/AppIcon.icns"
codesign --force --sign - "$bundle"
codesign --verify --strict "$bundle"
