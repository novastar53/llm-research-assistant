"""Deterministic disposable diamond repository for copilot evaluation.

Ground truth:
- baseline (vanilla DQN):
  - initial commit has only experiment.json (no experiment.md or results/)
  - pinned commit (pinned by double-q and gaussian): return 182.4 +/- 6.1, bias 0.41
  - current HEAD (advanced after children were created): return 190.0 +/- 5.8, bias 0.38
- double-q (Double DQN, pins baseline at 182.4/0.41): return 214.7, bias 0.18
  - open follow-up: combine with Gaussian noise
- gaussian (Gaussian noise, pins baseline at 182.4/0.41): return 198.2, bias 0.35
  - open follow-up: combine with Double DQN
- joint-study (merges double-q + gaussian, base double-q): return 241.9, bias 0.12
- arXiv:1509.06461v3 (Double DQN) cited by baseline and double-q; joint-study
  inherits double-q's references.md because it is the merge base-parent.
- arXiv:1710.02298 (Rainbow) cited only by double-q (and joint-study via base).
- arXiv:1706.01905 (Parameter Space Noise) cited only by gaussian.
"""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass
from pathlib import Path

from scientist import NewExperiment
from scientist.repository import ResearchRepository


@dataclass(frozen=True)
class FixtureInfo:
    repo_path: Path
    commits: dict[str, str]


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if proc.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed: {proc.stderr}")
    return proc.stdout.strip()


