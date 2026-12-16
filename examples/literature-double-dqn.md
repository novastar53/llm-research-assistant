# Plan a literature-backed Double DQN extension

This is a planned study in an illustrative repository. The commands use real
Git revisions when run in that repository. The example contains no measured
results.

## Traverse the evidence

Assume `dqn-fixed-replay` has a committed DQN baseline and a pinned scientific
parent that defines its replay protocol. Set `research` to that repository
and `worktree` to an unused path for the proposed child.

```bash
scientist --repo "$research" graph
parent_sha=$(git -C "$research" rev-parse --verify refs/heads/experiments/dqn-fixed-replay)
git -C "$research" show "$parent_sha:experiment.json"
git -C "$research" show "$parent_sha:experiment.md"
git -C "$research" show "$parent_sha:references.md"
git -C "$research" show "$parent_sha:blog.md"
```

Start backward. Read the replay-protocol parent at the SHA recorded in
`dqn-fixed-replay`'s manifest. Use `git show SHA:path` to verify the replay data
identity, evaluation settings, and any existing value estimates. Then follow
forward and sibling links and search other branches for a max-target ablation
or a bias check. Treat a reward-clipping study as a different intervention,
even if it shares the same baseline. If a relevant branch already isolated
selection from evaluation, compare its protocol before planning a duplicate.

If that comparison is still open, propose `double-dqn-bias` as a child of
`dqn-fixed-replay` at `parent_sha`. The pinned baseline provides the fixed
replay and frozen networks needed for a direct comparison. Changing the
bootstrap target is more diagnostic for this question than rerunning the
entire Atari protocol, and it can be evaluated on an authorized CPU worker.

## Record the source and design

Create a local `references.md` entry like this:

> **R1. Deep Reinforcement Learning with Double Q-learning**
>
> Hado van Hasselt, Arthur Guez, and David Silver. AAAI 2016. The consulted
> preprint revision dates to December 2015.
>
> **Relationship** extends and implements. Equation (3) defines the DQN
> target. The *Double DQN* section gives the online-selection and
> target-network-evaluation rule. Figure 3 reports value estimates and
> empirical returns from the Atari study and motivates measuring bias.
> [arXiv v3](https://arxiv.org/abs/1509.06461v3) · [AAAI DOI](https://doi.org/10.1609/aaai.v30i1.10295)

In `experiment.md`, ask whether Double DQN's change in action selection lowers
positive target bias in the pinned baseline. Use paired evaluations on the
same frozen replay transitions and online and target networks. Hold rewards,
discount, terminal handling, and the evaluation set fixed. In a small MDP with
known optimal values, compare both computed targets against the same oracle
one-step target. Record signed error and paired differences. If independently
seeded checkpoint pairs are available, assess uncertainty across those pairs.
Avoid treating transitions within one checkpoint pair as independent runs.

R1 evaluated learned agents in Atari. This study compares targets on fixed
transitions with an oracle reference and does not measure Atari scores or
learning performance. Keep the comparison in the journal so the scope of the
extension is clear. Write `Pending execution and verification` in the results
and conclusion sections until the study produces evidence. In `blog.md`, explain
why selecting an action with one network and scoring it with the other might
reduce overoptimism. State that the proposed comparison tests that intuition
under controlled conditions. Link the narrative to the journal and
R1 without claiming that bias has already decreased.

## Prepare and verify the child

Once authorized, use the captured parent pin when creating the branch:

```bash
scientist --repo "$research" extend dqn-fixed-replay double-dqn-bias \
  --parent-commit "$parent_sha" --title 'Double DQN bias on fixed replay'
git -C "$research" worktree add "$worktree" experiments/double-dqn-bias
scientist --repo "$research" graph
```

In the child worktree, use the [journal structure](../AGENTS.md#document-each-new-experiment),
write the child's blog and references, and remove parent-only result files.
Reuse the baseline's shared loader and cite its pinned evidence. Review the
new `extends` edge and its source SHA in the graph.

After the workload is tested, commit the child source and make its SHA
fetchable by the authorized worker. Follow the [reviewed rex launch](../docs/rex.md#prepare-run-and-inspect)
for that child SHA and record it separately from any later analysis commit.
Use the verified snapshot to check both target calculations and the paired
comparison before adding the child's own results and updating the narrative.
