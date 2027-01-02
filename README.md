# LLM Scientist

![Robot scientist made from computer hardware working in a lab](docs/images/robot-scientist-banner.png)

![CI](https://github.com/novastar53/llm-research-assistant/actions/workflows/ci.yml/badge.svg)
![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)
[![Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

A small, local, single-user tool that turns an ordinary Git repository into a
research experiment graph:

- **Experiments are Git branches** under `experiments/<id>`, each carrying an
  `experiment.json` manifest at the repository root.
- **Revisions are Git commits.** Parent references pin the exact historical
  commit a child was derived from.
- **Git stores the research.** The graph, code and results come from the
  repository. Session state and workspace assignments stay on your machine.
- **The Explorer reads committed research.** Inspect the graph, select
  evidence for your coding agent and manage local sessions. You can also
  explicitly remove a verified, unused Scientist worktree.
- **A coding agent or a human runs the research** using Git and the
  `scientist` CLI. The Explorer runs without model credentials.

![The Research Explorer showing a real experiment graph: the selected
experiment's manifest, parents and children, committed file list, and an
inline preview of a results figure](docs/images/explorer.png)

*The explorer on a real research repository: experiment graph with pinned
historical lineage, per-experiment file browser, and inline previews of
committed text, markdown and figures.*

See [`llm_scientist_mvp_spec.md`](llm_scientist_mvp_spec.md) for the full
implementation contract and [`docs/decisions.md`](docs/decisions.md) for
deliberate deviations from it.

## Install

Requirements: Python 3.11+, [uv](https://docs.astral.sh/uv/), Git, and —
for the browser UI — Node.js 20+ with npm.

```bash
git clone https://github.com/novastar53/llm-research-assistant.git
cd llm-research-assistant
uv sync                       # backend + CLI
cd frontend && npm install && npm run build && cd ..   # browser UI (optional)
```

## Research Explorer for macOS

### Install the standalone app

1. Download the disk image for your Mac from the
   [latest release](https://github.com/novastar53/llm-research-assistant/releases/latest).
   Choose [Apple Silicon (arm64)](https://github.com/novastar53/llm-research-assistant/releases/latest/download/Research-Explorer-arm64.dmg)
   or [Intel (x86_64)](https://github.com/novastar53/llm-research-assistant/releases/latest/download/Research-Explorer-x86_64.dmg).
   Each image comes with a separate SHA-256 file on the release page.
   These links become available after the first release.
2. Open the **.dmg** and drag **Research Explorer** into **Applications**.
   Eject the disk image and open the app from Finder.
   Only open builds from a trusted commit. The app is ad-hoc signed and
   has no Apple notarization. macOS may block first launch.
3. Choose your local repository or use the existing repository list.
   The app includes Python, Scientist, Git for local reads and the compiled
   web interface. It requires macOS 13 or later. You can move the app or
   remove the build checkout afterward.

For a local coding agent, open **Preferences… → Agent Integration**.
Run monitoring and experiment execution use an optional, separate `rex`
installation. Browsing repositories works without it.

For local testing, use the [development build](#development-build). To build
both disk images without publishing, choose **Run workflow** in
[macOS Explorer](https://github.com/novastar53/llm-research-assistant/actions/workflows/macos.yml).
Download the matching artifact and unzip it within 14 days.

### Build an Apple Silicon DMG locally

If a hosted runner is unavailable, quit Research Explorer to free port 8000.
Use a native Apple Silicon terminal in a logged-in Mac desktop session with
Xcode Command Line Tools, Node.js with npm, uv and network access. From this
checkout, build a trusted local revision (defaults to HEAD).

```bash
bash macos/build-local-arm64.sh HEAD
```

To build a different commit, fetch it first and replace `HEAD` with its full
SHA. The command runs `npm ci` in a temporary clone, builds the standalone
app, then mounts the image and tests a relocated copy. A test window opens
briefly. The current checkout and its uncommitted edits stay out of the build.

Each successful run prints a new directory under `dist/` with the DMG, its
SHA-256 file and `source-commit.txt`. The app is ad-hoc signed and lacks
Apple notarization. This command does not install the app, upload files,
create a tag or publish a release. Public releases still require verified
Apple Silicon and Intel images built from the same commit.

### Check for updates

Open **Research Explorer → About Research Explorer** for the installed version
and build number. **Check for Updates…** checks GitHub for a newer stable
release. **Check for Updates at Launch** is off by default. Enable it for a
check at launch at most once per day. An in-app alert shows release notes
once per newer version while the app is active. Manual checks are always
available. Checks send no research data or credentials to GitHub.

Choose **Download DMG** to open the matching image in your browser or
**Release Notes** to read the full announcement. Nothing is installed
automatically. Quit the app and replace it in the same location to keep
your installed Scientist CLI and agent links working. Preferences and
research repositories live outside the app. Before moving or uninstalling,
remove any agent links in Preferences, then move the app. You can reinstall
the links after a move.

#### Publishing a macOS release

The first app version is `0.1.0` (build 1). For each subsequent release,
update `CFBundleShortVersionString` in [Info.plist](macos/Info.plist) to a
stable `X.Y.Z` version and increment `CFBundleVersion`. Merge the change
into `main`. When ready to publish, push the matching tag (initially
`v0.1.0`) at the reviewed commit on `main`. The workflow runs the native
tests, verifies both DMGs and checksums, then creates a GitHub Release
with generated notes and four downloadable assets. PRs that touch the native app run compilation
and WebKit checks without packaging DMGs. Manual runs build and verify
both images. Only release tags trigger publication from this workflow.

### Open in Agent

1. Install and sign in to the Codex CLI or Claude Code on your Mac. Check that
   `codex` or `claude` works in Terminal.
2. Activate a repository on the canvas. Select an experiment, several
   experiments or leave the graph clear for a repository-wide question.
   Pick the commit you want to inspect. Choose **Agent → Open in Agent…**
   (⇧⌘A) in the macOS menu bar.
3. Confirm the repository, choose a [workspace](#automatic-workspace-selection)
   and select **Codex** or **Claude Code**. Each new launch creates a separate
   [research session](#research-sessions) and opens Terminal with the bundled `scientist` first on PATH and
   `SCIENTIST_SESSION` set. No global installation is required.
   Each launch captures the selection once. You can immediately browse to
   another experiment and launch a second agent without changing the first
   agent’s context.

For **Open in Agent** and **Attach to Session**, use `"$SCIENTIST_CLI"`
in place of `scientist` in the examples below. The launcher exports this
absolute path for each session. It keeps working when a login shell puts
an older installation first on PATH. For example, run
`"$SCIENTIST_CLI" workspace list --help`. If the variable is missing
in an older agent, exit and reattach it from the updated app. Independent
terminals continue to use their own CLI installation.

The Mac confirmation sheet also has two independent checkboxes. Both start checked
for each new launch and each attachment to a saved session.

- **Load the bundled research skill** supplies the research workflow as
  Codex's per-launch `developer_instructions` or appends it to Claude Code's
  system prompt. Uncheck this to keep custom Codex developer instructions.
- **Start with a research briefing** sends a [first prompt](macos/agent-briefing.md)
  to the interactive CLI. Leave this off to wait for your own first question.
  The briefing can use model credits and send research to your configured
  provider. Your CLI may ask for permission to read files or run commands.

With both options enabled, the agent is asked to read the skill and workflow,
run `scientist context` and prioritize pinned evidence. For one experiment
it reviews the journal, blog, supporting results, code and lineage at the saved
commit. For several, it compares them, starting with the focus and limiting
detailed reads to three. With no selection it surveys the graph and asks what
to explore. The briefing separates later branch changes from pinned findings.

Startup uses local research evidence only. A journal or result can describe
a run launched from an earlier source commit. The agent should cite that
commit when recorded and state that live status was not checked. To check
workers, ask a follow-up such as “Check live runs for this experiment,
including earlier source commits.” This can contact remote workers even
when you ask about one experiment.

These are instructions to the agent. They do not enforce a sandbox or change
its permissions. Only fixed app text is sent as instructions and prompt
arguments. The agent reads the research through Scientist and Git after the
session is claimed. Turning off both options still binds the session.

You can quit Explorer after launch. Scientist starts the agent in the chosen
workspace and leaves the primary checkout on its current branch. Launching
grants no editing or execution permission. For simultaneous edits, use a separate
Git worktree and branch for each writer. Each session has its own research
selection. The Explorer is a human-operated dashboard. You choose which
repository, experiment, commit and file to view. Agents can read the
selection and give you links to open yourself.

The launcher uses absolute directories on your Terminal PATH and common
local install locations. If the CLI is missing, check its installation and
Terminal PATH. Use a local checkout or linked worktree with a readable
`.git` entry. Bare repositories can still be browsed. Open in Agent is
available in the native macOS window only.

### Connect a local coding agent

1. Open the installed app in **Applications**, press **⌘,** and select
   **Agent Integration**. Click **Install** next to **Scientist CLI** and
   the instructions for **Codex**, **Claude Code**, or both. Each choice
   applies immediately for this Mac user. The standalone app supplies the
   runtime, launcher, research workflow, CLI guide and runner references.
2. Click **Verify Installation**. This checks the links, runs the linked CLI
   to check workspace support and list saved aliases, checks local Git
   commits and queries the optional
   runner version. It never contacts workers or starts jobs. Agent discovery
   and the agent's shell PATH are separate from these local checks.
3. Restart your local agent with access to the research folders. Ask it to
   use `research-explorer` to inspect the selected evidence. Named session reads and graph
   queries work with the app closed. The shared selection requires Explorer.
   A cloud session needs its own tools and repository access.

| Component | Per-user link |
|---|---|
| Scientist CLI | `~/.local/bin/scientist` |
| Codex | `~/.agents/skills/research-explorer` |
| Claude Code | `~/.claude/skills/research-explorer` |

The app leaves shell profiles, existing files, unrelated symlinks and
repository instructions untouched. Use **Show Conflict** to inspect an
occupied path. **Remove Link** only removes a link to this app. Links
follow app upgrades at the same location. If you already moved the app,
inspect any stale links before replacing them.

Try these from any working directory, substituting a saved alias for `lab`.
Use the full launcher path if another `scientist` is active or the agent
doesn’t have `~/.local/bin` on PATH.

```bash
~/.local/bin/scientist repos
~/.local/bin/scientist --repo @lab graph
~/.local/bin/scientist selection
```

A single folder chosen without a saved list has no CLI alias. Use
`--repo /absolute/path/to/research` or edit and save its alias in
**Repositories & Runs**. The agent still needs permission to read those
files. Use a full Git installation for direct Git and remote operations.

**Optional runner.** If Explorer finds `rex`, verify its version first.
Otherwise **Install rex…** offers an explicit, per-user installation of
the [pinned runner](docs/rex.md#installation) with uv, Git and your existing
access to the private GitHub repository. This may download Python. If
authentication requires a terminal, choose **Copy Command** and review it
there. The app does not request credentials or enable monitoring automatically.
Use `rex doctor` and the [runner guide](docs/rex.md) for worker setup and
preflight. The uv tool remains installed independently of Explorer.

### Build a disk image

On a Mac with Xcode command line tools, Node.js 20, npm and uv, run the
following from a clean checkout. Building downloads the pinned standalone
CPython archive, Git source and locked Python and frontend dependencies.
The output targets the build Mac's architecture.

```bash
npm ci --prefix frontend
bash macos/package.sh
```

Find the disk image and SHA-256 checksum in `dist/`. The script also accepts
an empty output directory as its argument. It leaves existing images alone.
The disk image includes the Git source and build instructions in **Sources**.
The app includes licenses in **Contents/Resources/Licenses** and Python
packages retain their distribution metadata.

### Development build

Use a Mac with macOS 13 or later, Xcode Command Line Tools, Git, Python 3.11+,
uv, Node.js 20+ and npm. Quit any installed copy with **⌘Q** to free port 8000.
From the repository root, run `make run` to build and launch
`build/Research Explorer.app`. Keep this checkout in place. You can pin the
app to your Dock. Monitoring is enabled by default for a new preferences profile.

To use the development build from independently launched coding agents,
run `make links` once from the checkout. It builds the app if needed and
links the Scientist CLI, Codex skill and Claude Code skill to that build.
It leaves the app closed if it was closed.

```bash
make links
~/.local/bin/scientist session adopt --help
~/.local/bin/scientist workspace inspect --help
```

The command creates missing [agent links](#connect-a-local-coding-agent)
and switches links from Research Explorer in `/Applications` or
`~/Applications`, even if that copy is gone. Links already pointing here
stay in place. A file, directory or unrelated link at any destination
blocks setup before any links change. Inspect the reported path and rerun
`make links` after resolving the conflict.

Before switching links, setup runs both help commands above through the
development launcher and stages the links in their destination directories.
If a switch fails, setup tries to restore the previous links and reports
any path it could not restore. No shell profile changes are needed if
`~/.local/bin` is already on your PATH.

After merging a PR, the usual update is

```bash
git pull --ff-only
make restart
```

Restart quits only this checkout’s app and waits for its server to stop.
The links follow rebuilds automatically. Restart warns about links to an
installed copy and leaves them untouched. After `make clean`, rebuild the
app to restore the link targets. An already running agent may need to
reread its instructions.
Named sessions survive the restart. Running experiment jobs continue independently.
For frontend-only changes, use `make frontend` and press **⌘R** in Explorer.

| Command | Effect |
|---|---|
| `make` or `make app` | Build the development app without launching it |
| `make run` | Build if needed and open the app |
| `make links` | Build if needed and point the CLI and both agent skills at this checkout’s app |
| `make stop` / `make restart` | Quit this checkout’s app / quit, rebuild and reopen |
| `make backend` | Sync the editable Python environment from the lockfile |
| `make frontend` | Restore npm dependencies if needed and build the UI |
| `make test` | Run Ruff, pytest, TypeScript and frontend tests |
| `make clean` | Remove development build outputs, keeping dependencies and disk images |
| `make dmg` | Package and verify the current checkout for this Mac in `dist/` |

The first build restores locked dependencies. Subsequent builds compare file
contents, including uncommitted changes. Python edits take effect on restart.
Frontend edits rebuild the UI. Swift, icons, launch scripts and bundled agent
instructions rebuild the app. Use `make clean` after switching toolchains.
If the development app's Info.plist is missing or damaged, quit the app and
move `build/Research Explorer.app` to a safe location before running `make`
again. The installer and cleanup both preserve bundles they cannot verify.
For `make dmg`, quit Explorer and move any previous image and checksum out
of `dist/` first. No Make target publishes a release.

### Install a development build

To install a checkout-backed copy in `~/Applications` instead, run
`make backend frontend` first, then run the installer.

```bash
bash macos/install.sh --monitor-runs
```

Omit `--monitor-runs` to start with read-only rex monitoring disabled. The installer
creates `~/Applications/Research Explorer.app` for the current Mac. Open it
from Finder or Spotlight and choose **Options → Keep in Dock** on its Dock
icon. No terminal or browser is needed for subsequent launches.

### Using the app

- The native window loads the same Explorer in WebKit. It uses your
  [repository list](#switch-repositories-and-share-experiment-links) at
  `~/.config/scientist/repos.toml`. Without that file, choose a local Git
  repository on first launch. The app remembers the folder. A configured
  list takes priority on the next launch.
- **⌘W** hides the window and keeps the session running. Click the Dock
  icon or press **⌘0** while the app is active to bring it back.
  **⌘R** reloads the view, **⌘[** and **⌘]** navigate history, and **⌘Q**
  stops the app's server. Experiment jobs run independently.
- The app starts its own loopback server at `127.0.0.1:8000`. Stop a
  terminal-launched Explorer first. If the port is busy the app offers
  **Try Again** and leaves the existing process alone. The same local
  `scientist selection` and `scientist context` commands work with the app.
  External web links open in your default browser. WebKit has its own settings.
- Finder launches use Git and rex from the checkout's virtual environment,
  `~/.local/bin`, Homebrew or standard system locations. The app does
  not source shell startup files. Standalone builds use their own Git first.
  The development build reads the existing backend and
  frontend from the checkout at launch. After a frontend update, rebuild
  with `npm run build --prefix frontend` and relaunch.
- The development build is tied to the checkout. Quit
  and rerun the installer after moving the checkout or updating the native code. The installer accepts
  `--output-dir DIRECTORY` for another destination. To uninstall, quit and
  move the app to the Trash. Repositories and run records are unaffected.

### Manage repositories in the Mac app

Open **Research Explorer → Preferences…** (**⌘,**).

- Choose **Add…** or **File → Add Repository…** (**⌘O**) to select one or
  more local Git folders. Each must contain at least one commit.
- Edit the alias beside a folder, use **Change…** to point to a moved
  checkout, or choose **Make Default** to open that repository first.
  Aliases are part of CLI commands, permanent links and external references.
  Renaming an alias can break existing links.
- Use the minus button to remove an entry from the list. Your files and Git
  branches stay in place. Keep at least one entry when saving a list.
- Toggle **Enable read-only run monitoring** to show or hide **Runs**.
  The Mac app remembers your choice across launches and upgrades. It
  overrides the installer default. Only the app uses this preference.
- **Save & Restart** validates the edited list and restarts the local server
  with a fresh window. Named sessions reappear for matching repositories. Running
  jobs continue. **Cancel** discards edits. **Reload from Disk** discards
  pending edits and picks up external configuration changes.

The app and CLI share `~/.config/scientist/repos.toml`. Editing a standalone
folder's entry or adding a second folder creates this list. Changing only
monitoring leaves the file untouched. Preferences preserves comments,
relative paths and other tables in the standard [one-entry-per-line format](#switch-repositories-and-share-experiment-links).
For symbolic links or other TOML layouts, use **Show in Finder** to edit
the file directly, then relaunch. If the file changes during editing, reload
and reapply your edits.

### Monitor runs from the Mac menu bar

In **Preferences…** (**⌘,**), select **Enable read-only run monitoring** and
**Show active runs in the menu bar**. Optionally select **Notify me when runs
complete or fail**. Click **Save & Restart**. Allow notifications when macOS
asks. Both new options start off, even if you installed with `--monitor-runs`.

- The flask counts verified preparing, launching and running rex jobs across
  all configured repositories, or your standalone checkout. Select one of
  the first 12 entries to open the experiment at its exact source commit.
  **+** means the count is incomplete. **?** means checks are unavailable
  or have gone stale. Open **Runs** in Explorer for details.
- While the app is open, it waits 30 seconds between checks, including after
  **⌘W**. Each pass shares the dashboard cache, lists the registry once and
  inspects at most 40 runs. This can contact registered workers over SSH.
  Large registries and unreachable workers can delay discovery. **⌘Q**
  stops monitoring and leaves jobs running.
- Alerts require an active run observed during this app session followed by
  a verified completion or failure. Runs that finish between checks without
  being seen active, old results, interruptions and lost connections stay
  silent. Multiple finishes in one check produce one summary. Individual
  alerts show the repository alias (when configured), experiment and run ID,
  which may be visible on your lock screen. Adjust previews or re-enable
  alerts in **System Settings → Notifications → Research Explorer**.

## Quick start

Point the tool at any existing Git repository (it needs at least one commit;
remote repositories can be cloned beforehand with ordinary Git):

```bash
cd /path/to/research-repo

scientist --repo . create baseline --title "Baseline" --base main
scientist --repo . extend baseline double-q --title "Double Q-learning"
scientist --repo . graph

scientist --repo . serve      # then open http://127.0.0.1:8000
```

In the browser: click a node to inspect its manifest, navigate to parents at
their pinned historical revisions, browse committed files, and read text
previews. Visible tabs check local branches every five seconds during use
and back off to once a minute when idle.
Turn off **Live updates** to use **Refresh** manually.

## Read experiment files

Select an experiment and expand **Commit history** to see dated revisions.
Choose a revision to inspect its pinned manifest. **Return to HEAD** follows
the branch again. Expand **Files** and click a filename to open the reader. The eye
button previews a file in the sidebar instead. Use **Open reader** to
expand a preview.

- **Files** toggles the directory tree. Open files in tabs and switch
  between them without losing your place. Closing the last tab or pressing
  **Esc** returns to the graph. Tabs last for the reading session.
- **Fullscreen** or **F** hides the tree and tab strip. Use **A−** and
  **A+** or Cmd/Ctrl with minus and plus to resize text. Click the size
  to reset. The browser remembers the size when local storage is available.
- Markdown opens rendered with math and tables. **Source** shows the original.
  Relative PNG, JPEG, GIF and WebP figures must be regular files in the same
  commit. External images and raw HTML stay blocked.
- Text files have line numbers and horizontal scrolling. Common source files
  get basic syntax coloring, with plain text for very long lines or dense
  files. Open an image to zoom, drag to pan and choose **Fit** to reset.

The reader uses the exact commit shown in its header for every tab. Graph
polling pauses while reading and resumes after returning. The graph remains
mounted, preserving selection, filters, folds and viewport.

### Inspect results

Click a committed result file in the experiment’s file tree. The full reader
chooses the view from its extension. **Source** always shows the original
text. Links to a specific line open in source mode at the pinned commit.

| File | Reader controls |
| --- | --- |
| CSV or TSV | Click a column heading to sort ascending, descending, then restore the original order. **Filter rows** searches across pages. Uncheck **First row is header** for headerless files. |
| JSON | Expand objects and arrays in **Tree**. Flat arrays of records also open as a sortable **Table**. |
| Jupyter v4 notebook (`.ipynb`) | Read Markdown, math, code, saved text and errors. Use **Hide code** to focus on outputs. Click **Zoom plot** for an embedded PNG or JPEG, drag to pan and use **Fit** to reset. |
| PNG, JPEG, GIF or WebP | Zoom and pan directly in the reader. |

Notebook previews never start a kernel or execute cells. The reader uses
saved raster or plain text alternatives for rich outputs. HTML, scripts,
SVG and live widgets stay disabled. Markdown figures must be committed
relative raster files from the same revision. Use **Source** to inspect
unsupported output formats.

The full reader accepts structured result files up to 4 MiB. Sidebar text
previews, ordinary text files and repository search retain the 256 KiB limit.
Open larger results by clicking the filename directly. Malformed data or
data beyond the rendering limits falls back to source within the file limit.
Delimited tables support up to 100,000 rows, 256 columns and 500,000 fields.
Large JSON collections expand in batches. Sorting and filtering affect
only the displayed table. [Select a result for your coding agent](#ask-about-a-result)
directly in the reader.

## Search experiments and files

Use the search field in the header or press **⌘K** / **Ctrl+K** from the
graph or reader. Experiment metadata matches appear as you type. After a
300 ms pause, the Explorer searches committed file contents and adds a
**Files** group. The graph highlights each matching experiment once, even
when several files match. Existing graph filters narrow both groups.

| Explorer query | Where to look |
| --- | --- |
| `narrative state` | Experiment metadata and file contents |
| `type:experiment narrative` | Titles, IDs, descriptions, branches, status labels, tags and relationships |
| `type:file narrative` | Committed text only |
| `file:*.py attention` | Python files |
| `status:completed attention` | Metadata and files in completed experiments |
| `tag:narrative memory` | Metadata and files in experiments tagged `narrative` |

Combine filters with a phrase, for example `tag:narrative file:experiment.md "working memory"`.
Use double quotes for tags or paths containing spaces. A status or tag alone
lists matching experiments. A file search needs text to find.

Select an experiment to inspect it or a file match to open the highlighted
line at its exact commit. Use **↑** and **↓** to move through results and
**Enter** to open a result. Markdown line links open in source mode. The
reader’s copy button shares the pinned URL.

**Show on graph** returns to the graph with matches highlighted. **Esc**
dismisses the results and keeps your query. **×** clears the query and
leaves graph filters intact. **Reset filters** clears both.

Search uses the current local `experiments/*` branch tips. It ignores working
tree edits and older revisions selected in the inspector. Refreshing the graph
updates active searches. Existing links keep their original commit as long as
it remains in the experiment’s history. Open links in an Explorer serving
the same repository and alias.

### File search from the CLI

The CLI searches committed files and prints JSON with a URL for each hit.
It supports `file:` and `status:`. The `type:` and `tag:` filters belong to
the Explorer.

```bash
scientist --repo @compression search "arithmetic coding"
scientist --repo @compression search 'file:references.md Shannon'
scientist --repo @compression search 'file:*.py arithmetic_encode'
scientist --repo @compression search 'file:experiment.md "working memory"'
scientist --repo @compression search 'status:completed perplexity'
scientist --repo @compression link 05-linguistic-structure --file experiment.md --line 12
```

- Search matches one case-insensitive literal phrase per line. Double quotes
  preserve spaces. Use one optional `file:` glob (case-sensitive basename,
  or full path when it contains `/`) and one optional `status:` manifest
  value, including `unspecified`.
- Only regular UTF-8 text files up to 256 KiB are eligible. Search skips
  images, binary data, symlinks, submodules and known credential filenames.
  Ordinary text files can still contain sensitive information.
- The Explorer lists up to 100 matching lines. The CLI accepts `--limit`
  from 1 to 500. Counts and graph matches cover all scanned lines. A scan
  that cannot list a tree or would exceed 20,000 files or 64 MiB reports
  partial results (`incomplete: true`). Narrow the search with filters.
- Use `--base-url` on either command for a different Explorer address.
  Use `link ID --revision FULL_SHA --file PATH` for a specific historical
  file. Add `--line N` for a one-based text line.

## Research health

Open **Health** in the Explorer header to check the current repository's
committed experiment tips, including experiments hidden by graph filters.
The scan runs on opening the dashboard or clicking **Rescan**. Filter the
snapshot by severity, experiment or check without reading Git again.
**Inspect** selects the scanned commit. For broken links, open the source
line in a new tab. If a branch advances, the findings keep their original
revisions until you rescan.

| Severity | What the check found |
| --- | --- |
| Error | An inline local link or image points to a missing path in the same commit. |
| Warning | A root `experiment.md` or `references.md` is absent or blank. |
| Warning | A `completed` experiment has no nonempty regular file under `results/`, excluding placeholders (`.gitkeep`, `.keep`, `.gitignore`) and sensitive paths. |
| Info | A root `blog.md` is absent or blank, or a check could not be completed. |
| Info | A result changed after the last journal or blog edit. The documents are checked independently. |
| Info | A parent has advanced beyond the commit pinned by the child. |
| Info | An `in_progress` experiment's latest commit is at least 30 days old by default. |
| Info | An optional rex scan found a successful run without a matching result directory or journal link. |

These are advisory conventions. Older experiments may store evidence
elsewhere. The default scan does not judge scientific quality, inspect result
contents, contact external sites or change any files. It checks simple
single-line inline Markdown links and images in those three documents.
Reference-style definitions, heading anchors, external URLs, sensitive
paths and paths outside the experiment are out of scope. Symlinks and
submodules are never followed.

### Check activity and provenance

Set **Inactive after** to 1–3,650 whole days and click **Rescan**. The summary
shows the threshold applied to the displayed snapshot. This check uses the
tip's Git committer date. It cannot see uncommitted work. An advanced parent
is a prompt to review changes. The child's original pin remains valid. Click
**Pinned parent** or **Newer parent** to inspect either captured revision.

**Results commit** opens the change that triggered a journal or blog finding.
The document link opens the copy at the scanned tip. Health follows up to
128 first-parent commits per eligible experiment and stops when ownership
changes. It compares commit order, even when clocks disagree, and compares a
merge against its first parent. Only content changes to eligible files still
under `results/` count. Deletions, executable-bit changes and inherited parent
history do not count. A document edited in the same commit as the result
counts as updated. Missing, blank and unreadable documents are skipped.
If shallow history, the commit limit or an unreadable historical manifest
prevents a comparison, Health marks the report partial. This check cannot
determine whether the writing is accurate.

### Check rex evidence on demand

Ordinary Health scans read local Git only. If the server was started with
`--monitor-runs`, **Scan with rex** can contact registered workers. This uses
one bounded monitoring pass and shares the Runs dashboard cache. It does not
poll, fetch artifacts or start jobs. Repeat the explicit scan to advance
pending discovery. **Rescan** returns to local checks.

Only verified `completed` runs with exit status zero are compared with their
own experiment's scanned tip. Health recognizes an exact `results/RUN_ID/`
directory containing an eligible file, or a journal link such as
`[rex:cpu-001](result.json)` to a nonempty committed evidence file. The link
label is case-sensitive. These are optional conventions. A matching source
SHA by itself cannot distinguish repeated runs. An unmatched run may have
evidence elsewhere. **Run source** opens the original revision.

Pending, unverified, stale and over-limit records make coverage partial.
Unavailable monitoring, local Git replacement refs or branches moving during
inspection also leave the local findings available without guessing run links.

### Audit from the command line

Get the same JSON report from the CLI with `scientist --repo PATH audit`
or `scientist --repo @lab audit` for a configured alias. Findings alone
do not cause a nonzero exit. Check `incomplete`, `counts` and `revisions`
before interpreting the findings. Source URLs are relative to the Explorer.
For bibliography classification and missing paper details, use
`scientist --repo PATH literature audit`.

```bash
scientist --repo PATH audit --inactive-days 14
scientist --repo PATH audit --include-runs  # optional, may contact SSH workers
```

The CLI starts with a fresh monitor cache and checks one batch. Inspect
`run_check` for status and coverage. Use the Explorer for incremental discovery.
The default CLI and API response reports `run_check.status` as `off`.

The server caches findings in memory for up to 256 experiment revisions.
Only regular UTF-8 documents up to 256 KiB are checked. The report flags
partial coverage for unreadable trees or documents, unverified symlink or
submodule links, skipped documents with lines over 8,192 characters, or
truncation. It reports up to 100 link issues per experiment and 2,500
findings overall, and stops starting new experiments after 16 MiB of
eligible documents.

## Research timeline

Open **Timeline** in the Explorer header to browse committed activity, newest
first. Choose one experiment branch or **Selected experiments** to follow the
branches selected on the graph. This uses the full available history of those
branches, even if the inspector is pinned to an earlier revision. Filter by
activity or inclusive UTC dates using **From** and **Through**.

- Click a commit ID to inspect the experiment at that exact revision. Browsing
  and filtering leave your selection unchanged. Inspecting a revision pins it
  in the selection shared with the coding agent.
- Expand **changed files** to see additions, modifications and deletions.
  Regular files link to the reader at that commit, subject to its format and
  size limits. PDFs download. Deleted files and symlinks have no reader link.
- Use **Load older commits** for more history. A sparse filter may require
  several pages. **Reload** starts a new snapshot. Live graph updates do
  not poll the timeline. If a branch moves, reload before continuing.

Each commit appears once, under the experiment identified by its valid
`experiment.json` at that revision. It must be reachable from the corresponding
local `experiments/<id>` tip. This keeps inherited commits with their original
experiment. Git committer time determines the day and order.

Activity labels describe files and Git history. **Experiment introduced** marks
an added manifest or a change from a different valid experiment ID on a
non-merge commit. This is not a Git branch creation timestamp. **Results**
covers changes under `results/`, including deletions. **References** covers
`references.md` and `papers/`. Journal, blog, metadata and code labels use
file names. A commit can have several labels. Git merges compare against their
first parent. Renames appear as deletion and addition. The timeline makes
no judgment about outcomes or whether a paper was replicated.

The server keeps one in-memory history walk for up to 20,000 commits. It
checks manifests and change lists in batches of 25, up to 100 candidate
commits per request. Pages show up to 25 matches by default and 60 paths
per commit. Credential-like names and unsupported paths are omitted. The
timeline flags partial history in shallow or capped checkouts. A shallow
boundary has no reliable parent comparison, so no changes are inferred there.
No database, model or external service is required.

## Explore literature

Open **Literature** in the Explorer header. The library reads committed
`references.md` files at the experiment branch tips and lists unlinked PDFs
under `papers/`. The library and paper graph views share one scan while
either is open. Choose **Rescan** to update it. Searching the snapshot and
changing filters require no Git or network requests. No migration, model,
external bibliographic service or persistent index is required.

- Search by title, excerpt (including author names where present), identifier,
  role or experiment ID. Select a paper to see all its entries.
- Click an experiment to inspect its captured revision, or open the cited
  `references.md` line in a separate tab. External links open only on click.
  Committed PDFs are available as downloads up to 20 MiB.
- **Highlight on graph** shows the associated experiment tips without changing
  the selection shared with a coding agent. If a tip advances, rescan to
  include its new revision. **Clear highlight** restores the normal graph.
- **Audit** shows missing or unreadable bibliographies and entries that lack
  an explicit relationship or need review. An unspecified citation is valid.

### Explore papers on the graph

Use the **Graph view** menu above the canvas.

| View | What appears |
| --- | --- |
| **Experiments** (default) | Experiment lineage. Opening the Explorer starts no literature scan. |
| **Literature** | Papers and their citing experiments, including tips inside collapsed branches. |
| **Combined** | Paper connections alongside the visible experiment lineage. Expand branches to include hidden experiments. |

Paper cards are numbered within each page of up to six papers. Papers
cited by more experiments appear first. The same numbers on the lines
identify each paper. Solid lines show declared use, dashed lines show
unspecified citations and dotted lines flag entries needing review. A
connection summarizes one paper and experiment pair. Mixed declarations
are flagged for review. No connection establishes a replication outcome.

Click a paper to open all its citations in **Literature**. Expand **Journal,
blog and results** to list the committed `experiment.md`, `blog.md` and
`results/` files for that entry. The Explorer requests the file list only
when expanded. Links open the existing reader at the exact revision, with
its usual format and size limits. PDFs are downloads.

Choose **View connections** in the library to isolate a paper. Switch to
**Combined** to see its place in the lineage, or choose **All papers** to
resume paging. Paper navigation leaves the selection shared with the coding
agent unchanged. Experiment controls still act on experiment nodes only.

Live graph refreshes drop connections to changed or deleted tips without
starting a scan. Use **Refresh** and then **Rescan papers** for a new
snapshot. A partial scan may omit connections.

### Command line

The same report is available as JSON from a checkout or a configured alias.

```bash
scientist --repo PATH literature
scientist --repo PATH literature audit
```

The full report contains `papers` with per-experiment `references`. The audit
returns `findings` for unspecified and review entries. Both include counts,
file-level `problems` and an `incomplete` flag. Source URLs are relative to
the Explorer and include the full commit and line number where available.

### How references are interpreted

A legacy link such as `- [Paper](https://arxiv.org/abs/1509.06461)` is
**Unspecified**. The scanner also recognizes numbered entries, Markdown
headings and the bold labels in the [worked example](examples/literature-double-dqn.md).

```markdown
## R1. Deep Reinforcement Learning with Double Q-learning
- Source: https://arxiv.org/abs/1509.06461v3
- Relationship: extends and implements
```

Only an explicit relationship field with recognized terms can be **Declared**.
The roles describe how a source was used. Even a declared replication says
nothing about its outcome. The scanner never infers roles from experimental
status, scientific graph edges, titles or journal prose.

- arXiv versions share a work ID while citations keep their specific links.
  DOI matching ignores case. A structured entry can connect an arXiv ID to
  a DOI when the pairing is unique in both directions. PDF-only entries
  group by Git blob ID. Similar titles alone never merge papers.
- Conflicting declarations, repeated labels, unclear identifiers, unsupported
  annotations, broken local PDF or evidence links, and unchanged entries or
  matching roles at pinned scientific parents are flagged **Needs review**.
  These entries retain their source text without assigning a role.
- Parsing is deliberately limited to common Markdown conventions. Use the
  pinned source to resolve unusual formatting. The scan limits each bibliography
  to 256 KiB and each line to 4,096 characters, with 8 MiB of bibliography
  text and 5,000 entries per scan. Check the partial-scan warning before
  treating counts as complete. Missing bibliographies are reported separately.

## Switch repositories and share experiment links

Create `~/.config/scientist/repos.toml` with the local repositories you want
to expose through this explorer.

```toml
[repositories]
interpretability = "~/dev/interp-experiments"
compression = "~/dev/llm-information-theory-experiments"
```

Run `scientist serve` and select a repository in the header. The first entry
opens by default. Relative paths resolve from the configuration file's directory.
Aliases can contain ASCII letters, digits, underscores and hyphens and must
start with a letter or digit. Restart the server after editing the allowlist.
Every listed path must be an existing Git repository with a commit.

- Use `scientist serve --repos PATH` to choose another TOML file.
- Use `scientist --repo PATH serve` to ignore the allowlist. With no configuration
  file or explicit path, the current directory is used.

Switching opens a fresh page. Selections, pins, filters,
search and viewport are saved per alias in this browser tab when storage is
available. Collapse settings persist across browser sessions. Keep aliases
stable to avoid reusing preferences or breaking bookmarks.

Select a node and use **Copy experiment link** to capture its full commit.
A link such as `/repos/compression/experiments/05-linguistic-structure?commit=2e2ab21`
also accepts an unambiguous prefix of at least seven hex characters. Omitting
the commit opens HEAD. Single-repository links use `/experiments/<id>`.
Links require access to a running explorer with the same alias and Git history.
A loopback address opens on the recipient's own computer.

### Shared canvas and permanent references

A fresh Explorer tab starts with the active repository alone. Click its name
beside **Research Explorer** to open the repository dropdown. Check another
repository to add its graph, then check more to keep adding them in order.
Uncheck any additional repository to remove its graph. The dropdown stays
open while you choose. Click outside it or press **Esc** to close it.
Your selection survives reloads in the same tab when session storage is
available. A single visible repository needs no shared canvas request.

Click a repository's name or the empty space inside its box to make it
**Active** and zoom to fit the whole box in the center of the canvas.
Click the active box again to recenter it after panning or zooming.
Drag to pan the canvas. You can also tab to a repository box and press
**Enter**. Use **Activate** in the dropdown to switch without zooming to
the box. Switching between visible repositories keeps the current group.
The active repository is
always checked. Activating an unchecked repository starts a new group with
that repository alone.

Search, selection, traversal, collapse controls, dashboards and literature
apply to the active repository in the header. Click a card in
another region to switch to that repository and inspect the exact displayed
commit. This opens its normal Explorer page in the same tab. **Fit** focuses
a region without changing the active repository.

Solid arrows run from parent to child. Dashed arrows point from a citing
experiment to the referenced experiment. Open **External references** above
the graph to see links and unresolved references. Select a card to filter
the list. Use **Fit pair** to see both endpoints or open a revision link in
a new tab to inspect historical evidence.

**Live updates** checks the active repository. Other visible graphs refresh
when the active graph reloads, when visibility changes or when you click
**Refresh**. Hidden repositories are excluded from the canvas request.
The same snapshot is available as JSON to coding agents.

```bash
scientist canvas interpretability compression
scientist --repos /path/to/repos.toml canvas interpretability compression
```

To record a link, commit an optional `external_references` array in the
**citing** branch's `experiment.json`. For example, add the following field
alongside the existing `parents` field, replacing the illustrative SHA with
the full commit from the referenced experiment.

```json
{
  "external_references": [
    {
      "repository": "github.com/novastar53/information-theory",
      "experiment": "conditional-entropy",
      "commit": "0123456789abcdef0123456789abcdef01234567",
      "relationship": "applies_method"
    }
  ]
}
```

- Use a GitHub identity without a scheme or clone suffix. Matching uses the
  selected checkouts' local SSH or HTTPS `origin` URLs, ignoring case. For a
  local project use an exact alias such as `@compression`. Alias links depend
  on the same mapping on every machine. The local Git adapter disables lazy
  fetches. In a partial clone, materialize any missing objects separately.
- Choose `extends`, `reproduces`, `applies_method`, `uses_data`, `contradicts`
  or `motivated_by`. Use a full lowercase SHA (40 or 64 hex digits). The
  `create`, `extend` and `merge` commands accept repeatable `--external-reference`
  arguments, each containing one JSON object. Split specs accept the array.
  Older manifests need no changes. Older clients with strict schemas must
  upgrade before reading the new field.
- The source manifest records the claim. Verification checks Git identity and
  reachability, not scientific validity. The target must resolve uniquely on
  this canvas, and the pinned manifest must identify the requested experiment
  in its branch history. Unresolved references remain listed without arrows.
  Multiple references between the same pair share an arrow. Each retains its
  own revision link. A malformed graph is flagged separately.
- These links never become local parents or affect ancestry, merge, split or
  layout. Reciprocal references are allowed. There is no automatic matching by
  experiment title, shared paper, filename or similar metrics.

### Use the same repositories from a coding session

From the assistant checkout, run these commands with the same local configuration
as the Explorer.

```bash
scientist repos
scientist --repo compression graph
scientist --repo @compression link 05-linguistic-structure
```

`repos` prints a JSON mapping of aliases to resolved local paths. An absent
default configuration returns `{}`. Use `scientist --repos PATH repos` or
`scientist --repos PATH --repo @compression graph` for a custom file.
Non-server commands default to the current directory, never the first alias.
For graph, search, link, mutations and rex commands, a bare name matching both an
alias and an existing path fails. Use `@compression` to require the alias
or `./compression` to require the path. Explicit `--repo PATH serve` remains
path-only and starts a single-repository server.

`link` validates the experiment and prints its full HEAD commit in the URL.
Pass `--revision FULL_SHA` for historical evidence and `--base-url URL` to
override `http://127.0.0.1:8000`. Use an alias with a shared Explorer and
a path with a single-repository Explorer. Generating a link works offline.

### Research sessions

Use one session per agent and repository. Two agents can work on different
branches of the same repository. Give each writer its own Git worktree.
A session holds research context. Saving a session leaves all checkouts
unchanged. Launching an agent can prepare a workspace automatically.

- Open **Sessions** in the header to see the repository, revision, experiment
  count, pinned evidence count and agent status. Choose **Refresh status**
  to check again. The panel refreshes on open without background polling.
  On macOS, **Agent → Manage Sessions…** opens the same panel.
  **Agent → Attach to Session…** opens it with **Detached only** checked.
  Clear that filter to see all sessions. Press Escape or click × to dismiss
  the panel without changing your selection.
- Each row shows the assigned checkout, its current Git branch or detached
  HEAD, short commit and **Clean** or **Modified** status. **Managed** means
  session storage, **Existing** means an in-place worktree, and **Snapshot**
  means a detached revision. **Repository** shows the original checkout when
  no separate workspace is assigned. These are saved assignments. An agent
  can change directories or launch in repository mode without changing them.
  **Detached** next to a session name means no agent is attached.
- Git status runs on open and **Refresh status**, once per distinct checkout
  in a repository. Modified includes staged, unstaged and untracked files
  (including unignored `.DS_Store` files). Ignored files are excluded.
  **Copy path** copies the local folder. The Mac app also offers **Reveal in
  Finder** and **Open in VS Code**. It rechecks the checkout on click.
  If the directory moves, the saved branch or snapshot changes, or another
  session claims the same worktree, Explorer shows a warning and withholds
  the path and shortcuts. An older managed worktree without a saved assignment
  must match the sole selected experiment and commit. A detached snapshot
  must match that exact commit. Viewing it never claims the worktree.
  If Git reports a warning, such as an unreadable directory, the panel shows
  **Git status unknown** and withholds shortcuts until a successful refresh.
  Review the checkout with `scientist workspace list --audit`. Refreshing
  never creates, moves or removes a worktree.
- Click the session name to inspect its saved experiments, commits and evidence.
  Explorer switches repositories when needed. Changes while browsing stay
  local to the tab.
- **Rename** changes the title even while an agent is attached. It preserves
  the current evidence and any unsaved selection edits.
- **Close** asks for confirmation before deleting the saved selection.
  Choose **Close and keep workspace** to preserve the files. For eligible
  checkouts, **Close and remove workspace** also removes the displayed
  local worktree. Closing the session you are viewing returns to independent
  exploration. Attach and Close are unavailable while an agent owns the
  session or ownership is unknown. See [Workspace cleanup](#workspace-cleanup).
- To change that agent’s context, choose **Update session**. This saves the
  selection at the time of the click. The button is also available in the
  fullscreen reader. The agent sees it on its next context read. If a commit
  or excerpt fails validation, the previous snapshot remains.
- **Independent exploration** returns to the previous selection in this
  repository. Experiments at HEAD follow the latest tip. Historical pins stay
  fixed. Leaving a session discards any unsent edits. **Open in Agent** from
  a session gives the current selection to a new agent in a separate session.
- `scientist context` returns the repository, selection revision and
  `research`. Each `research.selected` entry includes its ID, branch and full
  commit. Use `research.focus` for “this experiment” and the whole selection
  for comparisons. A clear selection means repository scope. Scientist reads
  selected evidence from Git at the pinned revisions.
- If another tab changes the same session, the dashboard rejects stale edits.
  Reopen the session under **Sessions** to see the latest selection.
- Agents use Git and Scientist in their own workspaces. **Live updates**
  can refresh the graph when branches change. You control the viewport,
  selection and reader. To share a result, an agent can provide a
  [pinned link](#share-evidence-with-a-link).

#### Start Codex or Claude Code independently

From an authorized research checkout with Scientist on PATH, these commands
work with Explorer closed and no `SCIENTIST_SESSION` set.

```sh
scientist context
scientist context --experiment 01-neuron-ablation
scientist graph
scientist runs 01-neuron-ablation
```

The first command reports repository scope even if the working tree is
on another experiment. Add `--revision FULL_SHA` to the second command to
resolve a historical commit. Use `git show FULL_SHA:experiment.md` and
`git grep PATTERN FULL_SHA` for the actual evidence. Compare the manifest,
journal and saved results with any registered runs.

For collaboration, start Explorer and run the following from the checkout
root. You can also prefix `session create` with `scientist --repo @ALIAS`
in place of `scientist` to address a configured repository.

```sh
scientist session create --name "Ablation review" --experiment 01-neuron-ablation
scientist session list
```

Use the full returned ID in place of `SESSION_ID`. An agent with separate
shell invocations can keep passing the ID explicitly.

```sh
scientist context --session SESSION_ID
scientist selection --session SESSION_ID
```

#### Register a repository-wide research agent

From an independently launched local Codex or Claude CLI or root Codex desktop
conversation in the primary research checkout, run:

```sh
scientist session adopt --scope repository --name "Repository research"
scientist context
scientist workspace inspect
```

This is an explicit repository-scoped session. It claims no experiment branch
and creates no Git worktree. Multiple agents can register independently for
the same repository. Each has its own persistent session ID and normal agent
ownership lock. Repeating adoption from the same registered agent returns the
same session. Use `--session SESSION_ID` to adopt a particular detached
repository session, or create one explicitly with the running Explorer via
`scientist session create --scope repository --name "Repository research"`.

The scope remains repository-wide even if the saved research selection focuses
on one experiment. Read committed evidence with Git and Scientist graph
commands; treat the primary checkout as read-only for experiment changes.
Adoption preserves the current branch (including an experiment branch) and
its local edits. Automatic agent launch for a repository session starts at
the primary checkout without claiming its selection; the existing launch
safety check still requires a non-experiment branch. For writable experiment
work, use independent experiment sessions until multiple claims are supported.
Desktop detachment remains explicit. Closing a detached repository session
keeps all repository files. Explorer need not run for offline adoption or
context.

Repository-scoped sessions use a version 2 context record, with explicit scope.
Existing sessions retain version 1 and single-worktree behavior. Update the
bundled and standalone Scientist CLI before adopting repository sessions;
older versions cannot read the new record and may refuse ownership-sensitive
operations while it exists. No existing session is silently converted.

#### Register an agent that is already running

Ask the independently started Codex or Claude CLI, or a root conversation in
the local Codex desktop app, to run these commands
inside its current linked experiment worktree. Explorer can be closed.

```sh
scientist session adopt
scientist context
scientist workspace inspect
```

The first command reports the session ID, agent, checkout path, branch,
commit and dirty status. It reserves the checkout in place, including
staged, unstaged, untracked and ignored files. Check for other writers first.
No Git checkout, commit, cleanup or model call is performed. A new session
focuses on the committed tip of the current `experiments/<id>` branch.
Uncommitted edits stay local. If a saved session already owns this worktree,
adoption keeps its name, research pins and selection. Repeating the command
in the same agent is safe.

- Add `--experiment 01-neuron-ablation` to require that exact branch.
  Use `--name "Ablation review"` to name a new session.
- Use `--session SESSION_ID` to require a specific session. A session without
  a checkout must have just this experiment selected at the current commit.
- Scientist matches the primary checkout to a unique configured alias.
  For ambiguity use `scientist --repo @lab session adopt`. Use an explicit
  primary path for standalone Explorer. Put `--repos PATH` before
  `session adopt` for a custom configuration.
- Scientist refuses primary checkouts, detached HEAD, locked worktrees,
  unresolved Git index conflicts and sessions with another live owner.
  A missing folder can still have a Git registration. If the session
  already has a registered workspace, inspect `git worktree list --porcelain`
  before trying to adopt a different checkout. Scientist preserves both.

Subsequent Scientist commands from that agent discover its session across
shell calls. A separate terminal stays independent. Check **Sessions** in
Explorer for the attached agent. For a foreground CLI, exiting makes the
session **Detached** and retains the worktree for later use.

CLI adoption requires a local foreground process visible in the command's process
ancestry, permission to write Scientist state and permission to start a
background helper. The helper holds the usual session lock and waits for
process exit using macOS kqueue or Linux pidfd. It uses no polling or
network connection. If the helper stops unexpectedly, Scientist checks the
original agent's process ID and start time on demand. The session stays
reserved while the agent lives. If verification fails, Explorer shows
**Ownership unknown** and blocks takeover and closure. Keep Explorer and your CLI
on the same version so both use this check.

**Codex desktop adoption.** Scientist recognizes a local Codex app/exec-server
ancestor and requires matching, valid `CODEX_THREAD_ID` and `CODEX_SESSION_ID`
labels from the root conversation. Subagents and shells without these labels
cannot adopt a desktop session. Each conversation has its own persistent
reservation, serialized with the same local session and workspace locks as CLI
adoption. The labels are for local coordination, not an authentication
boundary. Git commands still require cooperating agents to avoid simultaneous
edits.

Desktop reservations survive app and Explorer restarts. They do not expire on
idle turns or app exit. Before archiving or closing a desktop conversation,
ask it to finish its work and run:

```sh
scientist session detach
```

Only the owning root conversation can release its reservation. Detachment
preserves the session, worktree and edits; another agent can then adopt it.
If detachment was interrupted and the reservation has already ended, rerun
`scientist session adopt` explicitly in the intended worktree. Scientist can
discard a superseded conversation reference without changing another
conversation's reservation. Ordinary context reads still report lost ownership.
Lifecycle hooks and stale reservation recovery after a permanently lost
conversation are future work. Use the same CLI and Explorer version.

Remote shells or restricted executors without a recognized local agent remain
unsupported for adoption. Versioned native CLI executables are recognized when
the `claude` or `codex` launcher resolves to the running binary.

#### Automatic workspace selection

The Mac app defaults to **Automatic** for both **Open in Agent** and
**Attach to Session**. Browser attach commands include `--workspace auto`.
Start CLI commands at the saved repository root. Scientist verifies the
saved selection and starts the agent in the working directory below.

| Automatic mode, in priority order | Agent working directory |
|---|---|
| Session already has a workspace | The same checkout, preserving unfinished edits even if the research selection changed |
| One experiment pinned to its current branch tip | Its eligible linked checkout, or a new worktree in session storage |
| One experiment pinned to an earlier commit | A detached snapshot at the exact saved commit |
| No experiments or several experiments, even with a focus | The original repository, with no workspace claim |

Choose **Research repository** to start at the original root without
claiming or switching a worktree. Choose **Specific experiment** and enter
an existing experiment ID to work on its branch while keeping a different
selection as evidence. A session with a different workspace needs a new
session for that branch. Closing a session preserves its files.

```sh
scientist session attach SESSION_ID --agent codex --workspace auto
scientist session attach SESSION_ID --agent claude --workspace experiment --experiment 01-neuron-ablation
scientist session attach SESSION_ID --agent codex --workspace repository
```

Omitting `--workspace` in a hand-written agent command uses automatic
workspace selection. Use `--workspace repository` explicitly for a
non-experiment repository checkout. The agent can check `SCIENTIST_WORKSPACE_MODE`
(`branch`, `snapshot`, `repository` or `review`) and run `scientist workspace inspect`
to verify a saved checkout. The branch tip may have advanced since the
session captured its evidence. Use `scientist context` for the evidence pins.

If the requested branch is occupied, check the reported path and session ID.
After the owner exits, use **Agent → Attach to Session** to resume that session.
A conflict stops the launch without substituting another checkout. For a
separate review, explicitly use `--workspace review` from a non-experiment
repository checkout. The read-only warning is advisory, not a sandbox.
Repository and review modes cannot launch agents into an experiment branch
without its verified session claim. If the primary checkout is on an experiment,
leave it safely on a non-experiment branch before creating a linked worktree.
If a saved workspace has moved, changed branches or lost its registration,
inspect it before trying again. Scientist never silently selects a different
branch or detached checkout to resolve a conflict.

#### New experiments with worktrees

Add `--workspace` to `create`, `extend`, `split` or `merge` to prepare a
separate saved session and writable worktree for each new experiment.
Omit the flag to create only the branches. Both modes work offline.

For example, from the original repository root, split an existing
`baseline` into two experiments using a JSON file outside the checkout.

```sh
specs=$(mktemp)
printf '%s\n' '[{"id":"smaller","title":"Smaller model"},{"id":"longer","title":"Longer training"}]' > "$specs"
scientist split baseline --specs "$specs" --workspace
```

Each result includes the new branch and initial commit, plus a
`session_id` and `workspace.path`. The session is named after the child ID
and its evidence is pinned to that first commit. `--parent-commit FULL_SHA`
on a split or extension controls the source revision. A scientific merge
still inherits the tree of `--base-parent`.

Open **Sessions** in Explorer and attach an agent to the child, or start
from the original repository root in a separate terminal.

```sh
scientist workspace inspect --session SESSION_ID
scientist session attach SESSION_ID --agent codex --workspace auto
```

The command leaves your current agent, selection, checkout and local edits
in place. It never launches agents or jobs. An attached agent can run the
command from its own assigned worktree. For example, `create --base HEAD`
there inherits the committed files in that worktree. The child session
keeps the original Explorer repository and alias. Renaming either session
during checkout preserves the new name and the worktree assignment. If
**Update session** reports a checkout in progress, retry the update after
checkout finishes. You can still browse and edit your selection in the tab.

When working independently, match how you started Explorer.

- For standalone Explorer, pass `--repo /path/to/repo` or `--repo .` before
  the command, even if that directory also has a configured alias.
- For a configured Explorer, use its repository mapping and `--repo @ALIAS`.
- If you omit `--repo`, Scientist uses the current directory and infers a
  unique matching alias. If multiple aliases match, choose one explicitly.

**If checkout fails**, check the JSON output before retrying. Git creates
all split branches in one transaction, then Scientist prepares the worktrees
individually. A nonzero exit with `workspace_error` means the branch exists.
Successful siblings and partial files stay in place. Inspect
`scientist workspace list --audit` and verify the branch tip. If the failed
row has a session ID and no partial checkout, retry just that checkout with
`scientist workspace create --session SESSION_ID --experiment ID` from a
separate terminal. If no session was saved, create one for the existing
branch first. Never repeat the split to repair a checkout.

#### Session worktrees

A workspace is a local Git worktree for one saved session. Its working
branch is independent of the experiments selected for research. For example,
a session comparing two baselines can edit a third experiment without
changing either pin. Create that experiment first if it does not yet exist.

From the research checkout, list Git's worktrees, then prepare the existing
`experiments/01-neuron-ablation` branch for a named session. Substitute the
full session ID. A managed agent can omit `--session SESSION_ID` to use its
own `SCIENTIST_SESSION`.

```sh
scientist workspace list
scientist workspace create --session SESSION_ID --experiment 01-neuron-ablation
scientist workspace inspect --session SESSION_ID
```

- **List** reads Git's registrations for the current repository or
  `scientist --repo @ALIAS workspace list`. It includes the primary checkout,
  ordinary linked worktrees, branch, commit, Git lock and prunable flags.
  The `initializing` flag identifies a checkout Git has yet to finish.
  The `session_id` field identifies the current owner. It is `null` when
  no saved session owns the checkout, including after a session closes.
  Listing does not scan working files or test agent ownership.
- **Create** reuses an eligible linked worktree on the requested experiment
  branch. If no checkout exists, it creates one in session storage. The
  selection and its commit pins stay unchanged. Repeating the same request
  preserves your edits. A different target requires a different session.
- **Inspect** verifies the worktree registration and reports current branch,
  commit and `dirty` status including untracked files. Ignored files and
  unpublished commits can exist even when `dirty` is false.

Before creating or reusing a workspace, Scientist verifies the saved evidence
and checks the current agent attachment against the live lock. Background
workers lose workspace creation access when their agent exits. If the
agent was running before this upgrade, exit and reattach it first.

New sessions also remember the local Git directory's device and inode.
Replacing a checkout, even with a copy at the same path, can invalidate
that binding. Verify the replacement and start a new session. For older
sessions without a saved Git directory identity, Scientist uses the saved
experiments or pinned excerpts. If both are empty, verify the checkout and
use **Update session** to save a selection or start a new session.

If checkout times out, run `git worktree list --porcelain` in the research
repository. Wait for any ongoing checkout to finish. Scientist refuses to
reuse a worktree marked `locked initializing` or missing its Git index.
Preserve any edits before manual recovery. Unlocking alone cannot restore
missing files. Scientist leaves partial files and Git locks in place.

For a historical checkout, supply the exact full SHA in a separate session.
Scientist verifies the commit belongs to this experiment and creates a
detached worktree, including when the branch is in use.

```sh
scientist workspace create --session SESSION_ID --experiment 01-neuron-ablation --revision FULL_SHA
```

When preparing a workspace manually, change to the returned JSON `path`.
Automatic launch starts the agent there directly. Commit to an experiment
branch there for Live updates to see changes without a push. A detached
commit leaves the experiment branch unchanged. The primary checkout keeps
its own files, index and branch. Worktrees share Git objects, refs and
repository configuration. Use only trusted local repositories.

Create and inspect read the saved repository binding with Explorer open or
closed. For custom aliases pass the original `--repos PATH` before
`workspace`. Scientist places each newly created worktree at
`${XDG_STATE_HOME:-~/.local/state}/scientist/workspaces/SESSION_ID`. The
folder keeps its original name when another session reuses it. Keep this
path outside research checkouts. Moving it manually breaks the association.
By default, closing a session releases the claim and preserves all files. A later session
requesting the same branch can reuse the checkout in place after the usual
safety checks. Unfinished edits block reuse. Detached snapshots stay separate.
Use `workspace list --audit` to check ownership and eligibility. Scientist never
automatically removes, force-checks out or pushes a workspace.

### Canonical experiment worktrees

Open **Worktrees** in Explorer for an on-demand view of the active repository.
Each experiment has one canonical Git branch, at most one writable linked
checkout, at most one saved claiming session and at most one attached agent.
No agent-specific branches or new registry are created. Use
`scientist --repo @ALIAS workspace branches` for the same inventory in the CLI.

- **Available:** Agent launch can reuse the linked checkout in place.
- **Not created:** Agent launch can prepare a linked checkout.
- **Reserved:** A detached saved session still owns the branch. Attach to that
  session or close it to release the reservation.
- **Agent attached:** The session has an owner; wait for it to exit or explicitly
  detach the owning desktop conversation.
- **Needs review:** A primary checkout, duplicate branch checkout, stale
  reservation, local changes, detected process activity, or other safety conflict
  prevents automatic reuse.

Select **Inspect experiment**, then use the Mac app's **Open in Agent**.
For a reserved session, use **Attach agent…** or **Manage sessions**.
Close a session to release its checkout without deleting files. The **Unused
workspaces** view offers separately confirmed cleanup. Availability is a
preview, not an ownership guarantee; launch rechecks under the Git/session
locks. Reattachment to an existing reserved checkout also checks for detected
local activity. A worktree containing a separately configured repository is
protected against automatic allocation and reattachment. Same-user local
activity checks do not prove an idle unregistered agent has stopped. Register independent agents with `scientist session adopt` before
attempting reuse. Detached historical snapshots remain supported as read-only
evidence, and are not writable experiment branch reservations.

### Workspace cleanup

In **Sessions → Unused workspaces**, review the current repository's
retained worktrees. This scan runs on demand, even with no open sessions.
Check the path, branch and commit, choose **Remove workspace…** and confirm
one folder at a time. **Refresh status** discards old previews. When closing
a detached session you can instead review and remove its managed checkout
in the same step. A failed safety check leaves the session open.

For the CLI, run these commands from the original repository, or put
`--repo @ALIAS` before `workspace`. Explorer can be offline.

```sh
scientist workspace cleanup --dry-run
scientist workspace cleanup --dry-run --session CLOSED_SESSION_ID
scientist workspace cleanup --session CLOSED_SESSION_ID
```

Use the full `session` ID from the preview. A reused directory can still
carry an earlier owner's name. The CLI requires an explicit closed ID for
removal and ignores the ambient session as a target. A dry run reports
the reason in `blocked` for protected entries. Open sessions and primary
checkouts are excluded. Legacy worktrees outside Scientist storage are
excluded by default.
Cleanup protects every repository in the active configuration, including
when the CLI targets a path or the current directory. If Explorer uses a
custom configuration, pass `--repos PATH --repo @ALIAS` before `workspace`.

#### Unclaimed worktrees

To review older linked checkouts (including those created directly with Git),
enable **Include unclaimed worktrees** in **Sessions → Unused workspaces**.
The scan is scoped to the current research repository. Registered session
owners, primary checkouts and unverified folders in Scientist session storage
are protected. Review the branch, commit, absolute path and any blocked reason.
Select individual eligible checkouts or **Select all eligible unclaimed**, then
confirm removal. Batch removal revalidates each checkout and stops at the first
failure, retaining the remaining checkouts.

For the equivalent CLI workflow:

```sh
scientist --repo @ALIAS workspace cleanup --dry-run --include-unclaimed
scientist --repo @ALIAS workspace cleanup --path "/absolute/legacy/worktree" \
  --token PREVIEW_TOKEN --confirm-unused
```

Use the exact path and token returned by the dry run. Scientist checks local
same-user open files and working directories using system `lsof` when available.
Detected activity blocks cleanup. A missing or incomplete scan reports
`unknown`. Even `no_activity_detected` does not prove that a worktree is unused:
idle unregistered Codex/Claude desktop conversations, external processes and
future accesses may not appear. Close or release those agents and editors
before confirming. No session is inferred from chat history. The explicit
confirmation is required for unclaimed checkouts, and the activity, Git and
ownership checks are repeated at removal. No forced removal, automatic file
deletion, branch deletion or background cleanup is performed.

#### Managed workspace safety

After a normal close, Scientist keeps the last managed assignment under
`$XDG_STATE_HOME/scientist/closed-workspaces` (default state home
`~/.local/state`). It contains the closed ID, repository and directory
identities, worktree path and branch or detached commit. Closing deletes
the selection and pins. Removal clears the assignment. Older folders
without this proof are protected, even when their names look like session IDs.

Cleanup rechecks ownership, Git registration, the branch or detached
revision and the working tree before invoking Git's non-forced worktree
removal. Detected local process activity also blocks managed cleanup. A **Clean** badge alone is insufficient. Ignored results,
untracked files (including `.DS_Store`), local edits, unfinished Git
operations and worktree-specific Git references can all block cleanup.
Inspect the reported checkout with `git worktree list --porcelain` and
`git -C PATH status --ignored`. To inspect private references, run
`git -C PATH for-each-ref refs/worktree/ refs/bisect/ refs/rewritten/`.
Finish any Git operation first. Preserve any wanted commits on a
branch and move valuable local results to safety before refreshing.
Stop independent editors and jobs writing to the folder first. Scientist's
locks coordinate its own sessions only. Cleanup leaves branches and runs
intact and never stops a remote worker or releases a rented GPU.

#### Reuse existing worktrees

Keep the directories from your previous workflow. A single command chooses
the workspace for an explicitly requested branch. There is no migration step.
In a fresh agent launched from Explorer, try the following.

```sh
"$SCIENTIST_CLI" workspace list --audit
"$SCIENTIST_CLI" workspace create --experiment 01-neuron-ablation
"$SCIENTIST_CLI" workspace inspect
```

| Situation | Result |
|---|---|
| Eligible linked checkout already exists | `storage: "existing"`, `created: false`, with its original path |
| Eligible checkout in session storage belongs to a closed session | `storage: "session"`, `created: false`, with its original path and new owner |
| Experiment branch has no checkout | `storage: "session"`, `created: true`, with a new path |
| Primary checkout, protected workspace, conflicting session or unsafe local changes | The command stops and reports the conflict |
| Explicit `--revision FULL_SHA` | A detached snapshot in session storage |

The optional audit screens candidates without claiming them. It reports
`reuse.blocked` and file counts for checked candidates. Plain `list` skips
file scans. Browsing alone never claims a worktree.
For a first claim, loose `.DS_Store` and `.pyc` files can stay in place.
Tracked edits, other untracked or ignored entries (including entire ignored
directories), active Git operations and locked worktrees require review.
Check for independent editors or agents before writing. Scientist coordinates
sessions sharing a local state directory. It cannot prevent direct Git edits.

Both `workspace create` and automatic launch record the path, branch and
directory identity in `workspace.json` beside the session's `context.json`
before returning the checkout. Detached snapshots also record the exact
commit. If an older workspace has no saved target and differs from the
selection, verify it with `workspace inspect`, then confirm the intended
branch with `workspace create --experiment ID` or add `--revision FULL_SHA`
for a snapshot. Use matching, updated versions of the CLI and Explorer for
workspace operations and closing sessions. If a saved session is unreadable,
Scientist stops existing checkout claims and audits until ownership can be
verified. The Explorer still lists healthy sessions.

Scientist blocks launches into duplicate experiment checkouts and retains
branch reservations even when a claimed directory is manually moved or switched.
Independent writers can still change files during or after a check; the locks
coordinate Scientist sessions, not arbitrary Git or desktop processes.

The claim survives agent exit and Explorer restart, so reattaching can resume
unfinished work. Closing the session releases that claim and leaves all files
in place. A new session checks the checkout again before claiming it. A
missing, moved or switched checkout is reported instead of silently selecting
another branch. If your session already has a detached snapshot, use a fresh
session to work on the branch and keep the snapshot intact.

#### Attach an agent to a saved session

**Open in Agent** creates a new session and claims it for the launched CLI.
To reuse an existing session in the Mac app, exit its current agent, choose
**Agent → Attach to Session…**, then **Attach agent…** beside the session. Check the
saved title, revision and checkout in the confirmation sheet, then choose
**Codex** or **Claude Code**. This opens a fresh conversation with the saved
evidence. Choose **Update session** first if you want to include unsaved edits.
Use **Refresh status** after Terminal starts.

In a web browser, **Attach agent…** shows the commands to run from the original
research checkout root. For a custom repository list, select **Use a custom
--repos file** and replace the placeholder with the absolute path to the same
TOML file used to start Explorer.

Both the Mac launcher and browser commands include `--expect-revision N`.
If the saved selection changes before launch, refresh Sessions and confirm
the new revision. To attach to the latest saved selection from Terminal,
omit the flag. These commands also work with Explorer closed.

```sh
scientist session attach SESSION_ID --agent codex
scientist session attach SESSION_ID --agent claude
```

Scientist verifies the checkout, alias and saved evidence before launching the
chosen CLI in the foreground. For a custom repository list, launch with
`scientist --repos lab.toml session attach SESSION_ID --agent codex`.
The agent inherits the absolute file path in `SCIENTIST_REPOS`. Its Scientist
commands use that file across directory changes. An explicit `--repos` takes
precedence. If the file disappears or the session alias changes checkout,
alias lookups fail so you can restore the original mapping.

A direct terminal attachment uses the agent's normal settings. The automatic
briefing and bundled skill options apply to launches from the Mac app.

Open **Sessions** or run `scientist session list` to refresh the status.
**Codex attached** or **Claude attached** means the agent or its adoption
helper holds the local session lock. **Detached** means another agent can claim it.
If ownership is unknown,
check access to the session directory before retrying.
You can browse evidence and update the selection while an agent is attached.
A second managed launch and `scientist session close SESSION_ID` are blocked
until the owner exits. Closing a detached session deletes its saved context.

The lock belongs to the process on this machine. It survives Explorer restarts
and releases on process exit, including crashes. A background job cannot keep
it alive. If closing Terminal leaves the agent running, the lock remains held.
Use the foreground Codex or Claude CLI directly. Wrappers that close inherited
file descriptors or daemonize may release the lock early.

For read-only integrations, `scientist session attach SESSION_ID` without
`--agent` still returns the context and an `environment` object for a detached
session. Exporting `SCIENTIST_SESSION` only selects context. It does not track
independent processes or reserve ownership. A managed agent cannot switch
session IDs with `--session`. These checks coordinate local clients on a
trusted machine. They leave direct Git access unchanged.

Keep Explorer running for `session create`, listing, plain attachment and closure.
Use `--port N` for a custom server.
Graph, run and editing commands still require the correct working directory
or `--repo`.

**Named sessions survive quitting Explorer.** Run `scientist context` or
`scientist selection` with the session ID or exported variable on the same
machine, even with the app closed. These reads use local storage by default.
An explicit `--port` queries Explorer first and falls back to disk only if the
connection is refused. The shared selection still requires a running server.
For offline reads the saved alias must resolve to its original checkout.
If you started Explorer with a custom configuration, use that same file for
named reads, for example `scientist --repos lab.toml context --session SESSION_ID`.
A renamed, removed or reassigned alias requires restoring the original mapping
or choosing a new session.

Scientist saves one private `context.json` per session under
`${XDG_STATE_HOME:-~/.local/state}/scientist/sessions/SESSION_ID/`.
The file stores the repository path and alias, name, revision, focus, commit
pins and evidence coordinates. Scientist reads the contents from Git on demand.
Explorer lists sessions whose alias and resolved path still match its current
configuration. Sessions remain saved until explicitly closed. A saved session
does not indicate that an agent is running. The limit
is 64 sessions visible to the server. Sessions from older, memory-only versions
cannot be recovered after shutdown. Missing sessions and invalid
research pins fail explicitly. Session IDs route requests between local
clients. Other local processes can list and access them. Keep the Explorer
on loopback on a trusted single-user machine.

### Live updates and agent selection

Outside named sessions, select experiments in a focused Explorer tab. In another
terminal on the same machine run `scientist selection` (or
`scientist selection --port 9000` for a custom port). This reads the last
selection published by a focused tab in independent exploration,
even after switching to your terminal.
The JSON includes the repository, alias (null for standalone), UTC update
time and experiments with full commit IDs. No model is called.

- One snapshot is held in server memory. Focusing another tab replaces it.
  Clearing the graph selection empties `experiments` and keeps comparison
  pins. Closing a tab leaves its last
  snapshot available. Restarting the server clears it. Refocus a tab to resync.
- The CLI contacts 127.0.0.1 directly. A separate cloud session needs a pasted
  link or **••• → Copy research context**. Keep the server on loopback. Other local
  processes can read or replace the snapshot. Verify the target before acting.
- Live updates check `GET /api/heads` after 5 seconds. When idle, the next
  checks wait 10, 30, then 60 seconds after each response. A change made
  elsewhere can therefore take about a minute to appear in an idle tab.
  Focus, pointer, keyboard and wheel input restore the short interval.
  Returning to a hidden tab checks immediately. **Refresh** still works
  when live updates are off.
- Tip changes, additions and deletions reload the graph while preserving
  existing pins and filters. Polling stops during full refreshes and while
  reading a file. Selection sharing remains independent of polling.
- The Explorer automatically reuses validated experiments when refreshing the
  graph. It reads current Git refs on every graph request. A broken update
  returns an error and the UI marks a retained view stale. Correct the branch
  and refresh to recover. No database or cache files are created.
- The UI posts IDs, commits and optional evidence coordinates to
  `POST /api/selection` on focus or selection
  changes. `GET /api/selection` verifies the snapshot against Git before
  returning it. Removed or invalid revisions fail instead of falling back to
  HEAD. No files, Git refs or experiment records are written.

#### Ask about highlighted text or code

Open a committed file in the reader or quick preview. Highlight a passage or
some code with the mouse or keyboard. **Agent context** shows the experiment,
path and source lines. Switch to your local coding agent and ask it to explain
the selection. The agent can run `scientist selection` without clipboard
access, even when **Live updates** is off.

- The JSON keeps the existing `experiments` list and adds one optional
  `excerpt` with `id`, full `commit`, `path`, `type` (`text`), `start`, `end`,
  `start_line`, `end_line` and `content`. Line numbers are one-based and inclusive.
  Offsets count UTF-16 units from zero with an exclusive end.
- Only coordinates are shared. The server reads the exact committed source
  on demand, including intervening Markdown syntax. If a rendered selection
  is ambiguous, switch to **Source** in the reader. Use **Source** for
  a custom text range within a structured result.
- Select at most 16,384 UTF-16 units. Credential-like filenames are blocked.
  Other processes on your machine can read the snapshot. Avoid selecting
  sensitive passages, and clear the excerpt before closing the browser tab.
- Choose **×** on **Agent context** to clear just the passage. Changing files,
  revisions or reader views also clears it. Switching focus to the terminal
  keeps it available. A new highlight replaces the previous one.

#### Ask about a result

Click one result, then switch to your local coding agent and ask a question
such as “Why is this loss so high?” The agent reads `scientist selection`.
**Agent context** shows the chosen target. A new selection replaces the
active result and keeps any comparison pins.
Choose **×** to clear the result while keeping the experiment selected.

| Viewer | What to select | What the agent receives in `excerpt` |
| --- | --- | --- |
| CSV or TSV | Click a row, or focus its row number and press Enter. | `row` with original `record`, `header`, ordered `columns` and `values`, and inclusive source lines. |
| JSON | Choose a scalar in **Tree** or click a populated cell in **Table**. | `json` with an escaped JSON `pointer` and `content` containing a JSON literal. Numeric precision and trailing zeros are preserved. |
| Image or linked figure | Click a raster in the reader, image quick preview, Markdown document or notebook. Dragging a zoomed image pans it. | `image` with the committed image path, MIME type, byte size and SHA-256. |
| Saved notebook plot | Click the PNG or JPEG output, including in the zoom view. | `plot` with notebook path, zero-based `cell` and `output`, MIME type, byte size and SHA-256 of the decoded image. |

Every excerpt identifies its experiment and full commit. Images are references.
The CLI never embeds the image bytes. The reader displays one-based notebook
positions. The CLI uses zero-based indices into the saved arrays, including
Markdown cells and non-image outputs. It never runs notebook code.

CSV and TSV record numbers start at one, count the header when enabled,
and skip empty records. Sorting and filtering preserve the original record.
For example, displayed row 1 with a header is record 2. With **First row is
header** unchecked, `columns` is null. Changing header mode or hiding the
selected row clears the selection. JSON pointers use `~1` for a slash and
`~0` for a tilde. The empty pointer selects a scalar at the document root.

The server resolves coordinates on demand from the pinned revision. Duplicate
JSON keys, unsupported image types, invalid coordinates and oversized results
produce an error when read. Row and JSON payloads are limited to 16 KiB.
For larger values, select a smaller passage in **Source**.

#### Compare evidence across experiments

1. Select a passage, row, JSON value, image or saved plot. Once the Explorer
   shares it, choose **Pin for comparison** in **Agent context**.
2. Navigate to another experiment or revision and pin a second item. You can
   keep up to eight distinct items, including two revisions of the same file.
3. Ask your local agent a question such as “Compare the pinned loss values.
   Were they measured on the same split?” The agent runs `scientist selection`
   once to read the whole set. The Explorer does no analysis itself.

**Pinned for comparison** shows the items in the order you added them.
Choose an item to open its file at the original commit. Text pins jump to
the starting source line. Use **×** on a pin to remove it or **Clear pins**
to remove the set. Clearing the active excerpt or graph selection keeps
the comparison pins.

To add or remove pins in a named session, choose **Update session** after editing.
In independent exploration, pins live in this tab until reload or a
repository switch. Clear both
the pins and the active selection before closing the tab if you want to
remove them from the server's last snapshot.

The JSON adds `pinned_excerpts` only when there are pins. Each item has
the same fields as an `excerpt`, with its own experiment ID and full commit.
The graph's `experiments` list can be empty. The active `excerpt` can also
appear among the pins. If a pin can no longer be read, the command fails
and identifies the pin. Remove or replace it before retrying.

### Share evidence with a link

An agent can generate a link to a specific experiment, file or source line.
Use the repository alias and full SHA from the research context. For example,
replace `FULL_SHA` with the selected revision and `lab` with the local alias.

```sh
scientist --repo @lab link 01-neuron-ablation --revision FULL_SHA --file experiment.md --line 12
```

Open the link when you want to inspect the result. Generating it leaves
your dashboard unchanged. For a standalone repository, use its local path
instead of an alias. The earlier `scientist explorer` navigation commands
and Follow Agent controls have been removed.

## Explore scientific relationships

Right-click an experiment or open **Select** above the graph after clicking a node.
Choose parents, children, ancestors, descendants, siblings (any shared parent),
or frontier (reachable descendants with no children). Each action replaces
the selection and includes the starting experiment. Counts include that
experiment. Select the entire graph, invert the selection, or clear it from
the same menu.

The graph follows scientific relationships in the current branch manifests.
Selected experiments retain their chosen revisions when still included.
New selections start at HEAD. Use **••• → Copy research context** to copy the
selected revisions and their recorded parent pins. Search matches remain
visible alongside the selection.

Use **−** to collapse a branch and **+** to reopen it. The number beside
**+** counts hidden descendants, excluding shared experiments still visible
through another branch. **Collapse all** leaves only roots. **Expand all**
restores every branch. The browser remembers folds by GitHub origin or,
for local repositories, by repository name.

Search temporarily opens paths to matches. **Fit selected** opens paths
to hidden selections and frames the selected experiments. Collapsing keeps
selections and pins intact, including for context copying and traversal.
Click the minimap to recenter, drag to pan, or scroll over it to zoom.

### Track progress and filter experiments

Click a status count to filter the graph. Click it again to clear that status.
**Filters** combines a tag, incoming relationship, branch (the chosen experiment
and its scientific descendants), and inclusive local dates of the latest
commit with the search box. Totals always cover all current branch heads.
Matching experiments temporarily appear inside collapsed branches. Selection
and copied context remain independent of these filters. The inspector shows
metadata from the chosen revision.

Both metadata fields are optional. Existing experiments without a status
appear as **Unspecified**. Set `proposed`, `in_progress`, `completed`,
`inconclusive`, `failed`, or `abandoned` in `experiment.json`. Use
`failed` for an execution or methodology failure. A completed experiment
with a negative result can still be `completed`. Tags are case-sensitive,
trimmed strings of 1–64 characters. The explorer reads committed values.
It never infers progress from files or live runs.

For new experiments, `create`, `extend` and `merge` accept
`--status proposed --tag pilot --tag compression`. Split specifications
accept the same JSON fields. Children start with their own metadata.
Update older Scientist installations before using these new fields because
older manifest validators reject unknown keys.

## Execute an experiment with rex

Install the optional [Remote Experiment Runner](https://github.com/novastar53/remote-experiment-runner)
to execute a committed experiment locally or on an SSH worker.

```bash
uv tool install 'remote-experiment-runner @ git+https://github.com/novastar53/remote-experiment-runner.git@8f2d16ee3016d424cc691642f61b9ced82a0a551'
scientist --repo . run baseline --revision "$revision" --requirements
scientist --repo . run baseline --revision "$revision" --match --host local
scientist --repo . run baseline --revision "$revision" --host local --run-id cpu-001 --dry-run
```

Store the GPU count, accepted GPU models, minimum free VRAM per GPU, logical
CPUs, available RAM and disk in `[resources]` in the experiment's `remote.toml`.
The pinned rex 0.2.0 build above supports [offline requirements and worker
checks](docs/rex.md#choose-a-worker). No hardware is rented by these commands.

See [Running experiments with rex](docs/rex.md) for configuration, launch,
verified snapshots and a disposable CPU walkthrough.

### Run on existing capacity or Runpod

[Plan a Runpod experiment](docs/runpod.md) with the same committed
`remote.toml` and rex 0.2.0. Try authorized SSH aliases in order, then
quote matching Secure Cloud GPUs if you supplied a controller policy.

```bash
scientist --repo . runpod plan baseline --run-id study-001 --revision "$revision" \
  --worker lab-gpu --policy ~/.config/scientist/runpod.toml
```

Planning never rents hardware. Review the quote, stop time and exact rex
dry run before approving a start. Collect the verified final snapshot
and explicitly release the Pod. Stopped volumes can still incur charges.

After a session ends unexpectedly, run `scientist runpod orphans` on the
controller to [check for unreleased Pods](docs/runpod.md#check-for-unreleased-pods).
It flags running Pods with finished jobs, missed stops and retained storage.
Use `--check` to signal findings with exit code 2. The command never stops
or deletes a Pod.

For a [profile sweep](docs/runpod.md#sweep-several-profiles), use
`scientist sweep plan` with one pinned experiment, multiple profiles, a
parallelism limit and a shared Runpod quote budget. Review the combined
plan before launching. Use `scientist runpod costs` for local estimates and
last known charges by run, experiment, repository and project.

### Monitor runs in the Explorer

Start the Explorer on the rex controller with `scientist serve --monitor-runs`
or `scientist --repo PATH serve --monitor-runs`. Monitoring is off by default.
Keep the server on loopback. Opening either run view can contact SSH workers
registered for the selected repository.

- Click **Runs** in the header for the repository dashboard. Active jobs
  appear first. Search by run ID, experiment ID, worker or commit prefix and
  combine filters for experiment, worker and state. Click a
  source commit to inspect the exact revision used by the run. **Copy command**
  copies `rex stream RUN_ID` for use in a terminal on the controller.
- Click **Progress** beside one run to see training curves and current GPU
  utilization and memory. [Emit numeric metrics](docs/runpod.md#show-live-progress)
  to `$REX_ARTIFACTS/metrics.jsonl` with rex 0.2.0. Sampling pauses in hidden
  tabs and stops when the panel closes or the job finishes.
- Choose **Costs** for the active repository's Runpod estimates, reported
  charges and billing coverage. [Sync charges](docs/runpod.md#track-runpod-costs)
  on the controller, then click **Reload costs**. The browser reads local records.
- Close the dashboard to see running (▶) and failed (×) counts on graph nodes.
  These reflect the last dashboard snapshot of discovered runs across **all commits**.
  Reopen **Runs** to update them. Execution state is separate from scientific status.
- For one experiment, open **Runs · rex** in its inspector. It lists newest starts
  first. Use **This revision only** to filter to the selected commit.

Both views show 20 runs per page and share an in-memory cache per checkout.
Filtering, searching and changing pages work on discovered rows without
contacting workers. The registry has no start dates, so the first page may
change as runs are discovered. Counts and search results are partial until
discovery finishes. **Check next batch** advances discovery immediately.
**Refresh runs** also rechecks the visible page, including finished runs.

While a run view is open and visible, it checks again 30 seconds after each
response. Closing it stops polling. An in-flight check may finish. Each check
reads the local registry and verifies up to 20 unseen records alongside due
active jobs and requested rechecks, with at most 40 inspections total.
Completed, failed and interrupted runs stay cached until eviction, a manual
recheck, a registration change or a server restart. Source pins are revalidated
in Git when a branch tip changes. The server retains up to 10,000 registrations
in total across at most four checkouts. It evicts the least recently used
checkout as a unit. Reopening an evicted checkout restarts discovery in
batches. Registrations beyond the per-checkout limit of 10,000 still count
as overflow. Eviction never changes a worker, a run or its results.

Unreachable workers are retried after one minute, doubling up to 15 minutes.
Unverified records are counted separately from failures. A failed refresh
marks the previous snapshot stale. Slow workers may delay discovery and
leave individual active rows stale.

Use a supported rex build on PATH or set `SCIENTIST_REX`. The server permits one run listing
at a time. It checks matching Git `origin` records with up to four
concurrent inspections, eight seconds per list or inspect call and a shared
30-second rex budget. Listing uses version, list and inspect.
A selected progress panel has a separate limit of one sample at a time and
also uses a rex pull dry run and a read-only local or SSH probe.
Logs, diagnostics, artifact downloads and job controls stay outside the UI.
The `scientist runs` CLI continues to query rex directly.

## The Git convention

- Experiment branches live at `refs/heads/experiments/<id>`; an ID matches
  `^[a-z0-9][a-z0-9-]{0,63}$` and equals the manifest `id` and the branch
  suffix. Only local branches in this namespace are discovered.
- `experiment.json` (repository root, regular file, ≤ 256 KiB, strict UTF-8
  JSON, unknown fields rejected):

```json
{
  "id": "joint-study",
  "title": "Joint noise and learning-rate investigation",
  "status": "proposed",
  "tags": ["noise", "learning-rate"],
  "description": "Evaluate whether the two factors interact.",
  "parents": [
    {"id": "double-q", "commit": "<full commit object ID>", "relationship": "combines"},
    {"id": "gaussian", "commit": "<full commit object ID>", "relationship": "combines"}
  ]
}
```

- `relationship` is a closed vocabulary: `extends`, `split_from`, `combines`,
  `replicates`, `validates` (a deliberate deviation from the spec's open
  vocabulary — see `docs/decisions.md`).
- Scientific lineage comes **only** from manifests; a pinned parent commit
  must exist, carry a manifest identifying the parent, and be reachable from
  the parent's current tip. Git ancestry between parent and child is *not*
  required — independent validation is legitimate.
- Experiment branches normally advance by commits and fast-forwards. Do not
  force-push or rewrite history. Renaming, reparenting, or deleting an
  experiment is exceptional researcher-authorized maintenance: update every
  affected manifest and pinned child reference atomically, then validate the
  complete graph with `scientist graph`.
- The tool itself permits ordinary repository layouts for code, notebooks,
  results, and notes. When a coding agent works under this repository's
  [`AGENTS.md`](AGENTS.md), that file defines the research workflow,
  including how to preserve shared code and attribute evidence inherited
  from a scientific parent.

## Experiment documentation

The agent workflow gives each new experiment its own research record:

| File | Purpose |
| --- | --- |
| `experiment.json` | Strict identity and pinned scientific lineage |
| `experiment.md` | Formal scientific journal, using the template below |
| `blog.md` | Accessible explanation of the study's intuition, evidence, and limitations |
| `references.md` | Bibliography and literature map with stable labels such as `R1` |

Retain the experiment's own result artifacts once it runs and commit suitable
evidence. `papers/` can hold lawful local PDFs when useful. Scientist validates
only the manifest, so existing branches can retain their established files
and layouts.

```markdown
---
id: exp-<identifier>
title: <concise study title>
created: YYYY-MM-DD
status: planned | running | completed
tags: [<relevant-topic>, <relevant-method>]
---

# 1. Motivation

Why is this experiment worth conducting? What previous observation or
theoretical result motivates it?

# 2. Research question

What specific question are we trying to answer?

# 3. Hypothesis

What do we expect to observe, and why?

# 4. Experimental design

- Environment and algorithms
- Independent variables
- Dependent variables
- Controlled variables
- Evaluation methodology

# 5. Results

Quantitative results, tables, plots and links to raw data.

# 6. Analysis

Explanation of observed behaviour, unexpected findings, comparisons with
theoretical predictions and alternative explanations.

# 7. Conclusion

What did we learn? Was the hypothesis supported? What remains uncertain?

# 8. Limitations

Potential confounding factors, methodological weaknesses and limits to
generalizability.

# 9. Follow-up experiments

New research questions arising from the results.

# 10. References

Link material sources by their stable labels in `references.md` and record
relevant previous experiments with their source pins.
```

Create the documents with the experiment and mark evidence as pending before
a run. For a child, write its own journal and blog, remove inherited parent
results from the child, and retain relevant references with attribution.
After an authorized run, link suitable evidence and record the run's original
source commit. See [agent documentation and templates](AGENTS.md#document-each-new-experiment).

## CLI

```
scientist --repo PATH graph                                # print the graph as JSON
scientist --repo PATH create ID --title T --base REF       # root experiment
scientist --repo PATH extend PARENT ID --title T [--parent-commit OID]
scientist --repo PATH split PARENT --specs children.json [--parent-commit OID]
scientist --repo PATH merge P1 P2 ... --id ID --title T --base-parent P1
scientist --repo PATH serve [--host 127.0.0.1] [--port 8000]
          [--monitor-runs]
```

- Use [`--workspace`](#new-experiments-with-worktrees) on any of the four
  creation commands to prepare one session and worktree per new branch.
- `--base` accepts a full commit ID or a local ref, resolved once.
- `split` takes a JSON array of `{"id", "title", "description"}` objects and
  publishes all children in a single transaction (a collision aborts the
  whole split).
- `merge` creates a **scientific** combination only: the child inherits the
  `--base-parent` tree unchanged and records `combines` edges to every parent
  at its captured tip. It does **not** merge code — do that afterwards with
  ordinary Git inside the child's worktree, keeping the child's manifest.
- The CLI's `create` / `extend` / `split` / `merge` mutations never change an
  existing experiment: they create new branches with a fresh initial commit
  (whose Git parent is the chosen base). Researcher-authorized structural
  maintenance, such as a rename, uses ordinary Git as described above.

## Explorer HTTP API

`GET /api/repositories` returns configured aliases in order, or an empty list
in single-repository mode. Supply `?repo=<alias>` to scope graph, experiment,
file and image requests. Omitting it uses the first repository.
Unknown or repeated aliases return 404.

| Endpoint | Response |
| --- | --- |
| `GET /api/explorer/sessions` | saved sessions with current managed agent ownership |
| `POST /api/explorer/sessions` | create a session for one configured repository |
| `POST /api/explorer/sessions/rename?session=ID` | rename with `name` and `expected_update` from the list's `updated_at` value |
| `POST /api/explorer/sessions/close?session=ID` | close and keep files by default. To remove a verified managed worktree too, send both `expected_update` and the close preview's `cleanup_token` (the returned `token` value) |
| `GET /api/explorer/workspaces/branches` | current repository experiment-to-worktree inventory and reservation status |
| `GET /api/explorer/workspaces/cleanup` | preview unused managed worktrees in the selected repository. Add `?include_unclaimed=true` to include unclaimed linked checkouts, or `?session=ID` to preview closing a detached session instead |
| `POST /api/explorer/workspaces/cleanup` | remove one verified unused managed worktree using `session` and `token`, or one unclaimed checkout using its exact preview `path`, `token` and `confirm_unused: true` |
| `GET /api/explorer/context?session=ID` | research selection with evidence resolved against Git |
| `GET /api/explorer/research?session=ID` | restore selection coordinates and revision |
| `POST /api/explorer/research?session=ID&revision=N` | validate and save an explicit update, with HTTP 409 on a stale edit |
| `GET /api/experiments/{id}/runs` | opt-in verified history, requires `X-Scientist-Monitor: 1` |
| `GET /api/audit` | on-demand health findings, coverage and pinned revisions. Optional `inactive_days` (1–3650, default 30). `include_runs=true` requires enabled monitoring and `X-Scientist-Monitor: 1`. |
| `POST /api/timeline` | read-only JSON query with optional `experiments`, `activity`, `start`, `end`, `limit` (1–50) and `cursor`. Use `next_cursor` to continue the same query. |
| `GET /api/literature` | committed source groups, relationship classifications and audit findings |
| `GET /api/experiments/{id}/file/pdf?path=...&commit=...` | download a regular committed PDF at a full source SHA |
| `GET /api/graph` | full `ExperimentGraph` (nodes, manifests, edges) |
| `GET /api/experiments/{id}` | one experiment at its current head |
| `GET /api/experiments/{id}/files?commit=...` | `{commit, files}` at the pinned revision |
| `GET /api/experiments/{id}/file?path=...&commit=...` | exact text content (`TextFile`), with optional `reader=true` for larger structured results |
| `GET /api/experiments/{id}/file/raw?path=...&commit=...` | inline raster image bytes (PNG/JPEG/GIF/WebP only; SVG never served) |

Errors share one envelope: `{"error": {"code", "message"}}` with statuses
404 / 400 / 409 / 413 / 415 / 503 / 500. All responses are `Cache-Control:
no-store`. There are no mutation endpoints; the repository allowlist is fixed at
server startup and the server binds to loopback by default.

File inspection reads committed blobs only. Text must be strict UTF-8 and is
never truncated. The default limit is 256 KiB. The full reader and file-link
validation allow 4 MiB for CSV, TSV, JSON and IPYNB. Listings cap at 10,000
entries. Symlinks and submodules are listed but never followed.

## Development

```bash
uv run pytest -q               # backend tests (real temporary Git repos)
uv run ruff check .            # lint
uv run ruff format --check .   # format

cd frontend
npm run dev                    # vite dev server (proxies /api to :8000)
npm test                       # vitest: layout, selection/revision state, session sharing and sanitization
npm run typecheck              # tsc
npm run build                  # emits frontend/dist, served by FastAPI
```

### Git read performance

From the repository root, run the [Git read benchmark](benchmarks/git_reads/README.md)
with `uv run python benchmarks/git_reads/benchmark.py`. It builds a temporary
repository and reports timing, Git process counts, peak Python allocations
and result digests. It never needs your research data.

Add `--incremental` to compare warm Explorer refreshes, a new leaf commit
and a parent advancing against full rebuilds of the same Git snapshots.

Graph and history reads check object types, file modes and sizes before
batching manifest contents. The Explorer keeps the latest validated graph
for up to four recently used repositories under a shared 4 MiB metadata
budget. The budget uses serialized sizes as an estimate. Actual Python
memory use varies. Restarting the server clears these snapshots.

Changed and new tips get fresh manifests. Removing a branch removes its
node. A parent moving triggers fresh reachability checks for its historical
pins. Updated graphs still undergo full structural validation. Shallow
repositories, Git replacements and grafts bypass reuse. The standalone
CLI and ordinary library calls keep their original uncached behavior.

### Idle memory and long sessions

Graph snapshots and run summaries have separate server-wide budgets.
Health findings retain at most 256 revisions and the timeline retains one
history walk. The Explorer expires each cache entry after 30 minutes without
use. Cleanup happens on the next access to that cache or the next graph or
branch check. A completely idle server keeps its bounded entries until
activity resumes. There is no background cleanup timer. Saved selections,
pinned evidence and Git data are independent of these caches.

Measure a long session using temporary repositories from the project root.

```sh
uv run python benchmarks/git_reads/session.py --repos 6 --nodes 50 --rounds 10
```

Each round switches through all repositories, reads graphs and dates, lists
files and opens a pinned 128 KiB preview. The report includes peak and
retained Python allocations per round after a warmup. Use
`--max-growth-kib 256` to fail if the last round exceeds warmup by more than
256 KiB. Adjust the threshold for your environment. A separate synthetic
comparison uses 3,000 registrations per checkout by default
(`--registrations`) and contacts no workers. These measurements use
`tracemalloc` and exclude browser memory, child processes and native allocations.

### Explorer startup

Selecting a graph node uses its existing metadata. Expanding **Commit history**
or **Files** loads just that list. Collapsing either section cancels pending
requests and releases its contents. Reopening requests a fresh list.
Full experiment links validate the pinned manifest directly. Short commit
prefixes still require history to check uniqueness. File links and search hits
open the requested file directly.

The browser loads the reader and dashboards on first use.
Plain source needs no Markdown renderer. Structured results load their
parsers separately, and only a notebook opens the notebook viewer.
Loaded modules stay available in that tab. After a server upgrade, reload
an older tab if a requested module is no longer available.

Measure the initial JavaScript and CSS from the repository root with:

```sh
(cd frontend && npm run build -- --manifest)
node benchmarks/explorer/entry.mjs
```

The script follows static imports in the Vite manifest and counts each asset
once. Pass a second build's dist directory as its argument for comparison.
It reports raw bytes and per-file gzip estimates. These exclude dynamic
imports, fonts, HTML and API responses. Use the browser network panel to
check the actual transfers. Bundle sizes do not measure elapsed time or RAM.

### Real-browser benchmark

From the project root, with Chrome or Chromium installed and the usual
frontend dependencies restored (`cd frontend && npm ci` in a subshell), run

```sh
uv run --with playwright python -m benchmarks.explorer.browser
```

This opens a temporary browser profile and drives a production build of the
Explorer against a disposable Git repository on loopback. Keep the window
visible and let it run unattended. It checks 500 experiments, spends 30 seconds
idle, pans and zooms the overview, searches for siblings, switches between them and opens their
committed Markdown journals. No real repositories, credentials, models or
remote workers are needed. Playwright is only used by this command.

The interactive report opens in your default browser. Use the metric buttons
and sample slider to inspect individual measurements. The report and raw JSON
are written to `benchmarks/explorer/reports/` and replaced on the next run.
Use `--output PATH` to keep separate runs.

| Option | Behavior |
| --- | --- |
| `--nodes 100`, `500`, `1000` or `5000` | Change fixture size. Large Git fixtures take longer to prepare. |
| `--minutes 30` | Repeat the reader and selection cycle for 30 minutes after warmup to check retained heap growth. |
| `--smoke --headless` | Short run with 100 experiments by default, six idle seconds and two reader cycles. CI sets `--nodes 500` to exercise viewport culling. |
| `--chrome PATH` | Specify a Chrome or Chromium executable if automatic discovery fails. |

Startup includes browser navigation through a stable rendered graph. Selection
uses click-to-frame latency. Pan and zoom sample animation frames during actual
mouse gestures. Idle CPU includes Chromium processes present at both samples
and excludes the server. Heap samples use V8 after forced collection. Short
runs cannot establish 30-minute growth. Compare reports on the same machine,
browser version and display mode. CI checks the interactions and offline
report, uploads `explorer-browser-report` and leaves timing targets advisory.

### Graph rendering and benchmark

Below 35% zoom, experiment cards show the ID and branch controls. Selected
cards and search matches keep full details. Zoom in to restore all details.
With at least 250 experiments visible after branch collapse, the Experiments
view mounts only cards and edges in the viewport. The minimap still covers
the whole projection. Use **Fit selected** or search to reach offscreen cards.
Literature and Combined keep their full citation paths mounted.

The Explorer reuses the last layout while the ordered experiment IDs and
edge endpoints stay the same. Moving a single selection updates the two
affected cards. A long sequence of extensions uses an iterative layout.

To measure the graph in your browser, run the following from the repository
root after installing the usual frontend dependencies.

```sh
cd frontend
node benchmarks/graph.mjs
```

Open [the benchmark](http://127.0.0.1:4174/benchmarks/graph.html) in a
foreground tab. Choose 100, 500, 1,000 or 5,000 synthetic experiments and
click **Run benchmark**. The temporary production build uses the real graph
and minimap without reading a repository or changing the Explorer build.
For comparisons, reload between runs and use the same browser and machine.

- Startup runs from mounting the graph to a stable overview. The initial
  and focused counts include experiment cards only. At minimum zoom the
  overview may show part of a large graph.
- Selection measures time to the first animation frame showing each of
  nine alternating selections in the DOM. Navigation includes the 220 ms
  fit animation and two stable frames, excluding agent and network time.
- Moving frame intervals sample three animated pan and zoom transitions.
  Lower intervals are smoother. These samples do not measure GPU paint time.
- Heap is a single approximate browser reading in MiB when supported.
  A missing reading is reported as `null`. It excludes native and GPU memory.

### Manual browser smoke test

1. Create a demo repository, run `scientist create baseline`, two `extend`s
   from `baseline`, and a `merge` of the two children — a diamond.
2. `scientist serve`, open `http://127.0.0.1:8000`.
3. Expected (verified against a built checkout during development): the
   diamond renders as four selectable nodes with four directed labeled
   edges; selecting `joint-study` shows two `combines` parents; clicking a
   parent opens it at the pinned commit with an orange "historical
   revision" banner; **Return to HEAD** restores the current view. Expand
   **Files** and check that the list matches `git ls-tree -r` of that commit; text files preview
   verbatim; clicking **Refresh** after `scientist extend ... newcomer`
   shows the new node without a server restart; a repository with no
   experiments shows the empty state; a malformed `experiments/*` branch
   shows the invalid-graph error with the branch name and reason.

## Working with a coding agent

Start with `scientist --repo PATH graph`, choose the traversal that answers the
research question, and read scientific parents at their pinned commits. Read
relevant primary papers before designing a reproduction or extension. Check
whether follow-ups have already been investigated elsewhere in the graph.

Use [the full agent workflow](AGENTS.md) or adapt the
[portable instructions template](docs/AGENTS.example.md). The
[Double DQN worked example](examples/literature-double-dqn.md) shows how to
trace a baseline, map a primary paper to a proposed study, and select a pinned
parent. The [optional rex workflow](docs/rex.md) runs reviewed source commits
on authorized workers.

## Limitations

- Local, single-user, startup-configured repositories; loopback by
  default. Not a hardened multi-tenant service.
- The split/merge ref transaction protects cooperating local writers, not
  arbitrary concurrent destructive Git operations, and it is not a
  distributed transaction. Complete local histories are assumed.
- The Explorer reads committed Git blobs. It does not fetch LFS/DVC payloads
  or display uncommitted results. Notebook output is a saved snapshot.
- The library reports invalid repository state; it never repairs or mutates
  your research data to "fix" it.
