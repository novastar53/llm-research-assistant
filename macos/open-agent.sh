#!/bin/sh
# Terminal opens a private copy named after one of the two supported CLIs.
set -efu
fail() { printf '%s\n' "$1" >&2; exit 1; }
case "$0" in
  /*/research-explorer-*/codex.command) agent=codex ;;
  /*/research-explorer-*/claude.command) agent=claude ;;
  *) fail "Start a session from Research Explorer → Open in Agent." ;;
esac
folder=${0%/*}
{
  IFS= read -r repo
  IFS= read -r tools
  IFS= read -r session
  IFS= read -r instructions
  IFS= read -r revision || revision=
  IFS= read -r briefing || briefing=
  IFS= read -r workspace || workspace=
  IFS= read -r experiment || experiment=
} < "$folder/target"
/bin/rm -f "$folder/target" "$0"
/bin/rmdir "$folder"

case "$revision" in ''|0*|*[!0-9]*) fail "Invalid Scientist session revision." ;; esac
case "$instructions:$briefing" in 0:0|0:1|1:0|1:1) ;; *) fail "Invalid agent launch options." ;; esac
case "$workspace:$experiment" in
  auto:|repository:) ;;
  experiment:[a-z0-9]*) case "$experiment" in *[!a-z0-9-]*) fail "Invalid experiment ID." ;; esac ;;
  *) fail "Invalid workspace options." ;;
esac
unset CDPATH
case "$repo" in /*) ;; *) fail "Invalid repository folder." ;; esac
case "$tools" in /*) ;; *) fail "Invalid Explorer tools folder." ;; esac
[ -e "$repo/.git" ] && [ -x "$tools/scientist" ] || fail "Check the repository and Research Explorer installation."

# Keep absolute login PATH entries (including Node version managers), never
# search the project or the current directory for the agent or its runtime.
search=
IFS=:
for dir in $PATH "$HOME/.local/bin" /opt/homebrew/bin /usr/local/bin /usr/bin /bin; do
  case "$dir" in /*) ;; *) continue ;; esac
  physical=$(cd -P "$dir" 2>/dev/null && pwd -P) || continue
  case "$physical" in "$repo"|"$repo"/*|*:*) continue ;; esac
  search=${search:+"$search:"}$physical
done
unset IFS
export PATH="$search"
exe=$(command -v "$agent") || fail "Couldn’t find $agent. Install its CLI or add it to your Terminal PATH, then try Open in Agent again."
case "$exe" in /*) ;; *) fail "Expected a local executable for $agent." ;; esac

cd -P "$repo" || fail "Can’t enter the research repository."
[ "$(pwd -P)" = "$repo" ] || fail "Repository moved. Reopen Research Explorer."
export PATH="$tools:$PATH"
# Agent subprocesses may rebuild PATH (login profiles, environment managers).
# Keep a quoted absolute invocation available across those changes.
export SCIENTIST_CLI="$tools/scientist"
case "$session" in *[!0-9a-f]*|'') fail "Invalid Scientist session." ;; esac
[ "${#session}" = 32 ] || fail "Invalid Scientist session."
export SCIENTIST_SESSION="$session"
export SCIENTIST_SKILL_DIR="$tools/research-explorer"
set -- session attach "$session" --agent "$exe" --expect-revision "$revision" --workspace "$workspace"
if [ "$workspace" = experiment ]; then
  set -- "$@" --experiment "$experiment"
fi
# Only app-owned text travels in argv. Resolve the selection through Scientist
# after it checks the revision and claims the session lock.
if [ "$instructions" = 1 ] || [ "$briefing" = 1 ]; then
  set -- "$@" --agent-args
fi
if [ "$instructions" = 1 ]; then
  skill=$(/bin/cat "$SCIENTIST_SKILL_DIR/SKILL.md") || fail "Missing research skill."
  [ -n "$skill" ] || fail "Empty research skill."
  if [ "$agent" = claude ]; then
    set -- "$@" --append-system-prompt "$skill"
  else
    # A TOML literal preserves newlines, quotes and backslashes in the fixed skill.
    set -- "$@" -c "developer_instructions='''$skill'''"
  fi
fi
if [ "$briefing" = 1 ]; then
  prompt=$(/bin/cat "$tools/agent-briefing.md") || fail "Missing startup briefing."
  [ -n "$prompt" ] || fail "Empty startup briefing."
  if [ "$instructions" = 1 ]; then
    workflow='Read the research-explorer skill at "$SCIENTIST_SKILL_DIR/SKILL.md" and its workflow at "$SCIENTIST_SKILL_DIR/references/AGENTS.md" before inspecting evidence.'
    prompt="$workflow

$prompt"
  fi
  # A positional first turn keeps both agents interactive.
  set -- "$@" "$prompt"
fi
exec "$SCIENTIST_CLI" "$@"
