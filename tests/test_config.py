"""Tests for config module."""

import pytest

from mailmap.config import (
    DatabaseConfig,
    ImapConfig,
    OllamaConfig,
    ThunderbirdConfig,
    load_config,
)


class TestImapConfig:
    def test_defaults(self):
        config = ImapConfig(host="imap.example.com")
        assert config.port == 993
        assert config.use_ssl is True
        assert config.idle_folders == ["INBOX"]
        assert config.poll_interval_seconds == 300

    def test_custom_values(self):
        config = ImapConfig(
            host="mail.test.com",
            port=143,
            username="user",
            password="pass",
            use_ssl=False,
            idle_folders=["INBOX", "Sent"],
            poll_interval_seconds=60,
        )
        assert config.host == "mail.test.com"
        assert config.port == 143
        assert config.use_ssl is False


class TestOllamaConfig:
    def test_defaults(self):
        config = OllamaConfig()
        assert config.base_url == "http://localhost:11434"
        assert config.model == "qwen2.5:14b"
        assert config.embed_model == "nomic-embed-text"
        assert config.timeout_seconds == 300  # Increased for large batch processing


class TestDatabaseConfig:
    def test_defaults(self):
        config = DatabaseConfig()
        assert config.path == "mailmap.db"


class TestThunderbirdConfig:
    def test_defaults(self):
        config = ThunderbirdConfig()
        assert config.profile_path is None
        assert config.server_filter is None
        assert config.samples_per_folder == 20
        assert config.import_limit is None


class TestLoadConfig:
    def test_load_config(self, sample_config_toml, monkeypatch):
        # Clear username env var so it doesn't override config file value
        # (password is set by fixture since it only comes from env vars)
        monkeypatch.delenv("MAILMAP_IMAP_USERNAME", raising=False)

        config = load_config(sample_config_toml)

        assert config.imap.host == "imap.test.com"
        assert config.imap.port == 993
        assert config.imap.username == "user@test.com"
        assert config.imap.password == "secret"
        assert config.imap.idle_folders == ["INBOX", "Important"]
        assert config.imap.poll_interval_seconds == 120

        assert config.ollama.base_url == "http://localhost:11434"
        assert config.ollama.model == "llama3:8b"
        assert config.ollama.timeout_seconds == 60

        assert config.database.path == "test.db"

        assert config.thunderbird.samples_per_folder == 10

    def test_load_config_missing_file(self, temp_dir):
        with pytest.raises(FileNotFoundError):
            load_config(temp_dir / "nonexistent.toml")


def test_load_config_sorting_defaults(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[imap]\nhost = "h"\n')
    c = load_config(p)
    assert c.sorting.enabled == [] and c.sorting.refile_keep_days == 30
    assert c.model.provider == "ollama" and c.model.anthropic_model == "claude-haiku-5-5"
    assert c.refile_map["GitHub"] == "RKRoll.GitHub" and c.refile_map["Shopping"] == "classify"


def test_load_config_refile_map_override(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[imap]\nhost = "h"\n[refile.map]\nFoo = "Bulk.Events"\n')
    assert load_config(p).refile_map == {"Foo": "Bulk.Events"}


def test_load_config_ignores_unknown_sorting_and_model_keys(tmp_path):
    p = tmp_path / "c.toml"
    p.write_text('[imap]\nhost = "h"\n[sorting]\nbogus = 1\nenabled = ["a"]\n[model]\nbogus = 2\n')
    c = load_config(p)
    assert c.sorting.enabled == ["a"] and c.model.provider == "ollama"
