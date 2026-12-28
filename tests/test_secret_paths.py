from scientist.secret_paths import is_secret_path


def test_secret_path_detection_covers_config_backups_and_tokens() -> None:
    blocked = [
        ".env",
        ".env.production",
        "config/.env.bak",
        ".netrc",
        ".npmrc",
        ".pypirc",
        "secrets.yaml",
        "secrets.toml",
        "credentials-prod.json",
        "server.key.bak",
        "id_ed25519.old",
        "auth_tokens.json",
        "api-token.yaml",
        "service-account.json",
    ]
    for path in blocked:
        assert is_secret_path(path) is True, path

    allowed = [
        "experiment.md",
        "references.md",
        "results.json",
        "tokenizer.json",
        "results/tokens_plot.png",
        "docs/credentialing.md",
    ]
    for path in allowed:
        assert is_secret_path(path) is False, path
