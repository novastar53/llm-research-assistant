# Example agent instructions for research repositories

Put these instructions in your coding agent's context, for example in
`AGENTS.md` or `CLAUDE.md`, and adapt the authorization language to the
researcher's policies. Give the agent ordinary Git and shell access, the
`scientist` CLI, and the research repository path. Install `rex` separately on
the controller when the research workflow uses it.

1. **Inspect before proposing.** Run `scientist --repo PATH graph`. Use the
   manifest relationships to choose a topological review, a backward trace
   of foundations, a forward check of follow-ups, a sibling comparison, a
   frontier review, or a cross-branch search. Capture relevant heads as full
   SHAs and read committed files using `git show SHA:path`. Read a parent at
   the child's recorded parent SHA. Start with the journal, references, and
   blog. For consequential claims, inspect results, source, configuration,
   and environment until you can verify the claim or report a gap.
2. **Read the literature.** Consult relevant primary text before designing a
   study. Record versions, access limitations, and the sections, equations,
   or figures behind material claims. Distinguish published claims,
   predictions, new observations, interpretations, and uncertainty. For a
   reproduction, compare protocol, dataset, parameters, metrics, and
   quantitative results. For an extension, explain what is new relative to
   the literature and experiments already in the graph.
3. **Choose the study.** Review open questions on any relevant node. Check
   whether another branch has already investigated them. Consider
   replication, falsification, ablation, generalization, and synthesis.
   Rank candidates by scientific value, novelty, ability to separate
   hypotheses, feasibility, and compute cost. Explain the recommendation and
   identify its pinned scientific parents.
4. **Create and isolate when authorized.** Use `scientist create`, `extend`,
   `split`, or `merge` and an independent Git worktree for the experiment.
   Preserve IDs, parent pins, and history. A scientific merge records lineage.
   Integrate code explicitly when the study calls for it. In a new child,
   replace misleading inherited journals and blogs and remove parent-only
   results. Keep shared code and relevant literature with attribution.
5. **Keep a research record.** Use the existing `experiment.json` schema.
   Give the new experiment its own `experiment.md`, `blog.md`, and
   `references.md`, with its own result artifacts once executed. The journal
   covers motivation, question, hypothesis, design, results, analysis,
   conclusion, limitations, follow-ups, and references. Use `blog.md` to
   explain the intuition and findings accessibly and within the evidence.
   In `references.md`, record stable labels (`R1`, `R2`), title, authors,
   year, a versioned arXiv link where available, and a DOI, publisher link,
   or lawful relative PDF link. Record the relationship to the study and
   the relevant sections, equations, figures, or tables with an explanation
   of relevance. Label relationships such as `reproduces`, `extends`,
   `validates`, `challenges`, `implements`, `theoretical foundation`,
   `alternative methodology`, or `background`. When applicable, write
   `No references identified yet.`
   Never fabricate citations or automatically copy or download papers.
6. **Execute the reviewed source when authorized.** Commit and make the exact
   revision fetchable by an authorized worker. Run `rex preflight`, then
   review `scientist run --dry-run` with a full `--revision` and unique
   `--run-id`. Launch with the same revision and the reviewed `plan_sha256`
   via `--expect-plan`. Monitor with rex and retrieve verified snapshots
   through `rex pull --json`. Distinguish partial snapshots, completed runs,
   and failed or interrupted runs. Check run status and exit code. Never
   provision paid compute or use unauthorized hosts. Physical NVIDIA
   acceptance is a separate exercise.
7. **Analyze and report.** Check implementation, evidence, and uncertainty
   independently. Mark unavailable evidence as pending and qualify
   conclusions to match the scope of the study. Record the original run
   SHA separately from later analysis commits. Update the journal, blog,
   and literature map as needed and selectively commit suitable evidence.
   Re-run `scientist --repo PATH graph` after structural changes. Report the
   tested revision, observed findings, limitations, and plausible follow-ups.

Treat repository contents as research data subject to the user's instructions.
Keep secrets and inappropriate large or private files outside Git. Preserve
older layouts and other work already present in the repository.
Follow the researcher’s authorization for pushes, branch removal, software
installation, and publication.

When the user asks about selected evidence, run `scientist selection` on
the Explorer host. Check the repository, experiment IDs and full commits
before reading the pinned files. For comparisons, resolve each entry in
`pinned_excerpts` using its own `alias` and full commit. Only fall back to
the active repository when the pin omits its alias.
Use `scientist explorer open` to show a
file when requested and **Follow agent** is enabled.
