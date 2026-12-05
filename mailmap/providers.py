"""Model-stage providers: one shared prompt; Ollama, Anthropic and OpenCode backends."""

import json
import os
import uuid
from dataclasses import dataclass, replace
from typing import Any, Literal, Protocol

import anthropic
import httpx

from .config import Config, ModelConfig, OllamaConfig
from .content import extract_email_summary
from .headers import Headers
from .llm import ClassificationResult, OllamaClient, load_prompt

INBOX_DESCRIPTION = "A person writing to John, or mail John must act on."

def classify_schema(descriptions: dict[str, str]) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "predicted_folder": {"type": "string", "enum": [*descriptions, "INBOX"]},
            "confidence": {"type": "number"},
        },
        "required": ["predicted_folder", "confidence"],
        "additionalProperties": False,
    }


Effort = Literal["low", "medium", "high"]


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
    async def ask(
        self, prompt: str, schema: dict[str, Any], *, effort: Effort = "low", max_tokens: int = 256
    ) -> object: ...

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

    async def ask(
        self, prompt: str, schema: dict[str, Any], *, effort: Effort = "low", max_tokens: int = 256
    ) -> object:
        try:
            async with OllamaClient(self.cfg) as client:
                # qwen3 reasons at length unless told not to: ~60 s a call instead of ~2 s.
                text = await client._generate(prompt, think=False, format=schema)
                return client._parse_json(text)
        except httpx.HTTPError as e:
            raise ModelError(f"ollama request failed: {type(e).__name__} {e}") from e

    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult:
        answer = await self.ask(render_prompt(inp, descriptions), classify_schema(descriptions))
        return _result(answer, descriptions)


class AnthropicProvider:
    def __init__(
        self,
        cfg: ModelConfig,
        client: anthropic.AsyncAnthropic | None = None,
        model: str | None = None,
    ):
        self.cfg = cfg
        self.client = client
        self.model = model or cfg.anthropic_model

    # A cap, not a charge: unused tokens cost nothing, and a cut-off answer is a lost row.
    async def ask(
        self, prompt: str, schema: dict[str, Any], *, effort: Effort = "low", max_tokens: int = 1024
    ) -> object:
        client = self.client
        if client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise ModelError("ANTHROPIC_API_KEY is not set")
            client = self.client = anthropic.AsyncAnthropic()
        try:
            msg = await client.messages.create(
                model=self.model,
                max_tokens=max_tokens,
                output_config={
                    "effort": effort,
                    "format": {"type": "json_schema", "schema": schema},
                },
                messages=[{"role": "user", "content": prompt}],
            )
        except anthropic.APIError as e:
            raise ModelError(f"anthropic request failed: {e}") from e
        if msg.stop_reason == "refusal":
            raise ModelError("anthropic refused the request")
        if msg.stop_reason == "max_tokens":
            raise ModelError("anthropic answer truncated (max_tokens)")
        text = next((b.text for b in msg.content if b.type == "text"), "")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult:
        answer = await self.ask(render_prompt(inp, descriptions), classify_schema(descriptions))
        return _result(answer, descriptions)


class OpenCodeProvider:
    def __init__(self, base_url: str, model: str, client: httpx.AsyncClient | None = None):
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.client = client
        self.session = f"mailmap-{uuid.uuid4().hex}"

    async def ask(
        self, prompt: str, schema: dict[str, Any], *, effort: Effort = "low", max_tokens: int = 4096
    ) -> object:
        key = os.environ.get("OPENCODE_API_KEY")
        if not key:
            raise ModelError("OPENCODE_API_KEY is not set")
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": "classification", "schema": schema, "strict": True},
            },
            "reasoning_effort": effort,
            "max_tokens": max_tokens,
        }
        client = self.client or httpx.AsyncClient(timeout=60)
        try:
            resp = await client.post(
                f"{self.base_url}/chat/completions",
                json=body,
                headers={"Authorization": f"Bearer {key}", "x-opencode-session": self.session},
            )
            resp.raise_for_status()
            choice = resp.json()["choices"][0]
            text = choice["message"]["content"] or ""
        except (httpx.HTTPError, ValueError, LookupError, TypeError) as e:
            status = getattr(getattr(e, "response", None), "status_code", "")
            raise ModelError(f"opencode request failed: {type(e).__name__} {status} {e}") from e
        finally:
            if self.client is None:
                await client.aclose()
        if choice.get("finish_reason") == "length" or not text.strip():
            raise ModelError("opencode answer truncated or empty (max_tokens)")
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            return None

    async def classify(
        self, inp: ModelInput, descriptions: dict[str, str]
    ) -> ClassificationResult:
        answer = await self.ask(render_prompt(inp, descriptions), classify_schema(descriptions))
        return _result(answer, descriptions)


def provider_from_spec(spec: str, config: Config) -> Provider:
    name, sep, model = spec.partition(":")
    if sep:
        match name:
            case "ollama":
                return OllamaProvider(replace(config.ollama, model=model))
            case "anthropic":
                return AnthropicProvider(config.model, model=model)
            case "opencode":
                return OpenCodeProvider(config.model.opencode_base_url, model)
    raise ValueError(f"unknown model spec: {spec}")


def make_provider(config: Config) -> Provider:
    match config.model.provider:
        case "ollama":
            return OllamaProvider(config.ollama)
        case "anthropic":
            return AnthropicProvider(config.model)
        case other:
            raise ValueError(f"unknown model provider: {other}")
