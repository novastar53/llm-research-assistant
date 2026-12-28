"""Make a single Pod reachable by ordinary rex, including Explorer monitoring."""

import base64
import ipaddress
import os
import re
import shlex
import subprocess
import tempfile
from pathlib import Path

from .runpod_api import RunpodError, require


def _key(line):
    parts = line.strip().split()
    require(len(parts) >= 2 and parts[0] == "ssh-ed25519", "Expected an Ed25519 public key")
    raw = base64.b64decode(parts[1], validate=True)
    require(
        len(raw) == 51 and raw.startswith(b"\x00\x00\x00\x0bssh-ed25519\x00\x00\x00 "),
        "Invalid SSH public key",
    )
    return " ".join(parts[:2])


def _safe_path(path):
    require(re.fullmatch(r"/[A-Za-z0-9_./-]+", str(path)), "Unsafe SSH path")
    return path


def identity(policy):
    path = _safe_path(Path(policy.identity).expanduser().resolve())
    require(path.is_file(), "Missing SSH identity")
    return str(path), _key(Path(str(path) + ".pub").read_text())


def _folder():
    directory = _safe_path(Path.home() / ".ssh" / "scientist-runpod")
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    require(
        not directory.is_symlink() and not directory.stat().st_mode & 0o077,
        "Use a private ~/.ssh/scientist-runpod directory (0700)",
    )
    return directory


def remove(alias):
    for ext in (".conf", ".known_hosts"):
        (_folder() / (alias + ext)).unlink(missing_ok=True)


def _write(path, contents):
    with tempfile.NamedTemporaryFile(dir=path.parent, mode="w", delete=False) as tmp:
        tmp.write(contents)
    os.replace(tmp.name, path)


def _configure(alias, ip, port, private_key):
    folder = _folder()
    known = folder / (alias + ".known_hosts")
    settings = {
        "HostName": ip,
        "Port": str(port),
        "User": "root",
        "IdentityFile": private_key,
        "IdentitiesOnly": "yes",
        "UserKnownHostsFile": str(known),
        "HostKeyAlias": alias,
        "StrictHostKeyChecking": "yes",
        "ForwardAgent": "no",
        "ControlPath": "none",
        "GlobalKnownHostsFile": "/dev/null",
        "HostKeyAlgorithms": "ssh-ed25519",
        "UpdateHostKeys": "no",
        "ClearAllForwardings": "yes",
        "ProxyCommand": "none",
    }
    _write(
        folder / (alias + ".conf"),
        f"Host {alias}\n" + "".join(f"    {k} {v}\n" for k, v in settings.items()) + "Host *\n",
    )
    result = subprocess.run(["ssh", "-G", alias], capture_output=True, text=True, timeout=10)
    effective = result.stdout.splitlines()
    for key in ("HostName", "Port", "User", "HostKeyAlias", "UserKnownHostsFile", "IdentityFile"):
        require(
            result.returncode == 0
            and f"{key.lower()} {settings[key]}" in effective
            and "stricthostkeychecking true" in effective
            and "forwardagent no" in effective,
            "Check Include ~/.ssh/scientist-runpod/*.conf before other SSH settings",
        )
    return known


def check_include(alias, private_key):
    try:
        _configure(alias, "192.0.2.1", 22, private_key)
    finally:
        remove(alias)


def connect(api, pod, alias, private_key):
    direct = pod["ssh"]["direct"]
    ip = ipaddress.ip_address(direct["host"])
    port = direct["port"]
    require(
        ip.version == 4
        and ip.is_global
        and not ip.is_multicast
        and direct["username"] == "root"
        and type(port) is int
        and 1 <= port <= 65535,
        "Expected direct SSH on a public IPv4 address",
    )
    # Bootstrap trust over the authenticated control plane. Ignore provider shell strings.
    command = ["cat", "/etc/ssh/ssh_host_ed25519_key.pub"]
    response = api.request(
        f"/pods/{pod['id']}/exec", method="POST", body={"command": command, "timeoutSeconds": 10}
    )
    if response["exitCode"] != 0 or response["timedOut"] or response["truncated"]:
        return False
    key = _key(response["stdout"])
    known = _configure(alias, str(ip), port, private_key)
    record = f"{alias} {key}\n"
    if known.exists() and known.read_text() != record:
        raise RunpodError("Pod SSH host key changed")
    _write(known, record)
    probe = (
        "set -e; python3 -c 'import sys; assert sys.version_info >= (3,11)'; "
        "git --version; tmux -V; rsync --version; uv --version; "
        "nvidia-smi -L; test -w /workspace"
    )
    result = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", alias, probe],
        capture_output=True,
        timeout=20,
    )
    if result.returncode == 255:
        return False
    require(result.returncode == 0, "Worker tools unavailable. See docs/runpod.md")
    return True


def check_remote(alias, url):
    command = shlex.join(["env", "GIT_TERMINAL_PROMPT=0", "git", "ls-remote", "--", url, "HEAD"])
    probe = subprocess.run(
        ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", alias, command],
        capture_output=True,
        timeout=45,
    )
    require(
        probe.returncode == 0,
        "Worker cannot read Git remote. Configure read-only access and retry the same start",
    )
