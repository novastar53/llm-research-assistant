# Design decisions

Records deliberate deviations from, or interpretations of,
`llm_scientist_mvp_spec.md`. Each entry states the contract, the decision,
and why.

## 2026-11-24 — `parents[].relationship` is a closed, required enum

**Spec contract:** open vocabulary, optional field defaulting to
`derived_from`, max 100 characters; suggested values `extends`,
`split_from`, `combines`, `replicates`, `validates`.

**Decision:** `Relationship` is a closed `StrEnum` with exactly the five
suggested values, and the field is **required** in manifests (no default).

**Why:** Open vocabulary invites case/whitespace/synonym drift
(`Extends`, `based_on`, `derived_from`), which makes the value useless for
display and querying. The mutation operations write three of the values
mechanically; the other two (`replicates`, `validates`) cover the
meaningful agent-authored cases. Anything more nuanced belongs in the
free-text `description`. The spec's own default (`derived_from`) is not in
its suggested set, so no sensible default exists — requiring the field is
explicit and unambiguous. Relationship is display-only metadata; nothing in
graph construction depends on it, so this cannot corrupt lineage.

**Cost:** manifests authored outside this tool must use the exact five
values, lowercase.

## 2026-11-24 — Markdown files render as sanitized HTML in the preview panel

**Spec contract:** "No HTML rendering"; "Render repository-controlled
strings as text, not raw HTML. No `dangerouslySetInnerHTML` for file
previews."

**Decision:** committed `.md`/`.markdown` files render as formatted HTML
in the text preview (other files remain verbatim plain text). This
requires `dangerouslySetInnerHTML`, applied only to output that has passed
through two layers of defense in `frontend/src/markdown.ts`:

1. `markdown-it` parses with `html: false`, so raw HTML in the repository
   file is escaped, never passed through.
2. `DOMPurify` sanitizes the rendered HTML; `img`/`style` are forbidden
   entirely (no external resource loading, preserving the spec's ban on
   external URLs), and only safe link protocols survive.
3. External links open in a new tab with `rel="noopener noreferrer"`.

**Why:** the researcher asked for readable markdown rendering in the
viewer. Sanitized rendering is the standard safe way to show untrusted
markdown; plain-text display of every note made results files hard to
read.

**Cost:** a sanitizer bypass in DOMPurify would become an XSS vector in a
trusted local tool; keep the dependency current. The backend's text
endpoint still returns exact bytes — rendering is a client-side view.

## 2026-11-24 — Within-layer order is barycenter, not plain ID

**Spec contract:** "A basic deterministic topological-layer layout is
sufficient: roots at the top, children below the deepest parent, order
within a layer by ID."

**Decision:** within a layer, nodes are ordered by barycenter — the mean
column of their already-placed parents — with ID as tie-break, one
top-down pass. Roots and disconnected nodes still order by ID. Edges
additionally route as orthogonal `smoothstep` paths rather than beziers.

**Why:** with plain ID ordering, dense layers (six-plus nodes) produced
indistinguishable, crossing-heavy bezier bundles — user-reported
unreadability. Barycenter placement makes most edges short and near
vertical; smoothstep routing gives each remaining edge a distinct
vertical/horizontal path.

**Cost:** layout output for a given graph is still deterministic but
differs from the spec's example ordering; no persisted state depends on
it (layouts are never stored).

## 2026-11-26 — Inline raster image preview

**Spec contract:** "No ... image viewing"; binary files "have no viewer in
this release."

**Decision:** committed PNG/JPEG/GIF/WebP files render inline in the
preview panel via a new `GET /api/experiments/{id}/file/raw` endpoint.

**Security rules (the reason this is safe):**

- Strict extension-to-media-type allowlist; the exact `Content-Type` is
  set by the server, never sniffed (`X-Content-Type-Options: nosniff`).
- **SVG is never served inline** — it can carry script and would execute
  if navigated to on the API origin. SVG files remain text previews.
- `Content-Security-Policy: default-src 'none'` on raw responses.
- Same-origin only (the markdown renderer still strips `<img>`), 20 MiB
  size cap, and all of `read_text`'s path/revision validation applies.
- Residual risk (browser image-decoder bugs on malformed input) is the
  same exposure as opening the file in any local viewer — acceptable for
  a loopback, single-user tool showing the researcher's own figures.

**Cost:** one more endpoint to keep hardened; decoder risk is delegated
to the browser's sandbox.

## Optional execution through the rex CLI

Scientist resolves experiment revisions using its existing committed-file
rules. It delegates TOML precedence, deployment, setup, job state, and verified
pulls to pinned `rex v0.1.0`. Before a launch it asks rex for an offline plan,
compares the effective project repository and revision with the selected
experiment, and uses the same configuration bytes for the live invocation.
An optional plan fingerprint lets a separate launch command require the same
resolved request and target seen in an earlier preview without persisting plans.
`rex` confirms exact object availability at worker checkout. This keeps Git
preparation and execution out of Scientist and allows a dirty controller
checkout to request committed history safely.

`rex list --json` only contains location information. The CLI integration uses
`rex inspect --json` to read each relevant worker's manifest and compare both
its actual Git identity and `configuration.provenance.scientist` metadata.
The runner can merge workload-written metadata into the top-level provenance.
The original configuration keeps the Scientist linkage intact. A registry entry
with inaccessible metadata has unknown association, and a run only joins a
scientific experiment if its source revision still belongs to that experiment.
There is no run synchronization or persistence in Scientist.

A read-only explorer Runs section could be useful when a controller and its
workers are reachable. The current registry is controller-local and per-run
inspection can take network time. Keep this data in the CLI for this release
so loading the explorer continues to depend on Git alone.

## 2026-12-22 — Repository switching and experiment permalinks

The server opens a fixed list of Git repositories at startup. Each API request
resolves its alias independently so concurrent tabs cannot
change each other's active repository. Single-repository commands and API
requests without an alias keep their original semantics.

The browser navigates to a separate URL per alias, isolating file requests.
Session storage holds UI preferences and selected revisions only.
An explicit experiment URL takes precedence over restored state. Copied links
pin a full commit and the server validates revision access through the usual
experiment-specific history checks.

## 2026-12-28 — Keep model access in the external coding agent

The external coding agent already reads pinned Git revisions and can use
`scientist selection` to inspect evidence. Researchers open pinned
links to inspect agent findings on their own dashboard. This removes the need to configure a second
model, send repository contents to a provider from the server, or maintain
a separate conversation in the browser.

This supersedes the December 17 Copilot decision. Replace the Sabi launcher
or any `serve --chat` invocation with `scientist serve`, preserving the
repository, host, port and monitoring options. Rebuild the frontend and
restart the server together. The Explorer no longer reads model credentials.
