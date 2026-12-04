"""Tests for model providers."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import anthropic
import httpx
import pytest

from mailmap.config import Config, ImapConfig, ModelConfig, OllamaConfig
from mailmap.headers import Headers
from mailmap.llm import OllamaClient
from mailmap.providers import (
    _SCHEMA,
    AnthropicProvider,
    ModelError,
    ModelInput,
    OllamaProvider,
    build_input,
    make_provider,
    normalize_choice,
    render_prompt,
)

DESC = {"Bulk.Events": "Event announcements"}
INP = ModelInput("a@x.org", ["john@y.org"], "news.x.org", "Hello", "body text")


def headers() -> Headers:
    return Headers("a@x.org", ["john@y.org"], [], [], "news.x.org", "", None)


def msg(stop_reason: str, text: str = ""):
    return SimpleNamespace(
        stop_reason=stop_reason, content=[SimpleNamespace(type="text", text=text)]
    )


def fake_client(**kw) -> AsyncMock:
    fake = AsyncMock()
    fake.messages.create.return_value = msg(
        "end_turn", '{"predicted_folder": "Bulk.Events", "confidence": 0.9}'
    )
    fake.messages.create.configure_mock(**kw)
    return fake


def test_prompt_lists_leaves_and_inbox():
    p = render_prompt(INP, DESC)
    assert "- Bulk.Events: Event announcements" in p
    assert "INBOX: A person writing to John, or mail John must act on." in p


def test_prompt_includes_to_and_list_id():
    p = render_prompt(INP, DESC)
    assert "john@y.org" in p and "news.x.org" in p


def test_body_cut_to_500():
    assert len(build_input(headers(), "s", "x" * 900).body) <= 500


def test_normalize_choice_case():
    assert normalize_choice("inbox", {"INBOX"}) == "INBOX"


def test_normalize_choice_area_invalid():
    assert normalize_choice("Bulk", {"Bulk.Events", "INBOX"}) is None


def test_make_provider_selects_and_rejects():
    cfg = Config(imap=ImapConfig(host="h"))
    assert isinstance(make_provider(cfg), OllamaProvider)
    cfg.model.provider = "anthropic"
    assert isinstance(make_provider(cfg), AnthropicProvider)
    cfg.model.provider = "nope"
    with pytest.raises(ValueError):
        make_provider(cfg)


async def test_anthropic_request_shape():
    fake = fake_client()
    r = await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)
    kw = fake.messages.create.call_args.kwargs
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert r.predicted_folder == "Bulk.Events" and r.confidence == 0.9


async def test_anthropic_invalid_choice_is_empty():
    fake = fake_client()
    fake.messages.create.return_value = msg(
        "end_turn", '{"predicted_folder": "Bulk", "confidence": 0.9}'
    )
    r = await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)
    assert r.predicted_folder == "" and r.confidence == 0.9


async def test_anthropic_refusal_raises():
    fake = fake_client()
    fake.messages.create.return_value = msg("refusal")
    with pytest.raises(ModelError):
        await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)


async def test_anthropic_api_error_raises():
    fake = fake_client()
    fake.messages.create.side_effect = anthropic.APIConnectionError(
        request=httpx.Request("POST", "http://x")
    )
    with pytest.raises(ModelError):
        await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)


async def test_anthropic_missing_key_raises(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    with pytest.raises(ModelError):
        await AnthropicProvider(ModelConfig()).classify(INP, DESC)


async def test_ollama_uses_same_prompt():
    gen = AsyncMock(return_value='{"predicted_folder": "inbox", "confidence": 0.7}')
    with patch.object(OllamaClient, "_generate", gen):
        r = await OllamaProvider(OllamaConfig()).classify(INP, DESC)
    gen.assert_awaited_once_with(render_prompt(INP, DESC), think=False, format=_SCHEMA)
    assert r.predicted_folder == "INBOX" and r.confidence == 0.7


async def test_ollama_timeout_names_the_error():
    gen = AsyncMock(side_effect=httpx.ReadTimeout(""))
    with patch.object(OllamaClient, "_generate", gen), pytest.raises(ModelError, match="ReadTimeout"):
        await OllamaProvider(OllamaConfig()).classify(INP, DESC)


async def test_ollama_unparseable_gives_empty():
    with patch.object(OllamaClient, "_generate", AsyncMock(return_value="no json")):
        r = await OllamaProvider(OllamaConfig()).classify(INP, DESC)
    assert (r.predicted_folder, r.confidence) == ("", 0.0)


async def test_ollama_http_error_raises():
    gen = AsyncMock(side_effect=httpx.ConnectError("down"))
    with patch.object(OllamaClient, "_generate", gen), pytest.raises(ModelError):
        await OllamaProvider(OllamaConfig()).classify(INP, DESC)
