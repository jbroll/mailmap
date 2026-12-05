"""Tests for model providers."""

import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import anthropic
import httpx
import pytest

from mailmap.config import Config, ImapConfig, ModelConfig, OllamaConfig
from mailmap.headers import Headers
from mailmap.llm import OllamaClient
from mailmap.providers import (
    AnthropicProvider,
    ModelError,
    ModelInput,
    OllamaProvider,
    OpenCodeProvider,
    build_input,
    classify_schema,
    make_provider,
    normalize_choice,
    provider_from_spec,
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


def test_classify_schema_limits_the_answer_to_the_choices():
    enum = classify_schema(DESC)["properties"]["predicted_folder"]["enum"]
    assert enum == ["Bulk.Events", "INBOX"]


async def test_anthropic_request_shape():
    fake = fake_client()
    r = await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)
    kw = fake.messages.create.call_args.kwargs
    assert kw["model"] == "claude-haiku-5-5" and kw["output_config"]["effort"] == "low"
    assert kw["output_config"]["format"]["type"] == "json_schema"
    assert kw["max_tokens"] == 1024
    assert r.predicted_folder == "Bulk.Events" and r.confidence == 0.9


async def test_anthropic_invalid_choice_is_empty():
    fake = fake_client()
    fake.messages.create.return_value = msg(
        "end_turn", '{"predicted_folder": "Bulk", "confidence": 0.9}'
    )
    r = await AnthropicProvider(ModelConfig(), client=fake).classify(INP, DESC)
    assert r.predicted_folder == "" and r.confidence == 0.9


async def test_anthropic_max_tokens_raises():
    fake = fake_client()
    fake.messages.create.return_value = msg("max_tokens", '{"label": "Jun')
    with pytest.raises(ModelError, match="truncated"):
        await AnthropicProvider(ModelConfig(), client=fake).ask("p", classify_schema(DESC))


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
    gen.assert_awaited_once_with(render_prompt(INP, DESC), think=False, format=classify_schema(DESC))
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


def test_spec_ollama_splits_on_first_colon():
    p = provider_from_spec("ollama:qwen3:14b", Config(imap=ImapConfig(host="h")))
    assert isinstance(p, OllamaProvider)
    assert p.cfg.model == "qwen3:14b"


def test_spec_anthropic_sets_model():
    p = provider_from_spec("anthropic:claude-opus-5-5", Config(imap=ImapConfig(host="h")))
    assert isinstance(p, AnthropicProvider)
    assert p.model == "claude-opus-5-5"


def test_spec_opencode_uses_config_base_url():
    cfg = Config(imap=ImapConfig(host="h"), model=ModelConfig(opencode_base_url="http://x/v1"))
    p = provider_from_spec("opencode:deepseek-v4.1-flash", cfg)
    assert isinstance(p, OpenCodeProvider)
    assert (p.base_url, p.model) == ("http://x/v1", "deepseek-v4.1-flash")


@pytest.mark.parametrize("spec", ["haiku", "x:y"])
def test_spec_bad_raises_naming_spec(spec):
    with pytest.raises(ValueError, match=spec):
        provider_from_spec(spec, Config(imap=ImapConfig(host="h")))


def opencode(handler) -> OpenCodeProvider:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return OpenCodeProvider("http://oc/v1", "m1", client=client)


def reply(content: str):
    return httpx.Response(200, json={"choices": [{"message": {"content": content}}]})


async def test_opencode_request_and_parse(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    seen = {}
    sessions: list[str | None] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers["authorization"]
        sessions.append(request.headers.get("x-opencode-session"))
        seen["body"] = json.loads(request.content)
        return reply('{"predicted_folder": "Bulk.Events", "confidence": 0.9}')

    provider = opencode(handler)
    r = await provider.classify(INP, DESC)
    await provider.classify(INP, DESC)
    assert (r.predicted_folder, r.confidence) == ("Bulk.Events", 0.9)
    assert sessions[0] and sessions[0].startswith("mailmap-")
    assert sessions[0] == sessions[1]
    assert seen["url"] == "http://oc/v1/chat/completions"
    assert seen["auth"] == "Bearer k"
    body = seen["body"]
    assert set(body) == {"model", "messages", "response_format", "reasoning_effort", "max_tokens"}
    assert body["model"] == "m1"
    assert body["reasoning_effort"] == "low"
    assert body["max_tokens"] == 4096
    assert body["messages"] == [{"role": "user", "content": render_prompt(INP, DESC)}]
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {"name": "classification", "schema": classify_schema(DESC), "strict": True},
    }


async def test_opencode_missing_key_raises(monkeypatch):
    monkeypatch.delenv("OPENCODE_API_KEY", raising=False)
    with pytest.raises(ModelError, match="OPENCODE_API_KEY"):
        await opencode(lambda r: reply("{}")).classify(INP, DESC)


async def test_opencode_http_error_raises(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    with pytest.raises(ModelError, match="500"):
        await opencode(lambda r: httpx.Response(500)).classify(INP, DESC)


async def test_opencode_prose_content_gives_empty(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    r = await opencode(lambda r: reply("I think it is Events.")).classify(INP, DESC)
    assert r.predicted_folder == ""


async def test_opencode_empty_content_raises(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    with pytest.raises(ModelError, match="truncated or empty"):
        await opencode(lambda r: reply("")).classify(INP, DESC)


async def test_opencode_finish_reason_length_raises(monkeypatch):
    monkeypatch.setenv("OPENCODE_API_KEY", "k")
    resp = httpx.Response(200, json={"choices": [
        {"finish_reason": "length", "message": {"content": '{"predicted_folder": "Bulk.Ev'}}]})
    with pytest.raises(ModelError, match="truncated or empty"):
        await opencode(lambda r: resp).classify(INP, DESC)