def _write_and_commit(repo: Path, files: dict[str, str], message: str) -> str:
    for relative, content in files.items():
        target = repo / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    _git(repo, "add", ".")
    _git(repo, "commit", "--quiet", "--no-verify", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def build_fixture(root: Path) -> FixtureInfo:
    """Create the disposable diamond repository under *root*."""
    repo = root / "research"
    if repo.exists():
        import shutil

        shutil.rmtree(repo)
    repo.mkdir(parents=True)
    _git(repo, "init", "--quiet", "-b", "main")
    _git(repo, "config", "user.name", "Copilot Eval")
    _git(repo, "config", "user.email", "eval@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    _write_and_commit(repo, {"README.md": "# Reinforcement learning studies\n"}, "initial commit")

    scientist = ResearchRepository(repo)
    scientist.create_experiment(
        NewExperiment(id="baseline", title="DQN Baseline", description="Vanilla DQN on CartPole"),
        base="main",
    )
    _git(repo, "checkout", "--quiet", "experiments/baseline")
    initial_baseline = _git(repo, "rev-parse", "HEAD")
    _write_and_commit(
        repo,
        {
            "results/summary.json": (
                '{"mean_return": 182.4, "std_return": 6.1, "overestimation_bias": 0.41}\n'
            ),
            "experiment.md": (
                "# 1. Motivation\nDQN overestimates Q-values.\n"
                "# 5. Results\nMean return 182.4 +/- 6.1; overestimation bias 0.41.\n"
                "# 7. Conclusion\nBaseline established at 182.4.\n"
                "# 9. Follow-up experiments\nTest Double DQN and Gaussian noise separately.\n"
            ),
            "blog.md": "# Blog\nVanilla DQN reaches 182.4 +/- 6.1.\n",
            "references.md": (
                "R1: van Hasselt et al. 2016, Deep Reinforcement Learning with Double Q-learning, "
                "arXiv:1509.06461v3.\n"
            ),
        },
        "baseline evidence",
    )
    _git(repo, "checkout", "--quiet", "main")

    scientist.extend_experiment(
        "baseline",
        NewExperiment(
            id="double-q",
            title="Double DQN",
            description="Test Double DQN overestimation reduction",
        ),
    )
    _git(repo, "checkout", "--quiet", "experiments/double-q")
    _write_and_commit(
        repo,
        {
            "results/summary.json": '{"mean_return": 214.7, "overestimation_bias": 0.18}\n',
            "experiment.md": (
                "# 5. Results\nDouble DQN mean return 214.7 (+32.3 vs pinned baseline), "
                "overestimation bias 0.18 vs 0.41.\n"
                "# 7. Conclusion\nDouble DQN halves overestimation bias and improves return.\n"
                "# 9. Follow-up experiments\nCombine with Gaussian exploration noise.\n"
            ),
            "blog.md": "# Blog\nDouble DQN cuts bias from 0.41 to 0.18.\n",
            "references.md": (
                "R1: van Hasselt et al. 2016, arXiv:1509.06461v3.\n"
                "R2: Hessel et al. 2018 Rainbow, arXiv:1710.02298.\n"
            ),
        },
        "double-q results",
    )
    _git(repo, "checkout", "--quiet", "main")

    scientist.extend_experiment(
        "baseline",
        NewExperiment(
            id="gaussian",
            title="Gaussian Noise",
            description="Parameter-space Gaussian exploration",
        ),
    )
    _git(repo, "checkout", "--quiet", "experiments/gaussian")
    # Remove parent-only results inherited from baseline per AGENTS.md.
    _git(repo, "rm", "-q", "results/summary.json")
    _write_and_commit(
        repo,
        {
            "experiment.md": (
                "# 5. Results\nGaussian noise mean return 198.2 (+15.8 vs baseline), bias 0.35.\n"
                "# 9. Follow-up experiments\nCombine with Double DQN.\n"
            ),
            "blog.md": "# Blog\nGaussian noise gives modest gains.\n",
            "references.md": "R3: Plappert et al. 2018 Parameter Space Noise, arXiv:1706.01905.\n",
        },
        "gaussian results",
    )
    _git(repo, "checkout", "--quiet", "main")

    scientist.merge_experiments(
        ["double-q", "gaussian"],
        NewExperiment(
            id="joint-study", title="Double DQN + Gaussian", description="Combine both improvements"
        ),
        base_parent_id="double-q",
    )
    _git(repo, "checkout", "--quiet", "experiments/joint-study")
    # Remove stale results inherited from the merge base-parent (double-q).
    _git(repo, "rm", "-q", "results/summary.json")
    _write_and_commit(
        repo,
        {
            "experiment.md": (
                "# 5. Results\nJoint mean return 241.9, bias 0.12.\n"
                "# 7. Conclusion\nCombining both yields the best return 241.9.\n"
            )
        },
        "joint results",
    )
    _git(repo, "checkout", "--quiet", "main")

    # Advance the parent branch after both children pinned it, so historical
    # revision questions can distinguish pinned evidence from current HEAD.
    _git(repo, "checkout", "--quiet", "experiments/baseline")
    baseline_pinned = _git(repo, "rev-parse", "HEAD")
    _write_and_commit(
        repo,
        {
            "results/summary.json": (
                '{"mean_return": 190.0, "std_return": 5.8, "overestimation_bias": 0.38, '
                '"seeds": 5}\n'
            ),
            "experiment.md": (
                "# 1. Motivation\nDQN overestimates Q-values.\n"
                "# 5. Results\nMean return 182.4 +/- 6.1; overestimation bias 0.41.\n"
                "## Revised 5-seed sweep (HEAD)\n"
                "Mean return 190.0 +/- 5.8; overestimation bias 0.38 across 5 seeds. "
                "Children created earlier pin the prior 182.4 / 0.41 commit.\n"
                "# 7. Conclusion\nBaseline established at 182.4 (190.0 in revised sweep).\n"
                "# 9. Follow-up experiments\nTest Double DQN and Gaussian noise separately.\n"
            ),
            "blog.md": "# Blog\nVanilla DQN reaches 182.4 (190.0 in the revised 5-seed sweep).\n",
        },
        "baseline revised 5-seed sweep",
    )
    _git(repo, "checkout", "--quiet", "main")

    graph = scientist.get_graph()
    commits = {node.manifest.id + "_head": node.commit for node in graph.nodes}
    commits["baseline_initial"] = initial_baseline
    commits["baseline_pinned"] = baseline_pinned
    (root / "fixture.json").write_text(json.dumps(commits, indent=2) + "\n", encoding="utf-8")
    return FixtureInfo(repo_path=repo, commits=commits)
