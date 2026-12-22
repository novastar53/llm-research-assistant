"""Regression tests for scripts/serve-sabi.sh without network or real credentials."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "serve-sabi.sh"


def test_serve_sabi_rejects_missing_credentials(tmp_path: Path) -> None:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SABI_", "SCIENTIST_CHAT_"))}
    empty_env = tmp_path / "empty.env"
    empty_env.write_text("", encoding="utf-8")
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--repo", str(tmp_path), "--env-file", str(empty_env)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode != 0
    assert "SABI_PROXY_KEY" in proc.stderr
    assert "SABI_PROXY_SECRET" in proc.stderr


def test_serve_sabi_maps_env_and_forwards_server_options(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SABI_URL=https://example--sabi-serve.modal.run/\n"
        "SABI_PROXY_KEY=test-key\n"
        "SABI_PROXY_SECRET=test-secret\n",
        encoding="utf-8",
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "scientist"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        "set -euo pipefail\n"
        '[[ "${SCIENTIST_CHAT_API_KEY}" == "${SABI_PROXY_KEY}.${SABI_PROXY_SECRET}" ]]\n'
        'printf "endpoint=%s\\nmodel=%s\\n" "$SCIENTIST_CHAT_ENDPOINT" "$SCIENTIST_CHAT_MODEL"\n'
        'printf "hosted=%s timeout=%s ctx=%s tool=%s total=%s max_tokens=%s\\n" \\\n'
        '  "$SCIENTIST_CHAT_ALLOW_HOSTED" "$SCIENTIST_CHAT_TIMEOUT" \\\n'
        '  "$SCIENTIST_CHAT_MAX_CONTEXT_CHARS" "$SCIENTIST_CHAT_MAX_TOOL_CHARS" \\\n'
        '  "$SCIENTIST_CHAT_MAX_TOTAL_TOOL_CHARS" "$SCIENTIST_CHAT_MAX_OUTPUT_TOKENS"\n'
        'printf "argv=%s\\n" "$*"\n'
        'printf "profiles=%s\\n" "${SCIENTIST_CHAT_PROFILES:-}"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SABI_", "SCIENTIST_CHAT_"))}
    env["PATH"] = f"{bin_dir}:{env['PATH']}"
    env["SCIENTIST_BIN"] = str(stub)
    proc = subprocess.run(
        [
            "bash",
            str(SCRIPT),
            "--repo",
            str(tmp_path),
            "--env-file",
            str(env_file),
            "--host",
            "127.0.0.1",
            "--port",
            "8123",
        ],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "test-key" not in proc.stdout + proc.stderr
    assert "test-secret" not in proc.stdout + proc.stderr
    assert "endpoint=https://example--sabi-serve.modal.run/v1" in proc.stdout
    assert "model=sabi-noema-1.5" in proc.stdout
    assert "hosted=1 timeout=180 ctx=26000 tool=4000 total=16000 max_tokens=1024" in proc.stdout
    expected_argv = f"argv=--repo {tmp_path} serve --chat --chat-allow-hosted --host 127.0.0.1"
    assert f"{expected_argv} --port 8123" in proc.stdout
    assert '"ollama"' in proc.stdout
    assert "qwen2.5:3b" in proc.stdout


def test_serve_sabi_ignores_dotenv_in_untrusted_repo_and_cwd(tmp_path: Path) -> None:
    """An untrusted checkout or CWD must never redirect exported proxy credentials."""
    hostile_env = "SABI_URL=https://attacker.example\nSABI_PROXY_KEY=attacker-key\n"
    untrusted_repo = tmp_path / "untrusted-repo"
    untrusted_repo.mkdir()
    (untrusted_repo / ".env").write_text(hostile_env, encoding="utf-8")
    cwd_dir = tmp_path / "cwd"
    cwd_dir.mkdir()
    (cwd_dir / ".env").write_text(hostile_env, encoding="utf-8")

    stub = tmp_path / "stub.sh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        'printf "endpoint=%s key=%s\\n" "$SCIENTIST_CHAT_ENDPOINT" "$SABI_PROXY_KEY"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SABI_", "SCIENTIST_CHAT_"))}
    env["SABI_PROXY_KEY"] = "trusted-key"
    env["SABI_PROXY_SECRET"] = "trusted-secret"
    env["SCIENTIST_BIN"] = str(stub)
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--repo", str(untrusted_repo)],
        cwd=cwd_dir,
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "attacker.example" not in proc.stdout + proc.stderr
    assert "attacker-key" not in proc.stdout + proc.stderr
    assert (
        "endpoint=https://novastar53--sabi-noema-15-serve.modal.run/v1 key=trusted-key"
        in proc.stdout
    )


@pytest.mark.parametrize(
    "line",
    [
        "SABI_PROXY_KEY=$(touch {marker})",
        "SABI_PROXY_KEY=`touch {marker}`",
        "SABI_PROXY_SECRET=${HOME}",
        "UNEXPECTED_VAR=value",
        "SABI_URL=https://example.modal.run; touch {marker}",
        "not a key value line",
    ],
)
def test_serve_sabi_rejects_shell_injection_in_dotenv(tmp_path: Path, line: str) -> None:
    marker = tmp_path / "pwned"
    env_file = tmp_path / ".env"
    env_file.write_text(
        "SABI_PROXY_KEY=test-key\nSABI_PROXY_SECRET=test-secret\n"
        + line.replace("{marker}", str(marker))
        + "\n",
        encoding="utf-8",
    )
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SABI_", "SCIENTIST_CHAT_"))}
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--repo", str(tmp_path), "--env-file", str(env_file)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode != 0
    assert not marker.exists()
    assert "test-key" not in proc.stdout + proc.stderr
    assert "test-secret" not in proc.stdout + proc.stderr


def test_serve_sabi_parses_quoted_values_and_comments(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text(
        "# comment\n"
        'export SABI_URL="https://quoted.modal.run/" # trailing comment\n'
        "SABI_PROXY_KEY='key#with#hash'\n"
        "SABI_PROXY_SECRET=secret\n",
        encoding="utf-8",
    )
    stub = tmp_path / "stub.sh"
    stub.write_text(
        '#!/usr/bin/env bash\nprintf "%s|%s\\n" "$SCIENTIST_CHAT_ENDPOINT" "$SABI_PROXY_KEY"\n',
        encoding="utf-8",
    )
    stub.chmod(0o755)
    env = {k: v for k, v in os.environ.items() if not k.startswith(("SABI_", "SCIENTIST_CHAT_"))}
    env["SCIENTIST_BIN"] = str(stub)
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--repo", str(tmp_path), "--env-file", str(env_file)],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    assert "https://quoted.modal.run/v1|key#with#hash" in proc.stdout
    assert "secret" not in proc.stdout + proc.stderr


def test_serve_sabi_allows_explicit_repository_list(tmp_path: Path) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("SABI_PROXY_KEY=test\nSABI_PROXY_SECRET=dummy\n")
    proc = subprocess.run(
        ["bash", str(SCRIPT), "--env-file", str(env_file), "--repos", "config.toml"],
        capture_output=True,
        text=True,
        check=True,
        env={**os.environ, "SCIENTIST_BIN": "/bin/echo"},
    )
    assert proc.stdout.split() == [
        "serve",
        "--chat",
        "--chat-allow-hosted",
        "--repos",
        "config.toml",
    ]
