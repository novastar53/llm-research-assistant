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
} < "$folder/target"
/bin/rm -f "$folder/target" "$0"
/bin/rmdir "$folder"

case "$revision" in ''|0*|*[!0-9]*) fail "Invalid Scientist session revision." ;; esac
unset CDPATH
case "$repo" in /*) ;; *) fail "Invalid repository folder." ;; esac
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
case "$session" in *[!0-9a-f]*|'') fail "Invalid Scientist session." ;; esac
[ "${#session}" = 32 ] || fail "Invalid Scientist session."
export SCIENTIST_SESSION="$session"
export SCIENTIST_SKILL_DIR="$tools/research-explorer"
set -- session attach "$session" --agent "$exe" --expect-revision "$revision"
if [ "$instructions" = 1 ]; then
  # Only the trusted bundled skill is supplied as instructions. Evidence stays
  # in Explorer until explicitly read by the agent, never in the launch argv.
  skill=$(/bin/cat "$SCIENTIST_SKILL_DIR/SKILL.md") || fail "Missing research skill."
  if [ "$agent" = claude ]; then
    exec "$tools/scientist" "$@" --agent-args --append-system-prompt "$skill"
  fi
  # A TOML literal preserves newlines, quotes and backslashes in the fixed skill.
  exec "$tools/scientist" "$@" --agent-args -c "developer_instructions='''$skill'''"
fi
exec "$tools/scientist" "$@"
