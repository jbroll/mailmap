"""Model-stage providers: one shared prompt, Ollama and Anthropic backends."""

import json
import os
from dataclasses import dataclass
from typing import Protocol

import anthropic
import httpx

from .config import Config, ModelConfig, OllamaConfig
from .content import extract_email_summary
from .headers import Headers
from .llm import ClassificationResult, OllamaClient, load_prompt

INBOX_DESCRIPTION = "A person writing to John, or mail John must act on."

_SCHEMA = {
    "type": "object",
    "properties": {"predicted_folder": {"type": "string"}, "confidence": {"type": "number"}},
    "required": ["predicted_folder", "confidence"],
    "additionalProperties": False,
}


class ModelError(Exception):
    pass


@dataclass
class ModelInput:
    from_addr: str
    to: list[str]
    list_id: str
    subject: str
    body: str


class Provider(Protocol):
    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult: ...


def build_input(h: Headers, subject: str, body: str) -> ModelInput:
    cleaned = extract_email_summary(subject, h.from_addr, body, max_body_length=500)
    return ModelInput(h.from_addr, h.to, h.list_id, cleaned["subject"], cleaned["body"])


def render_prompt(inp: ModelInput, descriptions: dict[str, str]) -> str:
    choices = {**descriptions, "INBOX": INBOX_DESCRIPTION}
    return load_prompt("classify_v2").format(
        choices_text="\n".join(f"- {name}: {desc}" for name, desc in choices.items()),
        from_addr=inp.from_addr,
        to=", ".join(inp.to),
        list_id=inp.list_id,
        subject=inp.subject,
        body=inp.body,
    )


def normalize_choice(name: str, valid: set[str]) -> str | None:
    if name in valid:
        return name
    return next((v for v in valid if v.lower() == name.lower()), None)


def _result(data: object, descriptions: dict[str, str]) -> ClassificationResult:
    if not isinstance(data, dict):
        return ClassificationResult("", [], 0.0)
    valid = {*descriptions, "INBOX"}
    choice = normalize_choice(str(data.get("predicted_folder", "")), valid) or ""
    try:
        confidence = float(data.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    return ClassificationResult(choice, [], confidence)


class OllamaProvider:
    def __init__(self, cfg: OllamaConfig):
        self.cfg = cfg

    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult:
        prompt = render_prompt(inp, descriptions)
        try:
            async with OllamaClient(self.cfg) as client:
                # qwen3 reasons at length unless told not to: ~60 s a call instead of ~2 s.
                text = await client._generate(prompt, think=False, format=_SCHEMA)
                data = client._parse_json(text)
        except httpx.HTTPError as e:
            raise ModelError(f"ollama request failed: {type(e).__name__} {e}") from e
        return _result(data, descriptions)


class AnthropicProvider:
    def __init__(self, cfg: ModelConfig, client: anthropic.AsyncAnthropic | None = None):
        self.cfg = cfg
        self.client = client

    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult:
        client = self.client
        if client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ModelError("ANTHROPIC_API_KEY is not set")
            client = self.client = anthropic.AsyncAnthropic()
        try:
            msg = await client.messages.create(
                model=self.cfg.anthropic_model,
                max_tokens=256,
                output_config={
                    "effort": "low",
                    "format": {"type": "json_schema", "schema": _SCHEMA},
                },
                messages=[{"role": "user", "content": render_prompt(inp, descriptions)}],
            )
        except anthropic.APIError as e:
            raise ModelError(f"anthropic request failed: {e}") from e
        if msg.stop_reason == "refusal":
            raise ModelError("anthropic refused the request")
        text = next((b.text for b in msg.content if b.type == "text"), "")
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            data = None
        return _result(data, descriptions)


def make_provider(config: Config) -> Provider:
    match config.model.provider:
        case "ollama":
            return OllamaProvider(config.ollama)
        case "anthropic":
            return AnthropicProvider(config.model)
        case other:
            raise ValueError(f"unknown model provider: {other}")
