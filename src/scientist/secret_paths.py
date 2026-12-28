"""Credential filename checks shared by Explorer features."""

import re

_SECRET_BASENAMES = frozenset(
    {
        ".env",
        ".git-credentials",
        ".my.cnf",
        ".netrc",
        ".npmrc",
        ".pgpass",
        ".pypirc",
        "_netrc",
        "credentials",
        "id_dsa",
        "id_ecdsa",
        "id_ed25519",
        "id_rsa",
        "private.key",
        "secret",
        "secrets",
        "service-account.json",
        "service_account.json",
        "token.json",
        "tokens.json",
    }
)
_SECRET_PREFIXES = (
    ".env.",
    "credential-",
    "credential.",
    "credential_",
    "credentials-",
    "credentials.",
    "credentials_",
    "secret-",
    "secret.",
    "secret_",
    "secrets-",
    "secrets.",
    "secrets_",
    "service-account",
    "service_account",
)
_SECRET_SUFFIXES = frozenset({".jks", ".kdbx", ".key", ".keystore", ".p12", ".pem", ".pfx"})
_BACKUP_SUFFIXES = (".backup", ".bak", ".orig", ".old", ".tmp", "~")
_TOKEN_FILE = re.compile(
    r"(?:^|[-_.])tokens?[-_.](?:json|ya?ml|toml|txt|env|cfg|ini)$", re.IGNORECASE
)


def is_secret_path(path: str) -> bool:
    """Whether a repository-relative path looks like a credential file."""
    name = path.rsplit("/", 1)[-1].lower()
    for backup in _BACKUP_SUFFIXES:
        if name.endswith(backup):
            name = name[: -len(backup)]
            break
    if (
        name in _SECRET_BASENAMES
        or name.endswith(".env")
        or name.startswith(_SECRET_PREFIXES)
        or _TOKEN_FILE.search(name)
    ):
        return True
    # Strip multi-dot suffixes like server.pem.bak or id_rsa.pem.orig.
    return any(name.endswith(suffix) for suffix in _SECRET_SUFFIXES)
